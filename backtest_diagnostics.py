"""Accounted direction-level diagnostics and like-for-like baseline comparisons.

Exposure statistics use hourly closing snapshots. They are not exact intrabar
holding-time measurements, and opposite independent lots are never netted out.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd


DIRECTION_DIAGNOSTIC_COLUMNS = [
    "strategy", "sample", "side", "closed_trades", "win_rate_pct", "gross_pnl",
    "closed_entry_fees", "exit_fees", "closed_fees", "net_realized_pnl",
    "open_positions", "unrealized_gross_pnl", "open_entry_fees",
    "net_unrealized_pnl", "total_net_pnl", "entries_count", "entry_attempts",
    "entries_rejected_cash", "mean_positions", "mean_locked_principal",
    "active_bars", "both_sides_bars", "both_sides_time_pct",
    "locked_principal_sum", "snapshot_bars",
]

BASELINE_COMPARISON_COLUMNS = [
    "strategy", "sample", "baseline_total_return_pct", "current_total_return_pct",
    "return_change_pp", "baseline_max_drawdown_pct", "current_max_drawdown_pct",
    "baseline_final_equity", "current_final_equity", "baseline_closed_legs",
    "current_closed_legs", "baseline_entries_count", "current_entries_count",
    "delta_entries_count",
]


def _require_columns(frame: pd.DataFrame, required: list[str], label: str) -> None:
    missing = sorted(set(required).difference(frame.columns))
    if missing:
        raise ValueError(f"{label} is missing required columns: {', '.join(missing)}")


def _numeric(frame: pd.DataFrame, column: str, label: str) -> pd.Series:
    try:
        values = pd.to_numeric(frame[column], errors="raise").astype(float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}.{column} must contain numbers.") from exc
    if not np.isfinite(values.to_numpy()).all():
        raise ValueError(f"{label}.{column} must contain finite numbers.")
    return values


def _validate_sides(frame: pd.DataFrame, strategy_id: str, label: str) -> None:
    if frame.empty:
        return
    if not frame["side"].isin(("long", "short")).all():
        raise ValueError(f"{label}.side must be long or short.")
    if "strategy" in frame and not frame["strategy"].eq(strategy_id).all():
        raise ValueError(f"{label} contains a different strategy than {strategy_id}.")


def build_direction_diagnostics(
    trades: pd.DataFrame,
    equity: pd.DataFrame,
    *,
    strategy_id: str,
    sample: str,
    fixed_trade_notional: float | None = 100.0,
) -> pd.DataFrame:
    """Return two independently accounted rows, long then short.

    ``equity.attrs['open_positions']`` may be the engine's DataFrame or a list
    of dictionaries loaded from a saved open-position file. The supplied fixed
    notional is only a legacy fallback when principal snapshots are absent.
    With variable order sizes, pass None and provide actual per-side locked
    principal snapshots; lot count times a constant would be incorrect.
    Every nonempty equity input must contain the engine's cumulative per-side
    order counters; missing historical counters are not silently imputed.
    """
    if fixed_trade_notional is not None and (
        not math.isfinite(fixed_trade_notional) or fixed_trade_notional <= 0
    ):
        raise ValueError("fixed_trade_notional must be positive and finite.")

    trade_fields = ["side", "gross_pnl", "entry_fee", "exit_fee", "net_pnl"]
    if not trades.empty:
        _require_columns(trades, trade_fields, "trades")
        _validate_sides(trades, strategy_id, "trades")
        trade_numbers = {name: _numeric(trades, name, "trades") for name in trade_fields[1:]}
        if not np.allclose(
            trade_numbers["gross_pnl"] - trade_numbers["entry_fee"] - trade_numbers["exit_fee"],
            trade_numbers["net_pnl"], rtol=1e-10, atol=1e-7,
        ):
            raise ValueError("Closed trades do not reconcile: net != gross - entry fee - exit fee.")

    open_source = equity.attrs.get("open_positions")
    if open_source is None:
        open_lots = pd.DataFrame()
    elif isinstance(open_source, pd.DataFrame):
        open_lots = open_source
    elif isinstance(open_source, list):
        open_lots = pd.DataFrame(open_source)
    else:
        raise ValueError("equity.attrs['open_positions'] must be a DataFrame or list of dictionaries.")
    open_fields = ["side", "entry_fee", "unrealized_gross_pnl", "unrealized_pnl"]
    if not open_lots.empty:
        _require_columns(open_lots, open_fields, "open_positions")
        _validate_sides(open_lots, strategy_id, "open_positions")
        open_numbers = {name: _numeric(open_lots, name, "open_positions") for name in open_fields[1:]}
        if not np.allclose(
            open_numbers["unrealized_gross_pnl"] - open_numbers["entry_fee"],
            open_numbers["unrealized_pnl"], rtol=1e-10, atol=1e-7,
        ):
            raise ValueError("Open positions do not reconcile: net unrealized != gross - entry fee.")

    equity_numbers: dict[str, pd.Series] = {}
    principal_snapshots: dict[str, pd.Series] = {}
    if not equity.empty:
        required = [
            f"{side}_{suffix}"
            for side in ("long", "short")
            for suffix in ("position_count", "entries_count", "entry_attempts", "entries_rejected_cash")
        ]
        _require_columns(equity, required, "equity")
        equity_numbers = {name: _numeric(equity, name, "equity") for name in required}
        for name, values in equity_numbers.items():
            if (values < 0).any() or not np.equal(values, np.floor(values)).all():
                raise ValueError(f"equity.{name} must contain nonnegative integer counts.")
            if not name.endswith("position_count") and (values.diff().dropna() < 0).any():
                raise ValueError(f"equity.{name} must be cumulative and nondecreasing.")
        for side in ("long", "short"):
            if not np.array_equal(
                equity_numbers[f"{side}_entry_attempts"],
                equity_numbers[f"{side}_entries_count"] + equity_numbers[f"{side}_entries_rejected_cash"],
            ):
                raise ValueError(f"{side} entry attempts must equal entries plus cash rejections on every bar.")
        for side, column in (("long", "long_entry_notional_locked"), ("short", "short_collateral")):
            if column in equity:
                principal = _numeric(equity, column, "equity")
            elif fixed_trade_notional is not None:
                principal = equity_numbers[f"{side}_position_count"] * fixed_trade_notional
            else:
                raise ValueError(f"Variable sizing requires equity.{column} principal snapshots.")
            if (principal < 0).any():
                raise ValueError(f"equity.{column} must be nonnegative.")
            if not np.allclose(principal[equity_numbers[f"{side}_position_count"] == 0], 0.0, atol=1e-8):
                raise ValueError(f"{side} locked principal must be zero without open lots.")
            principal_snapshots[side] = principal
        if "entry_notional_locked" in equity and not np.allclose(
            principal_snapshots["long"] + principal_snapshots["short"],
            _numeric(equity, "entry_notional_locked", "equity"), rtol=1e-10, atol=1e-7,
        ):
            raise ValueError("Per-side principal does not reconcile to total locked principal.")
    elif not trades.empty or not open_lots.empty:
        raise ValueError("Nonempty trade/open-position records require equity snapshots.")

    both = (
        (equity_numbers["long_position_count"] > 0)
        & (equity_numbers["short_position_count"] > 0)
        if not equity.empty else pd.Series(dtype=bool)
    )
    both_count = int(both.sum())
    both_pct = float(both.mean() * 100.0) if len(both) else 0.0
    rows = []
    for side in ("long", "short"):
        closed = trades.loc[trades["side"] == side] if not trades.empty else pd.DataFrame()
        remaining = open_lots.loc[open_lots["side"] == side] if not open_lots.empty else pd.DataFrame()
        closed_sum = lambda name: float(pd.to_numeric(closed[name]).sum()) if len(closed) else 0.0
        open_sum = lambda name: float(pd.to_numeric(remaining[name]).sum()) if len(remaining) else 0.0
        realized = closed_sum("net_pnl")
        unrealized = open_sum("unrealized_pnl")
        fees_in = closed_sum("entry_fee")
        fees_out = closed_sum("exit_fee")
        counts = equity_numbers.get(f"{side}_position_count", pd.Series(dtype=float))
        entries = int(equity_numbers[f"{side}_entries_count"].iloc[-1]) if len(equity) else 0
        if len(counts) and int(counts.iloc[-1]) != len(remaining):
            raise ValueError(f"{side} final snapshot count does not match the open-position ledger.")
        if entries != len(closed) + len(remaining):
            raise ValueError(f"{side} entries do not reconcile with full-close trades and remaining independent lots.")
        mean_positions = float(counts.mean()) if len(counts) else 0.0
        principal = principal_snapshots.get(side, pd.Series(dtype=float))
        if len(principal) and len(remaining) and "notional_at_entry" in remaining:
            expected_principal = float(_numeric(remaining, "notional_at_entry", "open_positions").sum())
            if not math.isclose(float(principal.iloc[-1]), expected_principal, rel_tol=1e-10, abs_tol=1e-7):
                raise ValueError(f"{side} final principal does not match the open-position ledger.")
        elif len(principal) and len(remaining) and fixed_trade_notional is None:
            raise ValueError("Variable sizing requires open_positions.notional_at_entry.")
        rows.append({
            "strategy": strategy_id, "sample": sample, "side": side,
            "closed_trades": int(len(closed)),
            "win_rate_pct": float((pd.to_numeric(closed["net_pnl"]) > 0).mean() * 100.0) if len(closed) else 0.0,
            "gross_pnl": closed_sum("gross_pnl"), "closed_entry_fees": fees_in,
            "exit_fees": fees_out, "closed_fees": fees_in + fees_out,
            "net_realized_pnl": realized, "open_positions": int(len(remaining)),
            "unrealized_gross_pnl": open_sum("unrealized_gross_pnl"),
            "open_entry_fees": open_sum("entry_fee"), "net_unrealized_pnl": unrealized,
            "total_net_pnl": realized + unrealized, "entries_count": entries,
            "entry_attempts": int(equity_numbers[f"{side}_entry_attempts"].iloc[-1]) if len(equity) else 0,
            "entries_rejected_cash": int(equity_numbers[f"{side}_entries_rejected_cash"].iloc[-1]) if len(equity) else 0,
            "mean_positions": mean_positions,
            "mean_locked_principal": float(principal.mean()) if len(principal) else 0.0,
            "active_bars": int((counts > 0).sum()),
            "both_sides_bars": both_count, "both_sides_time_pct": both_pct,
            "locked_principal_sum": float(principal.sum()), "snapshot_bars": len(principal),
        })
    result = pd.DataFrame(rows, columns=DIRECTION_DIAGNOSTIC_COLUMNS)
    if not equity.empty:
        for equity_column, result_column in (
            ("realized_pnl", "net_realized_pnl"), ("unrealized_pnl", "net_unrealized_pnl"),
        ):
            if equity_column in equity:
                expected = float(_numeric(equity, equity_column, "equity").iloc[-1])
                if not math.isclose(float(result[result_column].sum()), expected, rel_tol=1e-10, abs_tol=1e-6):
                    raise ValueError(f"Direction diagnostics do not reconcile to equity.{equity_column}.")
    return result


def build_baseline_comparison(current_summary: pd.DataFrame, baseline_summary: pd.DataFrame) -> pd.DataFrame:
    """Match every current strategy/sample once; permit extra baseline strategies.

    Order follows the current summary. Return changes are percentage-point
    differences, not ratios. Entry counts include open and closed lots, not
    signal attempts or only closed trades. A legacy summary without that field
    keeps the corresponding count/difference unavailable, rather than zero.
    This is a historical comparison, not causal proof that any single code
    change accounts for the return difference.
    """
    keys = ["strategy", "sample"]
    values = ["total_return_pct", "max_drawdown_pct", "final_equity", "closed_legs"]
    prepared = {}
    for label, summary in (("current", current_summary), ("baseline", baseline_summary)):
        _require_columns(summary, keys + values, f"{label}_summary")
        if summary[keys].isna().any().any():
            raise ValueError(f"{label}_summary strategy/sample keys cannot be null.")
        if summary.duplicated(keys).any():
            raise ValueError(f"{label}_summary strategy/sample keys must be unique.")
        for name in values:
            _numeric(summary, name, f"{label}_summary")
        selected = summary[keys + values].copy()
        if "entries_count" in summary:
            entries = _numeric(summary, "entries_count", f"{label}_summary")
            if (entries < 0).any() or (entries != np.floor(entries)).any():
                raise ValueError(f"{label}_summary.entries_count must contain nonnegative integer counts.")
            selected["entries_count"] = entries
        else:
            selected["entries_count"] = np.nan
        prepared[label] = selected.rename(columns={name: f"{label}_{name}" for name in values + ["entries_count"]})
    current, baseline = prepared["current"], prepared["baseline"]
    merged = current.merge(baseline, on=keys, how="left", sort=False, validate="one_to_one", indicator=True)
    missing = merged.loc[merged["_merge"] != "both", keys]
    if not missing.empty:
        raise ValueError(f"Baseline is missing current strategy/sample keys: {missing.to_dict(orient='records')}")
    for name in values:
        merged[f"current_{name}"] = pd.to_numeric(merged[f"current_{name}"])
        merged[f"baseline_{name}"] = pd.to_numeric(merged[f"baseline_{name}"])
    merged["return_change_pp"] = merged["current_total_return_pct"] - merged["baseline_total_return_pct"]
    merged["delta_entries_count"] = merged["current_entries_count"] - merged["baseline_entries_count"]
    return merged.loc[:, BASELINE_COMPARISON_COLUMNS]
