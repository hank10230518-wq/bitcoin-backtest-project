from __future__ import annotations

import json
import math
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import btc_exhaustive_backtest as backtest  # noqa: E402


DATA_PATH = ROOT / "BTC_USDT_OKX_1h_6y_2026-10-01.csv"
CURRENT_DIR = ROOT / "outputs" / "teacher_evidence_2026-10-27" / "current"
OUTPUT_DIR = ROOT / "docx_task_2026-10-27"
SLIPPAGE = backtest.Config().slippage_rate


def safe_number(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): safe_number(v) for k, v in value.items()}
    if isinstance(value, list):
        return [safe_number(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return None if not math.isfinite(float(value)) else float(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def load_sample_files(strategy: str, sample: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    suffix = "_oos" if sample == "oos" else ""
    trades = pd.read_csv(CURRENT_DIR / f"trades_{strategy}{suffix}.csv")
    equity = pd.read_csv(CURRENT_DIR / f"equity_{strategy}{suffix}.csv")
    open_positions = pd.read_csv(CURRENT_DIR / f"open_positions_{strategy}{suffix}.csv")
    return trades, equity, open_positions


def slippage_cost(trades: pd.DataFrame, open_positions: pd.DataFrame, rate: float) -> float:
    total = 0.0
    if rate <= 0:
        return 0.0
    if not trades.empty:
        for row in trades.itertuples(index=False):
            qty = float(row.quantity)
            if row.side == "long":
                entry_raw = float(row.entry_price) / (1.0 + rate)
                exit_raw = float(row.exit_price) / (1.0 - rate)
            else:
                entry_raw = float(row.entry_price) / (1.0 - rate)
                exit_raw = float(row.exit_price) / (1.0 + rate)
            total += qty * (abs(float(row.entry_price) - entry_raw) + abs(float(row.exit_price) - exit_raw))
    if not open_positions.empty:
        for row in open_positions.itertuples(index=False):
            qty = float(row.quantity)
            entry_raw = float(row.entry_price) / (1.0 + rate if row.side == "long" else 1.0 - rate)
            total += qty * abs(float(row.entry_price) - entry_raw)
    return total


def detailed_stats(
    strategy: str,
    sample: str,
    trades: pd.DataFrame,
    equity: pd.DataFrame,
    open_positions: pd.DataFrame,
    summary_row: dict[str, Any],
    slippage_rate: float,
) -> dict[str, Any]:
    fees = float(trades.get("entry_fee", pd.Series(dtype=float)).sum())
    fees += float(trades.get("exit_fee", pd.Series(dtype=float)).sum())
    fees += float(open_positions.get("entry_fee", pd.Series(dtype=float)).sum())
    slip = slippage_cost(trades, open_positions, slippage_rate)
    net = float(summary_row["final_equity"]) - float(summary_row["initial_equity"])
    gross_before_costs = net + fees + slip
    notionals = []
    if not trades.empty:
        notionals.extend(trades["notional_at_entry"].astype(float).tolist())
    if not open_positions.empty:
        notionals.extend(open_positions["notional_at_entry"].astype(float).tolist())
    exposure = (
        equity["entry_notional_locked"].astype(float)
        / equity["equity"].astype(float).replace(0, np.nan)
        * 100.0
    )
    reasons = trades["exit_reason"].value_counts().to_dict() if not trades.empty else {}
    stop_exits = int(reasons.get("hard_stop", 0) + reasons.get("fixed_stop", 0))
    take_profit_exits = int(reasons.get("fixed_take_profit", 0))
    attempts = int(equity["long_entry_attempts"].iloc[-1] + equity["short_entry_attempts"].iloc[-1])
    entries = int(equity["entries_count"].iloc[-1])
    return {
        "strategy": strategy,
        "sample": sample,
        "signals": attempts,
        "entries": entries,
        "rejected": attempts - entries,
        "take_profit_exits": take_profit_exits,
        "stop_loss_exits": stop_exits,
        "other_exits": int(len(trades) - take_profit_exits - stop_exits),
        "open_positions": int(len(open_positions)),
        "average_holding_hours": float(trades["holding_hours"].mean()) if not trades.empty else None,
        "average_order_usd": float(np.mean(notionals)) if notionals else None,
        "average_exposure_pct": float(exposure.mean()),
        "time_in_market_pct": float(summary_row["time_in_market_pct"]),
        "gross_pnl_before_fee_slippage": gross_before_costs,
        "fees": fees,
        "slippage": slip,
        "total_cost": fees + slip,
        "net_pnl": net,
        "realized_net_pnl": float(summary_row["realized_pnl"]),
        "unrealized_net_pnl": float(summary_row["unrealized_pnl"]),
        "total_return_pct": float(summary_row["total_return_pct"]),
        "annualized_return_pct": float(summary_row["annualized_return_pct"]),
        "max_drawdown_pct": float(summary_row["max_drawdown_pct"]),
        "sharpe": float(summary_row["sharpe_hourly_annualized"]),
    }


def current_diagnostics() -> tuple[pd.DataFrame, dict[str, Any]]:
    summary = pd.read_csv(CURRENT_DIR / "summary.csv")
    rows = []
    for row in summary.to_dict(orient="records"):
        strategy = str(row["strategy"])
        sample = str(row["sample"])
        trades, equity, open_positions = load_sample_files(strategy, sample)
        rows.append(detailed_stats(strategy, sample, trades, equity, open_positions, row, SLIPPAGE))
    detail = pd.DataFrame(rows)
    full = detail[detail["sample"] == "full"]
    oos = detail[detail["sample"] == "oos"]
    overview = {
        "strategy_count": int(full["strategy"].nunique()),
        "initial_cash_per_strategy": 10_000.0,
        "median_average_order_usd": float(full["average_order_usd"].median()),
        "all_entries_average_order_usd": weighted_average(full, "average_order_usd", "entries"),
        "median_average_exposure_pct": float(full["average_exposure_pct"].median()),
        "median_time_in_market_pct": float(full["time_in_market_pct"].median()),
        "median_net_pnl": float(full["net_pnl"].median()),
        "median_total_return_pct": float(full["total_return_pct"].median()),
        "median_oos_return_pct": float(oos["total_return_pct"].median()),
        "median_gross_before_costs": float(full["gross_pnl_before_fee_slippage"].median()),
        "median_fees": float(full["fees"].median()),
        "median_slippage": float(full["slippage"].median()),
        "median_total_cost": float(full["total_cost"].median()),
        "total_entries_all_independent_accounts": int(full["entries"].sum()),
        "total_closed_trades_all_independent_accounts": int(
            (full["take_profit_exits"] + full["stop_loss_exits"] + full["other_exits"]).sum()
        ),
        "profitable_strategies": int((full["total_return_pct"] > 0).sum()),
        "profitable_oos_strategies": int((oos["total_return_pct"] > 0).sum()),
    }
    return detail, overview


def weighted_average(frame: pd.DataFrame, value_col: str, weight_col: str) -> float | None:
    values = frame[value_col].astype(float)
    weights = frame[weight_col].astype(float)
    mask = values.notna() & (weights > 0)
    if not mask.any():
        return None
    return float(np.average(values[mask], weights=weights[mask]))


def run_variant(name: str, config: backtest.Config, specs: Iterable[backtest.StrategySpec]) -> pd.DataFrame:
    print(f"Preparing variant {name}", flush=True)
    raw = backtest.load_ohlcv(DATA_PATH)
    window = backtest.resolve_trade_window(raw, config)
    raw = raw.iloc[: window["trade_end_index_exclusive"]].reset_index(drop=True)
    data = backtest.prepare_data(raw, config)
    trade_start = int(window["trade_start_index"])
    trade_bars = len(data) - trade_start
    oos_start = trade_start + int(trade_bars * 0.70)
    rows = []
    specs = list(specs)
    for i, spec in enumerate(specs, 1):
        print(f"{name} [{i}/{len(specs)}] {spec.strategy_id}", flush=True)
        for sample, start in (("full", trade_start), ("oos", oos_start)):
            trades, equity = backtest.run_backtest(data, spec, config, start)
            stats = backtest.metrics(trades, equity, config.initial_cash)
            open_positions = pd.DataFrame(equity.attrs["open_positions"])
            rows.append(detailed_stats(
                spec.strategy_id, sample, trades, equity, open_positions,
                stats, config.slippage_rate,
            ))
    return pd.DataFrame(rows)


def aggregate_volume(detail: pd.DataFrame, threshold: float) -> dict[str, Any]:
    full = detail[detail["sample"] == "full"]
    oos = detail[detail["sample"] == "oos"]
    return {
        "threshold": threshold,
        "strategy_count": int(full["strategy"].nunique()),
        "total_entries": int(full["entries"].sum()),
        "median_entries_per_strategy": float(full["entries"].median()),
        "weighted_average_holding_hours": weighted_average(full, "average_holding_hours", "entries"),
        "sum_gross_before_costs": float(full["gross_pnl_before_fee_slippage"].sum()),
        "sum_total_cost": float(full["total_cost"].sum()),
        "sum_net_pnl": float(full["net_pnl"].sum()),
        "median_return_pct": float(full["total_return_pct"].median()),
        "median_oos_return_pct": float(oos["total_return_pct"].median()),
    }


def buy_and_hold(data: pd.DataFrame, start_index: int, initial_cash: float, fee: float, slip: float) -> dict[str, Any]:
    frame = data.iloc[start_index:].reset_index(drop=True)
    first_open = float(frame["open"].iloc[0])
    entry_fill = first_open * (1.0 + slip)
    notional = initial_cash / (1.0 + fee)
    entry_fee = notional * fee
    qty = notional / entry_fill
    equity = qty * frame["close"].astype(float)
    values = np.concatenate(([initial_cash], equity.to_numpy()))
    returns = pd.Series(values).pct_change().iloc[1:]
    peaks = np.maximum.accumulate(values)
    drawdown = values / peaks - 1.0
    elapsed = (pd.Timestamp(frame["timestamp"].iloc[-1]) + pd.Timedelta(hours=1) - pd.Timestamp(frame["timestamp"].iloc[0])).total_seconds()
    years = elapsed / (365.25 * 24 * 3600)
    final = float(equity.iloc[-1])
    sharpe = float(np.sqrt(backtest.HOURS_PER_YEAR) * returns.mean() / returns.std(ddof=0))
    return {
        "initial_equity": initial_cash,
        "final_equity": final,
        "total_return_pct": (final / initial_cash - 1.0) * 100.0,
        "annualized_return_pct": ((final / initial_cash) ** (1.0 / years) - 1.0) * 100.0,
        "max_drawdown_pct": float(drawdown.min() * 100.0),
        "sharpe": sharpe,
        "entry_fee": entry_fee,
        "entry_slippage": qty * (entry_fill - first_open),
        "time_in_market_pct": 100.0,
    }


def median_strategy_comparison(detail: pd.DataFrame) -> dict[str, Any]:
    full = detail[detail["sample"] == "full"]
    return {
        "total_return_pct": float(full["total_return_pct"].median()),
        "annualized_return_pct": float(full["annualized_return_pct"].median()),
        "max_drawdown_pct": float(full["max_drawdown_pct"].median()),
        "sharpe": float(full["sharpe"].median()),
        "trading_cost": float(full["total_cost"].median()),
        "time_in_market_pct": float(full["time_in_market_pct"].median()),
    }


def data_audit(raw: pd.DataFrame) -> dict[str, Any]:
    ts = pd.to_datetime(raw["timestamp"], utc=True)
    diffs = ts.diff().dropna()
    gaps = diffs[diffs != pd.Timedelta(hours=1)]
    invalid_ohlc = (
        (raw["high"] < raw[["open", "close", "low"]].max(axis=1))
        | (raw["low"] > raw[["open", "close", "high"]].min(axis=1))
    )
    return {
        "rows": int(len(raw)),
        "start": ts.iloc[0].isoformat(),
        "end": ts.iloc[-1].isoformat(),
        "columns": list(raw.columns),
        "null_cells": int(raw.isna().sum().sum()),
        "duplicate_timestamps": int(ts.duplicated().sum()),
        "non_hourly_gaps": int(len(gaps)),
        "missing_hours_implied": int(sum(max(int(d / pd.Timedelta(hours=1)) - 1, 0) for d in gaps)),
        "invalid_ohlc_rows": int(invalid_ohlc.sum()),
        "negative_volume_rows": int((raw["volume"] < 0).sum()),
    }


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    current_detail, overview = current_diagnostics()
    current_detail.to_csv(OUTPUT_DIR / "strategy_diagnostics.csv", index=False)

    specs = backtest.build_strategy_specs()
    volume_specs = [spec for spec in specs if spec.volume_filter]
    current_volume = current_detail[current_detail["strategy"].isin([s.strategy_id for s in volume_specs])]
    config = backtest.Config()
    volume_1_path = OUTPUT_DIR / "volume_1_0_diagnostics.csv"
    volume_2_path = OUTPUT_DIR / "volume_2_0_diagnostics.csv"
    zero_cost_path = OUTPUT_DIR / "zero_cost_diagnostics.csv"
    volume_1 = (pd.read_csv(volume_1_path) if volume_1_path.is_file()
                else run_variant("volume_1_0", replace(config, entry_volume_multiple=1.0), volume_specs))
    volume_2 = (pd.read_csv(volume_2_path) if volume_2_path.is_file()
                else run_variant("volume_2_0", replace(config, entry_volume_multiple=2.0), volume_specs))
    zero_cost = (pd.read_csv(zero_cost_path) if zero_cost_path.is_file()
                 else run_variant("zero_cost", replace(config, fee_rate=0.0, slippage_rate=0.0), specs))

    raw = backtest.load_ohlcv(DATA_PATH)
    window = backtest.resolve_trade_window(raw, config)
    raw_window = raw.iloc[: window["trade_end_index_exclusive"]].reset_index(drop=True)
    trade_start = int(window["trade_start_index"])
    data = backtest.prepare_data(raw_window, config)
    buy_hold = buy_and_hold(data, trade_start, config.initial_cash, config.fee_rate, config.slippage_rate)

    evidence = {
        "generated_for_date": "2026-10-27",
        "data_audit": data_audit(raw),
        "current_config": asdict(config),
        "trade_window": {
            "indicator_history_start": window["history_start"],
            "indicator_history_end_exclusive": window["indicator_history_end_exclusive"],
            "trading_start": window["trade_start"],
            "trading_end_exclusive": window["trade_end_exclusive"],
            "trading_bars": len(data) - trade_start,
            "oos_start": data["timestamp"].iloc[trade_start + int((len(data) - trade_start) * 0.70)],
        },
        "current_overview": overview,
        "volume_threshold_comparison": [
            aggregate_volume(volume_1, 1.0),
            aggregate_volume(current_volume, 1.5),
            aggregate_volume(volume_2, 2.0),
        ],
        "comparison": {
            "strategy_median_actual": median_strategy_comparison(current_detail),
            "buy_and_hold": buy_hold,
            "strategy_median_zero_cost": median_strategy_comparison(zero_cost),
            "note": "Strategy values are medians across 45 independent USD 10,000 accounts, not a combined portfolio.",
        },
    }
    (OUTPUT_DIR / "teacher_evidence.json").write_text(
        json.dumps(safe_number(evidence), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    volume_1.to_csv(OUTPUT_DIR / "volume_1_0_diagnostics.csv", index=False)
    volume_2.to_csv(OUTPUT_DIR / "volume_2_0_diagnostics.csv", index=False)
    zero_cost.to_csv(OUTPUT_DIR / "zero_cost_diagnostics.csv", index=False)
    print(f"Evidence written to {OUTPUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
