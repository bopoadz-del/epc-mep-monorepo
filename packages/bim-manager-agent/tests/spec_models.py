"""Stand-ins for the language model, shared by the rule tests. None calls out.

``ScriptedModel`` replaces the client: it returns prepared answers and keeps what
it was asked. ``StubModelApi`` replaces the server instead, so the real SDK builds
a real HTTP request and parses a real response, all on this machine.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any


def requirement(quote: str, a: str, b: str, gap: float, clause: str = "3.1", axis: str = "any") -> dict[str, Any]:
    return {
        "system_a": a, "system_b": b, "min_gap_mm": gap,
        "axis": axis, "source_clause": clause, "quote": quote,
    }


class ScriptedModel:
    """Answers in order; an exception in the script is raised. The last answer repeats."""

    model = "scripted"

    def __init__(self, *answers: Any):
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.systems: list[str] = []

    def complete_json(self, system: str, prompt: str, schema: dict[str, Any]) -> Any:
        self.systems.append(system)
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if not isinstance(answer, list) else {"requirements": answer}


class FindsWhatIsThere:
    """Returns each known requirement whose quote is whole in the part it is shown,
    the way a careful reader of only that part would."""

    model = "careful reader"

    def __init__(self, *known: dict[str, Any]):
        self.known = known
        self.prompts: list[str] = []

    def complete_json(self, system: str, prompt: str, schema: dict[str, Any]) -> Any:
        self.prompts.append(prompt)
        return {"requirements": [k for k in self.known if k["quote"] in prompt]}


def message(text: str | None, stop_reason: str = "end_turn") -> dict[str, Any]:
    """A Messages API response body holding ``text``."""
    return {
        "id": "msg_stub", "type": "message", "role": "assistant", "model": "stub",
        "content": [] if text is None else [{"type": "text", "text": text}],
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


class StubModelApi:
    """An HTTP server on localhost that answers ``POST /v1/messages`` from a script."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.body: Any = message(json.dumps({"requirements": []}))
        self.content_type = "application/json"
        self.delay_s = 0.0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                stub.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": json.loads(self.rfile.read(length)),
                    }
                )
                time.sleep(stub.delay_s)
                raw = stub.body if isinstance(stub.body, bytes) else json.dumps(stub.body).encode()
                self.send_response(stub.status)
                self.send_header("Content-Type", stub.content_type)
                self.send_header("Content-Length", str(len(raw)))
                # The SDK retries what may pass; a test wants the first answer.
                self.send_header("x-should-retry", "false")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                """Keep the test output free of access logs."""

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True)

    def fails_with(self, status: int, kind: str, text: str) -> None:
        self.status = status
        self.body = {"type": "error", "error": {"type": kind, "message": text}}

    def __enter__(self) -> StubModelApi:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
