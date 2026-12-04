"""Run the supplied 45-strategy study and retrospective walk-forward together.

The execution engine and strategy-selection rules are unchanged.  The actual
configuration saved by the main run is the configuration used by the rolling
run, including any explicit engine command-line overrides.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import btc_exhaustive_backtest as engine
import walk_forward_btc_backtest as rolling
from excel_report import build_excel_report, validate_xlsx_runtime
from report_metrics import compute_report_metrics

ROOT = Path(__file__).resolve().parent
TAIPEI = timezone(timedelta(hours=8))
SOURCE_FILES = ("btc_exhaustive_backtest.py", "backtest_indicators.py",
                "backtest_diagnostics.py", "walk_forward_btc_backtest.py",
                "excel_report.py", "report_metrics.py", "run_research.py")


def save_json(path: Path, value) -> None:
    path.write_text(json.dumps(engine.make_json_safe(value), ensure_ascii=False,
                               indent=2, allow_nan=False), encoding="utf-8")


def source_snapshot() -> dict[str, str]:
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES}


@contextmanager
def output_lock(directory: Path):
    """An OS lock is released even if the console/process is forcibly closed."""
    handle = (directory / ".research.lock").open("a+b")
    handle.seek(0, 2)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    acquired = False
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
        yield
    except OSError as exc:
        if not acquired:
            raise RuntimeError("這個結果資料夾已有回測執行中；請等待前一次完成。") from exc
        raise
    finally:
        if acquired:
            handle.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def save_rolling(result: dict, output_dir: Path, csv_path: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for key in ("equity", "trades", "folds", "ranking", "summary", "buy_hold_equity"):
        result[key].to_csv(output_dir / f"walk_forward_{key}.csv", index=False,
                           encoding="utf-8-sig")
    metadata = result["metadata"]
    metadata["data_file"] = str(csv_path)
    metadata["data_sha256"] = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    metadata["source_sha256"] = {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in ("walk_forward_btc_backtest.py", "btc_exhaustive_backtest.py",
                     "backtest_indicators.py", "backtest_diagnostics.py")
    }
    save_json(output_dir / "walk_forward_metadata.json", metadata)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="執行45組策略主回測、回溯滾動測試，並匯出同一份Excel報告。",
        epilog="其他主回測參數會傳給原始引擎；滾動測試沿用該次主回測實際保存的同一份設定。")
    parser.add_argument("--csv", type=Path, default=ROOT / "BTC_USDT_OKX_1h_6y_2026-10-01.csv")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs" / "research")
    parser.add_argument("--strategy", choices=("all",), default="all",
                        help="完整研究固定比較全部45組策略")
    parser.add_argument("--train-months", type=int, default=12)
    parser.add_argument("--test-months", type=int, default=3)
    parser.add_argument("--min-closed-trades", type=int, default=30)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    copies = parser.add_mutually_exclusive_group()
    copies.add_argument("--no-excel-copy", action="store_true")
    copies.add_argument("--excel-copy-dir", type=Path, default=Path.home() / "Downloads")
    args, engine_args = parser.parse_known_args(argv)
    if min(args.train_months, args.test_months, args.min_closed_trades) < 1:
        parser.error("訓練月數、測試月數與最少交易筆數都必須大於零。")
    return args, engine_args


def run(args, engine_args) -> Path:
    validate_xlsx_runtime()
    csv_path = args.csv.expanduser().resolve(strict=True)
    output = args.output_dir.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    status_path = output / "research_run.json"
    with output_lock(output):
        status = {
            "status": "running", "started_at": datetime.now(TAIPEI).isoformat(),
            "csv": str(csv_path), "data_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
            "source_sha256": source_snapshot(),
            "completed_stages": [],
        }
        save_json(status_path, status)
        try:
            main_dir = output / "automatic_backtest"
            rolling_dir = output / "walk_forward"
            print("\n[1/3] 執行45組策略主回測（完整期間及歷史尾段）", flush=True)
            command = [sys.executable, "-E", "-s", "-B", "-X", "utf8", "-u",
                       str(ROOT / "btc_exhaustive_backtest.py"),
                       "--csv", str(csv_path), "--strategy", "all",
                       "--output-dir", str(main_dir), "--no-excel", *engine_args]
            subprocess.run(command, cwd=ROOT, check=True)
            metadata = json.loads((main_dir / "run_metadata.json").read_text(encoding="utf-8"))
            config = engine.Config(**metadata["config"])
            if source_snapshot() != status["source_sha256"]:
                raise RuntimeError("程式在回測執行過程中變動；請儲存修改後重新執行。")
            if metadata["data_sha256"].lower() != status["data_sha256"].lower():
                raise RuntimeError("主回測行情檔在執行過程中變動，停止滾動測試。")
            status["completed_stages"].append("main_backtest")
            save_json(status_path, status)

            print("\n[2/3] 執行回溯滾動測試（訓練選策略，測試資金逐輪承接）", flush=True)
            result = rolling.run_walk_forward(
                engine.load_ohlcv(csv_path), config,
                args.train_months, args.test_months, args.min_closed_trades, args.workers)
            if result["metadata"]["config"] != asdict(config):
                raise RuntimeError("主回測與滾動測試的共用設定不一致。")
            save_rolling(result, rolling_dir, csv_path)
            if source_snapshot() != status["source_sha256"]:
                raise RuntimeError("程式在滾動測試過程中變動；請重新執行。")
            if result["metadata"]["data_sha256"].lower() != status["data_sha256"].lower():
                raise RuntimeError("滾動測試行情檔與主回測不同，停止匯出。")
            print(result["summary"].to_string(index=False), flush=True)
            status["completed_stages"].append("walk_forward")
            save_json(status_path, status)

            print("\n[3/3] 匯出主回測、滾動測試與報告摘要至同一份Excel", flush=True)
            metrics = compute_report_metrics(main_dir, rolling_dir, csv_path)
            save_json(output / "report_metrics.json", metrics)
            stamp = datetime.now(TAIPEI).strftime("%Y%m%d_%H%M%S_%f")
            report_path = output / f"BTC回測與滾動測試結果_{stamp}.xlsx"
            build_excel_report(main_dir, report_path, rolling_dir=rolling_dir,
                               report_metrics=metrics)
            if not report_path.is_file():
                raise RuntimeError("Excel匯出未產生報告。")
            if (source_snapshot() != status["source_sha256"] or
                    hashlib.sha256(csv_path.read_bytes()).hexdigest() != status["data_sha256"]):
                raise RuntimeError("程式或行情檔在匯出過程中變動；請重新執行。")
            copied = None if args.no_excel_copy else engine.copy_excel_report(
                report_path, args.excel_copy_dir)
            status.update(
                status="completed", finished_at=datetime.now(TAIPEI).isoformat(),
                primary_path=str(report_path), copy_path=str(copied) if copied else None,
                config=asdict(config), shared_config_identical=True,
                fold_count=result["metadata"]["fold_count"],
                retrospective_validation=True,
                main_output=str(main_dir), rolling_output=str(rolling_dir),
            )
            status["completed_stages"].append("combined_excel")
            save_json(status_path, status)
            print(f"\nSUCCESS: 主回測與{status['fold_count']}輪滾動測試全部完成。", flush=True)
            print(f"Excel: {report_path}", flush=True)
            if copied:
                print(f"下載資料夾副本: {copied}", flush=True)
            return report_path
        except BaseException as exc:
            status.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                          finished_at=datetime.now(TAIPEI).isoformat())
            save_json(status_path, status)
            raise


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args, engine_args = parse_args(argv)
    try:
        run(args, engine_args)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: 回測或滾動測試未完成：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
