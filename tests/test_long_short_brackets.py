"""Symmetric fixed-bracket execution with independently collateralized shorts."""

from dataclasses import asdict, replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_exhaustive_backtest import (
    DEFAULT_CONFIG, INDICATORS, PendingAction, build_strategy_specs,
    metrics, open_position, run_backtest,
)
from qa_multi_position_outputs import audit_sample_v3


class LongShortBracketTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            DEFAULT_CONFIG, initial_cash=10_000.0, fixed_trade_notional=100.0,
            entry_cci_filter_enabled=False,
            shorts_enabled=True, fee_rate=0.0, slippage_rate=0.0,
            macd_fast=1, macd_slow=2, macd_signal=1,
            rsi_period=2, bb_period=2, mfi_period=2, atr_period=2, volume_period=2,
            entry_trend_ema_period=0, entry_sar_confirmation=False,
            entry_rebound_confirmation=False,
        )
        self.specs = build_strategy_specs()
        self.spec = next(spec for spec in self.specs if spec.strategy_id == "A_MACD")

    def make_data(self, count=12, long_indexes=(), short_indexes=(3,), regime="choppy"):
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0), "high": np.full(count, 101.0),
            "low": np.full(count, 99.0), "close": np.full(count, 100.0),
            "rsi": np.full(count, 50.0), "bb_upper": np.full(count, 150.0),
            "bb_lower": np.full(count, 50.0), "psar": np.full(count, 100.0),
            "atr": np.ones(count), "volume_entry_ok": np.ones(count, dtype=bool),
            "regime": [regime] * count, "volume_ratio": np.full(count, 4.0),
            "entry_quality_ok": np.ones(count, dtype=bool),
            "entry_quality_short_ok": np.ones(count, dtype=bool),
            "countertrend_long_ok": np.ones(count, dtype=bool),
            "countertrend_short_ok": np.ones(count, dtype=bool),
            "risk_short_ok": np.ones(count, dtype=bool),
        })
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = np.isin(np.arange(count), long_indexes)
            data[f"{indicator}_short"] = np.isin(np.arange(count), short_indexes)
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        return data

    def row_at(self, equity, data, index):
        return equity.loc[equity["timestamp"] == data.at[index, "timestamp"]].iloc[0]

    def assert_accounts(self, trades, equity, initial=None):
        initial = self.config.initial_cash if initial is None else initial
        np.testing.assert_allclose(equity["equity"], equity["cash"] + equity["position_value"], atol=1e-8, rtol=1e-11)
        np.testing.assert_allclose(equity["equity"], initial + equity["realized_pnl"] + equity["unrealized_pnl"], atol=1e-8, rtol=1e-11)
        np.testing.assert_allclose(equity["position_qty"], equity["long_position_qty"] - equity["short_position_qty"], atol=1e-10)
        np.testing.assert_allclose(equity["position_notional"], (equity["long_position_qty"] + equity["short_position_qty"]) * equity["close"], atol=1e-8)
        np.testing.assert_array_equal(equity["position_count"], equity["long_position_count"] + equity["short_position_count"])
        np.testing.assert_array_equal(equity["entries_count"], equity["long_entries_count"] + equity["short_entries_count"])
        self.assertTrue(equity["cash"].ge(-1e-9).all())
        self.assertAlmostEqual(float(trades["net_pnl"].sum()), equity.iloc[-1]["realized_pnl"])

    def assert_short_exit(self, data, reason, price):
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 1)
        trade = trades.iloc[0]
        self.assertEqual(trade["side"], "short")
        self.assertEqual(trade["exit_reason"], reason)
        self.assertAlmostEqual(trade["entry_price"], 100.0)
        self.assertAlmostEqual(trade["exit_price"], price)
        self.assertAlmostEqual(trade["quantity"], 1.0)
        self.assertAlmostEqual(trade["net_pnl"], 100.0 - price)
        self.assertEqual(equity.iloc[-1]["position_count"], 0)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 10_100.0 - price)
        self.assert_accounts(trades, equity)

    def test_short_stop_is_five_percent_above_entry(self):
        data = self.make_data()
        data.at[5, "high"] = 105.0
        self.assert_short_exit(data, "hard_stop", 105.0)

    def test_short_profit_is_five_percent_below_entry(self):
        data = self.make_data()
        data.at[5, "low"] = 95.0
        self.assert_short_exit(data, "fixed_take_profit", 95.0)

    def test_short_ambiguous_double_touch_uses_stop_first(self):
        data = self.make_data()
        data.loc[5, ["high", "low"]] = [106.0, 94.0]
        self.assert_short_exit(data, "hard_stop", 105.0)

    def test_short_upward_gap_uses_open_not_stop_threshold(self):
        data = self.make_data()
        data.loc[5, ["open", "high", "low", "close"]] = [110.0, 112.0, 109.0, 111.0]
        self.assert_short_exit(data, "hard_stop", 110.0)

    def test_short_downward_gap_profit_precedes_later_stop_touch(self):
        data = self.make_data()
        data.loc[5, ["open", "high", "low", "close"]] = [90.0, 106.0, 88.0, 100.0]
        self.assert_short_exit(data, "fixed_take_profit", 90.0)

    def test_short_can_take_profit_during_its_entry_candle(self):
        data = self.make_data()
        data.at[4, "low"] = 95.0
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["entry_time"], trades.iloc[0]["exit_time"])
        self.assertEqual(trades.iloc[0]["exit_reason"], "fixed_take_profit")
        self.assertAlmostEqual(trades.iloc[0]["net_pnl"], 5.0)
        self.assert_accounts(trades, equity)

    def test_short_entry_sells_with_slippage_and_stop_buys_with_slippage(self):
        config = replace(self.config, fee_rate=0.001, slippage_rate=0.001)
        data = self.make_data()
        data.at[5, "high"] = 105.0
        trades, equity = run_backtest(data, self.spec, config)
        self.assertEqual(len(trades), 1)
        trade = trades.iloc[0]
        self.assertAlmostEqual(trade["entry_price"], 99.9)
        self.assertAlmostEqual(trade["quantity"], 100.0 / 99.9)
        self.assertAlmostEqual(trade["exit_price"], 99.9 * 1.05 * 1.001)
        self.assertAlmostEqual(trade["entry_fee"], 0.1)
        self.assertAlmostEqual(trade["exit_fee"], trade["quantity"] * trade["exit_price"] * 0.001)
        self.assertAlmostEqual(trade["net_pnl"], trade["quantity"] * (trade["entry_price"] - trade["exit_price"]) - trade["entry_fee"] - trade["exit_fee"])
        self.assert_accounts(trades, equity)

    def test_short_lots_keep_individual_entry_prices_and_brackets(self):
        data = self.make_data(short_indexes=[3, 4])
        data.loc[5, ["open", "high", "low", "close"]] = [102.0, 103.0, 101.0, 102.0]
        data.loc[6, ["open", "high", "low", "close"]] = [100.0, 106.0, 99.0, 100.0]
        data.loc[7, ["open", "high", "low", "close"]] = [100.0, 101.0, 96.0, 100.0]
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 2)
        self.assertEqual(trades["position_id"].tolist(), [1, 2])
        self.assertEqual(trades["exit_reason"].tolist(), ["hard_stop", "fixed_take_profit"])
        self.assertAlmostEqual(trades.iloc[0]["exit_price"], 105.0)
        self.assertAlmostEqual(trades.iloc[1]["exit_price"], 96.9)
        self.assertAlmostEqual(trades.iloc[0]["net_pnl"], -5.0)
        self.assertAlmostEqual(trades.iloc[1]["net_pnl"], 5.0)
        self.assertEqual(self.row_at(equity, data, 6)["short_position_count"], 1)
        self.assert_accounts(trades, equity)

    def test_short_primitive_requires_same_full_cash_reserve_as_long(self):
        config = replace(self.config, fee_rate=0.001, slippage_rate=0.001)
        action = PendingAction("enter", "test", side="short")
        for cash, accepted in ((99.0, False), (100.0, False), (100.099, False), (100.1, True)):
            with self.subTest(cash=cash):
                lot, fee = open_position(100.0, pd.Timestamp("2026-01-01", tz="UTC"), 4, 1, action, cash, 1.0, config)
                self.assertEqual(lot is not None, accepted)
                if accepted:
                    self.assertAlmostEqual(lot.avg_entry, 99.9)
                    self.assertAlmostEqual(lot.stop_price, 99.9 * 1.05)
                    self.assertAlmostEqual(lot.qty * lot.avg_entry, 100.0)
                    self.assertAlmostEqual(fee, 0.1)
                else:
                    self.assertEqual(fee, 0.0)

    def test_short_sales_proceeds_are_not_spendable_free_cash(self):
        config = replace(self.config, initial_cash=250.0, fee_rate=0.001)
        data = self.make_data(short_indexes=range(3, 12))
        trades, equity = run_backtest(data, self.spec, config)
        last = equity.iloc[-1]
        self.assertTrue(trades.empty)
        self.assertEqual(last["short_entries_count"], 2)
        self.assertEqual(last["entries_rejected_cash"], 6)
        self.assertEqual(last["short_position_count"], 2)
        self.assertAlmostEqual(last["cash"], 49.8)
        self.assertAlmostEqual(last["short_collateral"], 200.0)
        self.assertAlmostEqual(last["position_value"], 200.0)
        self.assertAlmostEqual(last["equity"], 249.8)
        self.assert_accounts(trades, equity, initial=250.0)

    def test_persistent_short_condition_accumulates_independent_lots(self):
        data = self.make_data(short_indexes=range(3, 12))
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["short_position_count"], 8)
        self.assertEqual(equity.iloc[-1]["long_position_count"], 0)
        self.assertEqual(equity.iloc[-1]["position_side"], "short")
        self.assertAlmostEqual(equity.iloc[-1]["position_qty"], -8.0)
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 9_200.0)
        self.assert_accounts(trades, equity)

    def test_all_45_variants_can_hold_multiple_short_lots(self):
        data = self.make_data(count=8, short_indexes=range(3, 8), regime="bear")
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                trades, equity = run_backtest(data, spec, self.config)
                self.assertTrue(trades.empty)
                self.assertEqual(equity.iloc[-1]["short_position_count"], 4)
                self.assertEqual(equity.iloc[-1]["long_position_count"], 0)
                self.assert_accounts(trades, equity)

    def test_same_strategy_can_hold_long_and_short_without_netting_or_reversal(self):
        data = self.make_data(long_indexes=[3], short_indexes=[4])
        data.loc[5:, ["high", "close"]] = [104.0, 103.0]
        trades, equity = run_backtest(data, self.spec, self.config)
        last = equity.iloc[-1]
        self.assertTrue(trades.empty)
        self.assertEqual(last["position_side"], "hedged")
        self.assertEqual(last["position_count"], 2)
        self.assertEqual(last["long_position_count"], 1)
        self.assertEqual(last["short_position_count"], 1)
        self.assertAlmostEqual(last["position_qty"], 0.0)
        self.assertAlmostEqual(last["position_notional"], 206.0)
        self.assertAlmostEqual(last["position_value"], 200.0)
        self.assertAlmostEqual(last["cash"], 9_800.0)
        self.assertAlmostEqual(last["equity"], 10_000.0)
        self.assert_accounts(trades, equity)

    def test_two_direction_orders_in_one_bar_reserve_separate_collateral(self):
        data = self.make_data(long_indexes=[3], short_indexes=[3])
        trades, equity = run_backtest(data, self.spec, self.config)
        at_entry = self.row_at(equity, data, 4)
        self.assertEqual(at_entry["entries_count"], 2)
        self.assertEqual(at_entry["long_entries_count"], 1)
        self.assertEqual(at_entry["short_entries_count"], 1)
        self.assertAlmostEqual(at_entry["cash"], 9_800.0)
        self.assertAlmostEqual(at_entry["entry_notional_locked"], 200.0)
        self.assert_accounts(trades, equity)

    def test_long_order_precedes_short_if_cash_only_funds_one_same_bar_order(self):
        data = self.make_data(long_indexes=[3], short_indexes=[3])
        config = replace(self.config, initial_cash=100.1, fee_rate=0.001)
        trades, equity = run_backtest(data, self.spec, config)
        last = equity.iloc[-1]
        self.assertEqual(last["long_entries_count"], 1)
        self.assertEqual(last["short_entries_count"], 0)
        self.assertEqual(last["entries_rejected_cash"], 1)
        self.assertAlmostEqual(last["cash"], 0.0)
        self.assert_accounts(trades, equity, initial=100.1)

    def test_hedged_lots_close_independently_at_their_own_brackets(self):
        data = self.make_data(long_indexes=[3], short_indexes=[3])
        data.at[5, "high"] = 105.0
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertEqual(len(trades), 2)
        by_side = trades.set_index("side")
        self.assertEqual(by_side.at["long", "exit_reason"], "fixed_take_profit")
        self.assertEqual(by_side.at["short", "exit_reason"], "hard_stop")
        self.assertAlmostEqual(by_side.at["long", "net_pnl"], 5.0)
        self.assertAlmostEqual(by_side.at["short", "net_pnl"], -5.0)
        self.assertEqual(equity.iloc[-1]["position_side"], "flat")
        self.assert_accounts(trades, equity)

    def test_short_gap_proceeds_fund_pending_open_but_not_future_intrabar_proceeds(self):
        for gap, expected_entries, expected_rejected in ((True, 2, 0), (False, 1, 1)):
            with self.subTest(opening_gap=gap):
                data = self.make_data(short_indexes=[3, 4])
                if gap:
                    data.loc[5:, ["open", "high", "low", "close"]] = [90.0, 91.0, 89.0, 90.0]
                else:
                    data.at[5, "low"] = 95.0
                config = replace(self.config, initial_cash=100.0)
                trades, equity = run_backtest(data, self.spec, config)
                self.assertEqual(equity.iloc[-1]["entries_count"], expected_entries)
                self.assertEqual(equity.iloc[-1]["entries_rejected_cash"], expected_rejected)
                self.assertEqual(len(trades), 1)
                self.assert_accounts(trades, equity, initial=100.0)

    def test_all_old_long_short_gap_exits_release_cash_before_both_new_orders(self):
        data = self.make_data(long_indexes=[3, 4], short_indexes=[3, 4])
        data.loc[5:, ["open", "high", "low", "close"]] = [110.0, 111.0, 109.0, 110.0]
        config = replace(self.config, initial_cash=200.0)
        trades, equity = run_backtest(data, self.spec, config)
        self.assertEqual(len(trades), 2)
        self.assertEqual(equity.iloc[-1]["entries_count"], 4)
        self.assertEqual(equity.iloc[-1]["entries_rejected_cash"], 0)
        self.assertEqual(equity.iloc[-1]["position_side"], "hedged")
        self.assertAlmostEqual(equity.iloc[-1]["cash"], 0.0)
        self.assertAlmostEqual(equity.iloc[-1]["equity"], 200.0)
        self.assert_accounts(trades, equity, initial=200.0)

    def test_short_mark_to_market_survives_terminal_without_hypothetical_exit_cost(self):
        data = self.make_data()
        data.loc[4:, ["high", "close"]] = [104.0, 103.0]
        config = replace(self.config, fee_rate=0.001, slippage_rate=0.001)
        trades, equity = run_backtest(data, self.spec, config)
        qty = 100.0 / 99.9
        gross = qty * (99.9 - 103.0)
        self.assertTrue(trades.empty)
        last = equity.iloc[-1]
        self.assertAlmostEqual(last["cash"], 9_899.9)
        self.assertAlmostEqual(last["position_value"], 100.0 + gross)
        self.assertAlmostEqual(last["unrealized_pnl"], gross - 0.1)
        self.assertEqual(last["short_position_count"], 1)
        self.assert_accounts(trades, equity)

    def test_short_position_is_not_closed_by_regime_sar_rsi_time_or_terminal(self):
        data = self.make_data(count=150)
        data.loc[5:, ["psar", "rsi", "bb_lower"]] = [10.0, 1.0, 102.0]
        data.loc[5:, "regime"] = "risk"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        trades, equity = run_backtest(data, self.spec, self.config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["short_position_count"], 1)
        self.assert_accounts(trades, equity)

    def test_future_candles_cannot_change_already_recorded_long_short_equity(self):
        data = self.make_data(long_indexes=[3, 5], short_indexes=[4, 6])
        prefix = data.iloc[:9].copy()
        _, prefix_equity = run_backtest(prefix, self.spec, self.config)
        changed = data.copy(deep=True)
        changed.loc[9:, ["open", "high", "low", "close"]] = [110.0, 120.0, 90.0, 115.0]
        _, full_equity = run_backtest(changed, self.spec, self.config)
        actual_prefix = full_equity.loc[full_equity["timestamp"] <= data.at[8, "timestamp"]].reset_index(drop=True)
        pd.testing.assert_frame_equal(prefix_equity.reset_index(drop=True), actual_prefix)

    def test_long_and_short_zero_cost_pnl_are_mirrored(self):
        for high, low, open_price in ((106.0, 99.0, 100.0), (101.0, 94.0, 100.0),
                                      (106.0, 94.0, 100.0), (112.0, 109.0, 110.0),
                                      (92.0, 88.0, 90.0)):
            with self.subTest(high=high, low=low, opening=open_price):
                long_data = self.make_data(long_indexes=[3], short_indexes=[])
                long_data.loc[5, ["open", "high", "low", "close"]] = [open_price, high, low, open_price]
                short_data = self.make_data()
                short_data.loc[5, ["open", "high", "low", "close"]] = [200.0 - open_price, 200.0 - low, 200.0 - high, 200.0 - open_price]
                long_trades, _ = run_backtest(long_data, self.spec, self.config)
                short_trades, _ = run_backtest(short_data, self.spec, self.config)
                self.assertEqual(len(long_trades), 1)
                self.assertEqual(len(short_trades), 1)
                self.assertEqual(long_trades.iloc[0]["exit_reason"], short_trades.iloc[0]["exit_reason"])
                self.assertAlmostEqual(long_trades.iloc[0]["net_pnl"], short_trades.iloc[0]["net_pnl"])

    def test_entry_context_records_countertrend_without_forcing_reversal(self):
        for side, context, countertrend in (("long", "bear", True), ("short", "bull", True),
                                            ("long", "bull", False), ("short", "bear", False),
                                            ("short", "choppy", False)):
            with self.subTest(side=side, context=context):
                data = self.make_data(long_indexes=[3] if side == "long" else [],
                                      short_indexes=[3] if side == "short" else [], regime=context)
                trades, equity = run_backtest(data, self.spec, self.config)
                self.assertTrue(trades.empty)
                lot = equity.attrs["open_positions"].iloc[0]
                self.assertEqual(lot["side"], side)
                self.assertEqual(lot["entry_regime"], context)
                self.assertEqual(bool(lot["is_countertrend"]), countertrend)
                self.assert_accounts(trades, equity)

    def test_independent_v3_csv_audit_reconstructs_closed_and_open_hedged_lots(self):
        data = self.make_data(long_indexes=[3, 5], short_indexes=[4, 6])
        data.at[5, "high"] = 105.0
        trades, equity = run_backtest(data, self.spec, self.config)
        stats = metrics(trades, equity, self.config.initial_cash)
        self.assertEqual(len(trades), 2)
        self.assertEqual(equity.iloc[-1]["position_side"], "hedged")
        states = data.set_index("timestamp")[["regime", "entry_regime"]].copy()
        states["quality_ok"], states["short_quality_ok"] = True, True
        states["counter_long_ok"], states["counter_short_ok"] = True, True
        states["risk_short_ok"] = True
        states["volume_ok"] = True
        for component in INDICATORS:
            states[component] = data[f"{component}_long"].to_numpy()
            states[f"{component}_short"] = data[f"{component}_short"].to_numpy()
        metadata = {"config": asdict(self.config), "trading_start": data.at[3, "timestamp"],
                    "out_of_sample_start": data.at[3, "timestamp"],
                    "trading_end": data.iloc[-1]["timestamp"],
                    "trading_end_exclusive": data.iloc[-1]["timestamp"] + pd.Timedelta(hours=1),
                    "results": {self.spec.strategy_id: {"full": stats}}}
        row = {"strategy": self.spec.strategy_id, "sample": "full", "components": "MACD",
               "volume_filter": False, "regime_filter": False, **stats}
        with TemporaryDirectory(prefix="long_short_qa_") as temporary:
            directory = Path(temporary)
            trades.to_csv(directory / f"trades_{self.spec.strategy_id}.csv", index=False)
            equity.to_csv(directory / f"equity_{self.spec.strategy_id}.csv", index=False)
            equity.attrs["open_positions"].to_csv(directory / f"open_positions_{self.spec.strategy_id}.csv", index=False)
            report = audit_sample_v3(directory, row, metadata, data.set_index("timestamp"), states,
                                     ("bull", "bear", "choppy"))
        self.assertEqual(report["entries"], 4)
        self.assertEqual(report["closed_lots"], 2)
        self.assertEqual(report["open_lots"], 2)


if __name__ == "__main__":
    unittest.main()
