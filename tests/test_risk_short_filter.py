"""Only risk-context shorts receive the new volume-and-direction filter."""

from dataclasses import asdict, replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from btc_exhaustive_backtest import (
    DEFAULT_CONFIG, INDICATORS, apply_entry_filters, build_entry_arrays,
    build_strategy_specs, config_from_args, parse_args, run_backtest, validate_config,
)


class RiskShortFilterTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            DEFAULT_CONFIG, shorts_enabled=True, risk_short_filter_enabled=True,
            entry_cci_filter_enabled=False,
            risk_short_volume_multiple=3.0, initial_cash=10_000.0, fixed_trade_notional=100.0,
            fee_rate=0.0, slippage_rate=0.0, macd_fast=1, macd_slow=2, macd_signal=1,
            rsi_period=2, bb_period=2, mfi_period=2, atr_period=2, volume_period=2,
            entry_trend_ema_period=0, entry_sar_confirmation=False, entry_rebound_confirmation=False,
        )
        self.specs = build_strategy_specs()
        self.spec = next(spec for spec in self.specs if spec.strategy_id == "A_MACD")

    def make_raw(self, count=10, context="risk", volume=30.0):
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0), "high": np.full(count, 102.0),
            "low": np.full(count, 98.0), "close": np.full(count, 100.0),
            "volume": np.full(count, volume), "volume_ma": np.full(count, 10.0),
            "volume_entry_ok": np.ones(count, dtype=bool), "regime": [context] * count,
            "psar": np.full(count, 100.0),
        })
        data.at[3, "close"] = 99.0
        for component in INDICATORS:
            data[f"{component}_long"] = np.arange(count) == 3
            data[f"{component}_short"] = np.arange(count) == 3
        return data

    def prepare(self, data, config=None):
        return apply_entry_filters(data, self.config if config is None else config)

    def test_defaults_enable_two_times_filter_without_changing_other_constraints(self):
        self.assertIs(DEFAULT_CONFIG.risk_short_filter_enabled, True)
        self.assertEqual(DEFAULT_CONFIG.risk_short_volume_multiple, 2.0)
        self.assertEqual(DEFAULT_CONFIG.initial_cash, 10_000.0)
        self.assertIsNone(DEFAULT_CONFIG.fixed_trade_notional)
        self.assertEqual(DEFAULT_CONFIG.trade_cash_fraction, 0.03)
        self.assertEqual(DEFAULT_CONFIG.max_stop_loss_pct, 0.05)
        self.assertEqual(DEFAULT_CONFIG.take_profit_pct, 0.05)

    def test_exact_three_times_volume_passes_but_just_below_does_not(self):
        for volume, expected in ((29.999999, False), (30.0, True), (30.000001, True)):
            with self.subTest(volume=volume):
                prepared = self.prepare(self.make_raw(volume=volume))
                self.assertEqual(bool(prepared.at[3, "risk_short_ok"]), expected)
                self.assertEqual(bool(build_entry_arrays(prepared, self.spec, self.config)[1][3]), expected)

    def test_direction_is_strictly_down_not_flat_or_up(self):
        for close, expected in ((99.0, True), (100.0, False), (101.0, False)):
            with self.subTest(close=close):
                data = self.make_raw()
                data.at[3, "close"] = close
                prepared = self.prepare(data)
                self.assertEqual(bool(prepared.at[3, "risk_short_ok"]), expected)
                self.assertEqual(bool(build_entry_arrays(prepared, self.spec, self.config)[1][3]), expected)

    def test_risk_direction_confirmation_cannot_be_disabled_by_countertrend_switch(self):
        config = replace(self.config, countertrend_direction_confirmation=False)
        for close in (100.0, 101.0):
            with self.subTest(close=close):
                data = self.make_raw()
                data.at[3, "close"] = close
                prepared = self.prepare(data, config)
                self.assertTrue(prepared.at[3, "countertrend_short_ok"])
                self.assertFalse(prepared.at[3, "risk_short_ok"])
                self.assertFalse(build_entry_arrays(prepared, self.spec, config)[1][3])

    def test_risk_volume_multiple_is_independent_of_countertrend_multiple(self):
        config = replace(self.config, countertrend_volume_multiple=1.0, risk_short_volume_multiple=4.0)
        data = self.make_raw(volume=30.0)
        prepared = self.prepare(data, config)
        self.assertTrue(prepared.at[3, "countertrend_short_ok"])
        self.assertFalse(prepared.at[3, "risk_short_ok"])
        data.at[3, "volume"] = 40.0
        self.assertTrue(self.prepare(data, config).at[3, "risk_short_ok"])

    def test_nan_close_previous_close_volume_or_average_cannot_pass(self):
        for row, column in ((3, "close"), (2, "close"), (3, "volume"), (3, "volume_ma")):
            with self.subTest(row=row, column=column):
                data = self.make_raw()
                data.at[row, column] = np.nan
                prepared = self.prepare(data)
                self.assertFalse(prepared.at[3, "risk_short_ok"])
                self.assertFalse(build_entry_arrays(prepared, self.spec, self.config)[1][3])

    def test_zero_or_negative_average_and_first_bar_cannot_pass(self):
        for average in (0.0, -1.0):
            with self.subTest(average=average):
                data = self.make_raw()
                data.at[3, "volume_ma"] = average
                self.assertFalse(self.prepare(data).at[3, "risk_short_ok"])
        self.assertFalse(self.prepare(self.make_raw()).at[0, "risk_short_ok"])

    def test_disabled_switch_restores_legacy_risk_shorts_without_volume_or_direction(self):
        config = replace(self.config, risk_short_filter_enabled=False)
        data = self.make_raw(volume=1.0)
        data.at[3, "close"] = 101.0
        prepared = self.prepare(data, config)
        self.assertFalse(prepared.at[3, "risk_short_ok"])
        self.assertTrue(build_entry_arrays(prepared, self.spec, config)[1][3])
        trades, equity = run_backtest(prepared, self.spec, config)
        self.assertTrue(trades.empty)
        self.assertEqual(equity.iloc[-1]["short_entries_count"], 1)

    def test_every_risk_long_condition_is_unchanged_when_filter_is_toggled(self):
        disabled = replace(self.config, risk_short_filter_enabled=False)
        data = self.make_raw(volume=1.0)
        data.at[3, "close"] = 101.0
        prepared = self.prepare(data)
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                np.testing.assert_array_equal(build_entry_arrays(prepared, spec, self.config)[0],
                                              build_entry_arrays(prepared, spec, disabled)[0])

    def test_a_b_c_risk_shorts_require_filter_and_d_still_blocks_both(self):
        for passing in (False, True):
            prepared = self.prepare(self.make_raw(volume=30.0 if passing else 1.0))
            for spec in self.specs:
                with self.subTest(passing=passing, strategy=spec.strategy_id):
                    long_condition, short_condition, _, _ = build_entry_arrays(prepared, spec, self.config)
                    self.assertEqual(bool(short_condition[3]), passing and spec.layer != "D")
                    self.assertEqual(bool(long_condition[3]), spec.layer != "D")

    def test_nonrisk_bull_bear_choppy_arrays_are_exactly_unchanged(self):
        disabled = replace(self.config, risk_short_filter_enabled=False)
        for context in ("bull", "bear", "choppy"):
            data = self.make_raw(context=context, volume=1.0)
            prepared = self.prepare(data)
            for spec in self.specs:
                with self.subTest(context=context, strategy=spec.strategy_id):
                    active = build_entry_arrays(prepared, spec, self.config)
                    legacy = build_entry_arrays(prepared, spec, disabled)
                    for actual, expected in zip(active, legacy):
                        np.testing.assert_array_equal(actual, expected)

    def test_existing_indicator_quality_and_volume_requirements_are_not_bypassed(self):
        prepared = self.prepare(self.make_raw())
        spec = next(spec for spec in self.specs if spec.strategy_id == "C_MACD_RSI_VOL")
        self.assertTrue(build_entry_arrays(prepared, spec, self.config)[1][3])
        for column in ("MACD_short", "RSI_short", "volume_entry_ok", "entry_quality_short_ok"):
            with self.subTest(blocker=column):
                blocked = prepared.copy(deep=True)
                blocked.at[3, column] = False
                self.assertFalse(build_entry_arrays(blocked, spec, self.config)[1][3])

    def test_enabled_filter_requires_prepared_column_and_disabled_does_not(self):
        prepared = self.prepare(self.make_raw()).drop(columns="risk_short_ok")
        with self.assertRaisesRegex(ValueError, "risk_short_ok"):
            build_entry_arrays(prepared, self.spec, self.config)
        disabled = replace(self.config, risk_short_filter_enabled=False)
        self.assertTrue(build_entry_arrays(prepared, self.spec, disabled)[1][3])

    def test_filter_is_causal_and_does_not_mutate_inputs(self):
        data = self.make_raw()
        original = data.copy(deep=True)
        prefix = self.prepare(data.iloc[:6])
        full = self.prepare(data)
        future = data.copy(deep=True)
        future.loc[6:, ["close", "volume", "volume_ma", "regime"]] = [1.0, 1_000_000.0, 1.0, "bull"]
        changed = self.prepare(future)
        for column in ("risk_short_ok", "entry_regime", "entry_quality_ok", "entry_quality_short_ok"):
            pd.testing.assert_series_equal(prefix[column], full[column].iloc[:6])
            pd.testing.assert_series_equal(prefix[column], changed[column].iloc[:6])
        pd.testing.assert_frame_equal(data, original)

    def test_market_context_is_prior_bar_not_current_signal_regime(self):
        data = self.make_raw(context="bear", volume=1.0)
        data.at[2, "regime"] = "risk"
        prepared = self.prepare(data)
        self.assertEqual(prepared.at[3, "entry_regime"], "risk")
        self.assertEqual(prepared.at[3, "regime"], "bear")
        self.assertFalse(build_entry_arrays(prepared, self.spec, self.config)[1][3])
        data.at[2, "regime"], data.at[3, "regime"] = "bear", "risk"
        prepared = self.prepare(data)
        self.assertEqual(prepared.at[3, "entry_regime"], "bear")
        self.assertTrue(build_entry_arrays(prepared, self.spec, self.config)[1][3])

    def test_enabled_filter_blocks_only_short_execution_and_passes_next_open(self):
        for passing in (False, True):
            with self.subTest(passing=passing):
                prepared = self.prepare(self.make_raw(volume=30.0 if passing else 1.0))
                trades, equity = run_backtest(prepared, self.spec, self.config)
                self.assertTrue(trades.empty)
                self.assertEqual(equity.iloc[-1]["long_entries_count"], 1)
                self.assertEqual(equity.iloc[-1]["short_entries_count"], int(passing))
                self.assertEqual(equity.iloc[-1]["entries_count"], 1 + int(passing))
                lots = equity.attrs["open_positions"]
                self.assertTrue(lots["entry_time"].eq(prepared.at[4, "timestamp"]).all())
                self.assertTrue(lots["entry_regime"].eq("risk").all())

    def test_invalid_boolean_or_volume_settings_fail_validation(self):
        for value in (0, 1, "True", None):
            with self.subTest(enabled=value):
                with self.assertRaises(ValueError):
                    validate_config(replace(self.config, risk_short_filter_enabled=value))
        for value in (0.0, -1.0, float("nan"), float("inf")):
            with self.subTest(multiple=value):
                with self.assertRaises(ValueError):
                    validate_config(replace(self.config, risk_short_volume_multiple=value))

    def test_cli_overrides_only_the_two_new_fields(self):
        with patch.object(sys, "argv", ["backtest", "--no-risk-short-filter", "--risk-short-volume-multiple", "4"]):
            configured = config_from_args(parse_args())
        self.assertIs(configured.risk_short_filter_enabled, False)
        self.assertEqual(configured.risk_short_volume_multiple, 4.0)
        baseline = asdict(DEFAULT_CONFIG)
        actual = asdict(configured)
        for name in baseline:
            if name not in ("risk_short_filter_enabled", "risk_short_volume_multiple"):
                self.assertEqual(actual[name], baseline[name], name)


if __name__ == "__main__":
    unittest.main()
