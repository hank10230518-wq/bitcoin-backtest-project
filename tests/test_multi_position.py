"""Causal independent-lot execution, cash accounting, and bracket-only exits."""

from dataclasses import replace
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_exhaustive_backtest import (
    DEFAULT_CONFIG, INDICATORS, PendingAction, build_strategy_specs,
    open_position, run_backtest,
)


class MultiPositionTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            DEFAULT_CONFIG, initial_cash=10_000.0, fixed_trade_notional=100.0,
            entry_cci_filter_enabled=False,
            shorts_enabled=False,
            fee_rate=0.0, slippage_rate=0.0,
            macd_fast=1, macd_slow=2, macd_signal=1,
            rsi_period=2, bb_period=2, mfi_period=2, atr_period=2, volume_period=2,
            entry_trend_ema_period=0, entry_sar_confirmation=False,
            entry_rebound_confirmation=False,
        )
        self.specs = build_strategy_specs()
        self.spec = next(spec for spec in self.specs if spec.strategy_id == "A_MACD")

    def make_data(self, count=12, signal_indexes=None):
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0), "high": np.full(count, 101.0),
            "low": np.full(count, 99.0), "close": np.full(count, 100.0),
            "rsi": np.full(count, 50.0), "bb_upper": np.full(count, 200.0),
            "bb_lower": np.full(count, 50.0), "psar": np.full(count, 50.0),
            "atr": np.ones(count), "volatility_scale": np.ones(count),
            "volume_entry_ok": np.ones(count, dtype=bool), "regime": ["bull"] * count,
            "entry_quality_ok": np.ones(count, dtype=bool),
            "entry_quality_short_ok": np.ones(count, dtype=bool),
            "countertrend_long_ok": np.ones(count, dtype=bool),
            "countertrend_short_ok": np.ones(count, dtype=bool),
            "risk_short_ok": np.ones(count, dtype=bool),
        })
        signal = np.arange(count) >= 3 if signal_indexes is None else np.isin(np.arange(count), signal_indexes)
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = signal
            data[f"{indicator}_short"] = True
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        return data

    def row_at(self, equity, data, index):
        return equity.loc[equity["timestamp"] == data.at[index, "timestamp"]].iloc[0]

    def assert_equity_identity(self, equity, trades, initial_cash=None):
        initial_cash = self.config.initial_cash if initial_cash is None else initial_cash
        np.testing.assert_allclose(
            equity["equity"], equity["cash"] + equity["position_qty"] * equity["close"],
            rtol=1e-12, atol=1e-9,
        )
        np.testing.assert_allclose(
            equity["equity"], initial_cash + equity["realized_pnl"] + equity["unrealized_pnl"],
            rtol=1e-12, atol=1e-9,
        )
        self.assertTrue((equity["cash"] >= -1e-9).all())
        self.assertAlmostEqual(float(trades["net_pnl"].sum()), equity.iloc[-1]["realized_pnl"])

    def test_persistent_true_condition_creates_new_lot_each_next_open(self):
        data = self.make_data()
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(self.row_at(equity, data, 3)["position_count"], 0)
        self.assertEqual(self.row_at(equity, data, 4)["position_count"], 1)
        self.assertEqual(self.row_at(equity, data, 5)["position_count"], 2)
        final = equity.iloc[-1]
        self.assertEqual(final["position_count"], 8)
        self.assertEqual(final["entries_count"], 8)
        self.assertEqual(final["entries_rejected_cash"], 0)
        self.assertAlmostEqual(final["entry_notional_locked"], 800.0)
        self.assertAlmostEqual(final["cash"], 9_200.0)
        self.assertEqual(len(equity.attrs["open_positions"]), 8)
        self.assert_equity_identity(equity, trades)

    def test_all_45_variants_can_hold_multiple_lots_independently(self):
        data = self.make_data(count=8)
        self.assertEqual(len(self.specs), 45)
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                trades, equity = run_backtest(data, spec, self.config)
                self.assertTrue(trades.empty)
                self.assertEqual(equity.iloc[-1]["position_count"], 4)
                self.assertAlmostEqual(equity.iloc[-1]["cash"], 9_600.0)
                self.assertAlmostEqual(equity.iloc[-1]["equity"], 10_000.0)

    def test_one_entry_per_bar_not_per_indicator_in_a_combination(self):
        data = self.make_data(count=8)
        spec = next(spec for spec in self.specs if spec.strategy_id == "B_MACD_RSI_BB_SAR")
        _, equity = run_backtest(data, spec, self.config)
        self.assertEqual(equity.iloc[-1]["entries_count"], 4)
        self.assertEqual(equity.iloc[-1]["position_count"], 4)

    def test_last_bar_condition_cannot_execute_without_a_next_bar(self):
        data = self.make_data(signal_indexes=[11])
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assertEqual(equity.iloc[-1]["entries_count"], 0)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 10_000.0)

    def test_new_lot_can_hit_its_own_stop_on_entry_bar(self):
        data = self.make_data(signal_indexes=[3])
        data.at[4, "low"] = 94.0
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 1)
        self.assertEqual(pd.Timestamp(trades.iloc[0]["entry_time"]), data.at[4, "timestamp"])
        self.assertEqual(pd.Timestamp(trades.iloc[0]["exit_time"]), data.at[4, "timestamp"])
        self.assertEqual(trades.iloc[0]["exit_reason"], "hard_stop")
        self.assertAlmostEqual(trades.iloc[0]["net_pnl"], -5.0)
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assert_equity_identity(equity, trades)

    def test_each_lot_has_its_own_entry_price_and_brackets(self):
        data = self.make_data(signal_indexes=[3, 4])
        data.loc[5, ["open", "high", "low", "close"]] = [102.0, 103.0, 101.0, 102.0]
        data.loc[6, ["open", "high", "low", "close"]] = [100.0, 103.0, 96.0, 100.0]
        data.loc[7, ["open", "high", "low", "close"]] = [100.0, 105.0, 99.0, 100.0]
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 2)
        stopped, profit = trades.iloc[0], trades.iloc[1]
        self.assertEqual(stopped["position_id"], 2)
        self.assertEqual(stopped["exit_reason"], "hard_stop")
        self.assertAlmostEqual(stopped["entry_price"], 102.0)
        self.assertAlmostEqual(stopped["exit_price"], 96.9)
        self.assertAlmostEqual(stopped["net_pnl"], -5.0)
        self.assertEqual(profit["position_id"], 1)
        self.assertEqual(profit["exit_reason"], "fixed_take_profit")
        self.assertAlmostEqual(profit["exit_price"], 105.0)
        self.assertEqual(self.row_at(equity, data, 6)["position_count"], 1)
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assert_equity_identity(equity, trades)

    def test_cash_reserves_principal_and_fee_and_never_shrinks_a_100_order(self):
        data = self.make_data()
        config = replace(self.config, initial_cash=250.0, fee_rate=0.001)
        trades, equity = run_backtest(data, self.spec, config)
        final = equity.iloc[-1]
        self.assertTrue(trades.empty)
        self.assertEqual(final["entries_count"], 2)
        self.assertEqual(final["entries_rejected_cash"], 6)
        self.assertEqual(final["position_count"], 2)
        self.assertAlmostEqual(final["entry_notional_locked"], 200.0)
        self.assertAlmostEqual(final["cash"], 49.8)
        self.assertAlmostEqual(final["unrealized_pnl"], -0.2)
        self.assertAlmostEqual(final["unrealized_gross_pnl"], 0.0)
        self.assertAlmostEqual(final["equity"], 249.8)
        self.assert_equity_identity(equity, trades, initial_cash=250.0)

    def test_entry_boundary_requires_principal_plus_entry_fee(self):
        config = replace(self.config, fee_rate=0.001)
        action = PendingAction("enter", "entry_condition", side="long")
        for cash, accepted in ((99.0, False), (100.0, False), (100.099, False), (100.1, True)):
            with self.subTest(cash=cash):
                position, fee = open_position(
                    100.0, pd.Timestamp("2026-01-01", tz="UTC"), 4, 1,
                    action, cash, 1.0, config,
                )
                self.assertEqual(position is not None, accepted)
                if accepted:
                    self.assertAlmostEqual(position.qty * position.avg_entry, 100.0)
                    self.assertAlmostEqual(fee, 0.1)
                else:
                    self.assertEqual(fee, 0.0)

    def test_gap_exit_releases_cash_before_the_pending_open_entry(self):
        data = self.make_data(signal_indexes=[3, 4])
        data.loc[5:, ["open", "high", "low", "close"]] = [110.0, 111.0, 109.0, 110.0]
        config = replace(self.config, initial_cash=100.0)
        trades, equity = run_backtest(data, self.spec, config)
        final = equity.iloc[-1]
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(trades.iloc[0]["exit_price"], 110.0)
        self.assertEqual(final["entries_count"], 2)
        self.assertEqual(final["entries_rejected_cash"], 0)
        self.assertEqual(final["position_count"], 1)
        self.assertAlmostEqual(final["cash"], 10.0)
        self.assertAlmostEqual(final["equity"], 110.0)
        self.assert_equity_identity(equity, trades, initial_cash=100.0)

    def test_intrabar_exit_cannot_fund_an_earlier_open_order(self):
        data = self.make_data(signal_indexes=[3, 4])
        data.at[5, "high"] = 105.0
        config = replace(self.config, initial_cash=100.0)
        trades, equity = run_backtest(data, self.spec, config)
        self.assertEqual(len(trades), 1)
        self.assertEqual(equity.iloc[-1]["entries_count"], 1)
        self.assertEqual(equity.iloc[-1]["entries_rejected_cash"], 1)
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 105.0)
        self.assert_equity_identity(equity, trades, initial_cash=100.0)

    def test_rejected_order_is_not_queued_but_new_eligible_bar_can_retry(self):
        data = self.make_data(signal_indexes=[3, 4, 5])
        data.at[5, "high"] = 105.0
        config = replace(self.config, initial_cash=100.0)
        _, equity = run_backtest(data, self.spec, config)
        self.assertEqual(self.row_at(equity, data, 5)["position_count"], 0)
        self.assertEqual(self.row_at(equity, data, 6)["position_count"], 1)
        self.assertEqual(equity.iloc[-1]["entries_count"], 2)
        self.assertEqual(equity.iloc[-1]["entries_rejected_cash"], 1)

    def test_cash_not_mark_to_market_equity_limits_new_orders(self):
        data = self.make_data(signal_indexes=[3, 4])
        data.loc[4:, ["open", "high", "low", "close"]] = [100.0, 104.0, 99.0, 104.0]
        config = replace(self.config, initial_cash=100.0)
        trades, equity = run_backtest(data, self.spec, config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["entries_count"], 1)
        self.assertEqual(equity.iloc[-1]["entries_rejected_cash"], 1)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 0.0)
        self.assertAlmostEqual(equity.iloc[-1]["equity"], 104.0)

    def test_terminal_open_lot_is_marked_to_close_without_selling_fee(self):
        data = self.make_data(signal_indexes=[3])
        data.loc[4:, ["high", "close"]] = [104.0, 103.0]
        config = replace(self.config, fee_rate=0.001, slippage_rate=0.001)
        trades, equity = run_backtest(data, self.spec, config)
        quantity = 100.0 / 100.1
        expected_gross = quantity * (103.0 - 100.1)
        self.assertTrue(trades.empty)
        final = equity.iloc[-1]
        self.assertEqual(final["position_count"], 1)
        self.assertAlmostEqual(final["cash"], 9_899.9)
        self.assertAlmostEqual(final["unrealized_gross_pnl"], expected_gross)
        self.assertAlmostEqual(final["unrealized_pnl"], expected_gross - 0.1)
        self.assertAlmostEqual(final["equity"], 9_899.9 + quantity * 103.0)
        self.assert_equity_identity(equity, trades)

    def test_realized_and_unrealized_costs_reconcile_when_only_one_lot_closes(self):
        data = self.make_data(signal_indexes=[3, 4])
        data.loc[5, ["open", "high", "low", "close"]] = [102.0, 103.0, 101.0, 102.0]
        data.loc[6:, ["open", "high", "low", "close"]] = [100.0, 103.0, 99.0, 101.0]
        data.at[6, "low"] = 96.0
        config = replace(self.config, fee_rate=0.001, slippage_rate=0.0002)
        trades, equity = run_backtest(data, self.spec, config)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["position_id"], 2)
        self.assertEqual(equity.iloc[-1]["position_count"], 1)
        self.assertLess(trades.iloc[0]["net_pnl"], -5.0)
        self.assertAlmostEqual(trades.iloc[0]["entry_fee"], 0.1)
        self.assertAlmostEqual(trades.iloc[0]["exit_fee"], trades.iloc[0]["exit_price"] * trades.iloc[0]["quantity"] * 0.001)
        self.assert_equity_identity(equity, trades)

    def test_existing_lot_survives_sar_and_rsi_bollinger_exit_conditions(self):
        data = self.make_data(signal_indexes=[3])
        data.loc[5:, ["psar", "rsi", "bb_upper", "high"]] = [150.0, 99.0, 102.0, 104.0]
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["position_count"], 1)

    def test_existing_lot_survives_120_hours_without_time_or_terminal_exit(self):
        data = self.make_data(count=150, signal_indexes=[3])
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["position_count"], 1)
        self.assertAlmostEqual(equity.iloc[-1]["entry_notional_locked"], 100.0)

    def test_account_drawdown_above_three_percent_does_not_add_an_exit(self):
        data = self.make_data(signal_indexes=[3])
        data.loc[4, ["high", "close"]] = [104.0, 104.0]
        config = replace(self.config, initial_cash=100.0)
        trades, equity = run_backtest(data, self.spec, config)
        peak = self.row_at(equity, data, 4)["equity"]
        after_drop = self.row_at(equity, data, 5)["equity"]
        self.assertLess(after_drop / peak - 1.0, -0.03)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["position_count"], 1)

    def test_atr_and_volatility_values_cannot_disable_fixed_notional_entries(self):
        data = self.make_data(signal_indexes=[3])
        data["atr"] = np.nan
        data["volatility_scale"] = np.nan
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["entries_count"], 1)
        self.assertAlmostEqual(equity.iloc[-1]["entry_notional_locked"], 100.0)

    def test_d_only_risk_blocks_new_entries_and_never_closes_existing_lots(self):
        data = self.make_data(count=14)
        data.loc[5:7, "regime"] = "risk"
        data.loc[8:10, "regime"] = "bear"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_MACD_VOL_REGIME")
        trades, equity = run_backtest(data, spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(self.row_at(equity, data, 5)["position_count"], 2)
        self.assertEqual(self.row_at(equity, data, 6)["position_count"], 3)
        self.assertEqual(self.row_at(equity, data, 8)["position_count"], 3)
        self.assertEqual(self.row_at(equity, data, 9)["position_count"], 3)
        self.assertEqual(self.row_at(equity, data, 11)["position_count"], 5)
        self.assertEqual(self.row_at(equity, data, 12)["position_count"], 6)
        self.assertEqual(equity.iloc[-1]["position_count"], 7)
        self.assert_equity_identity(equity, trades)

    def test_all_d_strategies_can_hold_multiple_long_lots_in_bear_bull_or_choppy(self):
        for regime in ("bull", "bear", "choppy"):
            data = self.make_data(count=8)
            data["regime"] = regime
            data["entry_regime"] = data["regime"].shift(1).fillna("risk")
            for spec in (spec for spec in self.specs if spec.layer == "D"):
                with self.subTest(regime=regime, strategy=spec.strategy_id):
                    trades, equity = run_backtest(data, spec, self.config)
                    self.assertTrue(trades.empty)
                    self.assertEqual(equity.iloc[-1]["entries_count"], 4)
                    self.assertEqual(equity.iloc[-1]["position_count"], 4)
                    self.assertTrue(equity.attrs["open_positions"]["side"].eq("long").all())
                    self.assertAlmostEqual(equity.iloc[-1]["cash"], 9_600.0)
                    self.assert_equity_identity(equity, trades)

    def test_bear_to_risk_switch_preserves_lots_and_risk_to_bear_resumes_entries(self):
        data = self.make_data(count=12)
        data["regime"] = "bear"
        data.loc[5:7, "regime"] = "risk"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_MACD_VOL_REGIME")
        trades, equity = run_backtest(data, spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(self.row_at(equity, data, 5)["position_count"], 2)
        self.assertEqual(self.row_at(equity, data, 8)["position_count"], 3)
        self.assertEqual(self.row_at(equity, data, 9)["position_count"], 3)
        self.assertEqual(equity.iloc[-1]["position_count"], 5)
        self.assertTrue(equity.attrs["open_positions"]["side"].eq("long").all())
        self.assert_equity_identity(equity, trades)

    def test_start_open_uses_last_known_signal_without_any_historical_positions(self):
        data = self.make_data()
        trades, equity = run_backtest(data, self.spec, self.config, start_index=6)
        self.assertEqual(pd.Timestamp(equity.iloc[0]["timestamp"]), data.at[6, "timestamp"])
        self.assertEqual(equity.iloc[0]["position_count"], 1)
        self.assertAlmostEqual(equity.iloc[0]["cash"], 9_900.0)
        self.assertEqual(self.row_at(equity, data, 7)["position_count"], 2)
        self.assertEqual(equity.iloc[-1]["entries_count"], 6)
        open_lots = equity.attrs["open_positions"]
        self.assertTrue((pd.to_datetime(open_lots["entry_time"], utc=True) >= data.at[6, "timestamp"]).all())
        self.assert_equity_identity(equity, trades)

    def test_no_signal_has_stable_empty_trade_headers_and_zero_exposure(self):
        data = self.make_data(signal_indexes=[])
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        for column in ("strategy", "position_id", "side", "entry_time", "exit_time", "entry_price",
                       "exit_price", "quantity", "notional_at_entry", "entry_fee", "exit_fee", "net_pnl", "exit_reason"):
            self.assertIn(column, trades.columns)
        self.assertTrue(equity["position_count"].eq(0).all())
        self.assertTrue(equity["entries_count"].eq(0).all())
        self.assertEqual(len(equity.attrs["open_positions"]), 0)
        self.assert_equity_identity(equity, trades)


if __name__ == "__main__":
    unittest.main()
