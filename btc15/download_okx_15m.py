"""Download verified, closed OKX BTC-USDT spot candles without credentials."""

import argparse
import csv
import hashlib
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
API = "https://www.okx.com/api/v5"
HISTORY_URL = f"{API}/market/history-candles"
BAR_MS = 15 * 60 * 1000
CHUNK_MS = 30 * 24 * 60 * 60 * 1000
TAIPEI = timezone(timedelta(hours=8))
REQUEST_LOCK = threading.Lock()
next_request = 0.0


def request_data(url):
    global next_request
    for attempt in range(8):
        try:
            with REQUEST_LOCK:
                time.sleep(max(0, next_request - time.monotonic()))
                next_request = time.monotonic() + 0.145
            request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urlopen(request, timeout=20) as response:
                payload = json.load(response)
            if payload["code"] != "0":
                raise RuntimeError(str(payload)[:200])
            return payload["data"]
        except (OSError, RuntimeError, ValueError) as error:
            if attempt == 7:
                raise RuntimeError(f"OKX request failed: {url}") from error
            time.sleep(min(0.5 * 2**attempt, 12))


def timestamp_ms(value):
    return int(value.timestamp() * 1000)


def iso_time(ms, zone=timezone.utc):
    return datetime.fromtimestamp(ms / 1000, zone).isoformat(sep=" ")


def write_atomically(path, write):
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                            suffix=".tmp", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            write(temp)
            temp.close()
            temp_path.replace(path)
        finally:
            temp.close()
            temp_path.unlink(missing_ok=True)


def load_range(start, end):
    cache = DATA / "cache" / f"{start}-{end}.json"
    expected = list(range(start, end, BAR_MS))
    if cache.exists():
        try:
            rows = json.loads(cache.read_text(encoding="utf-8"))
            if [int(row[0]) for row in rows] == expected:
                return rows
        except (ValueError, TypeError, IndexError):
            pass

    cursor = end
    rows = []
    while cursor > start:
        page = request_data(f"{HISTORY_URL}?instId=BTC-USDT&bar=15m&limit=300&after={cursor}")
        relevant = sorted((row for row in page if start <= int(row[0]) < cursor),
                          key=lambda row: int(row[0]), reverse=True)
        if not relevant or int(relevant[0][0]) != cursor - BAR_MS:
            raise RuntimeError(f"OKX history gap before {iso_time(cursor)}")
        rows.extend(row[:6] for row in relevant if str(row[8]) == "1")
        cursor = int(relevant[-1][0])

    rows.reverse()
    if [int(row[0]) for row in rows] != expected:
        raise RuntimeError(f"Missing, unconfirmed or duplicate candles: {iso_time(start)} to {iso_time(end)}")
    write_atomically(cache, lambda file: json.dump(rows, file, separators=(",", ":")))
    return rows


def write_candles(file, chunks, start, end):
    writer = csv.writer(file)
    writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
    expected = start
    for chunk_start in sorted(chunks):
        for timestamp, open_, high, low, close, volume in chunks[chunk_start]:
            prices = [float(value) for value in (open_, high, low, close)]
            o, h, l, c = prices
            v = float(volume)
            if (int(timestamp) != expected or not all(math.isfinite(value) for value in (*prices, v))
                    or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0):
                raise ValueError(f"Invalid candle at {timestamp}. Expected {expected}.")
            writer.writerow([iso_time(expected), open_, high, low, close, volume])
            expected += BAR_MS
    if expected != end:
        raise RuntimeError("The output does not cover the complete verified range.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default="2020-01-01",
                        help="First Taipei date, inclusive")
    parser.add_argument("--end", type=date.fromisoformat, default="2026-12-12",
                        help="Last Taipei date, through its confirmed candles")
    args = parser.parse_args()
    start = timestamp_ms(datetime.combine(args.start, datetime.min.time(), TAIPEI))
    requested_end = datetime.combine(args.end + timedelta(days=1), datetime.min.time(), TAIPEI)
    server_time = int(request_data(f"{API}/public/time")[0]["ts"])
    end = min(timestamp_ms(requested_end), server_time // BAR_MS * BAR_MS)
    if end <= start:
        parser.error("No fully closed candles within the requested date range.")

    (DATA / "cache").mkdir(parents=True, exist_ok=True)
    target = DATA / f"BTC_USDT_OKX_15m_{args.start}_{args.end}.csv"
    chunks = {}
    print(f"OKX spot BTC-USDT 15m: {iso_time(start, TAIPEI)} to {iso_time(end, TAIPEI)} (end exclusive)", flush=True)
    with ThreadPoolExecutor(max_workers=10) as pool:
        pending = {pool.submit(load_range, point, min(point + CHUNK_MS, end)): point
                   for point in range(start, end, CHUNK_MS)}
        for future in as_completed(pending):
            chunks[pending[future]] = future.result()
            if len(chunks) % 8 == 0 or len(chunks) == len(pending):
                print(f"{len(chunks)}/{len(pending)} chunks verified", flush=True)

    write_atomically(target, lambda file: write_candles(file, chunks, start, end))
    info = {
        "exchange": "OKX",
        "market": "spot",
        "instrument": "BTC-USDT",
        "interval": "15m",
        "timezone": "Asia/Taipei",
        "start_taipei": iso_time(start, TAIPEI),
        "last_open_taipei": iso_time(end - BAR_MS, TAIPEI),
        "end_exclusive_taipei": iso_time(end, TAIPEI),
        "requested_end_exclusive_taipei": requested_end.isoformat(sep=" "),
        "through_requested_end": end == timestamp_ms(requested_end),
        "rows": (end - start) // BAR_MS,
        "gaps": 0,
        "duplicates": 0,
        "only_closed": True,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "source": HISTORY_URL,
    }
    write_atomically(target.with_suffix(".json"), lambda file: json.dump(info, file, ensure_ascii=False, indent=2))
    print(json.dumps(info, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
