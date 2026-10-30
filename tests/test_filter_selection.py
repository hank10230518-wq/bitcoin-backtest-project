"""Small synthetic checks for training-only entry-profile selection."""

from dataclasses import asdict, replace
import inspect
from pathlib import Path
import sys
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_exhaustive_backtest import DEFAULT_CONFIG, validate_config
from compare_entry_filters import PROFILES, profile_config, select_profile


class FilterSelectionTests(unittest.TestCase):
    def make_folds(self, profile_returns=None, trips=20, active=5, strategy_count=5):
        """Each profile has the same strategy catalog in both training blocks."""
        profile_returns = profile_returns or {}
        rows = []
        for profile in PROFILES:
            returns = profile_returns.get(profile, (0.0, 0.0))
            for fold_index, fold in enumerate(("first35", "second35")):
                for strategy_index in range(strategy_count):
                    rows.append({
                        "profile": profile,
                        "fold": fold,
                        "strategy": f"strategy_{strategy_index}",
                        "total_return_pct": returns[fold_index],
                        "round_trips": trips if strategy_index < active else 0,
                        "max_drawdown_pct": -0.1,
                    })
        return pd.DataFrame(rows)

    def test_selection_interface_requires_only_training_fold_data(self):
        self.assertEqual(list(inspect.signature(select_profile).parameters), ["folds"])
        folds = self.make_folds({"sar_confirmation": (0.1, 0.2)})
        self.assertNotIn("oos", folds.columns)
        winner, _ = select_profile(folds)
        self.assertEqual(winner, "sar_confirmation")

    def test_missing_training_block_is_rejected(self):
        folds = self.make_folds({"sar_confirmation": (10.0, 10.0)})
        incomplete = folds[~((folds.profile == "sar_confirmation") & (folds.fold == "second35"))]
        with self.assertRaisesRegex(ValueError, "complete two-block"):
            select_profile(incomplete)

    def test_holdout_fold_cannot_be_silently_used_for_selection(self):
        folds = self.make_folds()
        historical_validation = folds[folds.fold == "second35"].assign(fold="oos", total_return_pct=999.0)
        with self.assertRaisesRegex(ValueError, "complete two-block"):
            select_profile(pd.concat([folds, historical_validation], ignore_index=True))

    def test_duplicate_strategy_rows_are_rejected(self):
        folds = self.make_folds()
        duplicated = pd.concat([folds, folds.iloc[[0]]], ignore_index=True)
        with self.assertRaises(ValueError):
            select_profile(duplicated)

    def test_mismatched_strategy_sets_are_rejected(self):
        folds = self.make_folds()
        incomplete = folds[~((folds.profile == "ema200") & (folds.fold == "second35") & folds.strategy.eq("strategy_4"))]
        with self.assertRaises(ValueError):
            select_profile(incomplete)

    def test_inactive_zero_trade_profile_cannot_win_over_active_baseline(self):
        folds = self.make_folds({"baseline": (-0.1, -0.1)})
        folds.loc[folds.profile != "baseline", "round_trips"] = 0
        # Flat zero-trade returns exceed baseline, but activity must disqualify.
        winner, summary = select_profile(folds)
        self.assertEqual(winner, "baseline")
        inactive = summary[summary.profile != "baseline"]
        self.assertTrue(inactive.improved_both_blocks.all())
        self.assertFalse(inactive.eligible.any())
        self.assertTrue(inactive.total_trades.eq(0).all())

    def test_activity_floor_requires_both_100_trades_and_five_active_strategies(self):
        folds = self.make_folds({"sar_confirmation": (1.0, 1.0), "ema200": (2.0, 2.0)})
        folds.loc[folds.profile == "sar_confirmation", "round_trips"] = 19
        # Enough trades in aggregate, but only one active strategy is not enough.
        ema = folds.profile == "ema200"
        folds.loc[ema, "round_trips"] = 0
        folds.loc[ema & folds.strategy.eq("strategy_0"), "round_trips"] = 100
        winner, summary = select_profile(folds)
        self.assertEqual(winner, "baseline")
        indexed = summary.set_index("profile")
        self.assertFalse(indexed.at["sar_confirmation", "eligible"])
        self.assertFalse(indexed.at["ema200", "eligible"])
        self.assertEqual(indexed.at["ema200", "min_active_strategies"], 1)

    def test_activity_floor_must_hold_in_each_training_block(self):
        folds = self.make_folds({"sar_confirmation": (1.0, 1.0)})
        folds.loc[(folds.profile == "sar_confirmation") & (folds.fold == "first35"), "round_trips"] = 19
        winner, summary = select_profile(folds)
        self.assertEqual(winner, "baseline")
        self.assertFalse(summary.set_index("profile").at["sar_confirmation", "eligible"])

    def test_coverage_floor_rejects_five_of_ten_but_accepts_eight_of_ten(self):
        folds = self.make_folds({"sar_confirmation": (5.0, 5.0), "ema200": (1.0, 1.0)},
                                trips=25, active=10, strategy_count=10)
        candidate_five = (folds.profile == "sar_confirmation") & folds.strategy.isin(
            [f"strategy_{index}" for index in range(5, 10)])
        candidate_eight = (folds.profile == "ema200") & folds.strategy.isin(
            [f"strategy_{index}" for index in range(8, 10)])
        folds.loc[candidate_five | candidate_eight, "round_trips"] = 0
        winner, summary = select_profile(folds)
        indexed = summary.set_index("profile")
        # Both candidates exceed 100 trades in EACH fold. Five active strategies
        # are still insufficient when baseline has ten (80% coverage needs eight).
        self.assertEqual(indexed.at["sar_confirmation", "total_trades"], 250)
        self.assertEqual(indexed.at["ema200", "total_trades"], 400)
        self.assertFalse(indexed.at["sar_confirmation", "eligible"])
        self.assertTrue(indexed.at["ema200", "eligible"])
        self.assertEqual(indexed.at["sar_confirmation", "min_active_strategies"], 5)
        self.assertEqual(indexed.at["ema200", "min_active_strategies"], 8)
        self.assertEqual(winner, "ema200")

    def test_baseline_fallback_if_no_profile_improves_both_blocks(self):
        folds = self.make_folds({
            "baseline": (0.5, 0.5),
            "sar_confirmation": (0.5, 1.0),  # Equality is not improvement.
            "ema200": (10.0, 0.4),
            "ema200_sar": (0.4, 10.0),
            "ema200_sar_rebound": (0.4, 0.4),
        })
        winner, summary = select_profile(folds)
        self.assertEqual(winner, "baseline")
        self.assertFalse(summary.improved_both_blocks.any())

    def test_worst_block_return_has_priority_over_larger_average(self):
        folds = self.make_folds({
            "sar_confirmation": (2.0, 2.0),
            "ema200": (10.0, 1.0),
            "ema200_sar": (1.5, 2.5),
            "ema200_sar_rebound": (-1.0, 100.0),
        })
        winner, summary = select_profile(folds)
        self.assertEqual(winner, "sar_confirmation")
        indexed = summary.set_index("profile")
        self.assertGreater(indexed.at["ema200", "mean_return_pct"], indexed.at["sar_confirmation", "mean_return_pct"])
        self.assertEqual(indexed.at["sar_confirmation", "worst_block_mean_return_pct"], 2.0)
        self.assertFalse(indexed.at["ema200_sar_rebound", "improved_both_blocks"])

    def test_changed_historical_validation_values_do_not_affect_selection(self):
        folds = self.make_folds({"sar_confirmation": (0.2, 0.3), "ema200": (0.1, 0.4)})
        original_winner, original_summary = select_profile(folds)
        # These columns imitate changed last-30% evaluation data. The selector
        # must not read them, and its input still has only the two training folds.
        changed = folds.assign(oos_return_pct=1_000_000.0, validation_round_trips=1_000_000)
        changed.loc[changed.profile == "sar_confirmation", "oos_return_pct"] = -1_000_000.0
        changed_winner, changed_summary = select_profile(changed)
        self.assertEqual(changed_winner, original_winner)
        pd.testing.assert_frame_equal(changed_summary, original_summary)

    def test_row_order_and_strategy_names_do_not_change_the_selected_profile(self):
        folds = self.make_folds({"sar_confirmation": (0.3, 0.4), "ema200": (0.1, 0.5)})
        expected, _ = select_profile(folds)
        shuffled = folds.sample(frac=1, random_state=42).copy()
        shuffled["strategy"] = "renamed_" + shuffled["strategy"]
        actual, _ = select_profile(shuffled)
        self.assertEqual(actual, expected)

    def test_profiles_only_change_entry_filters_not_money_or_exit_rules(self):
        base = replace(DEFAULT_CONFIG, initial_cash=10_000.0, fixed_trade_notional=100.0,
                       max_stop_loss_pct=0.05, take_profit_pct=0.05)
        entry_fields = {"entry_trend_ema_period", "entry_sar_confirmation", "entry_rebound_confirmation",
                        "rsi_entry_oversold"}
        base_values = {key: value for key, value in asdict(base).items() if key not in entry_fields}
        self.assertEqual(list(PROFILES), ["baseline", "sar_confirmation", "ema200", "ema200_sar",
                                         "ema200_sar_rebound", "ema200_sar_rsi35", "ema200_sar_rsi40",
                                         "ema200_sar_rebound_rsi35", "ema200_sar_rebound_rsi40"])
        for profile in PROFILES:
            with self.subTest(profile=profile):
                config = profile_config(base, profile)
                validate_config(config)
                non_entry = {key: value for key, value in asdict(config).items() if key not in entry_fields}
                self.assertEqual(non_entry, base_values)
                self.assertEqual(config.initial_cash, 10_000.0)
                self.assertEqual(config.fixed_trade_notional, 100.0)
                self.assertEqual(config.max_stop_loss_pct, 0.05)
                self.assertEqual(config.take_profit_pct, 0.05)
                period, sar, rebound, rsi = PROFILES[profile]
                expected = (period, sar, rebound)
                self.assertEqual((config.entry_trend_ema_period, config.entry_sar_confirmation,
                                  config.entry_rebound_confirmation), expected)
                self.assertEqual(config.rsi_entry_oversold, base.rsi_entry_oversold if rsi is None else rsi)


if __name__ == "__main__":
    unittest.main()
