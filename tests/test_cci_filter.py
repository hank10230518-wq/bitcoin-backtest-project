"""CCI is a shared causal entry gate; SAR remains a named entry component."""

from dataclasses import asdict, replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import btc_exhaustive_backtest as backtest
from qa_multi_position_outputs import independent_cci, independent_entry_states


class CCIFilterTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            backtest.DEFAULT_CONFIG, cci_period=3, cci_long_max=-100.0, cci_short_min=100.0,
            entry_trend_ema_period=0, entry_sar_confirmation=False,
            entry_rebound_confirmation=False, countertrend_direction_confirmation=False,
            risk_short_filter_enabled=False, macd_fast=1, macd_slow=2, macd_signal=1,
            rsi_period=2, bb_period=2, mfi_period=2, atr_period=2, volume_period=2,
            fee_rate=0.0, slippage_rate=0.0,
        )
        self.specs = backtest.build_strategy_specs()
        self.spec = next(spec for spec in self.specs if spec.strategy_id == "A_MACD")

    def data(self, count=12):
        frame = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0), "high": np.full(count, 101.0),
            "low": np.full(count, 99.0), "close": np.full(count, 100.0),
            "volume": np.full(count, 30.0), "volume_ma": np.full(count, 10.0),
            "volume_entry_ok": True, "regime": "choppy", "psar": 100.0,
            "cci": -150.0,
        })
        for name in backtest.INDICATORS:
            frame[f"{name}_long"] = True
            frame[f"{name}_short"] = True
        return frame

    def test_defaults_keep_original_four_indicators_and_45_specs(self):
        config = backtest.DEFAULT_CONFIG
        self.assertEqual(tuple(backtest.INDICATORS), ("MACD", "RSI", "BB", "SAR"))
        self.assertEqual(len(self.specs), 45)
        self.assertEqual(len({spec.strategy_id for spec in self.specs}), 45)
        self.assertEqual({layer: sum(spec.layer == layer for spec in self.specs) for layer in "ABCD"},
                         {"A": 4, "B": 11, "C": 15, "D": 15})
        self.assertEqual([spec.components for spec in self.specs if spec.strategy_id == "A_SAR"], [("SAR",)])
        self.assertTrue(all("CCI" not in spec.components for spec in self.specs))
        self.assertIs(config.entry_cci_filter_enabled, True)
        self.assertIs(config.entry_sar_confirmation, False)
        self.assertEqual((config.cci_period, config.cci_long_max, config.cci_short_min), (20, -50.0, 50.0))

    def test_calculation_uses_hlc3_and_each_windows_own_mean_absolute_deviation(self):
        data = self.data(count=8)
        data["high"] = [5, 12, 13, 14, 16, 11, 8, 7]
        data["low"] = [1, 6, 7, 8, 10, 5, 2, 1]
        data["close"] = [0, 9, 10, 11, 12, 8, 5, 4]
        result = backtest.calculate_cci(data, 4)
        typical = data[["high", "low", "close"]].mean(axis=1).to_numpy()
        expected = np.full(len(data), np.nan)
        for index in range(3, len(data)):
            window = typical[index - 3:index + 1]
            mean = np.mean(window)
            expected[index] = (typical[index] - mean) / (0.015 * np.mean(np.abs(window - mean)))
        np.testing.assert_allclose(result, expected, equal_nan=True, rtol=1e-12)
        self.assertEqual(result.name, "cci")
        np.testing.assert_allclose(result, independent_cci(data, 4), equal_nan=True, rtol=1e-12)

    def test_calculation_preserves_input_index_and_does_not_mutate(self):
        data = self.data(count=7)
        data.index = pd.Index([4, 7, 9, 12, 16, 20, 25], name="custom")
        original = data.copy(deep=True)
        result = backtest.calculate_cci(data, 3)
        self.assertTrue(result.index.equals(data.index))
        pd.testing.assert_frame_equal(data, original)

    def test_flat_window_zero_deviation_is_nan_and_cannot_enter(self):
        data = self.data()
        data["cci"] = backtest.calculate_cci(data, 3)
        self.assertTrue(data.cci.isna().all())
        result = backtest.apply_entry_filters(data, self.config)
        self.assertFalse(result.entry_quality_ok.any())
        self.assertFalse(result.entry_quality_short_ok.any())

    def test_missing_or_nonfinite_source_price_invalidates_affected_windows(self):
        for column in ("high", "low", "close"):
            for invalid in (np.nan, np.inf, -np.inf):
                with self.subTest(column=column, invalid=invalid):
                    data = self.data(count=9)
                    data[column] += np.arange(len(data))
                    data.at[3, column] = invalid
                    result = backtest.calculate_cci(data, 3)
                    self.assertTrue(result.iloc[3:6].isna().all())
                    self.assertTrue(np.isfinite(result.iloc[6:]).all())
            with self.subTest(missing=column), self.assertRaises(ValueError):
                backtest.calculate_cci(self.data().drop(columns=column), 3)

    def test_short_history_and_empty_frame_do_not_create_cci_signal(self):
        self.assertTrue(backtest.calculate_cci(self.data(count=2), 3).isna().all())
        self.assertTrue(backtest.calculate_cci(self.data(count=0), 3).empty)

    def test_floating_constant_windows_remain_unavailable_not_epsilon_signals(self):
        data = self.data()
        data[["high", "low", "close"]] = 1.1
        self.assertTrue(backtest.calculate_cci(data, 7).isna().all())
        self.assertTrue(independent_cci(data, 7).isna().all())

    def test_calculation_is_causal_under_prefix_and_future_mutation(self):
        data = self.data(count=40)
        for column in ("high", "low", "close"):
            data[column] += np.sin(np.arange(len(data)) / 2) * 5
        prefix = backtest.calculate_cci(data.iloc[:25], 7)
        full = backtest.calculate_cci(data, 7)
        altered = data.copy()
        altered.loc[25:, ["high", "low", "close"]] = [1_000_001, 999_999, 1_000_000]
        future = backtest.calculate_cci(altered, 7)
        pd.testing.assert_series_equal(prefix, full.iloc[:25])
        pd.testing.assert_series_equal(prefix, future.iloc[:25])

    def test_inclusive_thresholds_are_continuous_states_and_fail_closed(self):
        data = self.data(count=12)
        data["cci"] = [-101, -100, -100, -99, 0, 99, 100, 100, 101, np.nan, np.inf, -np.inf]
        result = backtest.apply_entry_filters(data, self.config)
        np.testing.assert_array_equal(result.entry_quality_ok, [1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        np.testing.assert_array_equal(result.entry_quality_short_ok, [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0])
        pd.testing.assert_frame_equal(data, self.data(count=12).assign(cci=data.cci))

    def test_thresholds_are_editable_and_long_short_symmetric(self):
        data = self.data(count=5)
        data["cci"] = [-151, -150, 0, 150, 151]
        result = backtest.apply_entry_filters(data, replace(self.config, cci_long_max=-150, cci_short_min=150))
        np.testing.assert_array_equal(result.entry_quality_ok, [1, 1, 0, 0, 0])
        np.testing.assert_array_equal(result.entry_quality_short_ok, [0, 0, 0, 1, 1])

    def test_enabled_filter_requires_prepared_cci_and_disabled_mode_does_not(self):
        data = self.data().drop(columns="cci")
        with self.assertRaisesRegex(ValueError, "cci"):
            backtest.apply_entry_filters(data, self.config)
        result = backtest.apply_entry_filters(data, replace(self.config, entry_cci_filter_enabled=False))
        self.assertTrue(result.entry_quality_ok.all())
        self.assertTrue(result.entry_quality_short_ok.all())

    def test_every_strategy_requires_shared_cci_but_cci_cannot_create_a_signal(self):
        for side, value, array_index in (("long", -101, 0), ("short", 101, 1)):
            data = self.data()
            data["cci"] = value
            accepted = backtest.apply_entry_filters(data, self.config)
            rejected = backtest.apply_entry_filters(data.assign(cci=0), self.config)
            for spec in self.specs:
                with self.subTest(side=side, strategy=spec.strategy_id):
                    self.assertTrue(backtest.build_entry_arrays(accepted, spec, self.config)[array_index].any())
                    self.assertFalse(backtest.build_entry_arrays(rejected, spec, self.config)[array_index].any())
                    for component in spec.components:
                        blocked = accepted.copy()
                        blocked[f"{component}_{side}"] = False
                        self.assertFalse(backtest.build_entry_arrays(blocked, spec, self.config)[array_index].any())

    def test_sar_only_blocks_definitions_that_name_sar_not_all_other_definitions(self):
        for side, cci, index in (("long", -150, 0), ("short", 150, 1)):
            data = self.data()
            data["cci"] = cci
            data[f"SAR_{side}"] = False
            data["psar"] = 200 if side == "long" else 1
            prepared = backtest.apply_entry_filters(data, self.config)
            for spec in self.specs:
                with self.subTest(side=side, strategy=spec.strategy_id):
                    self.assertEqual(bool(backtest.build_entry_arrays(prepared, spec, self.config)[index].any()),
                                     "SAR" not in spec.components)

    def test_existing_volume_regime_and_other_quality_gates_are_not_bypassed(self):
        data = self.data()
        prepared = backtest.apply_entry_filters(data, self.config)
        for spec in self.specs:
            for column in ("entry_quality_ok", *(["volume_entry_ok"] if spec.volume_filter else [])):
                blocked = prepared.copy()
                blocked[column] = False
                self.assertFalse(backtest.build_entry_arrays(blocked, spec, self.config)[0].any())
            if spec.regime_filter:
                blocked = prepared.copy()
                blocked["entry_regime"] = "risk"
                self.assertFalse(backtest.build_entry_arrays(blocked, spec, self.config)[0].any())

    def test_cci_change_never_closes_existing_lots_and_repeated_states_open_multiple_lots(self):
        data = self.data()
        data["cci"] = [0, 0, 0, -150, -150, 0, 0, 0, 0, 0, 0, 0]
        prepared = backtest.apply_entry_filters(data, self.config)
        trades, equity = backtest.run_backtest(prepared, self.spec, self.config)
        self.assertTrue(trades.empty)
        opened = equity.attrs["open_positions"]
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened.entry_time.tolist(), [data.at[4, "timestamp"], data.at[5, "timestamp"]])
        np.testing.assert_allclose(opened.notional_at_entry, [300, 291])
        np.testing.assert_allclose(opened.stop_price, 95)
        np.testing.assert_allclose(opened.take_profit_price, 105)

    def test_only_five_percent_brackets_exit_when_cci_stops_passing(self):
        for side, cci, high, low, reason in (
            ("long", -150, 106, 99, "fixed_take_profit"),
            ("long", -150, 101, 94, "hard_stop"),
            ("short", 150, 106, 99, "hard_stop"),
            ("short", 150, 101, 94, "fixed_take_profit"),
        ):
            with self.subTest(side=side, reason=reason):
                data = self.data()
                data["cci"] = 0
                data.at[3, "cci"] = cci
                data.at[6, "high"], data.at[6, "low"] = high, low
                prepared = backtest.apply_entry_filters(data, self.config)
                trades, equity = backtest.run_backtest(prepared, self.spec, self.config)
                self.assertEqual(len(trades), 1)
                self.assertEqual(trades.iloc[0].side, side)
                self.assertEqual(trades.iloc[0].exit_time, data.at[6, "timestamp"])
                self.assertEqual(trades.iloc[0].exit_reason, reason)
                self.assertEqual(trades.iloc[0].exit_price, 105 if high == 106 else 95)
                self.assertTrue(equity.attrs["open_positions"].empty)

    def test_prepare_data_adds_numeric_cci_without_replacing_sar_states(self):
        data = self.data(count=30)
        data[["high", "low", "close"]] += np.sin(np.arange(len(data)) / 2)[:, None] * 4
        prepared = backtest.prepare_data(data[["timestamp", "open", "high", "low", "close", "volume"]], self.config)
        np.testing.assert_allclose(prepared.cci, backtest.calculate_cci(data, 3), equal_nan=True)
        np.testing.assert_array_equal(prepared.SAR_long, prepared.close > prepared.psar)
        np.testing.assert_array_equal(prepared.SAR_short, prepared.close < prepared.psar)

    def test_cci_period_is_included_in_engine_warmup(self):
        config = replace(self.config, cci_period=7)
        prepared = backtest.apply_entry_filters(self.data(), config)
        _, equity = backtest.run_backtest(prepared, self.spec, config)
        self.assertEqual(equity.iloc[0].timestamp, prepared.at[7, "timestamp"])

    def test_disabled_cci_period_does_not_shorten_unrelated_legacy_sample(self):
        active = replace(self.config, cci_period=50)
        with self.assertRaisesRegex(ValueError, "too short"):
            backtest.run_backtest(backtest.apply_entry_filters(self.data(), active), self.spec, active)
        disabled = replace(active, entry_cci_filter_enabled=False)
        prepared = backtest.apply_entry_filters(self.data().drop(columns="cci"), disabled)
        _, equity = backtest.run_backtest(prepared, self.spec, disabled)
        self.assertEqual(equity.iloc[0].timestamp, prepared.at[3, "timestamp"])

    def test_cli_omissions_keep_editable_defaults_and_explicit_overrides_only_change_cci(self):
        with patch.object(sys, "argv", ["backtest"]):
            args = backtest.parse_args()
            configured = backtest.config_from_args(args)
        self.assertEqual(configured, backtest.DEFAULT_CONFIG)
        for name in ("entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min"):
            self.assertIsNone(getattr(args, name))
        with patch.object(sys, "argv", ["backtest", "--no-entry-cci-filter", "--cci-period", "30",
                                       "--cci-long-max", "-150", "--cci-short-min", "150"]):
            changed = backtest.config_from_args(backtest.parse_args())
        self.assertIs(changed.entry_cci_filter_enabled, False)
        self.assertEqual((changed.cci_period, changed.cci_long_max, changed.cci_short_min), (30, -150, 150))
        fields = {"entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min"}
        for name, value in asdict(backtest.DEFAULT_CONFIG).items():
            if name not in fields:
                self.assertEqual(getattr(changed, name), value, name)
        edited = replace(backtest.DEFAULT_CONFIG, entry_cci_filter_enabled=False)
        with patch.object(backtest, "DEFAULT_CONFIG", edited), patch.object(sys, "argv", ["backtest", "--entry-cci-filter"]):
            self.assertTrue(backtest.config_from_args(backtest.parse_args()).entry_cci_filter_enabled)

    def test_invalid_period_thresholds_and_switches_are_rejected(self):
        for value in (0, 1, -1, 1.5, True, False, None, "20", np.inf):
            with self.subTest(period=value), self.assertRaises(ValueError):
                backtest.validate_config(replace(self.config, cci_period=value))
            with self.subTest(calculation_period=value), self.assertRaises(ValueError):
                backtest.calculate_cci(self.data(), value)
        for field in ("cci_long_max", "cci_short_min"):
            for value in (np.nan, np.inf, -np.inf, True, False, None, "100"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    backtest.validate_config(replace(self.config, **{field: value}))
        for value in (0, 1, None, "true"):
            with self.subTest(enabled=value), self.assertRaises(ValueError):
                backtest.validate_config(replace(self.config, entry_cci_filter_enabled=value))
        for long_max, short_min in ((100, 100), (101, 100)):
            with self.subTest(thresholds=(long_max, short_min)), self.assertRaises(ValueError):
                backtest.validate_config(replace(self.config, cci_long_max=long_max, cci_short_min=short_min))

    def test_independent_audit_uses_raw_ohlc_not_saved_cci_and_legacy_missing_flag_is_off(self):
        data = self.data(count=30)
        data[["high", "low", "close"]] += np.sin(np.arange(len(data)) / 2)[:, None] * 4
        raw = data.set_index("timestamp")
        raw["cci"] = 1_000_000.0
        config = asdict(self.config)
        active = independent_entry_states(raw, config, "multi_position_long_short_v6_cci_filter")
        expected = independent_cci(raw, 3)
        np.testing.assert_array_equal(active.quality_ok, np.isfinite(expected) & (expected <= -100))
        np.testing.assert_array_equal(active.short_quality_ok, np.isfinite(expected) & (expected >= 100))
        for field in ("entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min"):
            config.pop(field)
        legacy = independent_entry_states(raw, config, "multi_position_long_short_v5_cash_fraction")
        self.assertTrue(legacy.quality_ok.all())
        self.assertTrue(legacy.short_quality_ok.all())


if __name__ == "__main__":
    unittest.main()
