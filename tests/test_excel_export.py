"""Regression checks for default Excel export and verified Downloads copies.

All destinations are temporary; these tests never write to the real Downloads.
"""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import btc_exhaustive_backtest as backtest


class ExcelCopyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="backtest_excel_test_")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.primary = self.directory / "run" / "backtest_report.xlsx"
        self.primary.parent.mkdir()
        self.primary.write_bytes(b"Excel test content\x00\x01\xff")

    def test_copy_creates_directory_and_verifies_identical_content(self):
        destination = self.directory / "downloads" / "new"
        copy = backtest.copy_excel_report(self.primary, destination)
        self.assertEqual(copy, destination / self.primary.name)
        self.assertEqual(copy.read_bytes(), self.primary.read_bytes())
        self.assertEqual(backtest._file_sha256(copy), backtest._file_sha256(self.primary))

    def test_collision_preserves_existing_file_and_uses_new_suffix(self):
        destination = self.directory / "downloads"
        destination.mkdir()
        existing = destination / self.primary.name
        existing.write_bytes(b"Do not overwrite this report")
        first_copy = backtest.copy_excel_report(self.primary, destination)
        second_copy = backtest.copy_excel_report(self.primary, destination)
        self.assertEqual(existing.read_bytes(), b"Do not overwrite this report")
        self.assertEqual(first_copy.name, "backtest_report_1.xlsx")
        self.assertEqual(second_copy.name, "backtest_report_2.xlsx")
        self.assertEqual(first_copy.read_bytes(), self.primary.read_bytes())
        self.assertEqual(second_copy.read_bytes(), self.primary.read_bytes())

    def test_same_directory_does_not_overwrite_original(self):
        copy = backtest.copy_excel_report(self.primary, self.primary.parent)
        self.assertEqual(copy.name, "backtest_report_1.xlsx")
        self.assertEqual(copy.read_bytes(), self.primary.read_bytes())

    def test_missing_source_error_contains_original_path(self):
        missing = self.directory / "missing.xlsx"
        with self.assertRaisesRegex(RuntimeError, "Excel 副本儲存失敗") as caught:
            backtest.copy_excel_report(missing, self.directory / "downloads")
        self.assertIn(str(missing), str(caught.exception))

    def test_unwritable_destination_reports_original_and_keeps_it(self):
        with patch.object(Path, "mkdir", side_effect=PermissionError("test permission denied")):
            with self.assertRaisesRegex(RuntimeError, "test permission denied") as caught:
                backtest.copy_excel_report(self.primary, self.directory / "downloads")
        self.assertIn(str(self.primary), str(caught.exception))
        self.assertTrue(self.primary.is_file())

    def test_content_mismatch_removes_only_new_failed_copy(self):
        destination = self.directory / "downloads"
        with patch.object(backtest, "_file_sha256", side_effect=["original", "different"]):
            with self.assertRaisesRegex(RuntimeError, "內容不一致"):
                backtest.copy_excel_report(self.primary, destination)
        self.assertTrue(self.primary.is_file())
        self.assertFalse((destination / self.primary.name).exists())


class ExcelExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="backtest_excel_export_test_")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.run_dir = self.directory / "run"
        self.run_dir.mkdir()
        self.run_timestamp = "2026-10-06T05:00:00+00:00"
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps({"run_timestamp_utc": self.run_timestamp}), encoding="utf-8"
        )

    @staticmethod
    def fake_builder(command, **kwargs):
        output_path = Path(command[command.index("--output-path") + 1])
        output_path.write_bytes(b"Excel builder result\x01\xff")

    def test_export_without_copy_argument_automatically_copies_to_downloads(self):
        expected_copy = self.directory / "mock_downloads" / "report.xlsx"
        with patch.object(backtest.subprocess, "run", side_effect=self.fake_builder) as builder:
            with patch.object(backtest, "copy_excel_report", return_value=expected_copy) as copier:
                with redirect_stdout(StringIO()):
                    primary = backtest.export_excel_report(self.run_dir, runtime="mock_node.exe")
        copier.assert_called_once_with(primary, Path.home() / "Downloads")
        self.assertTrue(primary.is_file())
        command = builder.call_args.args[0]
        self.assertEqual(Path(command[command.index("--source-dir") + 1]), self.run_dir)
        manifest = json.loads((self.run_dir / "excel_export.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["primary_path"], str(primary))
        self.assertEqual(manifest["copy_path"], str(expected_copy))
        self.assertEqual(manifest["run_timestamp_utc"], self.run_timestamp)
        self.assertEqual(manifest["copy_status"], "complete")

    def test_export_to_custom_directory_copies_identical_file_and_prints_paths(self):
        destination = self.directory / "downloads"
        console = StringIO()
        with patch.object(backtest.subprocess, "run", side_effect=self.fake_builder):
            with redirect_stdout(console):
                primary = backtest.export_excel_report(self.run_dir, runtime="mock_node.exe", copy_dir=destination)
        copy = destination / primary.name
        self.assertEqual(primary.read_bytes(), copy.read_bytes())
        self.assertIn(str(primary), console.getvalue())
        self.assertIn(str(copy), console.getvalue())

    def test_explicit_none_skips_copy_and_records_null(self):
        console = StringIO()
        with patch.object(backtest.subprocess, "run", side_effect=self.fake_builder):
            with patch.object(backtest, "copy_excel_report") as copier:
                with redirect_stdout(console):
                    primary = backtest.export_excel_report(self.run_dir, runtime="mock_node.exe", copy_dir=None)
        copier.assert_not_called()
        manifest = json.loads((self.run_dir / "excel_export.json").read_text(encoding="utf-8"))
        self.assertTrue(primary.is_file())
        self.assertIsNone(manifest["copy_path"])
        self.assertEqual(manifest["copy_status"], "disabled")
        self.assertIn("--no-excel-copy", console.getvalue())

    def test_copy_failure_preserves_primary_and_failure_record(self):
        with patch.object(backtest.subprocess, "run", side_effect=self.fake_builder):
            with patch.object(backtest, "copy_excel_report", side_effect=RuntimeError("copy permission denied")):
                with redirect_stdout(StringIO()):
                    with self.assertRaisesRegex(RuntimeError, "copy permission denied"):
                        backtest.export_excel_report(self.run_dir, runtime="mock_node.exe", copy_dir=self.directory / "downloads")
        manifest = json.loads((self.run_dir / "excel_export.json").read_text(encoding="utf-8"))
        self.assertTrue(Path(manifest["primary_path"]).is_file())
        self.assertIsNone(manifest["copy_path"])
        self.assertEqual(manifest["copy_status"], "failed")
        self.assertIn("copy permission denied", manifest["copy_error"])

    def test_builder_failure_does_not_claim_excel_success(self):
        with patch.object(backtest.subprocess, "run", side_effect=OSError("builder unavailable")):
            with patch.object(backtest, "copy_excel_report") as copier:
                with redirect_stdout(StringIO()):
                    with self.assertRaisesRegex(RuntimeError, "Excel 匯出失敗"):
                        backtest.export_excel_report(self.run_dir, runtime="mock_node.exe", copy_dir=None)
        copier.assert_not_called()
        self.assertFalse((self.run_dir / "excel_export.json").exists())


class ExcelCliTests(unittest.TestCase):
    @staticmethod
    def args(*flags):
        with patch.object(sys, "argv", ["btc_exhaustive_backtest.py", *flags]):
            return backtest.parse_args()

    def test_default_exports_excel_and_downloads_copy(self):
        args = self.args()
        self.assertFalse(args.no_excel)
        self.assertFalse(args.no_excel_copy)
        self.assertEqual(args.excel_copy_dir, Path.home() / "Downloads")

    def test_explicit_flags(self):
        self.assertTrue(self.args("--no-excel").no_excel)
        args = self.args("--no-excel-copy")
        self.assertTrue(args.no_excel_copy)
        self.assertFalse(args.no_excel)
        self.assertEqual(self.args("--excel-copy-dir", "reports").excel_copy_dir, Path("reports"))

    def run_mock_main(self, directory, *flags):
        args = self.args("--output-dir", str(directory), *flags)
        raw = pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=12, freq="h", tz="UTC")})
        # The real calendar-window validation has its own six-year regression
        # tests. Keep this fixture tiny while exercising main's actual export
        # branches, including a three-bar OOS sample after the history cutoff.
        window = {
            "history_start": raw.timestamp.iloc[0],
            "indicator_history_end_exclusive": raw.timestamp.iloc[2],
            "trade_start": raw.timestamp.iloc[2],
            "trade_end_exclusive": raw.timestamp.iloc[-1] + pd.Timedelta(hours=1),
            "trade_start_index": 2,
            "trade_end_index_exclusive": len(raw),
        }
        open_columns = [
            "strategy", "position_id", "side", "entry_time", "entry_price", "quantity",
            "notional_at_entry", "stop_price", "take_profit_price", "mark_price", "entry_fee",
            "unrealized_gross_pnl", "unrealized_pnl",
        ]
        equity = pd.DataFrame({"timestamp": raw.timestamp.iloc[2:], "equity": 10_000.0})
        for side in ("long", "short"):
            for suffix in ("position_count", "entries_count", "entry_attempts", "entries_rejected_cash"):
                equity[f"{side}_{suffix}"] = 0
        equity["long_entry_notional_locked"] = 0.0
        equity["short_collateral"] = 0.0
        equity.attrs["open_positions"] = pd.DataFrame(columns=open_columns)
        spec = backtest.StrategySpec("A_MACD", "A", ("MACD",), False, False)
        stats = {
            "final_equity": 10_000.0, "total_return_pct": 0.0,
            "sharpe_hourly_annualized": 0.0, "max_drawdown_pct": 0.0,
            "round_trips": 0, "long_round_trips": 0, "short_round_trips": 0,
        }
        console = StringIO()
        with patch.object(backtest, "parse_args", return_value=args), \
             patch.object(backtest, "ensure_excel_runtime", return_value=Path("mock_node.exe")) as preflight, \
             patch.object(backtest, "build_strategy_specs", return_value=[spec]), \
             patch.object(backtest, "load_ohlcv", return_value=raw), \
             patch.object(backtest, "resolve_trade_window", return_value=window), \
             patch.object(backtest, "prepare_data", return_value=raw), \
             patch.object(backtest, "run_backtest", return_value=(pd.DataFrame(), equity)), \
             patch.object(backtest, "metrics", return_value=stats), \
             patch.object(backtest, "_file_sha256", return_value="mock-data-sha256"), \
             patch.object(backtest, "export_excel_report") as exporter, \
             redirect_stdout(console):
            backtest.main()
        self.assertEqual(len(pd.read_csv(directory / "direction_diagnostics.csv")), 4)
        self.assertTrue(pd.read_csv(directory / "baseline_comparison.csv").empty)
        return args, preflight, exporter, console.getvalue()

    def test_main_default_calls_excel_export_with_downloads_copy(self):
        with TemporaryDirectory(prefix="backtest_excel_main_test_") as directory:
            args, preflight, exporter, _ = self.run_mock_main(Path(directory))
        preflight.assert_called_once_with()
        exporter.assert_called_once_with(args.output_dir, runtime=Path("mock_node.exe"), copy_dir=Path.home() / "Downloads")

    def test_main_no_copy_still_automatically_exports_excel(self):
        with TemporaryDirectory(prefix="backtest_excel_main_test_") as directory:
            args, preflight, exporter, _ = self.run_mock_main(Path(directory), "--no-excel-copy")
        preflight.assert_called_once_with()
        exporter.assert_called_once_with(args.output_dir, runtime=Path("mock_node.exe"), copy_dir=None)

    def test_main_no_excel_explicitly_announces_skip(self):
        with TemporaryDirectory(prefix="backtest_excel_main_test_") as directory:
            _, preflight, exporter, console = self.run_mock_main(Path(directory), "--no-excel")
        preflight.assert_not_called()
        exporter.assert_not_called()
        self.assertIn("--no-excel", console)
        self.assertIn("本次停用 Excel", console)


if __name__ == "__main__":
    unittest.main()
