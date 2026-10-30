"""Calendar indicator-only history and latter-period execution regression tests.

These tests use synthetic data and temporary outputs, never real Downloads or
exchange requests.
"""

from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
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


def hourly_history(start="2020-10-01 05:00", years=6, extra_hours=0):
    first = pd.Timestamp(start, tz="UTC")
    end = first + pd.DateOffset(years=years) + pd.Timedelta(hours=extra_hours)
    return pd.DataFrame({"timestamp": pd.date_range(first, end, inclusive="left", freq="h")})


class TradeWindowTests(unittest.TestCase):
    def setUp(self):
        self.config = backtest.Config()
        self.data = hourly_history()

    def test_default_is_three_calendar_years_history_then_three_trading(self):
        window = backtest.resolve_trade_window(self.data, self.config)
        self.assertEqual(window["history_start"], pd.Timestamp("2020-10-01 05:00", tz="UTC"))
        self.assertEqual(window["trade_start"], pd.Timestamp("2023-10-01 05:00", tz="UTC"))
        self.assertEqual(window["indicator_history_end_exclusive"], window["trade_start"])
        self.assertEqual(window["trade_end_exclusive"], pd.Timestamp("2026-10-01 05:00", tz="UTC"))
        self.assertEqual(window["trade_end_index_exclusive"], len(self.data))
        self.assertTrue((self.data.timestamp.iloc[:window["trade_start_index"]] < window["trade_start"]).all())

    def test_calendar_split_is_not_fifty_percent_of_rows(self):
        window = backtest.resolve_trade_window(self.data, self.config)
        self.assertNotEqual(window["trade_start_index"], len(self.data) // 2)
        self.assertEqual(self.data.timestamp.iloc[window["trade_start_index"]], window["trade_start"])

    def test_last_hour_covers_exclusive_end(self):
        window = backtest.resolve_trade_window(self.data, self.config)
        self.assertEqual(self.data.timestamp.iloc[-1] + pd.Timedelta(hours=1), window["trade_end_exclusive"])

    def test_missing_final_hour_is_insufficient_history(self):
        with self.assertRaisesRegex(ValueError, "歷史資料不足"):
            backtest.resolve_trade_window(self.data.iloc[:-1], self.config)

    def test_extra_candles_are_excluded_by_end_index(self):
        extra = hourly_history(extra_hours=5)
        window = backtest.resolve_trade_window(extra, self.config)
        self.assertEqual(window["trade_end_index_exclusive"], len(self.data))
        self.assertEqual(extra.timestamp.iloc[window["trade_end_index_exclusive"]], window["trade_end_exclusive"])

    def test_leap_day_uses_calendar_offsets(self):
        data = hourly_history("2020-02-29 12:00")
        window = backtest.resolve_trade_window(data, self.config)
        self.assertEqual(window["trade_start"], pd.Timestamp("2023-02-28 12:00", tz="UTC"))
        self.assertEqual(window["trade_end_exclusive"], pd.Timestamp("2026-02-28 12:00", tz="UTC"))

    def test_configurable_history_and_trade_calendar_years(self):
        config = replace(self.config, indicator_history_years=1, trading_years=2)
        window = backtest.resolve_trade_window(hourly_history(years=3), config)
        self.assertEqual(window["trade_start"], pd.Timestamp("2021-10-01 05:00", tz="UTC"))
        self.assertEqual(window["trade_end_exclusive"], pd.Timestamp("2023-10-01 05:00", tz="UTC"))

    def test_duplicate_or_unsorted_timestamps_are_rejected(self):
        duplicate = self.data.copy()
        duplicate.loc[1, "timestamp"] = duplicate.loc[0, "timestamp"]
        with self.assertRaisesRegex(ValueError, "嚴格遞增"):
            backtest.resolve_trade_window(duplicate, self.config)
        unsorted = self.data.iloc[[1, 0, *range(2, len(self.data))]]
        with self.assertRaisesRegex(ValueError, "嚴格遞增"):
            backtest.resolve_trade_window(unsorted, self.config)

    def test_empty_missing_timestamp_or_invalid_years_are_rejected(self):
        for data in (pd.DataFrame(), pd.DataFrame({"other": [1, 2]})):
            with self.assertRaisesRegex(ValueError, "timestamp"):
                backtest.resolve_trade_window(data, self.config)
        for name in ("indicator_history_years", "trading_years"):
            for value in (0, -1, 1.5, True):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, "正整數"):
                    backtest.resolve_trade_window(self.data, replace(self.config, **{name: value}))


class TradeWindowCliTests(unittest.TestCase):
    @staticmethod
    def args(*flags):
        with patch.object(sys, "argv", ["btc_exhaustive_backtest.py", *flags]):
            return backtest.parse_args()

    def test_cli_overrides_calendar_years_and_keeps_editable_indicators(self):
        config = backtest.config_from_args(self.args(
            "--indicator-history-years", "2", "--trading-years", "4", "--bb-period", "22",
            "--trade-notional", "150", "--fee-bps", "8", "--slippage-bps", "3",
            "--no-entry-sar-confirmation",
        ))
        self.assertEqual(config.indicator_history_years, 2)
        self.assertEqual(config.trading_years, 4)
        self.assertEqual(config.bb_period, 22)
        self.assertEqual(config.fixed_trade_notional, 150)
        self.assertEqual(config.fee_rate, 0.0008)
        self.assertEqual(config.slippage_rate, 0.0003)
        self.assertFalse(config.entry_sar_confirmation)

    def test_removed_exit_options_are_not_silently_accepted(self):
        for flags in (
            ("--stop-loss-mode", "atr"), ("--max-holding-hours", "100"),
            ("--hourly-loss-limit", "0.1"), ("--cooldown-hours", "0"),
            ("--psar-exit-gap-bps", "5"), ("--rsi-bb-exit",), ("--risk-sizing",),
        ):
            with self.subTest(flags=flags), redirect_stdout(StringIO()):
                with patch("sys.stderr", new_callable=StringIO), self.assertRaises(SystemExit):
                    self.args(*flags)

    def test_cli_overrides_short_switch_and_countertrend_confirmation(self):
        config = backtest.config_from_args(self.args(
            "--no-shorts", "--countertrend-volume-multiple", "4",
            "--no-countertrend-direction-confirmation",
        ))
        self.assertFalse(config.shorts_enabled)
        self.assertEqual(config.countertrend_volume_multiple, 4.0)
        self.assertFalse(config.countertrend_direction_confirmation)
        self.assertEqual(config.entry_volume_multiple, backtest.DEFAULT_CONFIG.entry_volume_multiple)
        self.assertEqual(config.max_stop_loss_pct, 0.05)
        self.assertEqual(config.take_profit_pct, 0.05)

    def test_cli_omissions_keep_editable_v3_defaults_and_explicit_flags_enable(self):
        edited = replace(backtest.DEFAULT_CONFIG, shorts_enabled=False,
                         countertrend_volume_multiple=3.5, countertrend_direction_confirmation=False)
        with patch.object(backtest, "DEFAULT_CONFIG", edited):
            config = backtest.config_from_args(self.args())
            self.assertEqual(config, edited)
            enabled = backtest.config_from_args(self.args("--shorts", "--countertrend-direction-confirmation"))
        self.assertTrue(enabled.shorts_enabled)
        self.assertTrue(enabled.countertrend_direction_confirmation)
        self.assertEqual(enabled.countertrend_volume_multiple, 3.5)

    def test_legacy_comparison_fails_before_reading_its_config_or_files(self):
        args = self.args("--comparison-study", "does_not_exist")
        with patch.object(backtest, "parse_args", return_value=args):
            with patch.object(backtest, "load_ohlcv") as loader:
                with self.assertRaisesRegex(ValueError, "不相容"):
                    backtest.main()
        loader.assert_not_called()

    def test_main_passes_only_latter_period_start_and_exports_open_lots(self):
        raw = hourly_history(extra_hours=4)
        window = backtest.resolve_trade_window(raw, backtest.Config())
        spec = backtest.StrategySpec("A_MACD", "A", ("MACD",), False, False)
        stats = {
            "final_equity": 10_000.0, "total_return_pct": 0.0,
            "sharpe_hourly_annualized": 0.0, "max_drawdown_pct": 0.0,
            "round_trips": 0, "long_round_trips": 0, "short_round_trips": 0,
        }
        open_columns = [
            "entry_time", "entry_price", "quantity", "notional_at_entry", "stop_price",
            "take_profit_price", "mark_price", "entry_fee", "unrealized_gross_pnl", "unrealized_pnl",
        ]

        def fake_backtest(data, strategy, config, start):
            equity = pd.DataFrame({"timestamp": data.timestamp.iloc[start:].to_numpy(), "equity": config.initial_cash})
            for side in ("long", "short"):
                for suffix in ("position_count", "entries_count", "entry_attempts", "entries_rejected_cash"):
                    equity[f"{side}_{suffix}"] = 0
            equity["long_entry_notional_locked"] = 0.0
            equity["short_collateral"] = 0.0
            equity.attrs["open_positions"] = pd.DataFrame(columns=open_columns)
            return pd.DataFrame(columns=["entry_time", "exit_time", "net_pnl"]), equity

        with TemporaryDirectory(prefix="backtest_window_test_") as temporary:
            directory = Path(temporary)
            args = self.args("--no-excel", "--output-dir", str(directory))
            with ExitStack() as stack:
                stack.enter_context(patch.object(backtest, "parse_args", return_value=args))
                stack.enter_context(patch.object(backtest, "load_ohlcv", return_value=raw))
                stack.enter_context(patch.object(backtest, "build_strategy_specs", return_value=[spec]))
                prepare = stack.enter_context(patch.object(backtest, "prepare_data", side_effect=lambda data, config: data))
                runner = stack.enter_context(patch.object(backtest, "run_backtest", side_effect=fake_backtest))
                stack.enter_context(patch.object(backtest, "metrics", return_value=stats))
                stack.enter_context(patch.object(backtest, "_file_sha256", return_value="mock-data-sha256"))
                exporter = stack.enter_context(patch.object(backtest, "export_excel_report"))
                stack.enter_context(redirect_stdout(StringIO()))
                backtest.main()
            exporter.assert_not_called()
            prepared = prepare.call_args.args[0]
            self.assertEqual(len(prepared), window["trade_end_index_exclusive"])
            self.assertLess(prepared.timestamp.iloc[-1], window["trade_end_exclusive"])
            full_call, oos_call = runner.call_args_list
            self.assertEqual(full_call.args[3], window["trade_start_index"])
            trade_bars = len(prepared) - window["trade_start_index"]
            self.assertEqual(oos_call.args[3], window["trade_start_index"] + int(trade_bars * 0.7))
            full_equity = pd.read_csv(directory / "equity_A_MACD.csv")
            self.assertEqual(pd.Timestamp(full_equity.timestamp.iloc[0]), window["trade_start"])
            for suffix in ("", "_oos"):
                self.assertEqual(list(pd.read_csv(directory / f"open_positions_A_MACD{suffix}.csv").columns), open_columns)
            metadata = json.loads((directory / "run_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["engine_version"], "multi_position_long_short_v6_cci_filter")
            self.assertEqual(metadata["entry_filter_policy"], {
                "cci": {"enabled": True, "period": 20, "typical_price": "(high + low + close) / 3",
                        "mean_deviation": "mean(abs(window_typical_price - current_window_mean))",
                        "scaling_constant": 0.015, "long_max": -50.0, "short_min": 50.0,
                        "comparison": "inclusive_state_not_crossover", "unavailable_values": "fail_closed_when_enabled",
                        "scope": "all_A_B_C_D_entries_not_a_strategy_component"},
                "sar": {"role": "standalone_and_combination_entry_component", "shared_confirmation_enabled": False},
            })
            self.assertEqual(metadata["risk_short_policy"], {
                "enabled": True, "regime": "risk", "volume_multiple": 2.0,
                "direction_confirmation": True, "direction_reference": "previous_close",
            })
            self.assertEqual(metadata["position_direction"], "long_short")
            self.assertEqual(metadata["entry_regime_lag_bars"], 1)
            self.assertEqual(metadata["countertrend_policy"], {
                "long_regime": "bear", "short_regime": "bull", "volume_multiple": 2.0,
                "direction_confirmation": True, "direction_reference": "previous_close",
            })
            self.assertEqual(metadata["regime_short_entry_states"], ["bull", "bear", "choppy"])
            self.assertEqual(metadata["short_collateral_model"], "full_notional_reserved_no_reusable_sale_proceeds")
            self.assertTrue(metadata["allow_opposite_lots"])
            self.assertEqual(metadata["same_open_order_priority"], ["long", "short"])
            self.assertEqual(metadata["exit_policy"], "fixed_brackets_only")
            self.assertEqual(metadata["position_model"], "independent_lots")
            self.assertEqual(metadata["entry_trigger"], "every_eligible_bar")
            self.assertEqual(metadata["trade_bars"], trade_bars)
            self.assertEqual(pd.Timestamp(metadata["trading_start"]), window["trade_start"])
            self.assertNotIn("entry_filter_comparison", metadata)


if __name__ == "__main__":
    unittest.main()
