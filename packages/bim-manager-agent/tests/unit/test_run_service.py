"""The one-service start script: migrate, run both, and fall when either falls."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
import yaml

from tests.conftest import REPO_ROOT

SCRIPT = "scripts/run_service.py"


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _stays_up(note) -> list[str]:
    """A process that runs until it is asked to stop, and writes down that it was."""
    return _python(
        "import signal, sys, time\n"
        f"note = {str(note)!r}\n"
        "def stop(*_):\n"
        "    open(note, 'a').write('stopped')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "open(note, 'w').write('up ')\n"
        "time.sleep(60)\n"
    )


def _ends_after(note, code: str) -> list[str]:
    """A process that waits until the other one is up, then runs ``code``."""
    return _python(
        "import os, signal, time\n"
        f"while not os.path.exists({str(note)!r}): time.sleep(0.02)\n"
        f"{code}"
    )


def _supervise(first, then, stop_seconds: float = 10.0) -> subprocess.Popen:
    # In a process of its own: the script takes over the process's signal handlers.
    code = (
        "import json, sys\n"
        "from scripts.run_service import Supervisor\n"
        "first, then, stop_seconds = json.loads(sys.argv[1])\n"
        "raise SystemExit(Supervisor(stop_seconds).run(first, then))\n"
    )
    return subprocess.Popen(
        [*_python(code), json.dumps([first, then, stop_seconds])], cwd=REPO_ROOT
    )


@pytest.mark.parametrize(
    ("ending", "expected"),
    [
        ("raise SystemExit(3)", 3),
        ("raise SystemExit(0)", 1),
        ("os.kill(os.getpid(), signal.SIGKILL)", 137),
    ],
    ids=["fails", "ends-cleanly", "is-killed"],
)
@pytest.mark.parametrize("dies", ["api", "worker"])
def test_one_process_ending_stops_the_other_and_the_script_fails(
    tmp_path, dies, ending, expected
):
    note = tmp_path / "survivor"
    survivor = "worker" if dies == "api" else "api"
    script = _supervise(
        _python("pass"), {dies: _ends_after(note, ending), survivor: _stays_up(note)}
    )
    assert script.wait(timeout=20) == expected
    assert note.read_text() == "up stopped"


def test_a_migration_that_fails_starts_nothing(tmp_path):
    note = tmp_path / "started"
    script = _supervise(_python("raise SystemExit(4)"), {"api": _stays_up(note)})
    assert script.wait(timeout=20) == 4
    assert not note.exists()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_reaches_both_processes_and_is_no_failure(tmp_path, signum):
    notes = [tmp_path / "api", tmp_path / "worker"]
    script = _supervise(_python("pass"), {n.name: _stays_up(n) for n in notes})
    _until(lambda: all(n.exists() and n.read_text() for n in notes))
    script.send_signal(signum)
    assert script.wait(timeout=20) == 0
    assert [n.read_text() for n in notes] == ["up stopped", "up stopped"]


def test_a_process_that_will_not_stop_is_killed(tmp_path):
    note = tmp_path / "pid"
    stubborn = _python(
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(note)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    script = _supervise(_python("pass"), {"worker": stubborn}, stop_seconds=0.5)
    _until(lambda: note.exists() and note.read_text())
    script.send_signal(signal.SIGTERM)
    assert script.wait(timeout=10) == 0
    with pytest.raises(ProcessLookupError):
        os.kill(int(note.read_text()), 0)


def _until(condition, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _child(pid: int, module: str) -> int | None:
    listing = subprocess.run(
        ["ps", "-ewwo", "pid=,ppid=,args="], capture_output=True, text=True, check=True
    ).stdout
    for line in listing.splitlines():
        child, parent, args = line.split(None, 2)
        if int(parent) == pid and f"-m {module}" in args:
            return int(child)
    return None


def test_the_real_service_migrates_serves_and_ends_with_its_worker(settings, no_redis):
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    script = subprocess.Popen(
        [sys.executable, SCRIPT], cwd=REPO_ROOT, env={**os.environ, "PORT": str(port)}
    )

    def health() -> dict | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as answer:
                return json.load(answer)
        except (urllib.error.URLError, ConnectionError):
            return None

    try:
        _until(lambda: health() is not None)
        assert health()["database"] == "ok"
        api, worker = _child(script.pid, "uvicorn"), _child(script.pid, "arq")
        assert api and worker

        os.kill(worker, signal.SIGKILL)
        assert script.wait(timeout=30) == 137
        assert health() is None, "the API outlived its worker"
    finally:
        script.kill()
        script.wait()


def test_the_render_blueprint_runs_api_and_worker_where_the_disk_is():
    blueprint = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    services = {s["name"]: s for s in blueprint["services"]}
    assert not [s for s in services.values() if s["type"] == "worker"]

    api = services["mep-judge-api"]
    assert api["dockerCommand"] == f"python {SCRIPT}"
    assert (REPO_ROOT / SCRIPT).is_file()
    env = {e["key"]: e.get("value") for e in api["envVars"]}
    mount = api["disk"]["mountPath"]
    assert env["MEPJ_UPLOAD_DIR"].startswith(mount) and env["MEPJ_ARTIFACTS_DIR"].startswith(mount)
    assert "MEPJ_REDIS_URL" in env
