"""Single-change baseline provenance checks; all fixtures are temporary files.

These tests do not read or write Downloads, invoke Excel, or run a backtest.
"""

from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import btc_exhaustive_backtest as backtest


class ComparisonBaselineValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="backtest_baseline_validation_")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.baseline_dir = self.directory / "baseline"
        self.baseline_dir.mkdir()
        self.output_dir = self.directory / "current_output"
        self.current_csv = self.directory / "current_prices.csv"
        self.previous_csv = self.directory / "baseline_prices.csv"
        self.current_csv.write_bytes(b"timestamp,open,high,low,close,volume\n")
        self.previous_csv.write_bytes(self.current_csv.read_bytes())
        self.summary_path = self.baseline_dir / "summary.csv"
        self.summary = pd.DataFrame({
            "strategy": ["B_MACD_SAR", "B_MACD_SAR"],
            "sample": ["full", "oos"],
            "total_return_pct": [-23.22645551790542, -6.398457629016663],
            "max_drawdown_pct": [-24.407926433684423, -7.601494460658531],
            "final_equity": [7677.3544482094585, 9360.154237098333],
            "closed_legs": [13073, 3801],
        })
        self.summary.to_csv(self.summary_path, index=False)
        self.config = replace(
            backtest.DEFAULT_CONFIG, risk_short_filter_enabled=True,
            risk_short_volume_multiple=3.0, fixed_trade_notional=100.0,
            entry_cci_filter_enabled=False, cci_long_max=-100.0, cci_short_min=100.0,
        )
        self.trading_start = pd.Timestamp("2023-10-01T05:00:00+00:00")
        self.trading_end = pd.Timestamp("2026-10-01T05:00:00+00:00")
        self.oos_start = pd.Timestamp("2025-11-06T09:00:00+00:00")
        self.data_hash = "a" * 64
        self.summary_hash = "b" * 64
        # Old v3 metadata predates both new risk-short configuration fields.
        old_config = asdict(self.config)
        old_config.pop("risk_short_filter_enabled")
        old_config.pop("risk_short_volume_multiple")
        old_config.pop("trade_cash_fraction", None)
        self.metadata = {
            "run_timestamp_utc": "2026-10-15T14:59:01.039130+00:00",
            "engine_version": "multi_position_long_short_v3",
            "exit_policy": "fixed_brackets_only",
            "position_model": "independent_lots",
            "entry_trigger": "every_eligible_bar",
            "entry_regime_lag_bars": 1,
            "short_collateral_model": "full_notional_reserved_no_reusable_sale_proceeds",
            "allow_opposite_lots": True,
            "same_open_order_priority": ["long", "short"],
            "symbol": "BTC/USDT",
            "trading_start": self.trading_start.isoformat(),
            "trading_end_exclusive": self.trading_end.isoformat(),
            "out_of_sample_start": self.oos_start.isoformat(),
            "data_file": str(self.previous_csv),
            "data_sha256": self.data_hash,
            "config": old_config,
        }
        self.write_metadata()

    def write_metadata(self):
        (self.baseline_dir / "run_metadata.json").write_text(
            json.dumps(self.metadata, ensure_ascii=False), encoding="utf-8",
        )

    def fake_hash(self, path):
        resolved = Path(path).resolve()
        if resolved in (self.current_csv.resolve(), self.previous_csv.resolve()):
            return self.data_hash
        if resolved == self.summary_path.resolve():
            return self.summary_hash
        self.fail(f"Unexpected file requested for hashing: {path}")

    def load(self, **overrides):
        arguments = {
            "baseline_dir": self.baseline_dir, "output_dir": self.output_dir,
            "config": self.config, "symbol": "BTC/USDT", "csv_path": self.current_csv,
            "trading_start": self.trading_start, "trading_end": self.trading_end,
            "oos_start": self.oos_start,
        }
        arguments.update(overrides)
        return backtest.load_comparison_baseline(**arguments)

    def test_v3_missing_only_new_risk_fields_is_a_valid_baseline(self):
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash) as hasher:
            summary, info = self.load()
        pd.testing.assert_frame_equal(summary, self.summary)
        self.assertEqual(info["source_dir"], str(self.baseline_dir.resolve()))
        self.assertEqual(info["summary_sha256"], self.summary_hash)
        self.assertEqual(info["run_timestamp_utc"], self.metadata["run_timestamp_utc"])
        self.assertFalse(info["baseline_risk_short_filter_enabled"])
        self.assertTrue(info["current_risk_short_filter_enabled"])
        self.assertEqual(set(info["changed_config_fields"]), {
            "risk_short_filter_enabled", "risk_short_volume_multiple", "trade_cash_fraction",
        })
        self.assertEqual(hasher.call_args_list, [call(self.current_csv), call(self.summary_path)])

    def test_only_new_risk_filter_setting_differences_are_allowed(self):
        self.metadata["config"]["risk_short_filter_enabled"] = False
        self.metadata["config"]["risk_short_volume_multiple"] = 2.5
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load()
        self.assertEqual(info["changed_config_fields"]["risk_short_volume_multiple"], {
            "baseline": 2.5, "current": 3.0,
        })

    def test_identical_new_risk_settings_do_not_report_a_config_change(self):
        self.metadata["config"] = asdict(self.config)
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load()
        self.assertEqual(info["changed_config_fields"], {})

    def test_same_resolved_output_directory_is_rejected_before_read_or_hash(self):
        with patch.object(backtest, "_file_sha256") as hasher:
            with self.assertRaisesRegex(ValueError, "基準與本次輸出目錄不可相同"):
                self.load(output_dir=self.baseline_dir / "unused" / "..")
        hasher.assert_not_called()

    def test_different_trading_start_end_or_oos_start_are_rejected(self):
        for name in ("trading_start", "trading_end_exclusive", "out_of_sample_start"):
            with self.subTest(field=name):
                original = self.metadata[name]
                self.metadata[name] = (pd.Timestamp(original) + pd.Timedelta(hours=1)).isoformat()
                self.write_metadata()
                with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
                    with self.assertRaisesRegex(ValueError, name):
                        self.load()
                self.metadata[name] = original
        self.write_metadata()

    def test_equivalent_timezone_timestamps_are_allowed(self):
        for name in ("trading_start", "trading_end_exclusive", "out_of_sample_start"):
            self.metadata[name] = pd.Timestamp(self.metadata[name]).tz_convert("Asia/Taipei").isoformat()
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            summary, _ = self.load()
        self.assertEqual(len(summary), 2)

    def test_different_symbol_is_rejected(self):
        self.metadata["symbol"] = "ETH/USDT"
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            with self.assertRaisesRegex(ValueError, "symbol"):
                self.load()

    def test_shared_config_differences_are_rejected(self):
        changes = {
            "initial_cash": 20_000.0,
            "fee_rate": 0.002, "slippage_rate": 0.0004,
            "shorts_enabled": False, "take_profit_pct": 0.1,
            "max_stop_loss_pct": 0.1, "volume_period": 30,
        }
        for name, different_value in changes.items():
            with self.subTest(field=name):
                original = self.metadata["config"][name]
                self.metadata["config"][name] = different_value
                self.write_metadata()
                with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
                    with self.assertRaisesRegex(ValueError, rf"config\.{name}"):
                        self.load()
                self.metadata["config"][name] = original
        self.write_metadata()

    def test_v4_fixed_baseline_allows_only_documented_sizing_change(self):
        self.metadata["engine_version"] = "multi_position_long_short_v4_risk_short_filter"
        self.metadata["config"] = asdict(self.config)
        self.metadata["config"].pop("trade_cash_fraction")
        self.write_metadata()
        dynamic = replace(self.config, fixed_trade_notional=None, trade_cash_fraction=0.03)
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load(config=dynamic)
        self.assertEqual(set(info["changed_config_fields"]), {"fixed_trade_notional", "trade_cash_fraction"})
        self.assertEqual(info["changed_config_fields"]["fixed_trade_notional"], {"baseline": 100.0, "current": None})

    def test_missing_shared_config_field_is_not_silently_defaulted(self):
        self.metadata["config"].pop("macd_slow")
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            with self.assertRaisesRegex(ValueError, r"config\.macd_slow"):
                self.load()

    def test_v5_missing_cci_fields_are_explicitly_inferred_off_not_current_default(self):
        self.metadata["engine_version"] = "multi_position_long_short_v5_cash_fraction"
        self.metadata["config"] = asdict(self.config)
        inferred = {"entry_cci_filter_enabled": False, "cci_period": 20,
                    "cci_long_max": -100.0, "cci_short_min": 100.0}
        for field in inferred:
            self.metadata["config"].pop(field)
        self.metadata["config"]["entry_sar_confirmation"] = True
        self.write_metadata()
        current = replace(self.config, entry_cci_filter_enabled=True)
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load(config=current)
        self.assertEqual(info["baseline_config_inferred_fields"], inferred)
        self.assertEqual(info["changed_config_fields"], {
            "entry_cci_filter_enabled": {"baseline": False, "current": True},
            "entry_sar_confirmation": {"baseline": True, "current": False},
        })

    def test_new_cci_fields_and_optional_sar_are_documented_allowed_differences(self):
        self.metadata["config"] = asdict(self.config)
        self.write_metadata()
        current = replace(self.config, entry_cci_filter_enabled=True, cci_period=30,
                          cci_long_max=-150.0, cci_short_min=150.0, entry_sar_confirmation=True)
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load(config=current)
        self.assertEqual(set(info["changed_config_fields"]), {
            "entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min", "entry_sar_confirmation",
        })
        self.assertEqual(info["baseline_config_inferred_fields"], {})

    def test_v6_cannot_silently_default_missing_cci_fields(self):
        self.metadata["engine_version"] = "multi_position_long_short_v6_cci_filter"
        for field in ("entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min"):
            self.metadata["config"] = asdict(self.config)
            self.metadata["config"].pop(field)
            self.write_metadata()
            with self.subTest(field=field), patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
                with self.assertRaisesRegex(ValueError, rf"config\.{field}"):
                    self.load()

    def test_v6_moderate_comparison_records_only_eight_relaxed_entry_fields(self):
        from test_moderate_entry_profile import STRICT_ENTRY_VALUES, MODERATE_ENTRY_VALUES
        current = replace(backtest.DEFAULT_CONFIG, fixed_trade_notional=100.0)
        previous = replace(current, **STRICT_ENTRY_VALUES)
        self.metadata["engine_version"] = "multi_position_long_short_v6_cci_filter"
        self.metadata["config"] = asdict(previous)
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            _, info = self.load(config=current)
        self.assertEqual(set(info["changed_config_fields"]), set(MODERATE_ENTRY_VALUES))
        for field in MODERATE_ENTRY_VALUES:
            self.assertEqual(info["changed_config_fields"][field], {
                "baseline": STRICT_ENTRY_VALUES[field], "current": MODERATE_ENTRY_VALUES[field],
            })
        self.assertEqual(info["baseline_config_inferred_fields"], {})

    def test_execution_semantic_differences_are_rejected(self):
        changes = {
            "entry_regime_lag_bars": 0,
            "exit_policy": "sar_and_brackets",
            "position_model": "one_position_only",
            "entry_trigger": "false_to_true_edge",
            "short_collateral_model": "sale_proceeds_reusable",
            "allow_opposite_lots": False,
            "same_open_order_priority": ["short", "long"],
        }
        for name, different_value in changes.items():
            with self.subTest(field=name):
                original = self.metadata[name]
                self.metadata[name] = different_value
                self.write_metadata()
                with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
                    with self.assertRaisesRegex(ValueError, name):
                        self.load()
                self.metadata[name] = original
        self.write_metadata()

    def test_missing_execution_semantics_are_not_assumed_compatible(self):
        self.metadata.pop("entry_regime_lag_bars")
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            with self.assertRaisesRegex(ValueError, "entry_regime_lag_bars"):
                self.load()

    def test_different_recorded_data_hash_is_rejected(self):
        self.metadata["data_sha256"] = "c" * 64
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash):
            with self.assertRaisesRegex(ValueError, "data_sha256"):
                self.load()

    def test_legacy_metadata_without_data_hash_hashes_original_csv(self):
        self.metadata.pop("data_sha256")
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash) as hasher:
            summary, _ = self.load()
        self.assertEqual(len(summary), 2)
        self.assertEqual(hasher.call_args_list, [
            call(self.current_csv), call(self.previous_csv), call(self.summary_path),
        ])

    def test_legacy_original_csv_with_different_hash_is_rejected(self):
        self.metadata.pop("data_sha256")
        self.write_metadata()

        def mismatched_legacy_hash(path):
            return "c" * 64 if Path(path).resolve() == self.previous_csv.resolve() else self.fake_hash(path)

        with patch.object(backtest, "_file_sha256", side_effect=mismatched_legacy_hash):
            with self.assertRaisesRegex(ValueError, "data_sha256"):
                self.load()

    def test_legacy_metadata_without_hash_or_accessible_csv_is_rejected(self):
        self.metadata.pop("data_sha256")
        self.metadata["data_file"] = str(self.directory / "unavailable_original.csv")
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash) as hasher:
            with self.assertRaisesRegex(ValueError, "data_sha256"):
                self.load()
        self.assertEqual(hasher.call_args_list, [call(self.current_csv)])

    def test_recorded_matching_hash_does_not_require_original_csv_to_exist(self):
        self.metadata["data_file"] = str(self.directory / "unavailable_original.csv")
        self.write_metadata()
        with patch.object(backtest, "_file_sha256", side_effect=self.fake_hash) as hasher:
            summary, _ = self.load()
        self.assertEqual(len(summary), 2)
        self.assertEqual(hasher.call_args_list, [call(self.current_csv), call(self.summary_path)])


if __name__ == "__main__":
    unittest.main()
