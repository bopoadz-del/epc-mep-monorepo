"""The `threadforge-mcp` console script runs the MCP stdio server from an install."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path


def test_console_script_points_at_mcp_main():
    scripts = {ep.name: ep.value for ep in entry_points(group="console_scripts")}
    assert scripts.get("threadforge-mcp") == "threadforge.mcp_server:main"


def test_console_script_answers_tools_list_over_stdio(tmp_path, monkeypatch):
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    exe = shutil.which("threadforge-mcp", path=str(Path(sys.executable).parent))
    assert exe is not None, "threadforge-mcp is not installed beside this interpreter"
    request = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}) + "\n"
    proc = subprocess.run([exe], input=request, capture_output=True, text=True, timeout=120, check=True)
    reply = json.loads(proc.stdout.splitlines()[0])
    assert reply["id"] == 7
    names = {t["name"] for t in reply["result"]["tools"]}
    assert {"ingest_dexpi", "export_artefacts"} <= names
