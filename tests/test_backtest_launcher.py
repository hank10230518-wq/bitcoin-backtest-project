"""Launcher regression checks using tiny child processes, never real backtests.

All logs stay in temporary directories. These tests do not write Downloads,
fetch market data, or run the 45-strategy study.
"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import launch_backtest as launcher


class FlushRecordingConsole(StringIO):
    def __init__(self):
        super().__init__()
        self.flush_count = 0

    def flush(self):
        self.flush_count += 1
        super().flush()


class FailingChildOutputConsole(StringIO):
    """Accept headers, then reject both the child line and error reporting."""

    def __init__(self):
        super().__init__()
        self.failed = False

    def write(self, text):
        if text == "child output before console failure\n":
            self.failed = True
        if self.failed:
            raise OSError("controlled console write failure")
        return super().write(text)


class InterruptingChildOutput(StringIO):
    def __next__(self):
        raise KeyboardInterrupt


class LoggedChildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="backtest_launcher_test_")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.log_dir = self.directory / "logs"
        self.console = FlushRecordingConsole()

    def run_child(self, source):
        return launcher.run_logged(
            [sys.executable, "-c", source],
            cwd=self.directory,
            log_dir=self.log_dir,
            console=self.console,
        )

    def read_only_log(self):
        logs = list(self.log_dir.glob("launcher_*.log"))
        self.assertEqual(len(logs), 1)
        return logs[0].read_text(encoding="utf-8")

    def test_stdout_and_stderr_chinese_are_teed_and_flushed(self):
        code = self.run_child(
            "import sys; "
            "print('標準輸出：啟動成功', flush=True); "
            "print('標準錯誤：保留訊息', file=sys.stderr, flush=True)"
        )
        self.assertEqual(code, 0)
        log = self.read_only_log()
        for message in ("標準輸出：啟動成功", "標準錯誤：保留訊息"):
            self.assertIn(message, log)
            self.assertIn(message, self.console.getvalue())
        self.assertIn(str(self.directory), log)
        self.assertIn(sys.executable, log)
        self.assertIn("Exit code: 0", log)
        self.assertGreaterEqual(self.console.flush_count, 2)

    def test_child_exit_seven_is_preserved_and_logged(self):
        code = self.run_child("import sys; print('controlled failure'); sys.exit(7)")
        self.assertEqual(code, 7)
        log = self.read_only_log()
        self.assertIn("controlled failure", log)
        self.assertIn("Exit code: 7", log)

    def test_missing_executable_is_nonzero_and_error_is_persisted(self):
        missing = self.directory / "missing_python_executable.exe"
        code = launcher.run_logged(
            [str(missing)],
            cwd=self.directory,
            log_dir=self.log_dir,
            console=self.console,
        )
        self.assertNotEqual(code, 0)
        log = self.read_only_log()
        self.assertIn(str(missing), log)
        self.assertTrue("error" in log.lower() or "traceback" in log.lower())
        self.assertIn(f"Exit code: {code}", log)

    def test_two_runs_create_distinct_logs_without_overwriting(self):
        self.assertEqual(self.run_child("print('first unique run')"), 0)
        first_logs = list(self.log_dir.glob("launcher_*.log"))
        self.assertEqual(len(first_logs), 1)
        first_log = first_logs[0]
        original = first_log.read_bytes()
        self.assertEqual(self.run_child("print('second unique run')"), 0)
        logs = list(self.log_dir.glob("launcher_*.log"))
        self.assertEqual(len(logs), 2)
        self.assertEqual(first_log.read_bytes(), original)
        second_log = next(path for path in logs if path != first_log)
        self.assertIn("second unique run", second_log.read_text(encoding="utf-8"))

    def test_child_receives_requested_cwd_and_utf8_environment(self):
        code = self.run_child(
            "import os; print(os.getcwd()); "
            "print('PYTHONUTF8=' + os.environ.get('PYTHONUTF8', '')); "
            "print('PYTHONIOENCODING=' + os.environ.get('PYTHONIOENCODING', '')); "
            "print('PYTHONUNBUFFERED=' + os.environ.get('PYTHONUNBUFFERED', ''))"
        )
        self.assertEqual(code, 0)
        log = self.read_only_log()
        for message in (
            str(self.directory),
            "PYTHONUTF8=1",
            "PYTHONIOENCODING=utf-8",
            "PYTHONUNBUFFERED=1",
        ):
            self.assertIn(message, log)

    def test_repeated_console_write_failure_still_reclaims_child_and_pipe(self):
        child_output = StringIO("child output before console failure\n")
        process = MagicMock()
        process.stdout = child_output
        process.poll.return_value = None
        process.wait.return_value = 0
        failing_console = FailingChildOutputConsole()
        with patch.object(launcher.subprocess, "Popen", return_value=process):
            try:
                result = launcher.run_logged(
                    [sys.executable, "-c", "print('mock child only')"],
                    cwd=self.directory,
                    log_dir=self.log_dir,
                    console=failing_console,
                )
            except OSError as exc:
                self.assertIn("controlled console write failure", str(exc))
            else:
                self.assertNotEqual(result, 0)
        self.assertTrue(failing_console.failed)
        process.terminate.assert_called()
        process.wait.assert_called()
        self.assertTrue(child_output.closed)
        self.assertIn("child output before console failure", self.read_only_log())

    def test_keyboard_interrupt_returns_130_and_reclaims_child_and_pipe(self):
        child_output = InterruptingChildOutput()
        process = MagicMock()
        process.stdout = child_output
        process.poll.return_value = None
        process.wait.return_value = 0
        with patch.object(launcher.subprocess, "Popen", return_value=process):
            result = launcher.run_logged(
                [sys.executable, "-c", "print('mock child only')"],
                cwd=self.directory,
                log_dir=self.log_dir,
                console=self.console,
            )
        self.assertEqual(result, 130)
        process.terminate.assert_called()
        process.wait.assert_called()
        self.assertTrue(child_output.closed)
        self.assertIn("Exit code: 130", self.read_only_log())


class LauncherMainTests(unittest.TestCase):
    def test_main_passes_arguments_as_distinct_items_and_preserves_exit_code(self):
        arguments = [
            "--csv", "C:\\資料 路徑\\BTC_USDT.csv",
            "--output-dir", "C:\\研究 報告\\new results",
            "--strategy", "A_MACD",
            "--excel-copy-dir", "C:\\Users\\USER\\Downloads 測試",
        ]
        script_dir = Path(launcher.__file__).resolve().parent
        with patch.object(launcher, "run_logged", return_value=7) as logged:
            result = launcher.main(arguments)
        self.assertEqual(result, 7)
        logged.assert_called_once()
        command = logged.call_args.args[0]
        self.assertEqual(command[:4], [sys.executable, "-X", "utf8", "-u"])
        self.assertEqual(Path(command[4]), script_dir / "btc_exhaustive_backtest.py")
        self.assertEqual(command[5:], arguments)
        self.assertEqual(logged.call_args.kwargs["cwd"], script_dir)
        self.assertEqual(logged.call_args.kwargs["log_dir"], script_dir / "outputs" / "launcher_logs")
        self.assertEqual(arguments[1], "C:\\資料 路徑\\BTC_USDT.csv")

    def test_main_none_reads_sys_argv_without_injecting_backtest_defaults(self):
        with patch.object(sys, "argv", ["launch_backtest.py", "--help"]):
            with patch.object(launcher, "run_logged", return_value=0) as logged:
                self.assertEqual(launcher.main(), 0)
        self.assertEqual(logged.call_args.args[0][5:], ["--help"])

    def test_main_log_creation_oserror_returns_one(self):
        output = StringIO()
        with patch.object(launcher, "run_logged", side_effect=PermissionError("controlled log creation failure")):
            with redirect_stdout(output), redirect_stderr(output):
                result = launcher.main(["--help"])
        self.assertEqual(result, 1)
        self.assertIn("controlled log creation failure", output.getvalue())


if __name__ == "__main__":
    unittest.main()
