"""Deterministic execution checks for the long-only 5% price brackets.

Run from the project directory with:
    python -m unittest discover -s tests -p test_long_only_brackets.py -v
"""

from dataclasses import asdict, replace
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_exhaustive_backtest import (
    DEFAULT_CONFIG,
    INDICATORS,
    PendingAction,
    build_entry_arrays,
    build_strategy_specs,
    make_json_safe,
    open_position,
    run_backtest,
)


class LongOnlyBracketTests(unittest.TestCase):
    def setUp(self):
        # Short warm-up and no trading costs isolate the price execution rules.
        # Fixed bracket percentages are inherited from the production defaults.
        self.config = replace(
            DEFAULT_CONFIG,
            entry_cci_filter_enabled=False,
            initial_cash=10_000.0,
            fixed_trade_notional=100.0,
            shorts_enabled=False,
            fee_rate=0.0,
            slippage_rate=0.0,
            macd_fast=1,
            macd_slow=2,
            macd_signal=1,
            rsi_period=2,
            bb_period=2,
            mfi_period=2,
            atr_period=2,
            volume_period=2,
            entry_trend_ema_period=0,
            entry_sar_confirmation=False,
            entry_rebound_confirmation=False,
        )
        self.specs = build_strategy_specs()
        self.spec = next(spec for spec in self.specs if spec.strategy_id == "A_MACD")

    def make_data(self, count=12):
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0),
            "high": np.full(count, 101.0),
            "low": np.full(count, 99.0),
            "close": np.full(count, 100.0),
            "rsi": np.full(count, 50.0),
            "bb_upper": np.full(count, 200.0),
            "bb_lower": np.full(count, 50.0),
            "psar": np.full(count, 50.0),
            "atr": np.full(count, 0.1),
            "volatility_scale": np.ones(count),
            "volume_entry_ok": np.ones(count, dtype=bool),
            "regime": ["bull"] * count,
            "entry_quality_ok": np.ones(count, dtype=bool),
            "entry_quality_short_ok": np.ones(count, dtype=bool),
            "countertrend_long_ok": np.ones(count, dtype=bool),
            "countertrend_short_ok": np.ones(count, dtype=bool),
            "risk_short_ok": np.ones(count, dtype=bool),
        })
        for indicator in INDICATORS:
            # Exactly one completed-bar signal; multi-lot behavior has its own tests.
            data[f"{indicator}_long"] = np.arange(count) == 3
            # Deliberately inject hostile short signals; execution must ignore them.
            data[f"{indicator}_short"] = True
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        return data

    def assert_single_exit(self, data, reason, price):
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 1)
        trade = trades.iloc[0]
        self.assertEqual(trade["side"], "long")
        self.assertEqual(trade["exit_reason"], reason)
        self.assertAlmostEqual(trade["entry_price"], 100.0)
        self.assertAlmostEqual(trade["exit_price"], price)
        self.assertAlmostEqual(trade["quantity"], 1.0)
        self.assertAlmostEqual(trade["net_pnl"], price - 100.0)
        self.assertAlmostEqual(equity.iloc[-1]["equity"], 10_000.0 + price - 100.0)
        self.assertEqual(equity.iloc[-1]["position_side"], "flat")
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assertAlmostEqual(equity.iloc[-1]["position_qty"], 0.0)
        self.assertEqual(pd.Timestamp(trade["exit_time"]), data.at[5, "timestamp"])

    def test_default_brackets_are_fixed_five_percent_and_obsolete_exits_removed(self):
        self.assertEqual(DEFAULT_CONFIG.max_stop_loss_pct, 0.05)
        self.assertEqual(DEFAULT_CONFIG.take_profit_pct, 0.05)
        obsolete = {
            "stop_loss_mode", "stop_atr_multiple", "min_stop_distance_bps",
            "take_profit_fraction", "rsi_bb_exit_enabled", "overbought_rsi",
            "oversold_rsi", "overbought_take_profit_fraction", "max_holding_hours",
            "hourly_loss_limit", "cooldown_hours", "psar_exit_gap_bps",
        }
        self.assertTrue(obsolete.isdisjoint(asdict(DEFAULT_CONFIG)))

    def test_metadata_keeps_booleans_as_booleans(self):
        self.assertIs(make_json_safe(False), False)
        self.assertIs(make_json_safe(np.bool_(True)), True)

    def test_stop_loss_touch_at_95_closes_full_position(self):
        data = self.make_data()
        data.at[5, "low"] = 95.0
        self.assert_single_exit(data, "hard_stop", 95.0)

    def test_take_profit_touch_at_105_closes_full_position(self):
        data = self.make_data()
        data.at[5, "high"] = 105.0
        self.assert_single_exit(data, "fixed_take_profit", 105.0)

    def test_ambiguous_double_touch_uses_stop_first(self):
        data = self.make_data()
        data.loc[5, ["high", "low"]] = [106.0, 94.0]
        self.assert_single_exit(data, "hard_stop", 95.0)

    def test_downward_gap_executes_stop_at_open_90(self):
        data = self.make_data()
        data.loc[5, ["open", "high", "low", "close"]] = [90.0, 92.0, 88.0, 90.0]
        self.assert_single_exit(data, "hard_stop", 90.0)

    def test_upward_gap_executes_profit_at_open_110(self):
        data = self.make_data()
        data.loc[5, ["open", "high", "low", "close"]] = [110.0, 112.0, 109.0, 111.0]
        self.assert_single_exit(data, "fixed_take_profit", 110.0)

    def test_upward_gap_profit_precedes_later_low_below_stop(self):
        data = self.make_data()
        data.loc[5, ["open", "high", "low", "close"]] = [110.0, 112.0, 94.0, 100.0]
        self.assert_single_exit(data, "fixed_take_profit", 110.0)

    def test_stop_and_target_are_based_on_slipped_entry_fill(self):
        config = replace(self.config, slippage_rate=0.001)
        position, fee = open_position(
            100.0, pd.Timestamp("2026-01-01", tz="UTC"), 4, 1,
            PendingAction("enter", "entry_condition", side="long"),
            config.initial_cash, 1.0, config,
        )
        self.assertIsNotNone(position)
        self.assertAlmostEqual(position.avg_entry, 100.1)
        self.assertAlmostEqual(position.stop_price, 95.095)
        self.assertAlmostEqual(position.qty * position.avg_entry, 100.0)
        self.assertEqual(fee, 0.0)
        data = self.make_data()
        data.at[5, "high"] = 105.106
        trades, _ = run_backtest(data, self.spec, config)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["exit_reason"], "fixed_take_profit")
        self.assertAlmostEqual(trades.iloc[0]["exit_price"], 100.1 * 1.05 * 0.999)

    def test_execution_boundary_rejects_short(self):
        position, fee = open_position(
            100.0, pd.Timestamp("2026-01-01", tz="UTC"), 4, 1,
            PendingAction("enter", "entry_condition", side="short"),
            self.config.initial_cash, 1.0, self.config,
        )
        self.assertIsNone(position)
        self.assertEqual(fee, 0.0)

    def test_rsi_bollinger_extreme_and_end_of_data_do_not_close_position(self):
        data = self.make_data()
        data.loc[5, ["rsi", "bb_upper", "high"]] = [85.0, 103.0, 104.0]
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertIn("exit_reason", trades.columns)
        self.assertEqual(len(equity.attrs["open_positions"]), 1)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 9_900.0)
        self.assertAlmostEqual(equity.iloc[-1]["equity"], 10_000.0)
        for timestamp in data.loc[4:11, "timestamp"]:
            row = equity.loc[equity["timestamp"] == timestamp].iloc[0]
            self.assertAlmostEqual(row["position_qty"], 1.0)
            self.assertEqual(row["position_count"], 1)

    def test_d_bear_market_does_not_close_existing_lot(self):
        data = self.make_data()
        data.loc[5:, "regime"] = "bear"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_MACD_VOL_REGIME")
        trades, equity = run_backtest(data, spec, self.config)
        self.assertTrue(trades.empty)
        self.assertTrue(equity.loc[equity["timestamp"] >= data.at[6, "timestamp"], "position_side"].eq("long").all())
        self.assertEqual(equity.iloc[-1]["position_count"], 1)

    def test_d_bear_opened_lot_uses_the_same_full_five_percent_brackets(self):
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_MACD_VOL_REGIME")
        for reason, column, price in (("hard_stop", "low", 95.0),
                                      ("fixed_take_profit", "high", 105.0)):
            with self.subTest(exit_reason=reason):
                data = self.make_data()
                data["regime"] = "bear"
                data["entry_regime"] = data["regime"].shift(1).fillna("risk")
                data.at[5, column] = price
                trades, equity = run_backtest(data, spec, self.config)
                self.assertEqual(len(trades), 1)
                trade = trades.iloc[0]
                self.assertEqual(trade["side"], "long")
                self.assertEqual(trade["exit_reason"], reason)
                self.assertAlmostEqual(trade["quantity"], 1.0)
                self.assertAlmostEqual(trade["exit_price"], price)
                self.assertAlmostEqual(trade["net_pnl"], price - 100.0)
                self.assertEqual(equity.iloc[-1]["position_count"], 0)

    def test_all_45_strategies_ignore_short_signals_across_regimes(self):
        data = self.make_data(count=16)
        data.loc[5:7, "regime"] = "bear"
        data.loc[8:10, "regime"] = "choppy"
        data.loc[11:12, "regime"] = "risk"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        data.at[5, "high"] = 105.0
        self.assertEqual(len(self.specs), 45)
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                _, short_condition, _, short_edge = build_entry_arrays(data, spec, self.config)
                self.assertFalse(short_condition.any())
                self.assertFalse(short_edge.any())
                trades, equity = run_backtest(data, spec, self.config)
                self.assertFalse(trades.empty, "Fixture must exercise an actual entry.")
                self.assertTrue(trades["side"].eq("long").all())
                self.assertTrue(equity["position_side"].isin(("long", "flat")).all())


if __name__ == "__main__":
    unittest.main()
