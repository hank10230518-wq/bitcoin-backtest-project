"""目前45組回測使用的資料讀取與技術指標。

所有設定都由主程式的共用 Config 傳入；本模組沒有另一份預設參數。
僅計算會被目前進場規則使用的數值，不保留舊版ATR、槓桿或加倉策略。
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any

import numpy as np
import pandas as pd

HOURS_PER_YEAR = 24 * 365
REQUIRED_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume")



def completed_hour_utc() -> pd.Timestamp:
    """Timestamp of the last fully closed UTC hourly candle."""

    return pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=1)


def download_okx_ohlcv(
    output_path: Path,
    years: int,
    symbol: str = "BTC/USDT",
    timeframe: str = "1h",
) -> pd.DataFrame:
    """Download only completed OHLCV candles from OKX via ccxt.

    ccxt is intentionally imported here so a CSV-only run does not require it.
    The loop advances from the last returned timestamp, avoiding duplicated bars.
    """

    try:
        import ccxt  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "ccxt is not installed. Run: pip install ccxt  (or pip install -r requirements.txt)"
        ) from exc

    end = completed_hour_utc()
    start = end - pd.DateOffset(years=years) + pd.Timedelta(hours=1)
    exchange = ccxt.okx({"enableRateLimit": True})
    since_ms = int(start.timestamp() * 1_000)
    end_ms = int((end + pd.Timedelta(hours=1)).timestamp() * 1_000)
    interval_ms = 60 * 60 * 1_000
    rows: list[list[float]] = []
    retry_count = 0

    print(f"Downloading {symbol} {timeframe}: {start} to {end} (UTC)")
    while since_ms < end_ms:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=since_ms, limit=300)
            retry_count = 0
        except (ccxt.NetworkError, ccxt.ExchangeError) as exc:
            retry_count += 1
            if retry_count > 3:
                raise RuntimeError(f"OKX download failed after 3 retries: {exc}") from exc
            wait_seconds = retry_count * 2
            print(f"OKX request failed ({exc}); retrying in {wait_seconds}s")
            time.sleep(wait_seconds)
            continue

        if not batch:
            break
        rows.extend(batch)
        next_since = int(batch[-1][0]) + interval_ms
        if next_since <= since_ms:
            raise RuntimeError("OKX returned a non-advancing timestamp; stopped to avoid an infinite loop.")
        since_ms = next_since
        print(f"  downloaded through {pd.to_datetime(batch[-1][0], unit='ms', utc=True)}", end="\r")

    if not rows:
        raise RuntimeError("OKX returned no candles.")
    frame = pd.DataFrame(rows, columns=REQUIRED_COLUMNS)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    frame = (
        frame.drop_duplicates("timestamp")
        .sort_values("timestamp")
        .loc[lambda x: (x["timestamp"] >= start) & (x["timestamp"] <= end)]
        .reset_index(drop=True)
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_path, index=False)
    print(f"\nSaved {len(frame):,} candles to {output_path}")
    return frame


def load_ohlcv(csv_path: Path) -> pd.DataFrame:
    """Load and validate a standard OHLCV CSV without silently repairing prices."""

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")
    frame = pd.read_csv(csv_path)
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    aliases = {"time": "timestamp", "date": "timestamp", "datetime": "timestamp", "vol": "volume"}
    frame = frame.rename(columns={key: value for key, value in aliases.items() if key in frame.columns})
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")

    frame = frame.loc[:, REQUIRED_COLUMNS].copy()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    for column in REQUIRED_COLUMNS[1:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna().drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    if len(frame) < 100:
        raise ValueError("At least 100 clean OHLCV rows are required.")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any() or (frame["volume"] < 0).any():
        raise ValueError("Prices must be positive and volume cannot be negative.")
    if ((frame["high"] < frame[["open", "close", "low"]].max(axis=1)) | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))).any():
        raise ValueError("OHLC validation failed: high/low are inconsistent with open or close.")

    gaps = frame["timestamp"].diff().dropna().gt(pd.Timedelta(hours=1)).sum()
    if gaps:
        print(f"Warning: found {int(gaps)} gap(s) longer than one hour; no synthetic candles were inserted.")
    return frame


def wilder_rsi(close: pd.Series, period: int) -> pd.Series:
    change = close.diff()
    gains = change.clip(lower=0.0)
    losses = -change.clip(upper=0.0)
    average_gain = gains.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    average_loss = losses.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = average_gain / average_loss.replace(0.0, np.nan)
    value = 100.0 - 100.0 / (1.0 + rs)
    value = value.mask((average_loss == 0) & (average_gain > 0), 100.0)
    value = value.mask((average_gain == 0) & (average_loss > 0), 0.0)
    return value.mask((average_gain == 0) & (average_loss == 0), 50.0)


def parabolic_sar(high: pd.Series, low: pd.Series, close: pd.Series, step: float, maximum: float) -> pd.Series:
    """PSAR implemented directly so its behavior is transparent and reproducible."""

    highs, lows, closes = high.to_numpy(dtype=float), low.to_numpy(dtype=float), close.to_numpy(dtype=float)
    result = np.full(len(close), np.nan, dtype=float)
    if len(close) < 2:
        return pd.Series(result, index=close.index, name="psar")

    bull = closes[1] >= closes[0]
    sar = lows[0] if bull else highs[0]
    extreme = highs[0] if bull else lows[0]
    acceleration = step
    result[0] = sar

    for index in range(1, len(close)):
        candidate = sar + acceleration * (extreme - sar)
        if bull:
            candidate = min(candidate, lows[index - 1], lows[index - 2] if index > 1 else lows[index - 1])
            if lows[index] < candidate:
                bull, sar, extreme, acceleration = False, extreme, lows[index], step
            else:
                sar = candidate
                if highs[index] > extreme:
                    extreme, acceleration = highs[index], min(maximum, acceleration + step)
        else:
            candidate = max(candidate, highs[index - 1], highs[index - 2] if index > 1 else highs[index - 1])
            if highs[index] > candidate:
                bull, sar, extreme, acceleration = True, extreme, highs[index], step
            else:
                sar = candidate
                if lows[index] < extreme:
                    extreme, acceleration = lows[index], min(maximum, acceleration + step)
        result[index] = sar
    return pd.Series(result, index=close.index, name="psar")


def add_indicators(frame: pd.DataFrame, config: Any) -> pd.DataFrame:
    """Calculate only the ten numerical series used by the desktop entries."""
    df = frame.copy()
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]

    fast = close.ewm(span=config.macd_fast, adjust=False, min_periods=config.macd_fast).mean()
    slow = close.ewm(span=config.macd_slow, adjust=False, min_periods=config.macd_slow).mean()
    df["macd"] = fast - slow
    df["macd_signal"] = df["macd"].ewm(span=config.macd_signal, adjust=False, min_periods=config.macd_signal).mean()
    df["rsi"] = wilder_rsi(close, config.rsi_period)

    middle = close.rolling(config.bb_period, min_periods=config.bb_period).mean()
    deviation = close.rolling(config.bb_period, min_periods=config.bb_period).std(ddof=0)
    df["bb_upper"] = middle + config.bb_std * deviation
    df["bb_lower"] = middle - config.bb_std * deviation
    df["psar"] = parabolic_sar(high, low, close, config.psar_step, config.psar_maximum)

    typical_price = (high + low + close) / 3.0
    raw_money_flow = typical_price * volume
    positive_flow = raw_money_flow.where(typical_price.diff() > 0, 0.0).rolling(config.mfi_period, min_periods=config.mfi_period).sum()
    negative_flow = raw_money_flow.where(typical_price.diff() < 0, 0.0).rolling(config.mfi_period, min_periods=config.mfi_period).sum()
    money_ratio = positive_flow / negative_flow.replace(0.0, np.nan)
    mfi = 100.0 - 100.0 / (1.0 + money_ratio)
    mfi = mfi.mask((negative_flow == 0) & (positive_flow > 0), 100.0)
    mfi = mfi.mask((positive_flow == 0) & (negative_flow > 0), 0.0)
    df["mfi"] = mfi.mask((positive_flow == 0) & (negative_flow == 0), 50.0)

    df["volume_ma"] = volume.rolling(config.volume_period, min_periods=config.volume_period).mean()
    df["volume_ratio"] = volume / df["volume_ma"].replace(0.0, np.nan)
    df["return_1h"] = close.pct_change()
    return df
