"""Run the complete trading interval with a durable UTF-8 log.

This supervisor uses only the Python standard library. It does not change
strategy settings, retry failed runs, or connect to an exchange.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import traceback
from typing import TextIO


TAIPEI = timezone(timedelta(hours=8))


def run_logged(
    command: list[str],
    *,
    cwd: Path,
    log_dir: Path,
    console: TextIO | None = None,
) -> int:
    """Stream stdout/stderr to console and a unique file; preserve exit status."""
    console = sys.stdout if console is None else console
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(TAIPEI).strftime("%Y%m%d_%H%M%S_%f")
    log_path = (log_dir / f"launcher_{timestamp}_{os.getpid()}.log").resolve()
    environment = os.environ.copy()
    environment.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    with log_path.open("x", encoding="utf-8") as log:
        def emit(message: str) -> None:
            # Flush the file first so completed output survives a closed window.
            log.write(message)
            log.flush()
            console.write(message)
            console.flush()

        emit(f"Started: {datetime.now(TAIPEI).isoformat()}\n")
        emit(f"Python: {sys.executable}\n")
        emit(f"Working directory: {cwd.resolve()}\n")
        emit(f"Command: {subprocess.list2cmdline(command)}\n")
        emit(f"Execution log: {log_path}\n")
        emit("Please keep this window open until the command finishes.\n\n")
        process = None
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert process.stdout is not None
            for line in process.stdout:
                emit(line)
            return_code = process.wait()
        except KeyboardInterrupt:
            emit("\nInterrupted: the command was cancelled; results may be incomplete.\n")
            return_code = 130
        except OSError:
            emit(traceback.format_exc())
            return_code = 1
        finally:
            # A full disk or closed console can make error logging fail too.
            # Child cleanup must not depend on being able to print that error.
            if process is not None:
                try:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=10)
                finally:
                    if process.stdout is not None:
                        process.stdout.close()
        emit(f"\nFinished: {datetime.now(TAIPEI).isoformat()}\n")
        emit(f"Exit code: {return_code}\n")
        if return_code != 0:
            emit("ERROR: The command did not complete successfully. See the error above.\n")
        emit(f"Execution log saved to: {log_path}\n")
    return return_code


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    project_dir = Path(__file__).resolve().parent
    arguments = sys.argv[1:] if argv is None else argv
    explicit_leverage = any(arg.split("=", 1)[0] in {"--leverage", "--adaptive-leverage", "--no-adaptive-leverage"}
                            for arg in arguments)
    leverage_options = [] if explicit_leverage else ["--adaptive-leverage"]
    command = [
        sys.executable, "-E", "-s", "-B", "-X", "utf8", "-u",
        str(project_dir / "btc_exhaustive_backtest.py"), "--skip-tail", *leverage_options, *arguments,
    ]
    try:
        return run_logged(
            command, cwd=project_dir, log_dir=project_dir / "outputs" / "launcher_logs"
        )
    except OSError as exc:
        print(f"ERROR: Could not save the execution log or start the command: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
