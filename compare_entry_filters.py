"""Small, predeclared entry-filter study. No sizing or exit optimization.

Select one common profile using ONLY the first 70% of history, split into two
chronological 35% blocks. The already-viewed last 30% is historical validation,
not a fresh holdout. The 45 overlapping strategies are not independent samples
or a live portfolio. This script never changes the editable default Config.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd

import btc_exhaustive_backtest as bt


PROFILES = {
    "baseline": (0, False, False, None),
    "sar_confirmation": (0, True, False, None),
    "ema200": (200, False, False, None),
    "ema200_sar": (200, True, False, None),
    "ema200_sar_rebound": (200, True, True, None),
    "ema200_sar_rsi35": (200, True, False, 35.0),
    "ema200_sar_rsi40": (200, True, False, 40.0),
    "ema200_sar_rebound_rsi35": (200, True, True, 35.0),
    "ema200_sar_rebound_rsi40": (200, True, True, 40.0),
}


def profile_config(base: bt.Config, profile: str) -> bt.Config:
    period, sar, rebound, rsi = PROFILES[profile]
    return replace(base, entry_trend_ema_period=period,
                   entry_sar_confirmation=sar, entry_rebound_confirmation=rebound,
                   rsi_entry_oversold=base.rsi_entry_oversold if rsi is None else rsi)


def select_profile(folds: pd.DataFrame) -> tuple[str, pd.DataFrame]:
    """Worst-block mean return, with a fixed activity floor and baseline fallback.

The mean compares individual strategies; it is NOT a portfolio return. Every
    eligible profile needs >=100 trades and >=80% of baseline's active strategies
    (at least 5) in EACH block. Reduced activity alone is not sufficient.
Both blocks must improve on baseline. No last-30% value enters this function.
"""
    expected = {(p, f) for p in PROFILES for f in ("first35", "second35")}
    actual = set(folds[["profile", "fold"]].itertuples(index=False, name=None))
    if actual != expected or folds.duplicated(["profile", "fold", "strategy"]).any():
        raise ValueError("Selection requires complete two-block profiles with unique strategy rows.")
    reference = set(folds.loc[(folds.profile == "baseline") & (folds.fold == "first35"), "strategy"])
    if not reference or any(set(group.strategy) != reference for _, group in folds.groupby(["profile", "fold"])):
        raise ValueError("Selection requires complete two-block profiles with matching strategies.")
    grouped = folds.groupby(["profile", "fold"]).agg(
        mean_return_pct=("total_return_pct", "mean"),
        median_return_pct=("total_return_pct", "median"),
        trades=("round_trips", "sum"),
        active_strategies=("round_trips", lambda values: int((values > 0).sum())),
        positive_strategies=("total_return_pct", lambda values: int((values > 0).sum())),
        mean_drawdown_pct=("max_drawdown_pct", "mean"),
    ).reset_index()
    baseline = grouped[grouped.profile == "baseline"].set_index("fold")
    summaries = []
    for profile in PROFILES:
        rows = grouped[grouped.profile == profile].set_index("fold")
        delta = rows.mean_return_pct - baseline.mean_return_pct
        minimum_active = np.maximum(5, np.ceil(baseline.active_strategies * 0.8))
        eligible = bool((rows.trades >= 100).all() and (rows.active_strategies >= minimum_active).all())
        improved_both = bool((delta > 0).all())
        summaries.append({
            "profile": profile, "eligible": eligible,
            "improved_both_blocks": improved_both,
            "worst_block_mean_return_pct": float(rows.mean_return_pct.min()),
            "mean_return_pct": float(rows.mean_return_pct.mean()),
            "total_trades": int(rows.trades.sum()),
            "min_active_strategies": int(rows.active_strategies.min()),
        })
    summary = pd.DataFrame(summaries)
    allowed = summary[summary.eligible & summary.improved_both_blocks]
    if allowed.empty:
        return "baseline", summary
    winner = allowed.sort_values(
        ["worst_block_mean_return_pct", "mean_return_pct", "total_trades"],
        ascending=False, kind="stable",
    ).iloc[0].profile
    return str(winner), summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=Path("BTC_USDT_OKX_1h_6y_2026-10-01.csv"))
    parser.add_argument("--baseline-dir", type=Path, default=Path("outputs/automatic_backtest"))
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/entry_filter_study_2026-10-13"))
    parser.add_argument("--reuse-blocks", type=Path, help="Reuse matching earlier training blocks, never validation results")
    args = parser.parse_args()
    raise RuntimeError(
        "此工具是 2026-10-13 的舊單倉／六年交易研究，不能搭配新版多倉、前3年指標＋後3年交易引擎重跑或比較。"
        "請改用 run_backtest.cmd；既有研究結果仍保留。"
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    base_metadata = json.loads((args.baseline_dir / "run_metadata.json").read_text(encoding="utf-8"))
    base = profile_config(bt.Config(**base_metadata["config"]), "baseline")
    # User's hard limits: fail rather than silently optimize a different system.
    assert base.initial_cash == 10_000 and base.fixed_trade_notional == 100
    assert base.stop_loss_mode == "fixed" and base.max_stop_loss_pct == 0.05
    assert base.take_profit_pct == 0.05 and base.take_profit_fraction == 1
    bt.validate_config(base)
    raw = bt.load_ohlcv(args.csv)
    if len(raw) != base_metadata["bars"] or raw.timestamp.iloc[0].isoformat() != base_metadata["data_start"] or raw.timestamp.iloc[-1].isoformat() != base_metadata["data_end"]:
        raise ValueError("Baseline history does not match the selected CSV.")
    base_data = bt.prepare_data(raw, base)
    specs = bt.build_strategy_specs()
    midpoint, cutoff = int(len(raw) * 0.35), int(len(raw) * 0.70)
    split_plan = [("first35", 0, midpoint), ("second35", midpoint, cutoff)]
    rows = []
    previous_configs = {}
    if args.reuse_blocks is not None:
        previous = json.loads((args.reuse_blocks / "selection.json").read_text(encoding="utf-8"))
        if previous["data_sha256"] != bt._file_sha256(args.csv) or previous["baseline_config"] != asdict(base):
            raise ValueError("Reused training data/config do not match.")
        rows = pd.read_csv(args.reuse_blocks / "selection_blocks.csv").to_dict("records")
        previous_configs = previous["all_candidate_configs"]
    configurations = {}
    for number, profile in enumerate(PROFILES, 1):
        config = profile_config(base, profile)
        configurations[profile] = asdict(config)
        if profile in previous_configs:
            if previous_configs[profile] != asdict(config):
                raise ValueError("Reused candidate config changed.")
            print(f"[{number}/{len(PROFILES)}] {profile}: reuse identical training blocks", flush=True)
            continue
        candidate_data = base_data.copy()
        candidate_data["RSI_long"] = candidate_data["rsi"] <= config.rsi_entry_oversold
        data = bt.apply_entry_filters(candidate_data, config)
        for fold, start, end in split_plan:
            print(f"[{number}/{len(PROFILES)}] {profile} / {fold}", flush=True)
            for spec in specs:
                trades, equity = bt.run_backtest(data.iloc[:end], spec, config, start)
                stats = bt.metrics(trades, equity, config.initial_cash)
                rows.append({"profile": profile, "fold": fold,
                             "strategy": spec.strategy_id, **stats})
            pd.DataFrame(rows).to_csv(args.output_dir / "selection_blocks.csv", index=False)
    folds = pd.DataFrame(rows)
    winner, summary = select_profile(folds)
    summary.to_csv(args.output_dir / "profile_selection.csv", index=False)
    # Freeze the choice in a file BEFORE any validation or full results are read.
    decision = {
        "selected_profile": winner,
        "selection_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "method": "Two chronological 35% blocks; maximize worst-block mean individual-strategy return, after >=100 trades and >=80% baseline active-strategy coverage (min5) in each block and improvement in both blocks. Baseline fallback.",
        "iteration_note": "First five-filter study removed too many entries. Added four predeclared RSI35/40 candidates and an activity-coverage rule. Previously viewed historical validation is not a fresh holdout.",
        "independence_note": "The 45 strategies overlap and are not independent samples or a combined portfolio.",
        "validation_note": "Last 30% has been viewed previously; historical validation only, not fresh unseen OOS.",
        "data_file": str(args.csv.resolve()),
        "data_sha256": bt._file_sha256(args.csv),
        "first_block_end": raw.timestamp.iloc[midpoint - 1].isoformat(),
        "second_block_end": raw.timestamp.iloc[cutoff - 1].isoformat(),
        "validation_start": raw.timestamp.iloc[cutoff].isoformat(),
        "baseline_config": asdict(base),
        "selected_config": configurations[winner],
        "all_candidate_configs": configurations,
    }
    (args.output_dir / "selection.json").write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
    print(summary.to_string(index=False), flush=True)
    print(f"Frozen choice: {winner}", flush=True)
    baseline_results = pd.read_csv(args.baseline_dir / "summary.csv")
    baseline_results.to_csv(args.output_dir / "baseline_summary.csv", index=False)
    (args.output_dir / "baseline_metadata.json").write_text(json.dumps(base_metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Study saved: {args.output_dir.resolve()}", flush=True)


if __name__ == "__main__":
    main()
