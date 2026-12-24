"""The databases the registry tests run on, and the two checks they share with ``scripts/acceptance.py``.

``TF_POSTGRES_URL`` names a running PostgreSQL, as in CI. Without it a private server
is started from the installed PostgreSQL binaries and stopped at exit.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import text

from threadforge.persist import apply_migrations, connect, sqlite_url


def _pg_bin() -> Path:
    initdb = shutil.which("initdb") or next(
        (str(path) for path in sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"), reverse=True)), None
    )
    if initdb is None:
        raise RuntimeError("set TF_POSTGRES_URL, or install PostgreSQL (initdb was not found)")
    return Path(initdb).parent


@cache
def postgres_url() -> str:
    """A live PostgreSQL server, never a stand-in."""
    given = os.environ.get("TF_POSTGRES_URL")
    if given:
        return given
    bindir = _pg_bin()
    root = Path(tempfile.mkdtemp(prefix="tf-pg-"))
    data, port = root / "data", os.environ.get("TF_PGPORT", "55433")

    def run(tool: str, *args: str) -> None:
        subprocess.run([str(bindir / tool), *args], check=True, stdout=subprocess.DEVNULL)

    run("initdb", "-D", str(data), "--auth=trust", "--no-sync", "-U", "tf")
    run("pg_ctl", "-D", str(data), "-o", f"-p {port} -k {root}", "-l", str(root / "pg.log"), "-w", "start")
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    atexit.register(run, "pg_ctl", "-D", str(data), "-m", "fast", "stop")
    run("createdb", "-h", str(root), "-p", port, "-U", "tf", "threadforge")
    return f"postgresql+psycopg://tf@/threadforge?host={root}&port={port}"


def migrate_both(sqlite_path: Path) -> dict[str, Any]:
    """The same migrations on SQLite and on PostgreSQL."""
    return {
        "sqlite": apply_migrations(sqlite_url(sqlite_path)),
        "postgres": apply_migrations(postgres_url()),
    }


def audit_mutation_blocked(url: str) -> dict[str, bool]:
    """UPDATE and DELETE on audit_events must raise (append-only)."""
    engine = connect(url)
    blocked = {"update": False, "delete": False}
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_events(ts, role, action, resource, payload) "
                    "VALUES ('t', 'admin', 'probe', 'audit', '{}')"
                )
            )
        for kind, sql in (
            ("update", "UPDATE audit_events SET action='mutated' WHERE action='probe'"),
            ("delete", "DELETE FROM audit_events WHERE action='probe'"),
        ):
            try:
                with engine.begin() as conn:
                    conn.execute(text(sql))
            except Exception:  # noqa: BLE001
                blocked[kind] = True
    finally:
        engine.dispose()
    return blocked
