"""Chronological rolling strategy selection using the existing execution engine.

The fixed 39-field configuration was previously tuned on this historical data.
This is therefore retrospective walk-forward selection, NOT pristine unseen OOS.
Only the winning strategy is selected each fold; indicator parameters are fixed.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import btc_exhaustive_backtest as engine

ROOT = Path(__file__).resolve().parent
WORKER_DATA = None
SPECS = {s.strategy_id: s for s in engine.build_strategy_specs()}


@dataclass(frozen=True)
class Fold:
    fold: int
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp


def build_folds(start, end, train_months=12, test_months=3):
    if train_months <= 0 or test_months <= 0:
        raise ValueError("Training and test months must be positive.")
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        raise ValueError("Ordered timezone-aware date boundaries are required.")
    folds = []
    test_start = start + pd.DateOffset(months=train_months)
    while test_start < end:
        test_end = min(test_start + pd.DateOffset(months=test_months), end)
        folds.append(Fold(len(folds) + 1, test_start - pd.DateOffset(months=train_months),
                          test_start, test_start, test_end))
        test_start = test_end
    if not folds:
        raise ValueError("Not enough data after the training window.")
    return folds


def settle_boundary(trades, equity, config, strategy_id, reason):
    """Liquidate residual lots at the last candle CLOSE with real fees/slip."""
    trades, equity = trades.copy(), equity.copy()
    open_lots = equity.attrs["open_positions"].copy()
    if open_lots.empty:
        return trades, equity, 0
    records = []
    cash = float(equity.cash.iloc[-1])
    mark = float(equity.close.iloc[-1])
    boundary_time = pd.Timestamp(equity.timestamp.iloc[-1]) + pd.Timedelta(hours=1)
    for row in open_lots.itertuples(index=False):
        lot = engine.Position(
            int(row.position_id), row.side, float(row.quantity), float(row.entry_price),
            float(row.entry_fee), pd.Timestamp(row.entry_time), 0, float(row.stop_price),
            "range" if row.entry_regime == "choppy" else "trend",
            row.entry_regime, bool(row.is_countertrend))
        _, cash = engine.close_quantity(lot, lot.qty, mark, boundary_time, reason,
                                        cash, records, config, strategy_id)
    trades = pd.concat([trades, pd.DataFrame(records)], ignore_index=True)
    last = equity.index[-1]
    equity.loc[last, ["cash", "equity"]] = cash
    zeros = ["position_qty", "position_notional", "position_value", "net_position_notional",
             "long_position_qty", "short_position_qty", "long_position_value",
             "long_entry_notional_locked", "short_position_value", "short_collateral",
             "long_position_count", "short_position_count", "position_count",
             "entry_notional_locked", "unrealized_gross_pnl", "unrealized_pnl"]
    equity.loc[last, zeros] = 0
    equity.loc[last, "realized_pnl"] = float(trades.net_pnl.sum())
    equity.loc[last, "position_side"] = "flat"
    equity.attrs["open_positions"] = open_lots.iloc[:0].copy()
    if not math.isclose(cash, config.initial_cash + float(trades.net_pnl.sum()), abs_tol=1e-6):
        raise RuntimeError("Boundary cash does not reconcile to closed trades.")
    return trades, equity, len(records)


def evaluate_segment(data, strategy_id, config, start, end, reason):
    times = pd.DatetimeIndex(data.timestamp)
    a, z = int(times.searchsorted(start)), int(times.searchsorted(end))
    if a == 0 or z - a < 2:
        raise ValueError("Segment lacks indicator history or trading candles.")
    # Engine execution and signal arrays can never access end or any future row.
    bounded = data.iloc[:z]
    trades, equity = engine.run_backtest(bounded, SPECS[strategy_id], config, start_index=a)
    if pd.Timestamp(equity.timestamp.iloc[0]) != start:
        raise ValueError("Segment does not begin exactly at its requested boundary.")
    if pd.Timestamp(equity.timestamp.iloc[-1]) + pd.Timedelta(hours=1) != end:
        raise ValueError("Segment contains a gap or incomplete last candle.")
    trades, equity, liquidated = settle_boundary(trades, equity, config, strategy_id, reason)
    stats = engine.metrics(trades, equity, config.initial_cash)
    return trades, equity, stats, liquidated


def initialize_worker(data):
    global WORKER_DATA
    WORKER_DATA = data


def training_candidate(job):
    fold, strategy_id, config = job
    _, _, stats, n = evaluate_segment(WORKER_DATA, strategy_id, config,
                                      fold.train_start, fold.train_end, "training_boundary")
    return {"fold": fold.fold, "strategy": strategy_id, **stats,
            "boundary_liquidations": n}


def choose_candidate(rows, min_closed=30):
    eligible = [r for r in rows if r["round_trips"] >= min_closed
                and math.isfinite(float(r["sharpe_hourly_annualized"]))
                and math.isfinite(float(r["total_return_pct"]))]
    ranked = sorted(eligible, key=lambda r: (-r["sharpe_hourly_annualized"],
                                            -r["total_return_pct"], r["strategy"]))
    return ranked[0] if ranked else None


def performance(values, initial_cash):
    v = np.asarray(values, dtype=float)
    r = np.diff(np.r_[initial_cash, v]) / np.r_[initial_cash, v[:-1]]
    sd = float(r.std(ddof=0))
    return {
        "initial_equity": initial_cash, "final_equity": float(v[-1]),
        "total_return_pct": (float(v[-1]) / initial_cash - 1) * 100,
        "annualized_return_pct": ((float(v[-1]) / initial_cash) ** (365.25 * 24 / len(v)) - 1) * 100,
        "max_drawdown_pct": float((v / np.maximum(initial_cash, np.maximum.accumulate(v)) - 1).min() * 100),
        "sharpe_hourly_annualized": float(np.sqrt(8760) * r.mean() / sd) if sd else None,
    }


def buy_hold(data, config, start, end):
    frame = data.loc[(data.timestamp >= start) & (data.timestamp < end)]
    entry = engine.buy_fill(float(frame.open.iloc[0]), config)
    qty = config.initial_cash / (entry * (1 + config.fee_rate))
    fee_in = qty * entry * config.fee_rate
    values = frame.close.to_numpy(dtype=float) * qty
    exit_price = engine.sell_fill(float(frame.close.iloc[-1]), config)
    fee_out = qty * exit_price * config.fee_rate
    slip = qty * ((entry - float(frame.open.iloc[0])) + (float(frame.close.iloc[-1]) - exit_price))
    values[-1] = qty * exit_price - fee_out
    return pd.DataFrame({"timestamp": frame.timestamp.to_numpy(), "equity": values}), {
        "object": "buy_and_hold", **performance(values, config.initial_cash),
        "fees": fee_in + fee_out, "closed_trades": 1,
        "slippage_cost": slip, "total_transaction_cost": fee_in + fee_out + slip,
        "net_pnl": float(values[-1]) - config.initial_cash,
        "gross_before_costs": float(values[-1]) - config.initial_cash + fee_in + fee_out + slip,
        "time_in_market_pct": 100.0,
        "terminal_liquidation": True,
    }


COUNTERS = ["entries_count", "long_entries_count", "short_entries_count", "entries_rejected_cash",
            "long_entry_attempts", "short_entry_attempts", "long_entries_rejected_cash",
            "short_entries_rejected_cash", "realized_pnl"]


def run_walk_forward(raw, config, train_months=12, test_months=3, min_closed=30, workers=2):
    engine.validate_config(config)
    window = engine.resolve_trade_window(raw, config)
    raw = raw.iloc[:window["trade_end_index_exclusive"]].copy()
    data = engine.prepare_data(raw, config)
    folds = build_folds(window["trade_start"], window["trade_end_exclusive"], train_months, test_months)
    times = pd.DatetimeIndex(data.timestamp)
    if not times.is_unique or not times.is_monotonic_increasing or not (times[1:] - times[:-1] == pd.Timedelta(hours=1)).all():
        raise ValueError("Walk-forward requires contiguous, unique hourly candles.")
    cash = config.initial_cash
    ranks, fold_records, equity_frames, trade_frames = [], [], [], []
    offsets = {k: 0 for k in COUNTERS}
    next_id = 1
    initialize_worker(data)
    pool = ProcessPoolExecutor(max_workers=workers, initializer=initialize_worker, initargs=(data,)) if workers > 1 else None
    try:
        for fold in folds:
            print(f'Fold {fold.fold}/{len(folds)} train {fold.train_start} -> {fold.train_end}; test -> {fold.test_end}', flush=True)
            jobs = [(fold, sid, config) for sid in sorted(SPECS)]
            candidates = list(pool.map(training_candidate, jobs)) if pool else [training_candidate(j) for j in jobs]
            selected = choose_candidate(candidates, min_closed)
            for row in candidates:
                row["eligible"] = row["round_trips"] >= min_closed and math.isfinite(float(row["sharpe_hourly_annualized"]))
                row["selected"] = selected is not None and row["strategy"] == selected["strategy"]
            ranks.extend(candidates)
            initial = cash
            if selected is None:
                part = data.loc[(data.timestamp >= fold.test_start) & (data.timestamp < fold.test_end)]
                eq = pd.DataFrame({"timestamp": part.timestamp, "equity": cash, "cash": cash,
                                   "position_count": 0, "strategy": "CASH"}).reset_index(drop=True)
                trades = pd.DataFrame()
                liquidations, fees = 0, 0.0
                selected_id = "CASH"
                for k in COUNTERS: eq[k] = 0
            else:
                selected_id = selected["strategy"]
                trades, eq, _, liquidations = evaluate_segment(
                    data, selected_id, replace(config, initial_cash=cash), fold.test_start, fold.test_end, "walk_forward_boundary")
                fees = float(trades.entry_fee.sum() + trades.exit_fee.sum())
                trades["local_position_id"] = trades.position_id
                trades["position_id"] = trades.position_id.astype(int) + next_id - 1
                next_id += int(eq.entries_count.iloc[-1])
                trades["fold"] = fold.fold
                trade_frames.append(trades)
            cash = float(eq.equity.iloc[-1])
            eq["fold"] = fold.fold
            for k in COUNTERS:
                eq[k] = eq[k] + offsets[k]
                offsets[k] = float(eq[k].iloc[-1]) if k == "realized_pnl" else int(eq[k].iloc[-1])
            eq.attrs = {}
            equity_frames.append(eq)
            fold_records.append({
                "fold": fold.fold, "train_start": fold.train_start.isoformat(),
                "train_end_exclusive": fold.train_end.isoformat(), "test_start": fold.test_start.isoformat(),
                "test_end_exclusive": fold.test_end.isoformat(), "training_bars": int(times.searchsorted(fold.train_end) - times.searchsorted(fold.train_start)),
                "test_bars": len(eq), "selected_strategy": selected_id,
                "train_sharpe": selected["sharpe_hourly_annualized"] if selected else None,
                "train_return_pct": selected["total_return_pct"] if selected else None,
                "train_closed_trades": selected["round_trips"] if selected else 0,
                "eligible_candidates": sum(r["eligible"] for r in candidates),
                "initial_equity": initial, "final_equity": cash,
                "test_return_pct": (cash / initial - 1) * 100,
                "test_closed_trades": len(trades), "test_boundary_liquidations": liquidations,
                "test_fees": fees,
            })
            print(f'  selected {selected_id}; training Sharpe {fold_records[-1]["train_sharpe"]}; test {fold_records[-1]["test_return_pct"]:.4f}%', flush=True)
    finally:
        if pool: pool.shutdown(wait=True)
    equity = pd.concat(equity_frames, ignore_index=True)
    trades = pd.concat(trade_frames, ignore_index=True) if trade_frames else pd.DataFrame(columns=[
        "strategy", "position_id", "side", "entry_time", "exit_time", "entry_price", "exit_price",
        "quantity", "notional_at_entry", "gross_pnl", "entry_fee", "exit_fee", "net_pnl",
        "exit_reason", "holding_hours", "mode", "entry_regime", "is_countertrend", "local_position_id", "fold"])
    expected = pd.date_range(folds[0].test_start, folds[-1].test_end, freq="h", inclusive="left")
    if not pd.DatetimeIndex(equity.timestamp).equals(expected):
        raise RuntimeError("Walk-forward test candles are missing, duplicated or overlapping.")
    pnl = float(trades.net_pnl.sum()) if len(trades) else 0.0
    if not math.isclose(cash, config.initial_cash + pnl, abs_tol=1e-6):
        raise RuntimeError("Stitched portfolio does not reconcile.")
    stats = {"object": "walk_forward", **performance(equity.equity, config.initial_cash),
             "closed_trades": len(trades), "fees": float(trades.entry_fee.sum() + trades.exit_fee.sum()) if len(trades) else 0,
             "win_rate_pct": float((trades.net_pnl > 0).mean() * 100) if len(trades) else 0,
             "time_in_market_pct": float((equity.position_count > 0).mean() * 100),
             "boundary_liquidations": sum(r["test_boundary_liquidations"] for r in fold_records),
             "open_positions": 0, "net_pnl": pnl}
    if len(trades):
        direction = np.where(trades.side.eq("long"), 1.0, -1.0)
        raw_entry = trades.entry_price.to_numpy() / (1 + direction * config.slippage_rate)
        raw_exit = trades.exit_price.to_numpy() / (1 - direction * config.slippage_rate)
        slip = float((trades.quantity * (np.abs(trades.entry_price - raw_entry) + np.abs(trades.exit_price - raw_exit))).sum())
    else:
        slip = 0.0
    stats.update(slippage_cost=slip, total_transaction_cost=stats["fees"] + slip,
                 gross_before_costs=pnl + stats["fees"] + slip)
    bh_equity, bh = buy_hold(data, config, folds[0].test_start, folds[-1].test_end)
    metadata = {
        "engine_version": "retrospective_walk_forward_selection_v1", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": asdict(config), "train_months": train_months, "test_months": test_months, "min_closed_trades": min_closed,
        "candidate_count": len(SPECS), "fold_count": len(folds), "test_bars": len(equity),
        "test_start": folds[0].test_start.isoformat(), "test_end_exclusive": folds[-1].test_end.isoformat(),
        "selection_rule": "Finite training net-cost hourly Sharpe descending, then training total return descending, then strategy id ascending; min_closed_trades after training boundary liquidation. No eligible candidate => cash.",
        "parameter_policy": "All 39 fields fixed across candidates; only selected strategy changes. Training initial cash resets; test capital carries continuously between folds.",
        "boundary_policy": "Every train/test segment liquidates remaining lots at its last candle close using original side-specific slippage and entry/exit fees. Last exit_time equals segment end. Test liquidation occurs even if next selected strategy is unchanged.",
        "causality": "Prior-completed-candle signal may execute at first test open. Training engine receives only rows strictly before test_start. Indicators use historical warmup; no future fitted scaling. Selection before every test uses training metrics only.",
        "limitations": ["Fixed shared configuration was previously selected among 5260 configurations using this historical sample. Chronological strategy selection does not undo that selection bias; this is not pristine unseen OOS.",
                        "Research choices for train/test lengths, candidate set and scoring were made after viewing the historical study; no claims of untouched validation.",
                        "Hourly OHLC lacks intrabar path and latency; same-candle dual bracket touches use stop first. Boundary liquidation is an additional exit rule relative to the original full-period report.",
                        "Synthetic shorts reserve full notional; no funding, borrowing, liquidation or real exchange constraints."],
        "checks": {"continuous_nonoverlapping_test_bars": True, "cash_and_trades_reconcile": True,
                   "test_capital_reset_between_folds": False, "all_terminal_positions_closed": True},
    }
    return {"equity": equity, "trades": trades, "folds": pd.DataFrame(fold_records),
            "ranking": pd.DataFrame(ranks), "summary": pd.DataFrame([stats, bh]),
            "buy_hold_equity": bh_equity, "metadata": metadata}


def main():
    if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "BTC_USDT_OKX_1h_6y_2026-10-01.csv")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs/walk_forward")
    parser.add_argument("--train-months", type=int, default=12)
    parser.add_argument("--test-months", type=int, default=3)
    parser.add_argument("--min-closed-trades", type=int, default=30)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.min_closed_trades < 1 or not 1 <= args.workers <= 8: parser.error("Invalid minimum trades or workers (1..8).")
    result = run_walk_forward(engine.load_ohlcv(args.csv), engine.Config(), args.train_months,
                              args.test_months, args.min_closed_trades, args.workers)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for key in ["equity", "trades", "folds", "ranking", "summary", "buy_hold_equity"]:
        result[key].to_csv(args.output_dir / f"walk_forward_{key}.csv", index=False, encoding="utf-8-sig")
    result["metadata"]["data_file"] = str(args.csv.resolve())
    result["metadata"]["data_sha256"] = hashlib.sha256(args.csv.read_bytes()).hexdigest()
    result["metadata"]["source_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(__file__), ROOT/'btc_exhaustive_backtest.py', ROOT/'backtest_indicators.py']}
    (args.output_dir / "walk_forward_metadata.json").write_text(json.dumps(engine.make_json_safe(result["metadata"]), ensure_ascii=False, indent=2), encoding="utf-8")
    print(result["summary"].to_string(index=False))
    print(f'SUCCESS: {len(result["folds"])} walk-forward folds completed. Outputs: {args.output_dir.resolve()}')


if __name__ == "__main__":
    main()
