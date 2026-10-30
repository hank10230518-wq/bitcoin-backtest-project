"""Available-cash sizing; synthetic fixtures never download or write reports."""

from dataclasses import asdict, replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import btc_exhaustive_backtest as backtest
import test_long_short_brackets as bracket_fixtures
from qa_multi_position_outputs import (
    audit_sample_v3, independent_cash_sizing_replay, independent_first_bracket_touch,
    independent_direction_rows,
)
from backtest_diagnostics import build_direction_diagnostics


class CashFractionSizingTests(unittest.TestCase):
    def setUp(self):
        fixture = bracket_fixtures.LongShortBracketTests()
        fixture.setUp()
        self.make_data = fixture.make_data
        self.spec = fixture.spec
        self.specs = fixture.specs
        self.config = replace(fixture.config, fixed_trade_notional=None,
                              trade_cash_fraction=0.03, fee_rate=0.001)

    def open(self, cash=10_000.0, side="long", raw_price=100.0, **overrides):
        return backtest.open_position(
            raw_price, pd.Timestamp("2026-01-01", tz="UTC"), 4, 1,
            backtest.PendingAction("enter", "eligible_close", side=side),
            cash, 1.0, replace(self.config, **overrides),
        )

    def lots(self, trades, equity):
        frames = [frame for frame in (trades, equity.attrs["open_positions"]) if not frame.empty]
        return pd.concat(frames, ignore_index=True).sort_values("position_id")

    def run_case(self, long_indexes=(3, 4), short_indexes=(), **overrides):
        data = self.make_data(long_indexes=long_indexes, short_indexes=short_indexes)
        config = replace(self.config, **overrides)
        trades, equity = backtest.run_backtest(data, self.spec, config)
        return data, trades, equity, self.lots(trades, equity)

    def test_default_is_three_percent_of_available_cash_not_fixed_dollars(self):
        self.assertIsNone(backtest.DEFAULT_CONFIG.fixed_trade_notional)
        self.assertEqual(backtest.DEFAULT_CONFIG.trade_cash_fraction, 0.03)
        backtest.validate_config(backtest.DEFAULT_CONFIG)

    def test_first_and_second_orders_recalculate_cash_and_charge_fee_separately(self):
        _, trades, equity, lots = self.run_case()
        self.assertTrue(trades.empty)
        np.testing.assert_allclose(lots["notional_at_entry"], [300.0, 290.991])
        np.testing.assert_allclose(lots["entry_fee"], [0.3, 0.290991])
        self.assertAlmostEqual(equity.loc[equity.entries_count.eq(1), "cash"].iloc[0], 9699.7)
        self.assertAlmostEqual(equity.iloc[-1].cash, 9408.418009)

    def test_long_and_short_reserve_the_same_principal_and_fee(self):
        for side in ("long", "short"):
            with self.subTest(side=side):
                position, fee = self.open(side=side, slippage_rate=0.0002)
                self.assertAlmostEqual(position.qty * position.avg_entry, 300.0)
                self.assertAlmostEqual(fee, 0.3)
                self.assertAlmostEqual(position.stop_price / position.avg_entry,
                                       0.95 if side == "long" else 1.05)

    def test_same_bar_both_sides_use_cash_after_the_previous_order(self):
        _, trades, equity, lots = self.run_case(long_indexes=(3,), short_indexes=(3,))
        self.assertTrue(trades.empty)
        self.assertEqual(lots.side.tolist(), ["long", "short"])
        np.testing.assert_allclose(lots.notional_at_entry, [300, 290.991])
        self.assertEqual(equity.iloc[-1].position_side, "hedged")
        self.assertEqual(equity.iloc[-1].position_count, 2)

    def test_existing_long_and_short_lots_do_not_block_further_entries(self):
        _, _, equity, lots = self.run_case(long_indexes=(3, 4), short_indexes=(3, 4))
        self.assertEqual(len(lots), 4)
        self.assertEqual(equity.iloc[-1].long_position_count, 2)
        self.assertEqual(equity.iloc[-1].short_position_count, 2)
        expected_cash = 10_000.0
        for lot in lots.itertuples():
            self.assertAlmostEqual(lot.notional_at_entry, expected_cash * 0.03)
            expected_cash -= lot.notional_at_entry * 1.001
        self.assertAlmostEqual(equity.iloc[-1].cash, expected_cash)

    def test_sizing_uses_free_cash_not_equity_or_unrealized_profits(self):
        data = self.make_data(long_indexes=(3, 4), short_indexes=())
        data.loc[4:, "close"] = 104.0
        data.loc[4:, "high"] = 104.0
        trades, equity = backtest.run_backtest(data, self.spec, self.config)
        lots = self.lots(trades, equity)
        self.assertAlmostEqual(lots.iloc[1].notional_at_entry, 9699.7 * 0.03)
        entry_snapshot = equity.loc[equity.entries_count.eq(1)].iloc[0]
        self.assertGreater(entry_snapshot.equity, entry_snapshot.cash)
        self.assertNotAlmostEqual(lots.iloc[1].notional_at_entry, entry_snapshot.equity * 0.03)

    def test_gap_settlement_is_available_before_sizing_next_entry(self):
        data = self.make_data(long_indexes=(3, 4), short_indexes=())
        data.loc[5:, ["open", "high", "low", "close"]] = [110, 111, 109, 110]
        trades, equity = backtest.run_backtest(data, self.spec, self.config)
        lots = self.lots(trades, equity)
        cash_before_second = 9699.7 + 300 + 30 - 0.33
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(lots.iloc[1].notional_at_entry, cash_before_second * 0.03)

    def test_future_intrabar_settlement_is_not_available_to_opening_order(self):
        data = self.make_data(long_indexes=(3, 4), short_indexes=())
        data.loc[5, ["open", "high", "low", "close"]] = [102, 105, 101, 102]
        trades, equity = backtest.run_backtest(data, self.spec, self.config)
        lots = self.lots(trades, equity)
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(lots.iloc[1].notional_at_entry, 9699.7 * 0.03)
        self.assertEqual(trades.iloc[0].exit_reason, "fixed_take_profit")

    def test_fixed_notional_compatibility_and_affordability_are_preserved(self):
        _, _, equity, lots = self.run_case(fixed_trade_notional=100.0)
        np.testing.assert_allclose(lots.notional_at_entry, 100.0)
        self.assertAlmostEqual(equity.iloc[-1].cash, 9799.8)
        for cash, accepted in ((100.0, False), (100.099, False), (100.1, True)):
            position, _ = self.open(cash=cash, fixed_trade_notional=100.0)
            self.assertEqual(position is not None, accepted)

    def test_zero_cash_does_not_create_zero_quantity_lot(self):
        for side in ("long", "short"):
            position, fee = self.open(cash=0.0, side=side)
            self.assertIsNone(position)
            self.assertEqual(fee, 0.0)

    def test_finite_tiny_orders_are_not_subject_to_an_arbitrary_dollar_floor(self):
        for side in ("long", "short"):
            for cash, price in ((1e-10, 100.0), (1e-20, 100_000.0)):
                with self.subTest(side=side, cash=cash, price=price):
                    position, fee = self.open(cash=cash, side=side, raw_price=price)
                    self.assertIsNotNone(position)
                    self.assertGreater(position.qty, 0.0)
                    self.assertAlmostEqual(position.qty * position.avg_entry / cash, 0.03)
                    self.assertAlmostEqual(fee / cash, 0.00003)

    def test_underflow_or_unrepresentable_quantity_does_not_create_lot(self):
        for cash, price in ((np.nextafter(0.0, 1.0), 100.0), (1e-300, 1e300)):
            position, fee = self.open(cash=cash, raw_price=price)
            self.assertIsNone(position)
            self.assertEqual(fee, 0.0)

    def test_tiny_lots_can_close_fully_on_their_brackets(self):
        for side in ("long", "short"):
            data = self.make_data(long_indexes=(3,) if side == "long" else (),
                                  short_indexes=(3,) if side == "short" else ())
            data.loc[:, ["open", "high", "low", "close"]] *= 1000
            data.at[5, "high" if side == "long" else "low"] = 106_000 if side == "long" else 94_000
            config = replace(self.config, initial_cash=1e-10)
            trades, equity = backtest.run_backtest(data, self.spec, config)
            self.assertEqual(len(trades), 1)
            self.assertEqual(equity.iloc[-1].position_count, 0)
            self.assertTrue(equity.attrs["open_positions"].empty)
            self.assertGreater(trades.iloc[0].quantity, 0)
            self.assertGreater(trades.iloc[0].net_pnl, 0)
            self.assertTrue(np.isclose(equity.iloc[-1].equity / 1e-10,
                                       1 + trades.net_pnl.sum() / 1e-10, rtol=1e-12))

    def test_fraction_limits_finite_values_and_fee_affordability(self):
        for fraction in (0.0, -0.01, 1.01, True, None, float("nan"), float("inf")):
            with self.subTest(fraction=fraction), self.assertRaises(ValueError):
                backtest.validate_config(replace(self.config, trade_cash_fraction=fraction))
        backtest.validate_config(replace(self.config, trade_cash_fraction=1.0, fee_rate=0.0))
        position, _ = self.open(trade_cash_fraction=1.0, fee_rate=0.0)
        self.assertIsNotNone(position)
        # A valid fraction can still be unaffordable when fee is charged on top.
        position, fee = self.open(trade_cash_fraction=1.0)
        self.assertIsNone(position)
        self.assertEqual(fee, 0.0)

    def test_positive_fraction_and_fixed_notional_are_independently_validated(self):
        for notional in (0.0, -1.0, True, float("nan"), float("inf")):
            with self.subTest(notional=notional), self.assertRaises(ValueError):
                backtest.validate_config(replace(self.config, fixed_trade_notional=notional))

    def test_sizing_change_cannot_change_signal_arrays_or_bracket_prices(self):
        data = self.make_data(long_indexes=(3, 4), short_indexes=(6, 7))
        fixed = replace(self.config, fixed_trade_notional=100.0)
        for spec in self.specs:
            for dynamic_array, fixed_array in zip(backtest.build_entry_arrays(data, spec, self.config),
                                                  backtest.build_entry_arrays(data, spec, fixed)):
                np.testing.assert_array_equal(dynamic_array, fixed_array)
        dynamic_trades, dynamic_equity = backtest.run_backtest(data, self.spec, self.config)
        fixed_trades, fixed_equity = backtest.run_backtest(data, self.spec, fixed)
        dynamic, fixed_lots = self.lots(dynamic_trades, dynamic_equity), self.lots(fixed_trades, fixed_equity)
        self.assertEqual(dynamic.side.tolist(), fixed_lots.side.tolist())
        self.assertEqual(dynamic.entry_time.tolist(), fixed_lots.entry_time.tolist())
        for column in ("entry_price", "stop_price", "take_profit_price"):
            np.testing.assert_allclose(dynamic[column], fixed_lots[column])

    def test_actual_locked_principal_not_count_times_fixed_amount(self):
        _, _, equity, lots = self.run_case(long_indexes=(3,), short_indexes=(3, 4))
        last = equity.iloc[-1]
        expected_long = lots.loc[lots.side.eq("long"), "notional_at_entry"].sum()
        expected_short = lots.loc[lots.side.eq("short"), "notional_at_entry"].sum()
        self.assertAlmostEqual(last.long_entry_notional_locked, expected_long)
        self.assertAlmostEqual(last.short_collateral, expected_short)
        self.assertAlmostEqual(last.entry_notional_locked, expected_long + expected_short)
        self.assertNotAlmostEqual(last.entry_notional_locked, last.position_count * 100)


class CashFractionCliTests(unittest.TestCase):
    def args(self, *flags):
        with patch.object(sys, "argv", ["backtest", *flags]):
            return backtest.parse_args()

    def test_omitted_flags_preserve_editable_sizing_defaults(self):
        edited = replace(backtest.DEFAULT_CONFIG, fixed_trade_notional=None, trade_cash_fraction=0.07)
        with patch.object(backtest, "DEFAULT_CONFIG", edited):
            self.assertEqual(backtest.config_from_args(self.args()), edited)

    def test_fraction_cli_overrides_fixed_source_mode(self):
        edited = replace(backtest.DEFAULT_CONFIG, fixed_trade_notional=100.0)
        with patch.object(backtest, "DEFAULT_CONFIG", edited):
            config = backtest.config_from_args(self.args("--trade-cash-fraction", "0.05"))
        self.assertIsNone(config.fixed_trade_notional)
        self.assertEqual(config.trade_cash_fraction, 0.05)

    def test_fixed_notional_cli_overrides_fraction_mode(self):
        config = backtest.config_from_args(self.args("--trade-notional", "150"))
        self.assertEqual(config.fixed_trade_notional, 150)

    def test_sizing_flags_are_mutually_exclusive(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            self.args("--trade-cash-fraction", "0.03", "--trade-notional", "100")

    def test_fraction_cli_cannot_modify_other_strategy_parameters(self):
        config = backtest.config_from_args(self.args("--trade-cash-fraction", "0.05"))
        for name, value in asdict(backtest.DEFAULT_CONFIG).items():
            if name not in ("fixed_trade_notional", "trade_cash_fraction"):
                self.assertEqual(getattr(config, name), value, name)


class CashFractionAuditTests(unittest.TestCase):
    def setUp(self):
        fixture = bracket_fixtures.LongShortBracketTests()
        fixture.setUp()
        self.spec = fixture.spec
        self.config = replace(fixture.config, fixed_trade_notional=None,
                              trade_cash_fraction=0.03, fee_rate=0.001)
        self.data = fixture.make_data(long_indexes=(3, 5), short_indexes=(4, 6))
        self.data.at[5, "high"] = 106.0
        self.trades, self.equity = backtest.run_backtest(self.data, self.spec, self.config)
        self.raw = self.data.set_index("timestamp")
        self.lots = pd.concat([self.trades, self.equity.attrs["open_positions"]], ignore_index=True)
        self.due = {side: self.raw[f"MACD_{side}"].shift(1, fill_value=False) for side in ("long", "short")}
        self.timestamps = pd.DatetimeIndex(self.equity.timestamp)

    def test_independent_replay_rejects_wrong_sizing_even_if_entry_signal_is_valid(self):
        changed = self.lots.copy()
        changed.loc[changed.position_id.eq(1), "notional_at_entry"] *= 1.01
        with self.assertRaisesRegex(AssertionError, "pre-order cash sizing"):
            independent_cash_sizing_replay(changed, self.trades, self.equity, self.raw,
                                           self.due, asdict(self.config), "tampered")

    def test_independent_replay_rejects_unavailable_future_proceeds(self):
        changed = self.lots.copy()
        # Position 2 opens on the same candle that position 1 later takes profit.
        # Incorrectly adding those future proceeds changes its opening notional.
        changed.loc[changed.position_id.eq(2), "notional_at_entry"] += 9.45
        with self.assertRaisesRegex(AssertionError, "pre-order cash sizing"):
            independent_cash_sizing_replay(changed, self.trades, self.equity, self.raw,
                                           self.due, asdict(self.config), "lookahead")

    def test_independent_bracket_replay_rejects_delayed_exit(self):
        changed = self.trades.copy()
        changed.loc[changed.position_id.eq(1), "exit_time"] = self.data.at[6, "timestamp"]
        with self.assertRaisesRegex(AssertionError, "first bracket touch"):
            independent_first_bracket_touch(self.lots, changed, self.raw,
                                            self.timestamps, asdict(self.config), "delayed")

    def test_independent_direction_report_rejects_count_times_fixed_notional(self):
        saved = build_direction_diagnostics(self.trades, self.equity, strategy_id=self.spec.strategy_id,
                                             sample="full", fixed_trade_notional=None)
        locked = {"long": self.equity.long_entry_notional_locked.to_numpy(),
                  "short": self.equity.short_collateral.to_numpy()}
        independent_direction_rows(saved, self.trades, self.equity.attrs["open_positions"],
                                   self.equity, locked, "correct")
        saved.loc[saved.side.eq("long"), "mean_locked_principal"] = self.equity.long_position_count.mean() * 100
        with self.assertRaisesRegex(AssertionError, "mean_locked_principal"):
            independent_direction_rows(saved, self.trades, self.equity.attrs["open_positions"],
                                       self.equity, locked, "wrong_fixed_amount")

    def test_v5_saved_csv_full_audit_reconciles_dynamic_closed_and_open_lots(self):
        stats = backtest.metrics(self.trades, self.equity, self.config.initial_cash)
        states = self.raw[["regime", "entry_regime"]].copy()
        for name in ("quality_ok", "short_quality_ok", "counter_long_ok", "counter_short_ok", "risk_short_ok", "volume_ok"):
            states[name] = True
        for component in backtest.INDICATORS:
            states[component] = self.raw[f"{component}_long"]
            states[f"{component}_short"] = self.raw[f"{component}_short"]
        metadata = {
            "engine_version": "multi_position_long_short_v5_cash_fraction",
            "config": asdict(self.config), "trading_start": self.data.at[3, "timestamp"],
            "out_of_sample_start": self.data.at[3, "timestamp"],
            "trading_end": self.data.iloc[-1].timestamp,
            "trading_end_exclusive": self.data.iloc[-1].timestamp + pd.Timedelta(hours=1),
            "results": {self.spec.strategy_id: {"full": stats}},
        }
        row = {"strategy": self.spec.strategy_id, "sample": "full", "components": "MACD",
               "volume_filter": False, "regime_filter": False, **stats}
        with TemporaryDirectory(prefix="cash_fraction_csv_qa_") as temporary:
            directory = Path(temporary)
            self.trades.to_csv(directory / f"trades_{self.spec.strategy_id}.csv", index=False)
            self.equity.to_csv(directory / f"equity_{self.spec.strategy_id}.csv", index=False)
            self.equity.attrs["open_positions"].to_csv(directory / f"open_positions_{self.spec.strategy_id}.csv", index=False)
            result = audit_sample_v3(directory, row, metadata, self.raw, states, ("bull", "bear", "choppy"))
        self.assertEqual(result["entries"], 4)
        self.assertEqual(result["closed_lots"], 2)
        self.assertEqual(result["open_lots"], 2)


if __name__ == "__main__":
    unittest.main()
