"""MCP stdio server: tools + threadforge://job/{id}/{kind} resources.

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout. Implements the MCP lifecycle
(``initialize`` with protocol-version negotiation, the ``notifications/initialized``
notification, ``ping``) and the ``tools/*`` and ``resources/*`` methods. Messages without an
``id`` are notifications and never get a reply.

Result shapes follow the MCP specification (2025-06-18; the extra fields are ignored by clients
of the older revisions it negotiates):

* ``tools/list`` gives each tool a ``name``, ``description`` and an ``inputSchema`` JSON Schema
  derived from the tool function's signature; ``tools/call`` validates arguments against it.
* ``tools/call`` answers a ``CallToolResult``: the output as JSON text content plus
  ``structuredContent``; a tool that fails validation or raises answers ``isError: true``.
  Unknown tools and malformed params are JSON-RPC errors (-32602).
* ``resources/read`` answers ``{"contents": [...]}`` with ``text`` for text media and base64
  ``blob`` otherwise; ``_meta`` carries the content's ``sha256`` and ``size``. Unknown resources
  are -32002, malformed URIs -32602.
"""
from __future__ import annotations

import base64
import inspect
import json
import sys
from functools import cache
from typing import Any, get_type_hints
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model
from pydantic_core import PydanticUndefined, to_jsonable_python

from threadforge import __version__, agent_tools
from threadforge.persist import artefact_media_type, artefact_payload

RESOURCE_SCHEME = "threadforge"
SERVER_NAME = "threadforge"

# MCP protocol revisions this server speaks, oldest first; the last one is offered when the
# client asks for a revision not in this list.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2024-11-05", "2025-03-26", "2025-06-18")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
RESOURCE_NOT_FOUND = -32002


def _db_url() -> str:
    from threadforge.server import current_db_url

    return current_db_url()


# ---------------------------------------------------------------------------
# Tools: JSON Schema + argument validation derived from each tool's signature
# ---------------------------------------------------------------------------


class ToolNotFound(KeyError):
    """``tools/call`` named a tool that is not in the registry (a protocol error, -32602)."""


@cache
def _arguments_model(name: str) -> type[BaseModel]:
    """Pydantic model of one tool's keyword arguments, built from its signature and type hints.

    Fields are stored under internal names and carry the parameter name as their alias, so a
    parameter called e.g. ``json`` or ``copy`` cannot collide with a ``BaseModel`` attribute.
    A tool taking ``**kwargs`` accepts extra properties; every other tool rejects them.
    """
    fn = agent_tools.TOOL_REGISTRY[name]
    hints = get_type_hints(fn)
    fields: dict[str, Any] = {}
    allow_extra = False
    for index, param in enumerate(inspect.signature(fn).parameters.values()):
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            allow_extra = True
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.POSITIONAL_ONLY):
            raise TypeError(f"tool {name}: parameter {param.name} cannot be passed by keyword")
        annotation = hints.get(param.name, Any)
        default = PydanticUndefined if param.default is inspect.Parameter.empty else param.default
        fields[f"arg_{index}"] = (
            annotation,
            Field(default=default, alias=param.name, title=param.name),
        )
    config = ConfigDict(extra="allow" if allow_extra else "forbid", populate_by_name=False)
    model: type[BaseModel] = create_model(f"{name}_arguments", __config__=config, **fields)
    return model


def tool_input_schema(name: str) -> dict[str, Any]:
    """JSON Schema (``type: object``) of one tool's arguments."""
    schema = _arguments_model(name).model_json_schema(by_alias=True)
    schema.pop("title", None)
    schema["type"] = "object"
    schema.setdefault("properties", {})
    return schema


def validate_arguments(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Validate ``arguments`` against the tool's schema; return the keyword arguments to pass.

    Raises :class:`pydantic.ValidationError` for missing, unknown or ill-typed arguments. Only the
    arguments the caller sent are returned, so the tool's own defaults stay in charge.
    """
    model = _arguments_model(name)
    parsed = model.model_validate(arguments)
    kwargs = {
        str(model.model_fields[field].alias): getattr(parsed, field)
        for field in parsed.model_fields_set
        if field in model.model_fields
    }
    kwargs.update(parsed.model_extra or {})
    return kwargs


def list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": (fn.__doc__ or name).strip().splitlines()[0],
            "inputSchema": tool_input_schema(name),
        }
        for name, fn in sorted(agent_tools.TOOL_REGISTRY.items())
    ]


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> Any:
    """Run one tool with validated arguments and return its raw (Python) output."""
    if name not in agent_tools.TOOL_REGISTRY:
        raise ToolNotFound(name)
    kwargs = validate_arguments(name, arguments or {})
    return agent_tools.TOOL_REGISTRY[name](**kwargs)


def tool_result(output: Any) -> dict[str, Any]:
    """MCP ``CallToolResult`` for a successful call: JSON text content + structured content."""
    structured = to_jsonable_python(output)
    if not isinstance(structured, dict):
        structured = {"result": structured}
    return {
        "content": [{"type": "text", "text": json.dumps(to_jsonable_python(output))}],
        "structuredContent": structured,
        "isError": False,
    }


def tool_error_result(message: str) -> dict[str, Any]:
    """MCP ``CallToolResult`` for a tool that failed (validation or execution)."""
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _validation_summary(exc: ValidationError) -> str:
    """One ``field: message`` line per error, without pydantic's documentation links."""
    parts = []
    for err in exc.errors(include_url=False):
        where = ".".join(str(p) for p in err["loc"]) or "arguments"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def call_tool_result(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """``tools/call`` result. Unknown tools raise :class:`ToolNotFound`; failures are ``isError``."""
    if name not in agent_tools.TOOL_REGISTRY:
        raise ToolNotFound(name)
    try:
        kwargs = validate_arguments(name, arguments or {})
    except ValidationError as exc:
        return tool_error_result(f"invalid arguments for tool {name}: {_validation_summary(exc)}")
    try:
        output = agent_tools.TOOL_REGISTRY[name](**kwargs)
        return tool_result(output)
    except Exception as exc:  # noqa: BLE001 - any tool failure is reported to the model as isError
        return tool_error_result(f"tool {name} failed: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


def parse_job_resource(uri: str) -> tuple[str, str]:
    """threadforge://job/{id}/{kind} → (job_id, kind)."""
    raw = urlparse(uri)
    if raw.scheme != RESOURCE_SCHEME:
        raise ValueError(f"unsupported scheme {raw.scheme}")
    host = raw.netloc or raw.path.lstrip("/").split("/")[0]
    parts = [p for p in ((raw.path or "").split("/")) if p]
    if host == "job":
        if len(parts) < 2:
            raise ValueError("threadforge://job/{id}/{kind}")
        return parts[0], parts[1]
    if parts and parts[0] == "job" and len(parts) >= 3:
        return parts[1], parts[2]
    raise ValueError(f"not a job resource: {uri}")


def resource_uri(job_id: str, kind: str) -> str:
    return f"{RESOURCE_SCHEME}://job/{job_id}/{kind}"


def list_resources(job_id: str | None = None) -> list[dict[str, Any]]:
    from sqlalchemy import create_engine, text

    url = _db_url()
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            if job_id:
                rows = conn.execute(
                    text(
                        "SELECT job_id, kind, COUNT(*) FROM artefacts WHERE job_id=:j "
                        "GROUP BY job_id, kind ORDER BY kind"
                    ),
                    {"j": job_id},
                ).fetchall()
            else:
                rows = conn.execute(
                    text(
                        "SELECT job_id, kind, COUNT(*) FROM artefacts "
                        "GROUP BY job_id, kind ORDER BY job_id, kind"
                    )
                ).fetchall()
    finally:
        engine.dispose()
    return [
        {
            "uri": resource_uri(str(jid), str(kind)),
            "name": f"{jid}/{kind}",
            "mimeType": artefact_media_type(int(count)),
        }
        for jid, kind, count in rows
    ]


def _is_text_media(media: str) -> bool:
    base = media.split(";")[0].strip().lower()
    return (
        base.startswith("text/")
        or base in ("application/json", "application/xml")
        or base.endswith("+json")
        or base.endswith("+xml")
    )


def read_resource(uri: str) -> dict[str, Any]:
    """MCP ``ReadResourceResult`` for one ``threadforge://job/{id}/{kind}`` resource.

    Text media come back as ``text``; everything else (or bytes that are not UTF-8) as base64
    ``blob``. The content's sha256 and byte size travel in the item's ``_meta``. Raises
    ``ValueError`` for a URI that is not a job resource and ``KeyError`` when nothing is stored.
    """
    job_id, kind = parse_job_resource(uri)
    payload = artefact_payload(_db_url(), job_id, kind)
    if payload is None:
        raise KeyError(uri)
    data, digest, media = payload
    item: dict[str, Any] = {"uri": uri, "mimeType": media}
    text_body: str | None = None
    if _is_text_media(media):
        try:
            text_body = data.decode("utf-8")
        except UnicodeDecodeError:
            text_body = None
    if text_body is not None:
        item["text"] = text_body
    else:
        item["blob"] = base64.b64encode(data).decode("ascii")
    item["_meta"] = {"sha256": digest, "size": len(data)}
    return {"contents": [item]}


def resource_content_bytes(item: dict[str, Any]) -> bytes:
    """Bytes carried by one MCP resource content item (``text`` or base64 ``blob``)."""
    if "text" in item:
        return str(item["text"]).encode("utf-8")
    return base64.b64decode(str(item["blob"]), validate=True)


def negotiate_protocol_version(requested: str) -> str:
    """Echo the client's revision when supported, else offer the latest one we support."""
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION


def initialize_result(requested: str) -> dict[str, Any]:
    return {
        "protocolVersion": negotiate_protocol_version(requested),
        "capabilities": {
            "tools": {"listChanged": False},
            "resources": {"subscribe": False, "listChanged": False},
        },
        "serverInfo": {"name": SERVER_NAME, "version": __version__},
    }


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_message(msg: Any) -> dict[str, Any] | None:
    """Answer one JSON-RPC message; ``None`` means no reply (notifications and client responses)."""
    if not isinstance(msg, dict):
        return _error(None, INVALID_REQUEST, "a JSON-RPC message must be an object")
    if "method" not in msg:
        # a response to a server-initiated request; this server sends none, so nothing to answer
        return None
    if "id" not in msg:
        # notification (notifications/initialized, notifications/cancelled, ...): never answered
        return None
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        params = msg.get("params") or {}
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        if not isinstance(requested, str):
            return _error(req_id, INVALID_PARAMS, "initialize needs params.protocolVersion (string)")
        return {"jsonrpc": "2.0", "id": req_id, "result": initialize_result(requested)}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": list_tools()}}
    if method == "tools/call":
        params = msg.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _error(req_id, INVALID_PARAMS, "tools/call needs params.name (string)")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _error(req_id, INVALID_PARAMS, "tools/call params.arguments must be an object")
        try:
            result = call_tool_result(params["name"], args)
        except ToolNotFound:
            return _error(req_id, INVALID_PARAMS, f"unknown tool: {params['name']}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    if method == "resources/list":
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return _error(req_id, INVALID_PARAMS, "resources/list params must be an object")
        job_id = params.get("job_id")
        if job_id is not None and not isinstance(job_id, str):
            return _error(req_id, INVALID_PARAMS, "resources/list params.job_id must be a string")
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": list_resources(job_id)}}
    if method == "resources/read":
        params = msg.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("uri"), str):
            return _error(req_id, INVALID_PARAMS, "resources/read needs params.uri (string)")
        uri = params["uri"]
        try:
            return {"jsonrpc": "2.0", "id": req_id, "result": read_resource(uri)}
        except ValueError as exc:
            return _error(req_id, INVALID_PARAMS, f"invalid resource uri: {exc}")
        except KeyError:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": RESOURCE_NOT_FOUND, "message": "Resource not found", "data": {"uri": uri}},
            }
    return _error(req_id, METHOD_NOT_FOUND, f"unknown method {method}")


def answer(msg: Any) -> dict[str, Any] | None:
    """:func:`handle_message`, with a failure inside the server reported as -32603, not a crash.

    Tool failures never get here (they are ``isError`` results); this covers e.g. a registry
    database that cannot be read, so one bad request does not end the client's session.
    """
    try:
        return handle_message(msg)
    except Exception as exc:  # noqa: BLE001 - the stdio loop must keep serving
        req_id = msg.get("id") if isinstance(msg, dict) else None
        if isinstance(msg, dict) and "id" not in msg:
            return None
        return _error(req_id, INTERNAL_ERROR, f"internal error: {type(exc).__name__}: {exc}")


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            out: dict[str, Any] | None = _error(None, PARSE_ERROR, f"parse error: {exc}")
        else:
            out = answer(msg)
        if out is None:
            continue
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
