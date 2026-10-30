"""Independent direction accounting, snapshot exposure and baseline matching."""

from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backtest_diagnostics import (
    BASELINE_COMPARISON_COLUMNS, DIRECTION_DIAGNOSTIC_COLUMNS,
    build_baseline_comparison, build_direction_diagnostics,
)


class DirectionDiagnosticsTests(unittest.TestCase):
    def make_equity(self):
        equity = pd.DataFrame({
            "long_position_count": [1, 2, 1], "short_position_count": [1, 0, 1],
            "long_entries_count": [1, 2, 3], "short_entries_count": [1, 1, 2],
            "long_entry_attempts": [1, 2, 4], "short_entry_attempts": [1, 2, 3],
            "long_entries_rejected_cash": [0, 0, 1], "short_entries_rejected_cash": [0, 1, 1],
            "realized_pnl": [0.0, -5.195, -5.4], "unrealized_pnl": [0.0, 0.0, 0.8],
        })
        equity.attrs["open_positions"] = pd.DataFrame([
            {"strategy": "B_MACD_SAR", "position_id": 4, "side": "long", "entry_fee": 0.1,
             "unrealized_gross_pnl": 2.0, "unrealized_pnl": 1.9},
            {"strategy": "B_MACD_SAR", "position_id": 5, "side": "short", "entry_fee": 0.1,
             "unrealized_gross_pnl": -1.0, "unrealized_pnl": -1.1},
        ])
        return equity

    def make_trades(self):
        return pd.DataFrame([
            {"side": "long", "gross_pnl": 5.0, "entry_fee": 0.1, "exit_fee": 0.105, "net_pnl": 4.795},
            {"side": "long", "gross_pnl": -5.0, "entry_fee": 0.1, "exit_fee": 0.095, "net_pnl": -5.195},
            {"side": "short", "gross_pnl": -4.8, "entry_fee": 0.1, "exit_fee": 0.1, "net_pnl": -5.0},
        ])

    def build(self, trades=None, equity=None, **kwargs):
        return build_direction_diagnostics(
            self.make_trades() if trades is None else trades,
            self.make_equity() if equity is None else equity,
            strategy_id="B_MACD_SAR", sample="full", **kwargs,
        )

    def test_both_directions_reconcile_fees_realized_and_open_pnl(self):
        result = self.build().set_index("side")
        self.assertEqual(list(result.index), ["long", "short"])
        self.assertEqual(result.loc["long", "closed_trades"], 2)
        self.assertEqual(result.loc["long", "win_rate_pct"], 50.0)
        self.assertAlmostEqual(result.loc["long", "closed_fees"], 0.4)
        self.assertAlmostEqual(result.loc["long", "net_realized_pnl"], -0.4)
        self.assertAlmostEqual(result.loc["short", "closed_fees"], 0.2)
        self.assertAlmostEqual(result.loc["long", "total_net_pnl"], 1.5)
        self.assertAlmostEqual(result.loc["short", "total_net_pnl"], -6.1)
        self.assertAlmostEqual(result["total_net_pnl"].sum(), -4.6)
        np.testing.assert_allclose(result["gross_pnl"] - result["closed_fees"], result["net_realized_pnl"])
        np.testing.assert_allclose(result["unrealized_gross_pnl"] - result["open_entry_fees"], result["net_unrealized_pnl"])
        np.testing.assert_array_equal(result["entry_attempts"], result["entries_count"] + result["entries_rejected_cash"])

    def test_snapshot_exposure_does_not_net_opposite_lots(self):
        result = self.build(fixed_trade_notional=250.0).set_index("side")
        self.assertEqual(result.loc["long", "open_positions"], 1)
        self.assertEqual(result.loc["short", "open_positions"], 1)
        self.assertAlmostEqual(result.loc["long", "mean_positions"], 4 / 3)
        self.assertAlmostEqual(result.loc["short", "mean_positions"], 2 / 3)
        self.assertAlmostEqual(result["mean_locked_principal"].sum(), 500.0)
        self.assertEqual(result.loc["long", "active_bars"], 3)
        self.assertEqual(result.loc["short", "active_bars"], 2)
        self.assertTrue(result["both_sides_bars"].eq(2).all())
        np.testing.assert_allclose(result["both_sides_time_pct"], 200 / 3)

    def test_no_trades_no_equity_returns_two_zero_rows_without_nan(self):
        result = self.build(pd.DataFrame(), pd.DataFrame())
        self.assertEqual(list(result.columns), DIRECTION_DIAGNOSTIC_COLUMNS)
        self.assertFalse(result.isna().any().any())
        self.assertTrue(result.iloc[:, 3:].eq(0).all().all())

    def test_dynamic_sizing_mean_uses_actual_directional_principal(self):
        equity = self.make_equity()
        equity["long_entry_notional_locked"] = [300.0, 590.991, 290.991]
        equity["short_collateral"] = [291.0, 0.0, 273.5]
        opened = equity.attrs["open_positions"].copy()
        opened["notional_at_entry"] = [290.991, 273.5]
        equity.attrs["open_positions"] = opened
        result = self.build(equity=equity, fixed_trade_notional=None).set_index("side")
        self.assertAlmostEqual(result.loc["long", "mean_locked_principal"], (300 + 590.991 + 290.991) / 3)
        self.assertAlmostEqual(result.loc["short", "mean_locked_principal"], (291 + 273.5) / 3)
        self.assertAlmostEqual(result.loc["long", "locked_principal_sum"], 1181.982)
        self.assertTrue(result["snapshot_bars"].eq(3).all())

    def test_dynamic_sizing_requires_real_principal_fields(self):
        with self.assertRaisesRegex(ValueError, "long_entry_notional_locked|principal"):
            self.build(fixed_trade_notional=None)

    def test_dynamic_sizing_reconciles_open_principal(self):
        equity = self.make_equity()
        equity["long_entry_notional_locked"] = [300, 590.991, 290.991]
        equity["short_collateral"] = [291, 0, 273.5]
        opened = equity.attrs["open_positions"].copy()
        opened["notional_at_entry"] = [100, 273.5]
        equity.attrs["open_positions"] = opened
        with self.assertRaisesRegex(ValueError, "principal|notional"):
            self.build(equity=equity, fixed_trade_notional=None)

    def test_flat_snapshots_with_no_fills_and_cash_rejections(self):
        equity = self.make_equity()
        equity.loc[:, :] = 0
        equity["short_entry_attempts"] = [0, 1, 2]
        equity["short_entries_rejected_cash"] = [0, 1, 2]
        equity.attrs["open_positions"] = pd.DataFrame()
        result = self.build(pd.DataFrame(), equity).set_index("side")
        self.assertEqual(result.loc["short", "entries_rejected_cash"], 2)
        self.assertEqual(result.loc["long", "win_rate_pct"], 0)
        self.assertFalse(result.isna().any().any())

    def test_only_open_lots_accept_list_of_records(self):
        equity = self.make_equity().iloc[[0]].copy()
        equity["short_entry_attempts"] = 1
        equity["realized_pnl"] = 0.0
        equity["unrealized_pnl"] = 0.8
        equity.attrs["open_positions"] = self.make_equity().attrs["open_positions"].to_dict("records")
        result = self.build(pd.DataFrame(), equity)
        self.assertTrue(result["closed_trades"].eq(0).all())
        self.assertTrue(result["open_positions"].eq(1).all())
        self.assertAlmostEqual(result["total_net_pnl"].sum(), 0.8)

    def test_inconsistent_attempt_counters_raise(self):
        equity = self.make_equity()
        equity.loc[2, "short_entry_attempts"] = 4
        with self.assertRaisesRegex(ValueError, "attempts must equal"):
            self.build(equity=equity)

    def test_missing_counters_are_not_treated_as_zero(self):
        equity = self.make_equity().drop(columns="long_entries_rejected_cash")
        with self.assertRaisesRegex(ValueError, "missing required columns"):
            self.build(equity=equity)

    def test_bad_trade_accounting_raises(self):
        trades = self.make_trades()
        trades.loc[0, "net_pnl"] = 5.0
        with self.assertRaisesRegex(ValueError, "Closed trades do not reconcile"):
            self.build(trades=trades)

    def test_unknown_side_or_mismatched_strategy_raises(self):
        trades = self.make_trades()
        trades.loc[0, "side"] = "flat"
        with self.assertRaisesRegex(ValueError, "side must be"):
            self.build(trades=trades)
        trades = self.make_trades().assign(strategy="OTHER")
        with self.assertRaisesRegex(ValueError, "different strategy"):
            self.build(trades=trades)

    def test_missing_open_ledger_or_different_open_count_raises(self):
        equity = self.make_equity()
        equity.attrs.pop("open_positions")
        with self.assertRaisesRegex(ValueError, "snapshot count"):
            self.build(equity=equity)

    def test_invalid_notional_and_nonfinite_values_raise(self):
        with self.assertRaisesRegex(ValueError, "positive and finite"):
            self.build(fixed_trade_notional=0)
        trades = self.make_trades()
        trades.loc[0, "gross_pnl"] = np.nan
        with self.assertRaisesRegex(ValueError, "finite numbers"):
            self.build(trades=trades)


class BaselineComparisonTests(unittest.TestCase):
    def summary(self, strategies=("A_MACD", "B_MACD_SAR")):
        return pd.DataFrame([
            {"strategy": strategy, "sample": sample, "total_return_pct": 1.0 + i,
             "max_drawdown_pct": -2.0, "final_equity": 10100.0 + i * 100,
             "closed_legs": 20 + i}
            for i, strategy in enumerate(strategies) for sample in ("full", "oos")
        ])

    def test_matches_by_keys_not_row_order_and_changes_are_percentage_points(self):
        current = self.summary()
        baseline = self.summary().iloc[::-1].copy()
        current["total_return_pct"] += 3.25
        result = build_baseline_comparison(current, baseline)
        self.assertEqual(list(result.columns), BASELINE_COMPARISON_COLUMNS)
        self.assertEqual(result[["strategy", "sample"]].to_dict("records"), current[["strategy", "sample"]].to_dict("records"))
        np.testing.assert_allclose(result["return_change_pp"], 3.25)
        self.assertEqual(len(result), 4)

    def test_complete_45_strategy_two_sample_comparison_has_90_rows(self):
        current = self.summary(tuple(f"S_{i}" for i in range(45)))
        result = build_baseline_comparison(current, current.copy())
        self.assertEqual(len(result), 90)
        self.assertTrue(result["return_change_pp"].eq(0).all())

    def test_subset_current_allows_extra_baseline_keys(self):
        baseline = self.summary()
        current = baseline.loc[baseline["strategy"] == "B_MACD_SAR"].copy()
        result = build_baseline_comparison(current, baseline)
        self.assertEqual(len(result), 2)
        self.assertTrue(result["strategy"].eq("B_MACD_SAR").all())

    def test_missing_key_and_duplicate_keys_raise(self):
        current = self.summary()
        with self.assertRaisesRegex(ValueError, "missing current"):
            build_baseline_comparison(current, current.iloc[:-1])
        with self.assertRaisesRegex(ValueError, "must be unique"):
            build_baseline_comparison(pd.concat([current, current.iloc[[0]]]), current)
        with self.assertRaisesRegex(ValueError, "must be unique"):
            build_baseline_comparison(current, pd.concat([current, current.iloc[[0]]]))

    def test_missing_column_and_null_keys_raise(self):
        current = self.summary()
        with self.assertRaisesRegex(ValueError, "missing required"):
            build_baseline_comparison(current.drop(columns="closed_legs"), current)
        current.loc[0, "sample"] = None
        with self.assertRaisesRegex(ValueError, "cannot be null"):
            build_baseline_comparison(current, self.summary())

    def test_entry_count_comparison_matches_keys_and_counts_all_filled_lots(self):
        current = self.summary().assign(entries_count=[101, 0, 53, 92])
        baseline = self.summary().assign(entries_count=[88, 0, 54, 87]).iloc[::-1]
        result = build_baseline_comparison(current, baseline)
        np.testing.assert_array_equal(result.baseline_entries_count, [88, 0, 54, 87])
        np.testing.assert_array_equal(result.current_entries_count, [101, 0, 53, 92])
        np.testing.assert_array_equal(result.delta_entries_count, [13, 0, -1, 5])
        self.assertEqual(list(result.columns), BASELINE_COMPARISON_COLUMNS)

    def test_legacy_missing_both_entry_counts_remains_unknown_not_zero(self):
        result = build_baseline_comparison(self.summary(), self.summary())
        self.assertTrue(result[["baseline_entries_count", "current_entries_count", "delta_entries_count"]].isna().all().all())

    def test_one_sided_missing_entry_count_preserves_known_side_but_delta_unknown(self):
        known = self.summary().assign(entries_count=0)
        unknown = self.summary()
        for current, baseline, known_column, missing_column in (
            (known, unknown, "current_entries_count", "baseline_entries_count"),
            (unknown, known, "baseline_entries_count", "current_entries_count"),
        ):
            result = build_baseline_comparison(current, baseline)
            self.assertTrue(result[known_column].eq(0).all())
            self.assertTrue(result[missing_column].isna().all())
            self.assertTrue(result.delta_entries_count.isna().all())

    def test_real_zero_entry_counts_have_real_zero_change(self):
        zero = self.summary().assign(entries_count=0)
        result = build_baseline_comparison(zero, zero)
        self.assertFalse(result.isna().any().any())
        self.assertTrue(result.delta_entries_count.eq(0).all())

    def test_provided_entry_counts_require_finite_nonnegative_integers(self):
        valid = self.summary().assign(entries_count=5)
        for value in (-1, 1.1, np.nan, np.inf, -np.inf, "not_count"):
            for side in ("current", "baseline"):
                changed = valid.copy()
                changed["entries_count"] = changed.entries_count.astype(object)
                changed.at[0, "entries_count"] = value
                current, baseline = (changed, valid) if side == "current" else (valid, changed)
                with self.subTest(value=value, side=side), self.assertRaisesRegex(ValueError, "entries_count"):
                    build_baseline_comparison(current, baseline)


if __name__ == "__main__":
    unittest.main()
