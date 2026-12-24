"""Run the API and its worker as one service, for platforms where a disk has one owner.

The worker opens the files the API stored, so both need the same disk. Compose
gives them a shared volume. A platform that attaches a disk to exactly one
service (Render) leaves one way: both processes in that service.

This migrates the database, starts both, passes a stop signal on to them, and
ends with a non-zero code as soon as either one is gone. Half a service answers
health checks and judges nothing; ending it is what makes the platform start a
whole one.

Run: python scripts/run_service.py    (PORT selects the API's port, default 8000)
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: How long the processes get to stop before they are killed. Render waits 30 s
#: after its own stop signal, and this has to be over by then.
STOP_SECONDS = 20.0
POLL_SECONDS = 0.1

Command = list[str]


def migrate_command() -> Command:
    return [sys.executable, "-m", "alembic", "upgrade", "head"]


def service_commands(port: str) -> dict[str, Command]:
    return {
        "api": [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "0.0.0.0", "--port", port,
            # An open event stream never ends by itself, and without a limit the
            # API would wait for it until it is killed.
            "--timeout-graceful-shutdown", "10",
        ],
        "worker": [sys.executable, "-m", "arq", "app.worker.tasks.WorkerSettings"],
    }


class Supervisor:
    """Runs a step to its end, then a set of processes that must all stay up."""

    def __init__(self, stop_seconds: float = STOP_SECONDS):
        self._stop_seconds = stop_seconds
        self._stop_requested = False
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, self._request_stop)

    def _request_stop(self, signum: int, _frame: object) -> None:
        self._stop_requested = True

    def run(self, first: Command, then: dict[str, Command]) -> int:
        code = self._supervise({"migrate": first})
        if code != 0 or self._stop_requested:
            return code
        # A service process is not supposed to end, so ending well is a fault too.
        return self._supervise(then) or (0 if self._stop_requested else 1)

    def _supervise(self, commands: dict[str, Command]) -> int:
        """Run until one process ends or a stop is requested, then stop the rest.

        Returns 0 for a requested stop, otherwise the exit code of the process
        that ended first (128 + n for one killed by signal n).
        """
        running: dict[str, subprocess.Popen[bytes]] = {}
        try:
            for name, command in commands.items():
                running[name] = subprocess.Popen(command, cwd=ROOT)
            while not self._stop_requested:
                for name, process in running.items():
                    code = process.poll()
                    if code is not None:
                        print(f"run_service: {name} ended with code {code}", flush=True)
                        return code if code >= 0 else 128 - code
                time.sleep(POLL_SECONDS)
            print("run_service: stopping", flush=True)
            return 0
        finally:
            self._stop(running)

    def _stop(self, running: dict[str, subprocess.Popen[bytes]]) -> None:
        for process in running.values():
            process.terminate()
        deadline = time.monotonic() + self._stop_seconds
        for name, process in running.items():
            try:
                process.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                print(f"run_service: {name} did not stop in time, killing it", flush=True)
                process.kill()
                process.wait()


def main() -> int:
    return Supervisor().run(migrate_command(), service_commands(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    raise SystemExit(main())
