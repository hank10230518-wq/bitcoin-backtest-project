"""Read-only, independently reconstructed ledger audit for a completed run.

Usage: python tests/qa_multi_position_outputs.py outputs/<completed_run>
The script reads CSV/JSON only and never changes the backtest results.
"""

import argparse
from itertools import combinations
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from btc_research_backtest import BacktestConfig as IndicatorConfig, add_indicators


def require(condition, message):
    if not bool(condition):
        raise AssertionError(message)


def near(actual, expected, message):
    actual, expected = np.broadcast_arrays(np.asarray(actual, dtype=float), np.asarray(expected, dtype=float))
    matches = np.isclose(actual, expected, rtol=1e-9, atol=1e-6)
    if not matches.all():
        raise AssertionError(f"{message}; max absolute difference={float(np.max(np.abs(actual - expected))):.12g}")


def cumulative(frame, event_column, value_column, timestamps):
    if frame.empty:
        return np.zeros(len(timestamps))
    grouped = frame.groupby(event_column)[value_column].sum()
    return grouped.reindex(timestamps, fill_value=0.0).cumsum().to_numpy(dtype=float)


def independent_cci(raw, period):
    """Rebuild CCI from raw HLC only, without the current strategy engine."""
    prices = raw[["high", "low", "close"]].to_numpy(dtype=float)
    typical = np.mean(prices, axis=1)
    typical[~np.isfinite(prices).all(axis=1)] = np.nan
    values = np.full(len(raw), np.nan)
    for index in range(period - 1, len(raw)):
        window = typical[index - period + 1:index + 1]
        if not np.isfinite(window).all():
            continue
        center = np.mean(window)
        deviation = np.mean(np.abs(window - center))
        if np.isfinite(deviation) and deviation > 0 and np.max(window) > np.min(window):
            value = (typical[index] - center) / (0.015 * deviation)
            if np.isfinite(value):
                values[index] = value
    return pd.Series(values, index=raw.index, name="cci")


def independent_entry_states(raw, config, engine_version="multi_position_brackets_v2"):
    """Use indicator formulas, but independently rebuild the execution gates.

    The audit never imports the current engine's allowed-regime constant: an old
    report must keep the policy saved with that report rather than today's rule.
    """
    indicators = add_indicators(raw.reset_index(), IndicatorConfig(
        macd_fast=config["macd_fast"], macd_slow=config["macd_slow"], macd_signal=config["macd_signal"],
        rsi_period=config["rsi_period"], bb_period=config["bb_period"], bb_std=config["bb_std"],
        psar_step=config["psar_step"], psar_maximum=config["psar_maximum"],
        mfi_period=config["mfi_period"], atr_period=config["atr_period"], volume_period=config["volume_period"],
        target_annual_volatility=0.0, volatility_window=2, min_volatility_scale=1.0,
    )).set_index("timestamp")
    states = pd.DataFrame(index=raw.index)
    states["MACD"] = (indicators["macd"] - indicators["macd_signal"]) / indicators["close"] > config["macd_signal_gap_bps"] / 10_000.0
    states["RSI"] = indicators["rsi"] <= config["rsi_entry_oversold"]
    states["BB"] = indicators["close"] <= indicators["bb_lower"] * (1.0 - config["bb_entry_buffer_bps"] / 10_000.0)
    states["SAR"] = indicators["close"] > indicators["psar"] * (1.0 + config["psar_entry_gap_bps"] / 10_000.0)
    states["volume_ok"] = indicators["volume_ratio"] >= config["entry_volume_multiple"]
    volume_ok = indicators["volume"] >= indicators["volume_ma"] * config["regime_volume_multiple"]
    bull = (indicators["mfi"] > config["mfi_bull"]) & volume_ok & (
        (indicators["return_1h"] > config["regime_up_return_bps"] / 10_000.0)
        | (indicators["return_1h"].abs() <= config["flat_return_threshold_bps"] / 10_000.0)
    )
    bear = (indicators["mfi"] < config["mfi_bear"]) & volume_ok & (indicators["return_1h"] < -config["regime_down_return_bps"] / 10_000.0)
    choppy = indicators["mfi"].between(config["mfi_bear"], config["mfi_bull"], inclusive="both")
    states["regime"] = np.select([bull.fillna(False), bear.fillna(False), choppy.fillna(False)], ["bull", "bear", "choppy"], default="risk")
    quality = pd.Series(True, index=raw.index)
    period = config["entry_trend_ema_period"]
    if period > 0:
        quality &= indicators["close"] > indicators["close"].ewm(span=period, adjust=False, min_periods=period).mean()
    if config["entry_sar_confirmation"]:
        quality &= indicators["close"] > indicators["psar"]
    if config["entry_rebound_confirmation"]:
        quality &= indicators["close"] > indicators["close"].shift(1)
    if config.get("entry_cci_filter_enabled", False):
        cci = independent_cci(raw, config["cci_period"])
        quality &= np.isfinite(cci) & (cci <= config["cci_long_max"])
    states["quality_ok"] = quality.fillna(False)
    if engine_version in ("multi_position_long_short_v3", "multi_position_long_short_v4_risk_short_filter",
                          "multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"):
        states["MACD_short"] = (indicators["macd"] - indicators["macd_signal"]) / indicators["close"] < -config["macd_signal_gap_bps"] / 10_000.0
        states["RSI_short"] = indicators["rsi"] >= config["rsi_entry_overbought"]
        states["BB_short"] = indicators["close"] >= indicators["bb_upper"] * (1.0 + config["bb_entry_buffer_bps"] / 10_000.0)
        states["SAR_short"] = indicators["close"] < indicators["psar"] * (1.0 - config["psar_entry_gap_bps"] / 10_000.0)
        short_quality = pd.Series(True, index=raw.index)
        if period > 0:
            short_quality &= indicators["close"] < indicators["close"].ewm(span=period, adjust=False, min_periods=period).mean()
        if config["entry_sar_confirmation"]:
            short_quality &= indicators["close"] < indicators["psar"]
        if config["entry_rebound_confirmation"]:
            short_quality &= indicators["close"] < indicators["close"].shift(1)
        if config.get("entry_cci_filter_enabled", False):
            short_quality &= np.isfinite(cci) & (cci >= config["cci_short_min"])
        states["short_quality_ok"] = short_quality.fillna(False)
        states["entry_regime"] = states["regime"].shift(1).fillna("risk")
        states["counter_long_ok"] = (indicators["volume_ma"] > 0) & (
            indicators["volume"] >= indicators["volume_ma"] * config["countertrend_volume_multiple"]
        )
        states["counter_short_ok"] = states["counter_long_ok"].copy()
        if config["countertrend_direction_confirmation"]:
            states["counter_long_ok"] &= indicators["close"] > indicators["close"].shift(1)
            states["counter_short_ok"] &= indicators["close"] < indicators["close"].shift(1)
        states["risk_short_ok"] = (indicators["volume_ma"] > 0) & (
            indicators["volume"] >= indicators["volume_ma"] * config.get("risk_short_volume_multiple", 3.0)
        ) & (indicators["close"] < indicators["close"].shift(1))
    return states


def audit_sample_v2(directory, row, metadata, raw, entry_states, allowed_regimes):
    strategy, sample = row["strategy"], row["sample"]
    label = f"{strategy}/{sample}"
    suffix = "_oos" if sample == "oos" else ""
    closed = pd.read_csv(directory / f"trades_{strategy}{suffix}.csv")
    opened = pd.read_csv(directory / f"open_positions_{strategy}{suffix}.csv")
    equity = pd.read_csv(directory / f"equity_{strategy}{suffix}.csv")
    config = metadata["config"]
    initial = float(config["initial_cash"])
    notional = float(config["fixed_trade_notional"])
    fee = float(config["fee_rate"])
    slip = float(config["slippage_rate"])
    stop_pct = float(config["max_stop_loss_pct"])
    target_pct = float(config["take_profit_pct"])
    start = pd.Timestamp(metadata["out_of_sample_start"] if sample == "oos" else metadata["trading_start"])
    end = pd.Timestamp(metadata["trading_end_exclusive"])
    eligible = entry_states["quality_ok"].copy()
    for component in row["components"].split("+"):
        eligible &= entry_states[component]
    if bool(row["volume_filter"]):
        eligible &= entry_states["volume_ok"]
    if bool(row["regime_filter"]):
        eligible &= entry_states["regime"].isin(allowed_regimes)
    # Every eligible completed bar supplies the next actual candle's opening
    # order, including the last indicator-history bar at a sample boundary.
    opening_order_due = eligible.shift(1, fill_value=False)
    for frame in (closed, opened):
        frame["entry_time"] = pd.to_datetime(frame["entry_time"], utc=True)
        require(frame["strategy"].eq(strategy).all(), f"{label}: wrong strategy in lot records")
        require(frame["side"].eq("long").all(), f"{label}: non-long lot")
        require(frame["position_id"].is_unique, f"{label}: duplicate/partial lot record")
        require(((frame["entry_time"] >= start) & (frame["entry_time"] < end)).all(), f"{label}: entry outside sample")
        near(frame["notional_at_entry"], notional, f"{label}: fixed notional")
        near(frame["quantity"] * frame["entry_price"], notional, f"{label}: quantity/notional")
        near(frame["entry_fee"], notional * fee, f"{label}: entry fee")
        if not frame.empty:
            entry_opens = raw.loc[frame["entry_time"], "open"].to_numpy(dtype=float)
            near(frame["entry_price"], entry_opens * (1.0 + slip), f"{label}: entry not filled at known next open")
    require(set(closed["position_id"]).isdisjoint(set(opened["position_id"])), f"{label}: lot both closed and open")
    require(not any(column in opened for column in ("exit_time", "exit_price", "exit_reason")), f"{label}: open lot has an exit")
    closed["exit_time"] = pd.to_datetime(closed["exit_time"], utc=True)
    require(((closed["exit_time"] >= start) & (closed["exit_time"] < end)).all(), f"{label}: exit outside sample")
    require((closed["exit_time"] >= closed["entry_time"]).all(), f"{label}: exit before entry")
    require(closed["exit_reason"].isin(("hard_stop", "fixed_take_profit")).all(), f"{label}: unexpected exit reason")
    near(closed["holding_hours"], (closed["exit_time"] - closed["entry_time"]).dt.total_seconds() / 3600.0, f"{label}: holding period")
    near(closed["gross_pnl"], closed["quantity"] * (closed["exit_price"] - closed["entry_price"]), f"{label}: closed gross PnL")
    near(closed["exit_fee"], closed["quantity"] * closed["exit_price"] * fee, f"{label}: exit fee")
    near(closed["net_pnl"], closed["gross_pnl"] - closed["entry_fee"] - closed["exit_fee"], f"{label}: closed net PnL")
    if not closed.empty:
        bars = raw.loc[closed["exit_time"]]
        opens = bars["open"].to_numpy(dtype=float)
        lows = bars["low"].to_numpy(dtype=float)
        highs = bars["high"].to_numpy(dtype=float)
        stops = closed["entry_price"].to_numpy(dtype=float) * (1.0 - stop_pct)
        targets = closed["entry_price"].to_numpy(dtype=float) * (1.0 + target_pct)
        gap_stop = opens <= stops
        gap_target = (~gap_stop) & (opens >= targets)
        touched_stop = (~gap_stop) & (~gap_target) & (lows <= stops)
        touched_target = (~gap_stop) & (~gap_target) & (~touched_stop) & (highs >= targets)
        require((gap_stop | gap_target | touched_stop | touched_target).all(), f"{label}: exit without any touched bracket")
        expected_reason = np.where(gap_stop | touched_stop, "hard_stop", "fixed_take_profit")
        require(np.array_equal(closed["exit_reason"].to_numpy(), expected_reason), f"{label}: gap or double-touch priority")
        raw_fill = np.where(gap_stop | gap_target, opens, np.where(touched_stop, stops, targets))
        near(closed["exit_price"], raw_fill * (1.0 - slip), f"{label}: bracket exit fill")
    timestamps = pd.DatetimeIndex(pd.to_datetime(equity["timestamp"], utc=True))
    require(len(timestamps) > 0 and timestamps.is_unique and timestamps.is_monotonic_increasing, f"{label}: invalid equity timeline")
    require(timestamps[0] == start and timestamps[-1] == pd.Timestamp(metadata["trading_end"]), f"{label}: equity sample boundary")
    require((timestamps < end).all(), f"{label}: equity beyond trading end")
    require(equity["strategy"].eq(strategy).all(), f"{label}: equity strategy mismatch")
    require(np.array_equal(equity["regime"].to_numpy(), entry_states.loc[timestamps, "regime"].to_numpy()), f"{label}: independently reconstructed market regimes")
    require((equity["cash"] >= -1e-8).all(), f"{label}: borrowed/negative cash")
    near(equity["close"], raw.loc[timestamps, "close"], f"{label}: close marks")
    near(equity["position_notional"], equity["position_qty"] * equity["close"], f"{label}: position market value")
    near(equity["equity"], equity["cash"] + equity["position_notional"], f"{label}: cash + market-value equity")
    near(equity["equity"], initial + equity["realized_pnl"] + equity["unrealized_pnl"], f"{label}: realized + unrealized equity")
    require(np.array_equal(equity["position_side"].to_numpy(), np.where(equity["position_count"] > 0, "long", "flat")), f"{label}: side/count mismatch")
    lots = pd.concat([closed, opened], ignore_index=True, sort=False)
    lots["one"] = 1
    lots["entry_debit"] = lots["notional_at_entry"] + lots["entry_fee"]
    closed["one"] = 1
    closed["exit_credit"] = closed["quantity"] * closed["exit_price"] - closed["exit_fee"]
    entry_count = cumulative(lots, "entry_time", "one", timestamps)
    close_count = cumulative(closed, "exit_time", "one", timestamps)
    independent_cash = initial - cumulative(lots, "entry_time", "entry_debit", timestamps) + cumulative(closed, "exit_time", "exit_credit", timestamps)
    independent_qty = cumulative(lots, "entry_time", "quantity", timestamps) - cumulative(closed, "exit_time", "quantity", timestamps)
    independent_locked = cumulative(lots, "entry_time", "notional_at_entry", timestamps) - cumulative(closed, "exit_time", "notional_at_entry", timestamps)
    independent_fees = cumulative(lots, "entry_time", "entry_fee", timestamps) - cumulative(closed, "exit_time", "entry_fee", timestamps)
    independent_realized = cumulative(closed, "exit_time", "net_pnl", timestamps)
    require(np.array_equal(equity["entries_count"], entry_count), f"{label}: ledger entry count")
    require(np.array_equal(equity["entries_count"] + equity["entries_rejected_cash"], opening_order_due.loc[timestamps].cumsum()), f"{label}: eligible candles must equal filled + cash-rejected opening orders")
    require(np.array_equal(equity["position_count"], entry_count - close_count), f"{label}: ledger position count")
    require((np.diff(entry_count) <= 1).all() and entry_count[0] <= 1, f"{label}: multiple new entries on one candle")
    near(equity["cash"], independent_cash, f"{label}: independently reconstructed cash")
    near(equity["position_qty"], independent_qty, f"{label}: independently reconstructed quantity")
    near(equity["entry_notional_locked"], independent_locked, f"{label}: independently reconstructed locked principal")
    near(equity["realized_pnl"], independent_realized, f"{label}: independently reconstructed realized PnL")
    near(equity["unrealized_gross_pnl"], independent_qty * equity["close"] - independent_locked, f"{label}: independent gross unrealized")
    near(equity["unrealized_pnl"], independent_qty * equity["close"] - independent_locked - independent_fees, f"{label}: independent net unrealized")
    ids = sorted(lots["position_id"].astype(int).tolist())
    require(opening_order_due.loc[lots["entry_time"]].all(), f"{label}: entry without previous completed-bar full conditions")
    entry_indexes = entry_states.index.get_indexer(lots["entry_time"])
    require((entry_indexes > 0).all(), f"{label}: entry without any previous candle")
    entry_regimes = entry_states["regime"].iloc[entry_indexes - 1].to_numpy()
    if bool(row["regime_filter"]):
        require(np.isin(entry_regimes, allowed_regimes).all(), f"{label}: D entry in disallowed prior-close regime")
    require(ids == list(range(1, len(lots) + 1)), f"{label}: missing or reused position ID")
    last = equity.iloc[-1]
    require(len(closed) + len(opened) == int(last["entries_count"]), f"{label}: closed + open != all entries")
    require(len(opened) == int(row["open_positions"]) == int(last["position_count"]), f"{label}: terminal open count")
    require(len(closed) == int(row["round_trips"]) == int(row["closed_legs"]), f"{label}: closed count")
    require(int(row["short_round_trips"]) == 0, f"{label}: short trades in summary")
    near(opened["stop_price"], opened["entry_price"] * (1.0 - stop_pct), f"{label}: open lot stop")
    near(opened["take_profit_price"], opened["entry_price"] * (1.0 + target_pct), f"{label}: open lot target")
    near(opened["mark_price"], last["close"], f"{label}: open lot final mark")
    near(opened["unrealized_gross_pnl"], opened["quantity"] * (opened["mark_price"] - opened["entry_price"]), f"{label}: open lot gross PnL")
    near(opened["unrealized_pnl"], opened["unrealized_gross_pnl"] - opened["entry_fee"], f"{label}: open lot net PnL")
    near(opened["unrealized_pnl"].sum(), last["unrealized_pnl"], f"{label}: terminal open PnL sum")
    for field, column in (("final_equity", "equity"), ("final_cash", "cash"), ("realized_pnl", "realized_pnl"),
                          ("unrealized_pnl", "unrealized_pnl"), ("entries_count", "entries_count"),
                          ("max_concurrent_positions", "max_concurrent_positions"), ("entries_rejected_cash", "entries_rejected_cash")):
        near(row[field], last[column], f"{label}: summary {field}")
        near(row[field], metadata["results"][strategy][sample][field], f"{label}: metadata {field}")
    near(row["total_return_pct"], (last["equity"] / initial - 1.0) * 100.0, f"{label}: return sign/value")
    return {
        "strategy": strategy, "sample": sample, "equity_rows": len(equity),
        "closed_lots": len(closed), "open_lots": len(opened), "entries": len(lots),
        "rejected_cash": int(last["entries_rejected_cash"]),
        "bear_entries": int((entry_regimes == "bear").sum()),
        "d_bear_entries": int((entry_regimes == "bear").sum()) if bool(row["regime_filter"]) else 0,
        "max_concurrent": int(last["max_concurrent_positions"]), "minimum_cash": float(equity["cash"].min()),
    }


def independent_cash_sizing_replay(lots, closed, equity, raw, due, config, label):
    """Reconstruct every opening cash decision without importing engine code.

    The already-validated exit records are split into older-lot opening gaps and
    later intrabar settlements. Only the first group may fund this bar's orders.
    Long precedes short, and each order recomputes its amount from remaining
    cash. This detects equity-based sizing, stale cash, fee-inclusive fractions,
    pre-used intrabar proceeds, missing/reordered lots, and cash overdrafts.
    """
    timestamps = pd.DatetimeIndex(pd.to_datetime(equity["timestamp"], utc=True))
    entries = {(row.entry_time, row.side): row for row in lots.itertuples()}
    require(len(entries) == len(lots), f"{label}: duplicate same-side entry at one open")
    opening_credits, intrabar_credits = {}, {}
    stop_pct, target_pct = config["max_stop_loss_pct"], config["take_profit_pct"]
    for record in closed.itertuples():
        direction = 1.0 if record.side == "long" else -1.0
        opening = float(raw.at[record.exit_time, "open"])
        gap = record.entry_time < record.exit_time and (
            direction * opening <= direction * record.entry_price * (1 - direction * stop_pct)
            or direction * opening >= direction * record.entry_price * (1 + direction * target_pct)
        )
        credits = opening_credits if gap else intrabar_credits
        credit = record.notional_at_entry + record.gross_pnl - record.exit_fee
        credits[record.exit_time] = credits.get(record.exit_time, 0.0) + credit
    cash, next_id = float(config["initial_cash"]), 1
    fixed = config.get("fixed_trade_notional")
    fraction, fee, slip = config.get("trade_cash_fraction", 0.03), config["fee_rate"], config["slippage_rate"]
    replay_cash, replay_rejected = [], []
    rejected = 0
    for timestamp in timestamps:
        cash += opening_credits.get(timestamp, 0.0)
        for side in ("long", "short"):
            if not due[side].at[timestamp]:
                require((timestamp, side) not in entries, f"{label}: unexpected {side} order")
                continue
            notional = float(fixed) if fixed is not None else cash * fraction
            fill = float(raw.at[timestamp, "open"]) * (1 + (1 if side == "long" else -1) * slip)
            quantity = notional / fill
            filled_notional = quantity * fill
            entry_fee = filled_notional * fee
            debit = filled_notional + entry_fee
            accepted = (cash > 0 and np.isfinite(notional) and notional > 0
                        and np.isfinite(quantity) and quantity > 0
                        and np.isfinite(debit) and debit > 0 and debit <= cash
                        and cash - debit < cash)
            actual = entries.get((timestamp, side))
            require((actual is not None) == accepted, f"{label}: {timestamp}/{side} cash acceptance")
            if not accepted:
                rejected += 1
                continue
            require(actual.position_id == next_id, f"{label}: {timestamp}/{side} lot allocation order")
            near(actual.notional_at_entry, filled_notional, f"{label}: {timestamp}/{side} pre-order cash sizing")
            near(actual.entry_fee, entry_fee, f"{label}: {timestamp}/{side} fee outside principal")
            near(actual.quantity, quantity, f"{label}: {timestamp}/{side} sized quantity")
            cash -= debit
            require(cash >= -1e-8, f"{label}: {timestamp}/{side} borrowed cash")
            next_id += 1
        cash += intrabar_credits.get(timestamp, 0.0)
        replay_cash.append(cash)
        replay_rejected.append(rejected)
    near(equity["cash"], replay_cash, f"{label}: independent hourly sizing cash replay")
    require(np.array_equal(equity["entries_rejected_cash"], replay_rejected), f"{label}: independently replayed cash rejections")
    require(next_id - 1 == len(lots), f"{label}: replay covered every entry")


def independent_first_bracket_touch(lots, closed, raw, timestamps, config, label):
    """Verify that no recorded lot silently survives an earlier bracket touch."""
    market = raw.loc[timestamps]
    index_by_time = {timestamp: index for index, timestamp in enumerate(timestamps)}
    lows, highs = market.low.to_numpy(), market.high.to_numpy()
    actual_exits = {record.position_id: record.exit_time for record in closed.itertuples()}
    for record in lots.itertuples():
        first = index_by_time[record.entry_time]
        actual_exit = actual_exits.get(record.position_id)
        last = index_by_time[actual_exit] + 1 if actual_exit is not None else len(timestamps)
        direction = 1 if record.side == "long" else -1
        stop = record.entry_price * (1 - direction * config["max_stop_loss_pct"])
        target = record.entry_price * (1 + direction * config["take_profit_pct"])
        touched = ((lows[first:last] <= stop) | (highs[first:last] >= target)) if direction > 0 else (
            (highs[first:last] >= stop) | (lows[first:last] <= target))
        matches = np.flatnonzero(touched)
        expected_exit = timestamps[first + matches[0]] if len(matches) else None
        require(actual_exit == expected_exit,
                f"{label}: lot {record.position_id} did not exit at its first bracket touch")


def independent_direction_rows(saved, closed, opened, equity, locked, label):
    """Audit report statistics from actual ledgers, never lot-count times $100."""
    require(len(saved) == 2 and set(saved.side) == {"long", "short"}, f"{label}: missing direction report rows")
    both = int(((equity.long_position_count > 0) & (equity.short_position_count > 0)).sum())
    for side in ("long", "short"):
        result = saved.loc[saved.side.eq(side)].iloc[0]
        trades = closed.loc[closed.side.eq(side)]
        remaining = opened.loc[opened.side.eq(side)]
        principal = locked[side]
        expected = {
            "closed_trades": len(trades), "win_rate_pct": float((trades.net_pnl > 0).mean() * 100) if len(trades) else 0,
            "gross_pnl": trades.gross_pnl.sum(), "closed_entry_fees": trades.entry_fee.sum(),
            "exit_fees": trades.exit_fee.sum(), "closed_fees": trades.entry_fee.sum() + trades.exit_fee.sum(),
            "net_realized_pnl": trades.net_pnl.sum(), "open_positions": len(remaining),
            "unrealized_gross_pnl": remaining.unrealized_gross_pnl.sum(), "open_entry_fees": remaining.entry_fee.sum(),
            "net_unrealized_pnl": remaining.unrealized_pnl.sum(),
            "total_net_pnl": trades.net_pnl.sum() + remaining.unrealized_pnl.sum(),
            "mean_positions": equity[f"{side}_position_count"].mean(),
            "mean_locked_principal": principal.mean(), "locked_principal_sum": principal.sum(),
            "snapshot_bars": len(equity), "active_bars": (equity[f"{side}_position_count"] > 0).sum(),
            "both_sides_bars": both, "both_sides_time_pct": both / len(equity) * 100,
        }
        for field in ("entries_count", "entry_attempts", "entries_rejected_cash"):
            expected[field] = equity[f"{side}_{field}"].iloc[-1]
        for field, value in expected.items():
            near(result[field], value, f"{label}/{side}: independent direction report {field}")


def audit_sample_v3(directory, row, metadata, raw, states, allowed_regimes):
    strategy, sample = row["strategy"], row["sample"]
    label = f"{strategy}/{sample}"
    suffix = "_oos" if sample == "oos" else ""
    closed = pd.read_csv(directory / f"trades_{strategy}{suffix}.csv")
    opened = pd.read_csv(directory / f"open_positions_{strategy}{suffix}.csv")
    equity = pd.read_csv(directory / f"equity_{strategy}{suffix}.csv")
    config = metadata["config"]
    initial = float(config["initial_cash"])
    fixed_notional = config.get("fixed_trade_notional")
    fee, slip = float(config["fee_rate"]), float(config["slippage_rate"])
    stop_pct, target_pct = float(config["max_stop_loss_pct"]), float(config["take_profit_pct"])
    start = pd.Timestamp(metadata["out_of_sample_start"] if sample == "oos" else metadata["trading_start"])
    end = pd.Timestamp(metadata["trading_end_exclusive"])
    context = states["entry_regime"]
    long_condition = states["quality_ok"].copy()
    short_condition = states["short_quality_ok"].copy() & bool(config["shorts_enabled"])
    for component in row["components"].split("+"):
        long_condition &= states[component]
        short_condition &= states[f"{component}_short"]
    if bool(row["volume_filter"]):
        long_condition &= states["volume_ok"]
        short_condition &= states["volume_ok"]
    if bool(row["regime_filter"]):
        long_condition &= context.isin(allowed_regimes)
        short_condition &= context.isin(allowed_regimes)
    long_condition &= ~context.eq("bear") | states["counter_long_ok"]
    short_condition &= ~context.eq("bull") | states["counter_short_ok"]
    if config.get("risk_short_filter_enabled", False):
        short_condition &= ~context.eq("risk") | states["risk_short_ok"]
    due = {"long": long_condition.shift(1, fill_value=False), "short": short_condition.shift(1, fill_value=False)}
    recorded_context = context.shift(1).fillna("risk")
    for frame in (closed, opened):
        frame["entry_time"] = pd.to_datetime(frame["entry_time"], utc=True)
        require(frame["strategy"].eq(strategy).all(), f"{label}: strategy mismatch")
        require(frame["side"].isin(("long", "short")).all(), f"{label}: invalid side")
        require(frame["position_id"].is_unique, f"{label}: duplicate/partial lot")
        require(((frame["entry_time"] >= start) & (frame["entry_time"] < end)).all(), f"{label}: entry outside sample")
        direction = np.where(frame["side"].eq("long"), 1.0, -1.0)
        require(frame["notional_at_entry"].gt(0).all(), f"{label}: positive actual principal")
        if fixed_notional is not None:
            near(frame["notional_at_entry"], float(fixed_notional), f"{label}: fixed notional")
        near(frame["quantity"] * frame["entry_price"], frame["notional_at_entry"], f"{label}: quantity/notional")
        near(frame["entry_fee"], frame["notional_at_entry"] * fee, f"{label}: entry fee")
        if not frame.empty:
            near(frame["entry_price"], raw.loc[frame["entry_time"], "open"].to_numpy() * (1.0 + direction * slip), f"{label}: entry fill")
            saved_context = recorded_context.loc[frame["entry_time"]].to_numpy()
            require(np.array_equal(frame["entry_regime"], saved_context), f"{label}: context must predate signal candle")
            expected_counter = ((direction > 0) & (saved_context == "bear")) | ((direction < 0) & (saved_context == "bull"))
            require(np.array_equal(frame["is_countertrend"].to_numpy(dtype=bool), expected_counter), f"{label}: countertrend flag")
            for side in ("long", "short"):
                require(due[side].loc[frame.loc[frame["side"].eq(side), "entry_time"]].all(), f"{label}: {side} missing complete prior signal")
    require(set(closed["position_id"]).isdisjoint(opened["position_id"]), f"{label}: lot open and closed")
    require(not any(column in opened for column in ("exit_time", "exit_price", "exit_reason")), f"{label}: forced terminal exit")
    closed["exit_time"] = pd.to_datetime(closed["exit_time"], utc=True)
    require(((closed["exit_time"] >= start) & (closed["exit_time"] < end)).all(), f"{label}: exit outside sample")
    require((closed["exit_time"] >= closed["entry_time"]).all(), f"{label}: exit before entry")
    require(closed["exit_reason"].isin(("hard_stop", "fixed_take_profit")).all(), f"{label}: non-bracket exit")
    direction = np.where(closed["side"].eq("long"), 1.0, -1.0)
    near(closed["gross_pnl"], direction * closed["quantity"] * (closed["exit_price"] - closed["entry_price"]), f"{label}: signed gross PnL")
    near(closed["exit_fee"], closed["quantity"] * closed["exit_price"] * fee, f"{label}: exit fee")
    near(closed["net_pnl"], closed["gross_pnl"] - closed["entry_fee"] - closed["exit_fee"], f"{label}: net closed PnL")
    near(closed["holding_hours"], (closed["exit_time"] - closed["entry_time"]).dt.total_seconds() / 3600, f"{label}: holding hours")
    if not closed.empty:
        bars = raw.loc[closed["exit_time"]]
        opens, lows, highs = (bars[column].to_numpy() for column in ("open", "low", "high"))
        stops = closed["entry_price"].to_numpy() * (1.0 - direction * stop_pct)
        targets = closed["entry_price"].to_numpy() * (1.0 + direction * target_pct)
        gap_stop = direction * opens <= direction * stops
        gap_target = (~gap_stop) & (direction * opens >= direction * targets)
        touch_stop = (~gap_stop) & (~gap_target) & (np.where(direction > 0, lows, -highs) <= direction * stops)
        touch_target = (~gap_stop) & (~gap_target) & (~touch_stop) & (np.where(direction > 0, highs, -lows) >= direction * targets)
        require((gap_stop | gap_target | touch_stop | touch_target).all(), f"{label}: untouched bracket")
        require(np.array_equal(closed["exit_reason"], np.where(gap_stop | touch_stop, "hard_stop", "fixed_take_profit")), f"{label}: gap or double-touch priority")
        raw_fill = np.where(gap_stop | gap_target, opens, np.where(touch_stop, stops, targets))
        near(closed["exit_price"], raw_fill * (1.0 - direction * slip), f"{label}: exit fill/slippage")
    timestamps = pd.DatetimeIndex(pd.to_datetime(equity["timestamp"], utc=True))
    require(len(timestamps) > 0 and timestamps.is_unique and timestamps.is_monotonic_increasing, f"{label}: equity timeline")
    require(timestamps[0] == start and timestamps[-1] == pd.Timestamp(metadata["trading_end"]) and (timestamps < end).all(), f"{label}: sample boundary")
    require(equity["strategy"].eq(strategy).all(), f"{label}: wrong equity strategy")
    require(equity["cash"].ge(-1e-8).all(), f"{label}: negative free cash")
    near(equity["close"], raw.loc[timestamps, "close"], f"{label}: final marks")
    require(np.array_equal(equity["regime"], states.loc[timestamps, "regime"]), f"{label}: reconstructed regimes")
    lots = pd.concat([closed, opened], ignore_index=True, sort=False)
    if metadata.get("engine_version") in ("multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"):
        independent_cash_sizing_replay(lots, closed, equity, raw, due, config, label)
        independent_first_bracket_touch(lots, closed, raw, timestamps, config, label)
    lots["one"], closed["one"] = 1, 1
    lots["entry_debit"] = lots["notional_at_entry"] + lots["entry_fee"]
    closed["exit_credit"] = closed["notional_at_entry"] + closed["gross_pnl"] - closed["exit_fee"]
    entry_count = cumulative(lots, "entry_time", "one", timestamps)
    cash = initial - cumulative(lots, "entry_time", "entry_debit", timestamps) + cumulative(closed, "exit_time", "exit_credit", timestamps)
    realized = cumulative(closed, "exit_time", "net_pnl", timestamps)
    quantities, locked, counts, entries = {}, {}, {}, {}
    for side in ("long", "short"):
        entered_side, closed_side = lots.loc[lots["side"].eq(side)], closed.loc[closed["side"].eq(side)]
        entries[side] = cumulative(entered_side, "entry_time", "one", timestamps)
        counts[side] = entries[side] - cumulative(closed_side, "exit_time", "one", timestamps)
        quantities[side] = cumulative(entered_side, "entry_time", "quantity", timestamps) - cumulative(closed_side, "exit_time", "quantity", timestamps)
        locked[side] = cumulative(entered_side, "entry_time", "notional_at_entry", timestamps) - cumulative(closed_side, "exit_time", "notional_at_entry", timestamps)
        near(equity[f"{side}_position_qty"], quantities[side], f"{label}: {side} quantity ledger")
        require(np.array_equal(equity[f"{side}_position_count"], counts[side]), f"{label}: {side} position count")
        require(np.array_equal(equity[f"{side}_entries_count"], entries[side]), f"{label}: {side} entry count")
        if f"{side}_entry_attempts" in equity:
            require(np.array_equal(equity[f"{side}_entry_attempts"], due[side].loc[timestamps].astype(int).cumsum()), f"{label}: {side} attempts")
        if f"{side}_entries_rejected_cash" in equity:
            rejected = due[side].loc[timestamps].astype(int).cumsum().to_numpy() - entries[side]
            require(np.array_equal(equity[f"{side}_entries_rejected_cash"], rejected), f"{label}: {side} cash rejections")
    if "long_entry_notional_locked" in equity:
        near(equity["long_entry_notional_locked"], locked["long"], f"{label}: actual long principal ledger")
    elif metadata.get("engine_version") in ("multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"):
        raise AssertionError(f"{label}: v5/v6 must save actual long reserved principal")
    net_qty = quantities["long"] - quantities["short"]
    gross_unrealized = net_qty * equity["close"] - locked["long"] + locked["short"]
    open_fees = cumulative(lots, "entry_time", "entry_fee", timestamps) - cumulative(closed, "exit_time", "entry_fee", timestamps)
    value = locked["long"] + locked["short"] + gross_unrealized
    for column, expected in (("cash", cash), ("position_qty", net_qty), ("short_collateral", locked["short"]),
                             ("entry_notional_locked", locked["long"] + locked["short"]), ("position_value", value),
                             ("position_notional", (quantities["long"] + quantities["short"]) * equity["close"]),
                             ("realized_pnl", realized), ("unrealized_gross_pnl", gross_unrealized),
                             ("unrealized_pnl", gross_unrealized - open_fees), ("equity", cash + value)):
        near(equity[column], expected, f"{label}: independent {column}")
    near(equity["equity"], initial + realized + gross_unrealized - open_fees, f"{label}: initial + realized + unrealized")
    require(np.array_equal(equity["position_count"], counts["long"] + counts["short"]), f"{label}: total lot count")
    require(np.array_equal(equity["entries_count"], entry_count), f"{label}: total entries")
    attempts = due["long"].loc[timestamps].astype(int) + due["short"].loc[timestamps].astype(int)
    require(np.array_equal(equity["entries_count"] + equity["entries_rejected_cash"], attempts.cumsum()), f"{label}: all eligible entries/declines")
    side_labels = np.select([(counts["long"] > 0) & (counts["short"] > 0), counts["long"] > 0, counts["short"] > 0], ["hedged", "long", "short"], default="flat")
    require(np.array_equal(equity["position_side"], side_labels), f"{label}: position side/hedge labels")
    require(sorted(lots["position_id"].astype(int).tolist()) == list(range(1, len(lots) + 1)), f"{label}: missing/reused lot IDs")
    for _, same_bar in lots.groupby("entry_time"):
        require(not same_bar["side"].duplicated().any(), f"{label}: multiple same-side orders/bar")
        if len(same_bar) == 2:
            require(same_bar.sort_values("position_id")["side"].tolist() == ["long", "short"], f"{label}: cash allocation ordering")
    last = equity.iloc[-1]
    require(len(closed) + len(opened) == int(last["entries_count"]), f"{label}: open + closed entry reconciliation")
    require(len(opened) == int(row["open_positions"]) == int(last["position_count"]), f"{label}: terminal open count")
    require(len(closed) == int(row["round_trips"]) == int(row["closed_legs"]), f"{label}: closed lot count")
    for side in ("long", "short"):
        require(int(closed["side"].eq(side).sum()) == int(row[f"{side}_round_trips"]), f"{label}: directional closed count")
    direction = np.where(opened["side"].eq("long"), 1.0, -1.0)
    near(opened["stop_price"], opened["entry_price"] * (1.0 - direction * stop_pct), f"{label}: open stops")
    near(opened["take_profit_price"], opened["entry_price"] * (1.0 + direction * target_pct), f"{label}: open targets")
    near(opened["mark_price"], last["close"], f"{label}: terminal mark")
    near(opened["unrealized_gross_pnl"], direction * opened["quantity"] * (opened["mark_price"] - opened["entry_price"]), f"{label}: open signed PnL")
    near(opened["unrealized_pnl"], opened["unrealized_gross_pnl"] - opened["entry_fee"], f"{label}: open net PnL")
    near(opened["unrealized_pnl"].sum(), last["unrealized_pnl"], f"{label}: terminal open PnL sum")
    for field, column in (("final_equity", "equity"), ("final_cash", "cash"), ("realized_pnl", "realized_pnl"),
                          ("unrealized_pnl", "unrealized_pnl"), ("entries_count", "entries_count"),
                          ("max_concurrent_positions", "max_concurrent_positions"), ("entries_rejected_cash", "entries_rejected_cash")):
        near(row[field], last[column], f"{label}: summary {field}")
        near(row[field], metadata["results"][strategy][sample][field], f"{label}: metadata {field}")
    near(row["total_return_pct"], (last["equity"] / initial - 1.0) * 100.0, f"{label}: return/sign")
    for side in ("long", "short"):
        for field in (f"{side}_entry_attempts", f"{side}_entries_rejected_cash"):
            if field in row:
                near(row[field], last[field], f"{label}: directional summary {field}")
                near(row[field], metadata["results"][strategy][sample][field], f"{label}: directional metadata {field}")
    diagnostics_path = directory / "direction_diagnostics.csv"
    if metadata.get("engine_version") in ("multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter") and diagnostics_path.is_file():
        diagnostics = pd.read_csv(diagnostics_path)
        independent_direction_rows(diagnostics.loc[diagnostics.strategy.eq(strategy) & diagnostics["sample"].eq(sample)],
                                   closed, opened, equity, locked, label)
    bear_longs = int((lots["entry_regime"].eq("bear") & lots["side"].eq("long")).sum())
    return {"strategy": strategy, "sample": sample, "equity_rows": len(equity), "closed_lots": len(closed),
            "open_lots": len(opened), "entries": len(lots), "rejected_cash": int(last["entries_rejected_cash"]),
            "bear_entries": bear_longs, "d_bear_entries": bear_longs if bool(row["regime_filter"]) else 0,
            "long_entries": int(lots["side"].eq("long").sum()), "short_entries": int(lots["side"].eq("short").sum()),
            "countertrend_long_entries": bear_longs,
            "countertrend_short_entries": int((lots["entry_regime"].eq("bull") & lots["side"].eq("short")).sum()),
            "risk_short_entries": int((lots["entry_regime"].eq("risk") & lots["side"].eq("short")).sum()),
            "max_concurrent": int(last["max_concurrent_positions"]), "minimum_cash": float(equity["cash"].min())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory.resolve()
    metadata = json.loads((directory / "run_metadata.json").read_text(encoding="utf-8"))
    summary = pd.read_csv(directory / "summary.csv")
    catalog = pd.read_csv(directory / "strategy_catalog.csv")
    version = metadata["engine_version"]
    require(version in ("multi_position_brackets_v2", "multi_position_long_short_v3", "multi_position_long_short_v4_risk_short_filter", "multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"), "Wrong engine version")
    require(metadata["exit_policy"] == "fixed_brackets_only", "Wrong exit policy")
    require(metadata["position_model"] == "independent_lots", "Wrong position model")
    if version == "multi_position_long_short_v6_cci_filter":
        config = metadata["config"]
        policy = metadata["entry_filter_policy"]
        cci_policy = policy["cci"]
        require(cci_policy["enabled"] == config["entry_cci_filter_enabled"], "CCI policy/config enabled mismatch")
        for saved, configured in (("period", "cci_period"), ("long_max", "cci_long_max"), ("short_min", "cci_short_min")):
            near(cci_policy[saved], config[configured], f"CCI policy/config {saved} mismatch")
        near(cci_policy["scaling_constant"], 0.015, "CCI must use standard 0.015 constant")
        require(cci_policy["comparison"] == "inclusive_state_not_crossover", "CCI must remain inclusive continuous state")
        require(cci_policy["unavailable_values"] == "fail_closed_when_enabled", "Unavailable CCI must reject entries")
        require(cci_policy["scope"] == "all_A_B_C_D_entries_not_a_strategy_component", "CCI must filter all 45 not become a component")
        require(policy["sar"]["role"] == "standalone_and_combination_entry_component", "SAR component role changed")
        require(policy["sar"]["shared_confirmation_enabled"] == config["entry_sar_confirmation"], "SAR optional legacy gate mismatch")
        expected_catalog = set()
        for size in range(1, 5):
            for components in combinations(("MACD", "RSI", "BB", "SAR"), size):
                joined = "+".join(components)
                expected_catalog.add(("A" if size == 1 else "B", joined, False, False))
                expected_catalog.add(("C", joined, True, False))
                expected_catalog.add(("D", joined, True, True))
        saved_catalog = set(zip(catalog.layer, catalog.components, catalog.volume_filter, catalog.regime_filter))
        require(saved_catalog == expected_catalog, "CCI/SAR change must preserve exactly the original 45 definitions")
    if version in ("multi_position_long_short_v4_risk_short_filter", "multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"):
        policy = metadata["risk_short_policy"]
        require(policy["enabled"] == metadata["config"]["risk_short_filter_enabled"], "Risk policy/config enabled mismatch")
        require(policy["regime"] == "risk", "Risk filter must only apply to risk context")
        near(policy["volume_multiple"], metadata["config"]["risk_short_volume_multiple"], "Risk policy/config volume mismatch")
        require(policy["direction_confirmation"] is True and policy["direction_reference"] == "previous_close", "Risk direction confirmation must remain independently enabled")
    if version in ("multi_position_long_short_v5_cash_fraction", "multi_position_long_short_v6_cci_filter"):
        diagnostics = pd.read_csv(directory / "direction_diagnostics.csv")
        require(len(diagnostics) == 180 and not diagnostics.duplicated(["strategy", "sample", "side"]).any(),
                "Expected 180 unique saved direction rows")
        require(set(zip(diagnostics.strategy, diagnostics["sample"])) == set(zip(summary.strategy, summary["sample"])),
                "Direction report must cover all 90 summary keys")
        if metadata["config"]["fixed_trade_notional"] is None:
            near(metadata["config"]["trade_cash_fraction"], 0.03, "Expected 3% free-cash orders")
        else:
            require(metadata["config"]["fixed_trade_notional"] > 0, "Fixed-mode orders must remain positive")
    else:
        require(metadata["config"]["fixed_trade_notional"] == 100.0, "Expected legacy fixed USD 100 orders")
    require(metadata["config"]["initial_cash"] == 10_000.0, "Expected independent USD 10,000 accounts")
    require(metadata["config"]["max_stop_loss_pct"] == 0.05 and metadata["config"]["take_profit_pct"] == 0.05, "Expected 5% brackets")
    require(len(catalog) == 45 and catalog["strategy"].is_unique, "Expected all 45 unique strategy definitions")
    require(len(summary) == 90 and not summary.duplicated(["strategy", "sample"]).any(), "Expected 90 unique summary rows")
    require(set(summary["sample"]) == {"full", "oos"}, "Wrong sample names")
    for sample in ("full", "oos"):
        require(set(summary.loc[summary["sample"] == sample, "strategy"]) == set(catalog["strategy"]), f"{sample}: incomplete strategy catalog")
    raw = pd.read_csv(metadata["data_file"])
    raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
    raw = raw.set_index("timestamp")
    raw = raw.loc[raw.index < pd.Timestamp(metadata["trading_end_exclusive"])]
    allowed_regimes = tuple(metadata.get("regime_long_entry_states", ("bull", "choppy")))
    require(set(allowed_regimes).issubset({"bull", "bear", "choppy"}) and {"bull", "choppy"}.issubset(allowed_regimes), "Invalid saved D long-entry regime policy")
    entry_states = independent_entry_states(raw, metadata["config"], version)
    audit_sample = audit_sample_v2 if version == "multi_position_brackets_v2" else audit_sample_v3
    results = [audit_sample(directory, row, metadata, raw, entry_states, allowed_regimes) for _, row in summary.iterrows()]
    stats = pd.DataFrame(results)
    grouped = {}
    for sample in ("full", "oos"):
        frame = stats[stats["sample"] == sample]
        grouped[sample] = {
            "strategy_samples": len(frame), "equity_rows": int(frame["equity_rows"].sum()),
            "closed_lots": int(frame["closed_lots"].sum()), "open_lots": int(frame["open_lots"].sum()),
            "entries": int(frame["entries"].sum()), "rejected_cash": int(frame["rejected_cash"].sum()),
            "bear_entries": int(frame["bear_entries"].sum()), "d_bear_entries": int(frame["d_bear_entries"].sum()),
            "largest_concurrent_lots": int(frame["max_concurrent"].max()), "minimum_cash": float(frame["minimum_cash"].min()),
        }
        for column in ("long_entries", "short_entries", "countertrend_long_entries", "countertrend_short_entries", "risk_short_entries"):
            if column in frame:
                grouped[sample][column] = int(frame[column].sum())
    print(json.dumps({"status": "pass", "directory": str(directory), "summary_rows": len(summary),
                      "saved_d_long_entry_regimes": list(allowed_regimes),
                      "trading_start": metadata["trading_start"], "trading_end_exclusive": metadata["trading_end_exclusive"],
                      "oos_start": metadata["out_of_sample_start"], "samples": grouped}, indent=2))


if __name__ == "__main__":
    main()
