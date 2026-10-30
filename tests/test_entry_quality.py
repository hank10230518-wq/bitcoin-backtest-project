"""Symmetric causal entries with prior-regime countertrend confirmation.

Run with: python -m unittest discover -s tests -p test_entry_quality.py -v
"""

from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_exhaustive_backtest import (
    DEFAULT_CONFIG,
    INDICATORS,
    apply_entry_filters,
    build_entry_arrays,
    build_strategy_specs,
    config_from_args,
    parse_args,
    prepare_data,
    run_backtest,
    validate_config,
)


class EntryQualityTests(unittest.TestCase):
    def setUp(self):
        # Explicitly disable filters: the production defaults may later be
        # selected by a training-only comparison, not by these unit tests.
        self.disabled = replace(
            DEFAULT_CONFIG,
            entry_cci_filter_enabled=False,
            rsi_entry_oversold=30.0,
            rsi_entry_overbought=70.0,
            bb_std=1.5,
            entry_volume_multiple=2.0,
            countertrend_volume_multiple=3.0,
            risk_short_volume_multiple=3.0,
            entry_trend_ema_period=0,
            entry_sar_confirmation=False,
            entry_rebound_confirmation=False,
            shorts_enabled=False,
            countertrend_direction_confirmation=False,
            initial_cash=10_000.0,
            fixed_trade_notional=100.0,
            max_stop_loss_pct=0.05,
            take_profit_pct=0.05,
            macd_fast=1,
            macd_slow=2,
            macd_signal=1,
            rsi_period=2,
            bb_period=2,
            mfi_period=2,
            atr_period=2,
            volume_period=2,
        )
        self.specs = build_strategy_specs()
        self.rsi_spec = next(spec for spec in self.specs if spec.strategy_id == "A_RSI")

    def make_data(self, count=20, prepared=True):
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": np.full(count, 100.0),
            "high": np.full(count, 101.0),
            "low": np.full(count, 99.0),
            "close": np.full(count, 100.0),
            "rsi": np.full(count, 25.0),
            "bb_upper": np.full(count, 200.0),
            "bb_lower": np.full(count, 110.0),
            "psar": np.full(count, 50.0),
            "atr": np.ones(count),
            "volatility_scale": np.ones(count),
            "volume": np.full(count, 30.0),
            "volume_ma": np.full(count, 10.0),
            "volume_entry_ok": np.ones(count, dtype=bool),
            "regime": ["bull"] * count,
        })
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = np.arange(count) >= 3
            # Existing filter-only tests isolate long entries. Dedicated tests
            # below enable symmetric short states and the countertrend policy.
            data[f"{indicator}_short"] = False
        return apply_entry_filters(data, self.disabled) if prepared else data

    def test_disabled_quality_filters_preserve_prepared_entry_arrays(self):
        data = self.make_data()
        data.loc[5:7, "volume_entry_ok"] = False
        data.loc[8:10, "regime"] = "bear"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        filtered = apply_entry_filters(data, self.disabled)
        self.assertTrue(filtered["entry_quality_ok"].all())
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                legacy_arrays = build_entry_arrays(data, spec)
                filtered_arrays = build_entry_arrays(filtered, spec)
                for legacy, actual in zip(legacy_arrays, filtered_arrays):
                    np.testing.assert_array_equal(legacy, actual)
                legacy_trades, legacy_equity = run_backtest(data, spec, self.disabled)
                filtered_trades, filtered_equity = run_backtest(filtered, spec, self.disabled)
                pd.testing.assert_frame_equal(legacy_trades, filtered_trades)
                pd.testing.assert_frame_equal(legacy_equity, filtered_equity)

    def test_filters_return_copy_without_mutating_input(self):
        data = self.make_data(prepared=False)
        original = data.copy(deep=True)
        result = apply_entry_filters(data, replace(self.disabled, entry_sar_confirmation=True))
        self.assertIsNot(result, data)
        self.assertNotIn("entry_quality_ok", data.columns)
        pd.testing.assert_frame_equal(data, original)

    def test_oversold_long_is_blocked_when_price_is_below_sar(self):
        data = self.make_data()
        data["psar"] = 101.0
        self.assertTrue(data["RSI_long"].iloc[3])
        legacy_condition, _, legacy_edge, _ = build_entry_arrays(data, self.rsi_spec)
        self.assertTrue(legacy_condition[3])
        self.assertTrue(legacy_edge[3])
        config = replace(self.disabled, entry_sar_confirmation=True)
        filtered = apply_entry_filters(data, config)
        long_condition, short_condition, long_edge, short_edge = build_entry_arrays(filtered, self.rsi_spec)
        self.assertFalse(long_condition.any())
        self.assertFalse(long_edge.any())
        self.assertFalse(short_condition.any())
        self.assertFalse(short_edge.any())
        trades, _ = run_backtest(filtered, self.rsi_spec, config)
        self.assertTrue(trades.empty)

    def test_all_45_definitions_and_existing_layer_filters_remain(self):
        self.assertEqual(len(self.specs), 45)
        self.assertEqual(len({spec.strategy_id for spec in self.specs}), 45)
        self.assertEqual({layer: sum(spec.layer == layer for spec in self.specs) for layer in "ABCD"},
                         {"A": 4, "B": 11, "C": 15, "D": 15})
        data = self.make_data(count=10)
        data["entry_quality_ok"] = [False, True, False, True, False, True, True, False, True, True]
        data.loc[5, "volume_entry_ok"] = False
        data.loc[8, "regime"] = "risk"
        data["entry_regime"] = data["regime"].shift(1).fillna("risk")
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                expected = data["entry_quality_ok"].to_numpy(dtype=bool).copy()
                for indicator in spec.components:
                    expected &= data[f"{indicator}_long"].to_numpy(dtype=bool)
                if spec.volume_filter:
                    expected &= data["volume_entry_ok"].to_numpy(dtype=bool)
                if spec.regime_filter:
                    expected &= data["entry_regime"].isin(("bull", "bear", "choppy")).to_numpy()
                condition, short, edges, short_edges = build_entry_arrays(data, spec)
                np.testing.assert_array_equal(condition, expected)
                np.testing.assert_array_equal(edges, expected & np.r_[True, ~expected[:-1]])
                self.assertFalse(short.any())
                self.assertFalse(short_edges.any())

    def test_all_d_combinations_allow_confirmed_previous_bear_bull_choppy_not_risk(self):
        data = self.make_data(count=8)
        data["regime"] = ["bull", "bear", "choppy", "bull", "bear", "choppy", "risk", "bear"]
        data["entry_regime"] = data["regime"]
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = True
        for spec in (spec for spec in self.specs if spec.layer == "D"):
            with self.subTest(strategy=spec.strategy_id):
                condition, shorts, _, short_edges = build_entry_arrays(data, spec)
                np.testing.assert_array_equal(condition, [True, True, True, True, True, True, False, True])
                self.assertFalse(shorts.any())
                self.assertFalse(short_edges.any())

    def test_bear_market_never_bypasses_d_indicator_volume_or_quality_requirements(self):
        data = self.make_data(count=8)
        data["regime"] = "bear"
        data["entry_regime"] = "bear"
        data["entry_quality_ok"] = True
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = True
        for spec in (spec for spec in self.specs if spec.layer == "D"):
            self.assertTrue(build_entry_arrays(data, spec)[0].all())
            for required in (*[f"{component}_long" for component in spec.components],
                             "volume_entry_ok", "entry_quality_ok"):
                with self.subTest(strategy=spec.strategy_id, blocked_by=required):
                    blocked = data.copy(deep=True)
                    blocked[required] = False
                    self.assertFalse(build_entry_arrays(blocked, spec)[0].any())
                    trades, equity = run_backtest(blocked, spec, self.disabled)
                    self.assertTrue(trades.empty)
                    self.assertTrue(equity["entries_count"].eq(0).all())
                    self.assertTrue(equity["cash"].eq(self.disabled.initial_cash).all())

    def test_bear_entry_still_requires_enabled_common_sar_confirmation(self):
        data = self.make_data(count=8)
        data["regime"] = "bear"
        data["psar"] = 101.0
        config = replace(self.disabled, entry_sar_confirmation=True)
        prepared = apply_entry_filters(data, config)
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_RSI_VOL_REGIME")
        self.assertTrue(data["RSI_long"].iloc[3])
        self.assertTrue(data["volume_entry_ok"].all())
        self.assertFalse(prepared["entry_quality_ok"].any())
        trades, equity = run_backtest(prepared, spec, config)
        self.assertTrue(trades.empty)
        self.assertTrue(equity["entries_count"].eq(0).all())

    def test_a_b_c_have_no_hard_regime_gate_when_countertrend_is_confirmed(self):
        data = self.make_data(count=8)
        data["regime"] = ["bull", "bear", "choppy", "risk", "bear", "risk", "bull", "choppy"]
        data["entry_regime"] = data["regime"]
        for spec in (spec for spec in self.specs if spec.layer != "D"):
            with self.subTest(strategy=spec.strategy_id):
                expected = np.ones(len(data), dtype=bool)
                for component in spec.components:
                    expected &= data[f"{component}_long"].to_numpy(dtype=bool)
                if spec.volume_filter:
                    expected &= data["volume_entry_ok"].to_numpy(dtype=bool)
                np.testing.assert_array_equal(build_entry_arrays(data, spec)[0], expected)

    def test_quality_transitions_are_applied_before_entry_edges(self):
        data = self.make_data(count=8)
        data["RSI_long"] = True
        data["entry_quality_ok"] = [False, False, True, True, False, True, True, False]
        condition, _, edges, _ = build_entry_arrays(data, self.rsi_spec)
        np.testing.assert_array_equal(condition, data["entry_quality_ok"])
        np.testing.assert_array_equal(edges, [False, False, True, False, False, True, False, False])

    def test_filters_are_causal_when_future_bars_change_or_are_appended(self):
        data = self.make_data(count=16)
        data["close"] = [100, 99, 100, 102, 103, 101, 104, 105, 104, 106, 105, 107, 108, 109, 110, 111]
        data["psar"] = [98, 101, 99, 100, 100, 102, 103, 104, 105, 104, 103, 106, 106, 108, 109, 110]
        config = replace(self.disabled, entry_trend_ema_period=3,
                         entry_sar_confirmation=True, entry_rebound_confirmation=True)
        prefix_count = 10
        prefix = apply_entry_filters(data.iloc[:prefix_count], config)
        original = apply_entry_filters(data, config)
        changed_future = data.copy(deep=True)
        changed_future.loc[prefix_count:, "close"] = [1, 1_000_000, 1, 1_000_000, 1, 1_000_000]
        changed_future.loc[prefix_count:, "psar"] = 1_000_000
        changed_future.loc[prefix_count:, "volume"] = 1_000_000
        changed_future.loc[prefix_count:, "regime"] = "risk"
        changed = apply_entry_filters(changed_future, config)
        for column in ("entry_quality_ok", "entry_quality_short_ok", "entry_regime",
                       "countertrend_long_ok", "countertrend_short_ok", "entry_trend_ema"):
            with self.subTest(column=column):
                pd.testing.assert_series_equal(prefix[column], original[column].iloc[:prefix_count])
                pd.testing.assert_series_equal(prefix[column], changed[column].iloc[:prefix_count])

    def test_ema_requires_full_period_and_strictly_above_average(self):
        data = self.make_data(count=6)
        data["close"] = [100, 101, 102, 103, 104, 105]
        config = replace(self.disabled, entry_trend_ema_period=3)
        result = apply_entry_filters(data, config)
        np.testing.assert_array_equal(result["entry_quality_ok"], [False, False, True, True, True, True])
        self.assertFalse(result["entry_quality_short_ok"].any())
        data["close"] = [105, 104, 103, 102, 101, 100]
        result = apply_entry_filters(data, config)
        np.testing.assert_array_equal(result["entry_quality_short_ok"], [False, False, True, True, True, True])
        self.assertFalse(result["entry_quality_ok"].any())
        data["close"] = 100.0
        result = apply_entry_filters(data, config)
        self.assertFalse(result["entry_quality_ok"].any(), "Close == EMA must not pass a strict trend filter.")
        self.assertFalse(result["entry_quality_short_ok"].any())

    def test_sar_and_rebound_comparisons_are_strict(self):
        data = self.make_data(count=4)
        data["close"] = [100, 100, 101, 100]
        data["psar"] = [100, 99, 101, 99]
        sar = apply_entry_filters(data, replace(self.disabled, entry_sar_confirmation=True))
        np.testing.assert_array_equal(sar["entry_quality_ok"], [False, True, False, True])
        np.testing.assert_array_equal(sar["entry_quality_short_ok"], [False, False, False, False])
        data["psar"] = [101, 99, 102, 99]
        sar = apply_entry_filters(data, replace(self.disabled, entry_sar_confirmation=True))
        np.testing.assert_array_equal(sar["entry_quality_short_ok"], [True, False, True, False])
        rebound = apply_entry_filters(data, replace(self.disabled, entry_rebound_confirmation=True))
        np.testing.assert_array_equal(rebound["entry_quality_ok"], [False, False, True, False])
        np.testing.assert_array_equal(rebound["entry_quality_short_ok"], [False, False, False, True])

    def test_nan_values_cannot_pass_an_active_filter(self):
        data = self.make_data(count=5)
        data["close"] = [100, 101, np.nan, 103, 104]
        ema = apply_entry_filters(data, replace(self.disabled, entry_trend_ema_period=2))
        self.assertFalse(ema.at[2, "entry_quality_ok"])
        self.assertFalse(ema.at[2, "entry_quality_short_ok"])
        data["psar"] = [99, np.nan, 99, 99, 99]
        sar = apply_entry_filters(data, replace(self.disabled, entry_sar_confirmation=True))
        self.assertFalse(sar.at[1, "entry_quality_ok"])
        self.assertFalse(sar.at[2, "entry_quality_ok"])
        self.assertFalse(sar.at[1, "entry_quality_short_ok"])
        self.assertFalse(sar.at[2, "entry_quality_short_ok"])
        rebound = apply_entry_filters(data, replace(self.disabled, entry_rebound_confirmation=True))
        self.assertFalse(rebound.at[0, "entry_quality_ok"])
        self.assertFalse(rebound.at[2, "entry_quality_ok"])
        self.assertFalse(rebound.at[3, "entry_quality_ok"])
        self.assertFalse(rebound.at[2, "entry_quality_short_ok"])
        self.assertFalse(rebound.at[3, "entry_quality_short_ok"])

    def test_prepare_data_applies_quality_filters_to_indicator_output(self):
        indicator_data = self.make_data(count=10)
        indicator_data["macd"] = 1.0
        indicator_data["macd_signal"] = 0.0
        indicator_data["volume_ratio"] = 3.0
        indicator_data["volume"] = 30.0
        indicator_data["volume_ma"] = 10.0
        indicator_data["return_1h"] = 0.01
        indicator_data["mfi"] = 60.0
        indicator_data["psar"] = 101.0
        config = replace(self.disabled, entry_sar_confirmation=True)
        with patch("btc_exhaustive_backtest.add_indicators", return_value=indicator_data):
            result = prepare_data(pd.DataFrame(), config)
        self.assertIn("entry_quality_ok", result.columns)
        self.assertFalse(result["entry_quality_ok"].any())

    def test_active_filters_require_prepared_quality_column(self):
        data = self.make_data(prepared=False)
        active_configs = (
            replace(self.disabled, entry_trend_ema_period=5),
            replace(self.disabled, entry_sar_confirmation=True),
            replace(self.disabled, entry_rebound_confirmation=True),
        )
        for config in active_configs:
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    run_backtest(data, self.rsi_spec, config)

    def test_ema_period_is_included_in_backtest_warmup(self):
        data = self.make_data(count=20)
        data["close"] = np.arange(len(data), dtype=float) + 100.0
        config = replace(self.disabled, entry_trend_ema_period=8)
        filtered = apply_entry_filters(data, config)
        _, equity = run_backtest(filtered, self.rsi_spec, config)
        self.assertEqual(pd.Timestamp(equity.iloc[0]["timestamp"]), data.at[8, "timestamp"])
        too_long = replace(config, entry_trend_ema_period=20)
        with self.assertRaises(ValueError):
            run_backtest(apply_entry_filters(data, too_long), self.rsi_spec, too_long)

    def test_cli_overrides_filters_without_changing_cash_size_or_exits(self):
        with patch.object(sys, "argv", ["backtest", "--entry-trend-ema-period", "48",
                                       "--entry-sar-confirmation", "--entry-rebound-confirmation"]):
            configured = config_from_args(parse_args())
        self.assertEqual(configured.entry_trend_ema_period, 48)
        self.assertIs(configured.entry_sar_confirmation, True)
        self.assertIs(configured.entry_rebound_confirmation, True)
        for field in ("initial_cash", "fixed_trade_notional", "max_stop_loss_pct",
                      "take_profit_pct", "fee_rate", "slippage_rate"):
            self.assertEqual(getattr(configured, field), getattr(DEFAULT_CONFIG, field), field)
        self.assertEqual(configured.initial_cash, 10_000.0)
        self.assertIsNone(configured.fixed_trade_notional)
        self.assertEqual(configured.trade_cash_fraction, 0.03)
        self.assertEqual(configured.max_stop_loss_pct, 0.05)
        self.assertEqual(configured.take_profit_pct, 0.05)
        with patch.object(sys, "argv", ["backtest", "--entry-trend-ema-period", "0",
                                       "--no-entry-sar-confirmation", "--no-entry-rebound-confirmation"]):
            disabled = config_from_args(parse_args())
        self.assertEqual(disabled.entry_trend_ema_period, 0)
        self.assertIs(disabled.entry_sar_confirmation, False)
        self.assertIs(disabled.entry_rebound_confirmation, False)

    def test_omitted_cli_values_preserve_editable_source_defaults(self):
        with patch.object(sys, "argv", ["backtest"]):
            args = parse_args()
            config = config_from_args(args)
        self.assertIsNone(args.entry_trend_ema_period)
        self.assertIsNone(args.entry_sar_confirmation)
        self.assertIsNone(args.entry_rebound_confirmation)
        self.assertEqual(config.entry_trend_ema_period, DEFAULT_CONFIG.entry_trend_ema_period)
        self.assertEqual(config.entry_sar_confirmation, DEFAULT_CONFIG.entry_sar_confirmation)
        self.assertEqual(config.entry_rebound_confirmation, DEFAULT_CONFIG.entry_rebound_confirmation)

    def test_invalid_ema_periods_and_non_boolean_switches_fail_validation(self):
        for value in (-1, 1.5, "24", True, False, None):
            with self.subTest(period=value):
                with self.assertRaises(ValueError):
                    validate_config(replace(self.disabled, entry_trend_ema_period=value))
        for field in ("entry_sar_confirmation", "entry_rebound_confirmation", "shorts_enabled",
                      "countertrend_direction_confirmation"):
            for value in (0, 1, "True", None):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        validate_config(replace(self.disabled, **{field: value}))
        validate_config(self.disabled)
        validate_config(replace(self.disabled, entry_trend_ema_period=24,
                                entry_sar_confirmation=True, entry_rebound_confirmation=True))

    def test_prepare_data_builds_all_four_symmetric_short_indicators(self):
        data = self.make_data(count=8, prepared=False)
        data["macd"] = [0.11, 0.10, 0.0, -0.10, -0.11, 1.0, -1.0, np.nan]
        data["macd_signal"] = 0.0
        data["rsi"] = [29, 30, 31, 69, 70, 71, np.nan, 50]
        data["bb_lower"] = [101, 100, 99, 99, 99, 99, 99, np.nan]
        data["bb_upper"] = [101, 101, 101, 100, 99, 101, 101, np.nan]
        data["psar"] = [99, 100, 101, 99, 100, 101, np.nan, 99]
        data["volume_ratio"] = 3.0
        data["return_1h"] = 0.0
        data["mfi"] = 50.0
        config = replace(self.disabled, shorts_enabled=True, macd_signal_gap_bps=10.0)
        with patch("btc_exhaustive_backtest.add_indicators", return_value=data):
            result = prepare_data(pd.DataFrame(), config)
        expected = {
            "MACD_long": [True, False, False, False, False, True, False, False],
            "MACD_short": [False, False, False, False, True, False, True, False],
            "RSI_long": [True, True, False, False, False, False, False, False],
            "RSI_short": [False, False, False, False, True, True, False, False],
            "BB_long": [True, True, False, False, False, False, False, False],
            "BB_short": [False, False, False, True, True, False, False, False],
            "SAR_long": [True, False, False, True, False, False, False, True],
            "SAR_short": [False, False, True, False, False, True, False, False],
        }
        for column, values in expected.items():
            with self.subTest(column=column):
                np.testing.assert_array_equal(result[column], values)
        np.testing.assert_array_equal(result.entry_regime, ["risk", *["choppy"] * 7])

    def test_bollinger_buffer_and_sar_gap_are_symmetric(self):
        data = self.make_data(count=4, prepared=False)
        data["close"] = [98.0, 99.0, 101.0, 102.0]
        data["macd"] = 0.0
        data["macd_signal"] = 0.0
        data["bb_lower"] = 100.0
        data["bb_upper"] = 100.0
        data["psar"] = 100.0
        data["volume_ratio"] = 3.0
        data["return_1h"] = 0.0
        data["mfi"] = 50.0
        config = replace(self.disabled, bb_entry_buffer_bps=100.0, psar_entry_gap_bps=100.0)
        with patch("btc_exhaustive_backtest.add_indicators", return_value=data):
            result = prepare_data(pd.DataFrame(), config)
        np.testing.assert_array_equal(result.BB_long, [True, True, False, False])
        np.testing.assert_array_equal(result.BB_short, [False, False, True, True])
        np.testing.assert_array_equal(result.SAR_long, [False, False, False, True])
        np.testing.assert_array_equal(result.SAR_short, [True, False, False, False])

    def test_countertrend_requires_three_times_volume_and_strict_direction(self):
        data = self.make_data(count=6, prepared=False)
        data["close"] = [100.0, 101.0, 100.0, 100.0, 99.0, 100.0]
        data["volume"] = [30.0, 30.0, 30.0, 30.0, 29.9, 30.0]
        config = replace(self.disabled, countertrend_direction_confirmation=True)
        result = apply_entry_filters(data, config)
        np.testing.assert_array_equal(result.countertrend_long_ok, [False, True, False, False, False, True])
        np.testing.assert_array_equal(result.countertrend_short_ok, [False, False, True, False, False, False])
        self.assertTrue(result.entry_quality_ok.all(), "Countertrend gates must not be folded into normal long quality.")
        self.assertTrue(result.entry_quality_short_ok.all())

    def test_countertrend_direction_can_be_disabled_but_volume_cannot_be_bypassed(self):
        data = self.make_data(count=6, prepared=False)
        data["volume"] = [30.0, 29.9, 30.1, 0.0, np.nan, 30.0]
        data["volume_ma"] = [10.0, 10.0, 10.0, 0.0, 10.0, np.nan]
        result = apply_entry_filters(data, self.disabled)
        expected = [True, False, True, False, False, False]
        np.testing.assert_array_equal(result.countertrend_long_ok, expected)
        np.testing.assert_array_equal(result.countertrend_short_ok, expected)

    def test_regime_uses_previous_completed_candle_not_same_bar(self):
        data = self.make_data(count=6, prepared=False)
        data["regime"] = ["bear", "risk", "bull", "choppy", "bear", "risk"]
        data["close"] = [100.0, 101.0, 100.0, 101.0, 100.0, 101.0]
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = True
            data[f"{indicator}_short"] = True
        config = replace(self.disabled, shorts_enabled=True, countertrend_direction_confirmation=True)
        prepared = apply_entry_filters(data, config)
        np.testing.assert_array_equal(prepared.entry_regime, ["risk", "bear", "risk", "bull", "choppy", "bear"])
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_RSI_VOL_REGIME")
        longs, shorts, _, _ = build_entry_arrays(prepared, spec, config)
        np.testing.assert_array_equal(longs, [False, True, False, True, True, True])
        np.testing.assert_array_equal(shorts, [False, True, False, False, True, True])
        self.assertEqual(prepared.regime.iloc[1], "risk")
        self.assertTrue(longs[1], "A prior bearish background can admit a current bullish reversal candle.")

    def test_all_45_apply_countertrend_only_to_bear_longs_and_bull_shorts(self):
        data = self.make_data(count=6)
        for indicator in INDICATORS:
            data[f"{indicator}_long"] = True
            data[f"{indicator}_short"] = True
        data["entry_regime"] = ["bull", "bull", "bear", "bear", "choppy", "risk"]
        data["countertrend_long_ok"] = [False, False, True, False, False, False]
        data["countertrend_short_ok"] = [True, False, False, False, False, False]
        # This test isolates the pre-existing countertrend rule. The independent
        # risk-context short gate is covered in test_risk_short_filter.py.
        config = replace(self.disabled, shorts_enabled=True, risk_short_filter_enabled=False)
        for spec in self.specs:
            with self.subTest(strategy=spec.strategy_id):
                longs, shorts, _, _ = build_entry_arrays(data, spec, config)
                np.testing.assert_array_equal(longs, [True, True, True, False, True, spec.layer != "D"])
                np.testing.assert_array_equal(shorts, [True, False, True, True, True, spec.layer != "D"])

    def test_countertrend_never_bypasses_component_volume_or_common_quality(self):
        config = replace(self.disabled, shorts_enabled=True)
        for spec in self.specs:
            for side, regime, array_index, quality in (
                ("long", "bear", 0, "entry_quality_ok"),
                ("short", "bull", 1, "entry_quality_short_ok"),
            ):
                data = self.make_data(count=6)
                data["entry_regime"] = regime
                for indicator in INDICATORS:
                    data[f"{indicator}_long"] = True
                    data[f"{indicator}_short"] = True
                self.assertTrue(build_entry_arrays(data, spec, config)[array_index].all())
                required = [*[f"{component}_{side}" for component in spec.components], quality,
                            f"countertrend_{side}_ok"]
                if spec.volume_filter:
                    required.append("volume_entry_ok")
                for column in required:
                    with self.subTest(strategy=spec.strategy_id, side=side, blocked_by=column):
                        blocked = data.copy()
                        blocked[column] = False
                        self.assertFalse(build_entry_arrays(blocked, spec, config)[array_index].any())

    def test_disabling_shorts_does_not_restore_unconfirmed_bear_longs(self):
        data = self.make_data(count=4)
        data["RSI_long"] = True
        data["RSI_short"] = True
        data["entry_regime"] = ["bear", "bear", "bull", "choppy"]
        data["countertrend_long_ok"] = [False, True, False, False]
        longs, shorts, _, _ = build_entry_arrays(data, self.rsi_spec, self.disabled)
        np.testing.assert_array_equal(longs, [False, True, True, True])
        self.assertFalse(shorts.any())

    def test_required_prepared_columns_fail_explicitly_instead_of_skipping_gates(self):
        data = self.make_data(count=6)
        spec = next(spec for spec in self.specs if spec.strategy_id == "D_MACD_RSI_BB_SAR_VOL_REGIME")
        required = ["entry_quality_ok", "entry_quality_short_ok", "entry_regime",
                    "countertrend_long_ok", "countertrend_short_ok", "volume_entry_ok",
                    *[f"{indicator}_{side}" for indicator in INDICATORS for side in ("long", "short")]]
        for column in required:
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, column):
                build_entry_arrays(data.drop(columns=[column]), spec, self.disabled)
        raw = self.make_data(count=6, prepared=False)
        for column in ("close", "volume", "volume_ma", "regime"):
            with self.subTest(raw_column=column), self.assertRaisesRegex(ValueError, column):
                apply_entry_filters(raw.drop(columns=[column]), self.disabled)

    def test_empty_prepared_frame_returns_four_empty_arrays(self):
        arrays = build_entry_arrays(self.make_data(count=0), self.rsi_spec, self.disabled)
        self.assertEqual(len(arrays), 4)
        self.assertTrue(all(array.dtype == bool and len(array) == 0 for array in arrays))

    def test_invalid_countertrend_volume_multiples_are_rejected(self):
        for value in (0, -1, np.nan, np.inf, -np.inf, True, False, None, "3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_config(replace(self.disabled, countertrend_volume_multiple=value))
        validate_config(replace(self.disabled, countertrend_volume_multiple=3.0))

    def test_slippage_must_keep_sell_fills_strictly_positive(self):
        for value in (1.0, 1.00001, 2.0):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "slippage_rate"):
                validate_config(replace(self.disabled, slippage_rate=value))
        for value in (0.0, 0.0002, 0.999):
            with self.subTest(valid_value=value):
                validate_config(replace(self.disabled, slippage_rate=value))

    def test_real_indicator_and_regime_preparation_is_causal(self):
        count, prefix_count = 60, 35
        close = 100.0 + np.sin(np.arange(count) / 3.0) * 3.0 + np.arange(count) * 0.01
        opening = np.r_[close[0], close[:-1]]
        data = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": opening, "close": close,
            "high": np.maximum(opening, close) + 0.5,
            "low": np.minimum(opening, close) - 0.5,
            "volume": 20.0 + np.arange(count) % 7 * 10.0,
        })
        config = replace(self.disabled, shorts_enabled=True, entry_sar_confirmation=True,
                         countertrend_direction_confirmation=True)
        prefix = prepare_data(data.iloc[:prefix_count], config)
        original = prepare_data(data, config)
        changed = data.copy()
        changed.loc[prefix_count:, ["open", "high", "low", "close", "volume"]] = [1000, 1001, 999, 1000, 1_000_000]
        altered = prepare_data(changed, config)
        columns = ["entry_regime", "regime", "entry_quality_ok", "entry_quality_short_ok",
                   "countertrend_long_ok", "countertrend_short_ok",
                   *[f"{indicator}_{side}" for indicator in INDICATORS for side in ("long", "short")]]
        for column in columns:
            with self.subTest(column=column):
                pd.testing.assert_series_equal(prefix[column], original[column].iloc[:prefix_count])
                pd.testing.assert_series_equal(prefix[column], altered[column].iloc[:prefix_count])


if __name__ == "__main__":
    unittest.main()
