"""Moderate profile relaxes conjunctions; it never forces fills or changes risk."""

from dataclasses import asdict, replace
from itertools import combinations
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import btc_exhaustive_backtest as backtest


STRICT_ENTRY_VALUES = {
    "rsi_entry_oversold": 30.0, "rsi_entry_overbought": 70.0,
    "bb_std": 1.5, "cci_long_max": -100.0, "cci_short_min": 100.0,
    "entry_volume_multiple": 2.0, "countertrend_volume_multiple": 3.0,
    "risk_short_volume_multiple": 3.0,
}
MODERATE_ENTRY_VALUES = {
    "rsi_entry_oversold": 40.0, "rsi_entry_overbought": 60.0,
    "bb_std": 1.0, "cci_long_max": -50.0, "cci_short_min": 50.0,
    "entry_volume_multiple": 1.5, "countertrend_volume_multiple": 2.0,
    "risk_short_volume_multiple": 2.0,
}


class ModerateEntryProfileTests(unittest.TestCase):
    def raw_sample(self, count=1800, seed=42):
        rng = np.random.default_rng(seed)
        close = 100 * np.exp(np.cumsum(rng.normal(0, .004, count)))
        close *= np.exp(.04 * np.sin(np.arange(count) / 19))
        opening = np.r_[close[0], close[:-1]]
        return pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "open": opening, "high": np.maximum(opening, close) * 1.002,
            "low": np.minimum(opening, close) * .998, "close": close,
            "volume": rng.lognormal(3.0, .9, count),
        })

    def test_default_relaxes_only_eight_named_entry_parameters(self):
        moderate = backtest.DEFAULT_CONFIG
        for field, value in MODERATE_ENTRY_VALUES.items():
            self.assertEqual(getattr(moderate, field), value, field)
        strict = replace(moderate, **STRICT_ENTRY_VALUES)
        changed = {field for field, value in asdict(moderate).items() if getattr(strict, field) != value}
        self.assertEqual(changed, set(MODERATE_ENTRY_VALUES))
        for config in (moderate, strict):
            backtest.validate_config(config)
            self.assertEqual(config.initial_cash, 10_000)
            self.assertIsNone(config.fixed_trade_notional)
            self.assertEqual(config.trade_cash_fraction, .03)
            self.assertEqual(config.max_stop_loss_pct, .05)
            self.assertEqual(config.take_profit_pct, .05)
            self.assertTrue(config.entry_cci_filter_enabled)
            self.assertFalse(config.entry_sar_confirmation)
            self.assertEqual(config.cci_period, 20)
            self.assertTrue(config.countertrend_direction_confirmation)
            self.assertTrue(config.risk_short_filter_enabled)

    def test_catalog_remains_exactly_original_45_and_every_component_is_and_required(self):
        actual = backtest.build_strategy_specs()
        expected = set()
        for size in range(1, 5):
            for components in combinations(("MACD", "RSI", "BB", "SAR"), size):
                expected.add(("A" if size == 1 else "B", components, False, False))
                expected.add(("C", components, True, False))
                expected.add(("D", components, True, True))
        self.assertEqual(len(actual), 45)
        self.assertEqual({(s.layer, s.components, s.volume_filter, s.regime_filter) for s in actual}, expected)
        data = pd.DataFrame({
            "entry_quality_ok": [True], "entry_quality_short_ok": [True],
            "volume_entry_ok": [True], "entry_regime": ["choppy"],
            "countertrend_long_ok": [True], "countertrend_short_ok": [True], "risk_short_ok": [True],
        })
        for component in backtest.INDICATORS:
            for side in ("long", "short"):
                data[f"{component}_{side}"] = True
        for spec in actual:
            for side, index in (("long", 0), ("short", 1)):
                self.assertTrue(backtest.build_entry_arrays(data, spec, backtest.DEFAULT_CONFIG)[index][0])
                for component in spec.components:
                    blocked = data.copy()
                    blocked[f"{component}_{side}"] = False
                    with self.subTest(strategy=spec.strategy_id, side=side, component=component):
                        self.assertFalse(backtest.build_entry_arrays(blocked, spec, backtest.DEFAULT_CONFIG)[index][0])

    def test_relaxed_eligible_directions_are_supersets_not_replacements_or_forced_signals(self):
        moderate = backtest.DEFAULT_CONFIG
        strict = replace(moderate, **STRICT_ENTRY_VALUES)
        specs = backtest.build_strategy_specs()
        for seed in (42, 31415):
            raw = self.raw_sample(seed=seed)
            old_data = backtest.prepare_data(raw, strict)
            new_data = backtest.prepare_data(raw, moderate)
            increased = {"long": 0, "short": 0}
            for spec in specs:
                old = backtest.build_entry_arrays(old_data, spec, strict)
                new = backtest.build_entry_arrays(new_data, spec, moderate)
                for index, side in enumerate(("long", "short")):
                    with self.subTest(seed=seed, strategy=spec.strategy_id, side=side):
                        self.assertFalse((old[index] & ~new[index]).any(), "Relaxation must not remove an eligible direction.")
                        increased[side] += int(new[index].sum() - old[index].sum())
                        for component in spec.components:
                            self.assertFalse((new[index] & ~new_data[f"{component}_{side}"].to_numpy()).any())
                        finite = np.isfinite(new_data.cci)
                        cci_ok = finite & ((new_data.cci <= -50) if side == "long" else (new_data.cci >= 50))
                        self.assertFalse((new[index] & ~cci_ok.to_numpy()).any())
            self.assertGreater(increased["long"], 0)
            self.assertGreater(increased["short"], 0)

    def test_cci_still_uses_inclusive_continuous_states_not_crossings(self):
        data = self.raw_sample(count=10)
        data["volume_ma"] = 10
        data["regime"] = "choppy"
        data["cci"] = [-51, -50, -50, -49, 49, 50, 50, 51, np.nan, np.inf]
        prepared = backtest.apply_entry_filters(data, backtest.DEFAULT_CONFIG)
        np.testing.assert_array_equal(prepared.entry_quality_ok, [1, 1, 1, 0, 0, 0, 0, 0, 0, 0])
        np.testing.assert_array_equal(prepared.entry_quality_short_ok, [0, 0, 0, 0, 0, 1, 1, 1, 0, 0])


if __name__ == "__main__":
    unittest.main()
