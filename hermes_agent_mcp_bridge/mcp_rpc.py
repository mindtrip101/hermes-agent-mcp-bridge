"""Streamable HTTP MCP, JSON responses, allowlisted tools only."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import jwt
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from hermes_agent_mcp_bridge import SCOPE, SERVER_NAME, __version__
from hermes_agent_mcp_bridge.config import render_playbook
from hermes_agent_mcp_bridge.errors import ConfigError
from hermes_agent_mcp_bridge.hub.errors import HubError
from hermes_agent_mcp_bridge.identity import Principal
from hermes_agent_mcp_bridge.oauth import resource_metadata_url
from hermes_agent_mcp_bridge.runtime import Runtime
from hermes_agent_mcp_bridge.store import JobRecord
from hermes_agent_mcp_bridge.tokens import decode_access_token

_SUPPORTED = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})
_MESSAGES = {
    "invalid_input": "The prompt was empty or too long.",
    "rate_limited": "Too many requests. Wait and try again.",
    "busy": "The queue is full.",
    "timeout": "The wait elapsed. Poll get_job.",
    "hermes_error": "The local agent run failed.",
    "not_found": "No job with that id was found.",
    "interrupted": "The local agent run was interrupted.",
    "forbidden": "This user may not use that tool or profile.",
    "not_cancellable": "The job already finished.",
}

_STATUS_TOOLS = frozenset({"bridge_status", "recent_calls"})
_JOB_ID = re.compile(r"job_[0-9a-f]{32}")
_ASK_TOOLS = frozenset({"ask_hermes", "ask_hermes_sync", "get_job", "list_jobs", "cancel_job", "list_profiles"})
_RUN_TOOLS = frozenset({"run_task"})
# Hub passthrough and the audit view stay owner-level: they need hermes:admin.
_ADMIN_TOOLS = frozenset({"audit_tail", "list_agents", "delegate_task", "task_status", "complete_task"})
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


def required_scope(name: str) -> str:
    if name in _STATUS_TOOLS:
        return "hermes:status"
    if name in _RUN_TOOLS:
        return "hermes:run"
    if name in _ADMIN_TOOLS:
        return "hermes:admin"
    return "hermes:ask"


def visible_tools(runtime: Runtime, principal: Principal) -> list[dict[str, Any]]:
    return [item for item in tools(runtime) if principal.has(required_scope(item["name"]))]


def tools(runtime: Runtime) -> list[dict[str, Any]]:
    prompt_max = runtime.settings.limits.max_prompt_chars
    listed = [
        _tool(
            "ask_hermes",
            "Queue a prompt for the local Hermes agent. Returns a job id. Poll get_job for the reply.",
            {"prompt": {"type": "string", "minLength": 1, "maxLength": prompt_max}},
            ["prompt"],
            read_only=False,
            open_world=True,
        ),
        _tool(
            "get_job",
            "Read one queued job, including the reply when it has finished.",
            {"job_id": {"type": "string", "minLength": 4, "maxLength": 80}},
            ["job_id"],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "bridge_status",
            "Report bridge version, queue depth, and whether the local agent API answered a health check.",
            {},
            [],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "recent_calls",
            "List recent MCP tool calls. Returns tool name, outcome, and job id. Does not return prompts.",
            {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
            [],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "list_jobs",
            "List your recent jobs: status, profile, times, and sizes. Prompts and replies are not included.",
            {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
            [],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "cancel_job",
            "Cancel one of your jobs. Queued jobs cancel at once; a running job is stopped on the Hermes side.",
            {"job_id": {"type": "string", "minLength": 4, "maxLength": 80}},
            ["job_id"],
            read_only=False,
            open_world=True,
        ),
        _tool(
            "list_profiles",
            "List the Hermes profiles you may use with ask_hermes and run_task.",
            {},
            [],
            read_only=True,
            open_world=False,
        ),
    ]
    if runtime.settings.playbooks:
        listed.append(
            _tool(
                "run_task",
                "Run a configured playbook: " + ", ".join(sorted(runtime.settings.playbooks)) + ". Returns a job id.",
                {
                    "playbook": {"type": "string", "minLength": 1, "maxLength": 48},
                    "inputs": {"type": "object", "additionalProperties": {"type": "string"}},
                    "profile": {"type": "string", "minLength": 1, "maxLength": 64},
                },
                ["playbook"],
                read_only=False,
                open_world=True,
            )
        )
    listed.append(
        _tool(
            "audit_tail",
            "Admin only. Show recent audit entries and whether the hash chain verifies. No prompts or replies.",
            {"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
            [],
            read_only=True,
            open_world=False,
        )
    )
    for item in listed:
        if item["name"] == "ask_hermes":
            item["inputSchema"]["properties"]["profile"] = {"type": "string", "minLength": 1, "maxLength": 64}
    if runtime.settings.limits.sync_ask_enabled:
        listed.append(
            _tool(
                "ask_hermes_sync",
                "Queue a prompt and wait up to the configured limit for the reply. On timeout, poll get_job.",
                {"prompt": {"type": "string", "minLength": 1, "maxLength": prompt_max}},
                ["prompt"],
                read_only=False,
                open_world=True,
            )
        )
        listed[-1]["inputSchema"]["properties"]["profile"] = {"type": "string", "minLength": 1, "maxLength": 64}
    if runtime.hub is not None:
        listed.extend(_hub_tools(runtime))
    return listed


async def handle_mcp(request: Request, runtime: Runtime) -> Response:
    header_version = request.headers.get("mcp-protocol-version")
    if header_version is not None and header_version not in _SUPPORTED:
        return Response(status_code=400)
    accept = request.headers.get("accept", "")
    if accept and "application/json" not in accept and "*/*" not in accept:
        if "text/event-stream" in accept:
            body = await _dispatch(request, runtime)
            if isinstance(body, Response):
                return body
            if body is None:
                return Response(status_code=202)
            payload = json.dumps(body, separators=(",", ":"))
            return Response(
                content=f"event: message\ndata: {payload}\n\n",
                media_type="text/event-stream",
                headers={"cache-control": "no-store"},
            )
        return Response(status_code=406)
    body = await _dispatch(request, runtime)
    if isinstance(body, Response):
        return body
    if body is None:
        return Response(status_code=202)
    return JSONResponse(body, headers={"cache-control": "no-store"})


async def _dispatch(request: Request, runtime: Runtime) -> dict[str, Any] | Response | None:
    principal = _authenticate(request, runtime)
    if isinstance(principal, Response):
        return principal
    raw = await request.body()
    if len(raw) > 65_536:
        return _rpc_error(None, -32700, "Parse error")
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        return _rpc_error(None, -32700, "Parse error")
    if isinstance(message, list) or not isinstance(message, dict):
        return _rpc_error(None, -32600, "Invalid Request")
    method = message.get("method")
    rpc_id = message.get("id")
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if not isinstance(method, str) or "id" not in message:
        return _rpc_error(rpc_id if _id_ok(rpc_id) else None, -32600, "Invalid Request")
    if method == "initialize":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        requested = str(params.get("protocolVersion", "2025-06-18"))
        version = requested if requested in _SUPPORTED else "2025-06-18"
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": visible_tools(runtime, principal)}}
    if method == "tools/call":
        params = message.get("params")
        if not isinstance(params, dict):
            return _rpc_error(rpc_id, -32602, "Invalid params")
        return {"jsonrpc": "2.0", "id": rpc_id, "result": _call(runtime, principal, params)}
    return _rpc_error(rpc_id, -32601, "Method not found")


def _call(runtime: Runtime, principal: Principal, params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        result = _tool_error("invalid_input")
        _record(runtime, principal, name, {}, result)
        return result
    result = _dispatch_tool(runtime, principal, name, arguments)
    _record(runtime, principal, name, arguments, result)
    return result


def _dispatch_tool(runtime: Runtime, principal: Principal, name: object, arguments: dict[str, Any]) -> dict[str, Any]:
    owner = principal.user_id
    allowed = {item["name"] for item in tools(runtime)}
    if not isinstance(name, str) or name not in allowed:
        return _tool_error("invalid_input")
    if not principal.has(required_scope(name)):
        return _tool_error("forbidden")
    if name == "bridge_status":
        return _ok(_status_payload(runtime))
    if name == "recent_calls":
        return _recent_calls(runtime, principal, arguments)
    if name == "get_job":
        return _get_job(runtime, principal, arguments)
    if name == "list_jobs":
        return _list_jobs(runtime, principal, arguments)
    if name == "cancel_job":
        return _cancel_job(runtime, principal, arguments)
    if name == "list_profiles":
        return _list_profiles(runtime, principal)
    if name == "audit_tail":
        return _audit_tail(runtime, arguments)
    if name in {"list_agents", "delegate_task", "task_status", "complete_task"}:
        return _hub_call(runtime, owner, name, arguments)
    if name == "run_task":
        return _run_task(runtime, principal, arguments)
    return _enqueue(runtime, principal, name, arguments)


def _get_job(runtime: Runtime, principal: Principal, arguments: dict[str, Any]) -> dict[str, Any]:
    if not runtime.limiter.allow(f"poll:{principal.user_id}", runtime.settings.limits.polls_per_minute, 60):
        return _tool_error("rate_limited")
    job_id = arguments.get("job_id")
    if not isinstance(job_id, str):
        return _tool_error("invalid_input")
    job = runtime.store.get_job(job_id, principal.user_id, admin=principal.admin)
    if job is None:
        return _tool_error("not_found")
    return _ok(_job_payload(job))


def _list_jobs(runtime: Runtime, principal: Principal, arguments: dict[str, Any]) -> dict[str, Any]:
    if not runtime.limiter.allow(f"poll:{principal.user_id}", runtime.settings.limits.polls_per_minute, 60):
        return _tool_error("rate_limited")
    limit = arguments.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        return _tool_error("invalid_input")
    jobs = runtime.store.list_jobs(principal.user_id, limit=limit, admin=principal.admin)
    rows = []
    for job in jobs:
        row: dict[str, Any] = {
            "job_id": job.job_id,
            "status": job.status,
            "profile": job.profile,
            "created_at": job.created_at,
            "finished_at": job.updated_at if job.status in _TERMINAL else None,
            "prompt_chars": job.prompt_chars,
            "result_chars": job.result_chars,
        }
        if principal.admin:
            row["user_id"] = job.user_id
        rows.append(row)
    return _ok({"jobs": rows})


def _cancel_job(runtime: Runtime, principal: Principal, arguments: dict[str, Any]) -> dict[str, Any]:
    if not runtime.limiter.allow(f"poll:{principal.user_id}", runtime.settings.limits.polls_per_minute, 60):
        return _tool_error("rate_limited")
    job_id = arguments.get("job_id")
    if not isinstance(job_id, str):
        return _tool_error("invalid_input")
    store = runtime.store
    job = store.get_job(job_id, principal.user_id, admin=principal.admin)
    if job is None:
        return _tool_error("not_found")
    if job.status in _TERMINAL:
        return _tool_error("not_cancellable")
    if job.status == "queued" and store.cancel_queued(job_id):
        return _ok({"job_id": job_id, "status": "cancelled"})
    store.request_cancel(job_id)
    fresh = store.get_job(job_id, principal.user_id, admin=principal.admin) or job
    backend = runtime.backends.get(fresh.profile)
    if backend is None:
        store.mark_cancelled(job_id)
        return _ok({"job_id": job_id, "status": "cancelled"})
    try:
        stopped = backend.stop(fresh.backend_run_id, job_id=job_id)
    except Exception:
        stopped = False
    if stopped:
        store.mark_cancelled(job_id)
        return _ok({"job_id": job_id, "status": "cancelled"})
    current = store.get_job(job_id, principal.user_id, admin=principal.admin) or fresh
    if current.status in _TERMINAL:
        return _ok({"job_id": job_id, "status": current.status})
    return _ok({"job_id": job_id, "status": current.status, "cancel_requested": True})


def _list_profiles(runtime: Runtime, principal: Principal) -> dict[str, Any]:
    classes = {item.name: item.data_class for item in runtime.settings.profiles}
    profiles = [
        {"name": name, "data_class": classes.get(name, "normal"), "default": index == 0}
        for index, name in enumerate(principal.profiles)
    ]
    return _ok({"profiles": profiles})


def _audit_tail(runtime: Runtime, arguments: dict[str, Any]) -> dict[str, Any]:
    limit = arguments.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        return _tool_error("invalid_input")
    chain_ok, bad_id = runtime.store.verify_audit_chain()
    entries = [
        {
            "id": item.audit_id,
            "ts": item.ts,
            "user_id": item.user_id,
            "tool": item.tool,
            "outcome": item.outcome,
            "job_id": item.job_id,
            "input_chars": item.input_chars,
            "output_chars": item.output_chars,
            "hash": item.hash,
        }
        for item in runtime.store.audit_tail(limit)
    ]
    return _ok({"chain_ok": chain_ok, "first_bad_id": bad_id, "entries": entries})


def _pick_profile(principal: Principal, requested: object) -> str | None:
    if requested is None:
        return principal.profiles[0] if principal.profiles else None
    if not isinstance(requested, str) or requested not in principal.profiles:
        return None
    return requested


def _enqueue(runtime: Runtime, principal: Principal, name: object, arguments: dict[str, Any]) -> dict[str, Any]:
    prompt = arguments.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return _tool_error("invalid_input")
    profile = _pick_profile(principal, arguments.get("profile"))
    if profile is None:
        return _tool_error("forbidden")
    return _queue(runtime, principal, prompt, profile, sync=name == "ask_hermes_sync")


def _queue(runtime: Runtime, principal: Principal, prompt: str, profile: str, *, sync: bool) -> dict[str, Any]:
    owner = principal.user_id
    if len(prompt) > runtime.settings.limits.max_prompt_chars:
        return _tool_error("invalid_input")
    if not runtime.limiter.allow(f"ask:{owner}", runtime.settings.limits.asks_per_hour, 3600):
        return _tool_error("rate_limited")
    if runtime.store.queue_depth() >= runtime.settings.limits.max_queue:
        return _tool_error("busy")
    job_id = runtime.store.create_job(owner_sub=owner, prompt=prompt, profile=profile)
    if sync:
        return _ok(_wait(runtime, owner, job_id))
    return _ok({"job_id": job_id, "status": "queued", "profile": profile})


def _run_task(runtime: Runtime, principal: Principal, arguments: dict[str, Any]) -> dict[str, Any]:
    name = arguments.get("playbook")
    inputs = arguments.get("inputs", {})
    if not isinstance(name, str) or not isinstance(inputs, dict):
        return _tool_error("invalid_input")
    book = runtime.settings.playbooks.get(name)
    if book is None:
        return _tool_error("unknown_playbook", "No playbook with that name is configured.")
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in inputs.items()):
        return _tool_error("invalid_input", "Playbook inputs must be strings.")
    profile = _pick_profile(principal, arguments.get("profile"))
    if profile is None or (book.profiles and profile not in book.profiles):
        if arguments.get("profile") is None and book.profiles:
            profile = next((item for item in principal.profiles if item in book.profiles), None)
        else:
            profile = None
    if profile is None:
        return _tool_error("forbidden")
    try:
        prompt = render_playbook(book, inputs)
    except ConfigError as exc:
        return _tool_error("invalid_input", str(exc))
    return _queue(runtime, principal, prompt, profile, sync=False)


def _recent_calls(runtime: Runtime, principal: Principal, arguments: dict[str, Any]) -> dict[str, Any]:
    if not runtime.limiter.allow(f"poll:{principal.user_id}", runtime.settings.limits.polls_per_minute, 60):
        return _tool_error("rate_limited")
    limit = arguments.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        return _tool_error("invalid_input")
    scope_user = None if principal.admin else principal.user_id
    calls = [
        {
            "tool": _tool_label(runtime, item.tool_name),
            "ok": item.ok,
            "error_code": item.error_code,
            "job_id": item.job_id,
            "at": item.created_at,
        }
        for item in runtime.store.recent_tool_calls(limit, scope_user)
    ]
    return _ok({"calls": calls})


def _record(
    runtime: Runtime, principal: Principal, name: object, arguments: dict[str, Any], result: dict[str, Any]
) -> None:
    structured = result.get("structuredContent")
    payload = structured if isinstance(structured, dict) else {}
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    job_id = payload.get("job_id")
    if not isinstance(job_id, str):
        job_id = arguments.get("job_id")
    job_id = _known_job_id(runtime, principal, job_id)
    label = _tool_label(runtime, name)
    code = code if isinstance(code, str) else None
    runtime.store.record_tool_call(
        tool_name=label,
        ok=not bool(result.get("isError")),
        error_code=code,
        job_id=job_id,
        user_id=principal.user_id,
    )
    content = result.get("content")
    text = content[0].get("text", "") if isinstance(content, list) and content and isinstance(content[0], dict) else ""
    runtime.store.append_audit(
        user_id=principal.user_id,
        tool=label,
        outcome="ok" if code is None and not result.get("isError") else (code or "error"),
        job_id=job_id,
        input_chars=len(json.dumps(arguments, default=str)),
        output_chars=len(str(text)),
    )


def _tool_label(runtime: Runtime, name: object) -> str:
    """Only fixed tool names are recorded; anything else is the literal label `invalid`."""

    if isinstance(name, str) and name in {item["name"] for item in tools(runtime)}:
        return name
    return "invalid"


def _known_job_id(runtime: Runtime, principal: Principal, value: object) -> str | None:
    """A job id is recorded only when it is server-issued and visible to the caller."""

    if not isinstance(value, str) or not _JOB_ID.fullmatch(value):
        return None
    job = runtime.store.get_job(value, principal.user_id, admin=principal.admin)
    return value if job is not None else None


def status_document(runtime: Runtime) -> dict[str, Any]:
    """Public status view. Job ids and prompts are omitted."""
    body = _status_payload(runtime)
    body["calls"] = [
        {
            "tool": _tool_label(runtime, item.tool_name),
            "ok": item.ok,
            "error_code": item.error_code,
            "at": item.created_at,
        }
        for item in runtime.store.recent_tool_calls(20)
    ]
    return body


def _wait(runtime: Runtime, owner: str, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + runtime.settings.limits.sync_timeout_seconds
    while time.monotonic() < deadline:
        job = runtime.store.get_job(job_id, owner)
        if job is not None and job.status in {"succeeded", "failed"}:
            return _job_payload(job)
        time.sleep(0.05)
    job = runtime.store.get_job(job_id, owner)
    payload = _job_payload(job) if job is not None else {"job_id": job_id, "status": "queued"}
    payload["error"] = {"code": "timeout", "message": _MESSAGES["timeout"]}
    return payload


def _status_payload(runtime: Runtime) -> dict[str, Any]:
    try:
        reachable = bool(runtime.backend.health())
    except Exception:
        reachable = False
    return {
        "version": __version__,
        "queue_depth": runtime.store.queue_depth(),
        "hermes_reachable": reachable,
        "sync_ask_enabled": runtime.settings.limits.sync_ask_enabled,
    }


def _job_payload(job: JobRecord) -> dict[str, Any]:
    body: dict[str, Any] = {"job_id": job.job_id, "status": job.status, "truncated": job.truncated}
    if job.status == "succeeded":
        body["result"] = job.result_text or ""
    if job.error_code:
        body["error"] = {"code": job.error_code, "message": _MESSAGES.get(job.error_code, "The request failed.")}
    return body


def _authenticate(request: Request, runtime: Runtime) -> Principal | Response:
    header = request.headers.get("authorization")
    token = _bearer(header)
    if token is None:
        return _unauthorized(runtime, "invalid_token")
    directory = runtime.directory
    if directory is None:
        return _unauthorized(runtime, "invalid_token")
    if directory.static_enabled:
        static = directory.match_static(token)
        if static is not None:
            return static
    try:
        claims = decode_access_token(
            token,
            key=runtime.key,
            kid=runtime.kid,
            issuer=runtime.settings.server.issuer,
            resource=runtime.settings.server.resource or "",
            clock_skew=runtime.settings.tokens.clock_skew_seconds,
            max_ttl=runtime.settings.tokens.access_ttl_seconds,
        )
    except jwt.PyJWTError:
        return _unauthorized(runtime, "invalid_token")
    jti = claims.get("jti")
    if not isinstance(jti, str) or runtime.store.jti_revoked(jti):
        return _unauthorized(runtime, "invalid_token")
    sub = claims.get("sub")
    principal = directory.get(sub) if isinstance(sub, str) else None
    if principal is None:
        return _unauthorized(runtime, "invalid_token")
    scope = claims.get("scope")
    if not isinstance(scope, str) or SCOPE not in scope.split(" "):
        return _unauthorized(runtime, "insufficient_scope")
    return principal


def _bearer(header: str | None) -> str | None:
    if header is None or header != header.strip() or "\n" in header or "\r" in header:
        return None
    parts = header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1] or len(parts[1]) > 8192:
        return None
    return parts[1]


def _unauthorized(runtime: Runtime, error: str) -> Response:
    metadata = resource_metadata_url(runtime.settings.server.resource or "")
    challenge = f'Bearer error="{error}", resource_metadata="{metadata}"'
    if error == "insufficient_scope":
        challenge += f', scope="{SCOPE}"'
    return Response(status_code=401, headers={"www-authenticate": challenge, "cache-control": "no-store"})


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    *,
    read_only: bool,
    open_world: bool,
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": False,
            "openWorldHint": open_world,
        },
    }


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
        "structuredContent": payload,
        "isError": False,
    }


def _hub_tools(runtime: Runtime) -> list[dict[str, Any]]:
    max_chars = runtime.settings.hub.max_task_chars
    max_output = runtime.settings.hub.max_output_chars
    max_wait = runtime.settings.hub.max_wait_seconds
    return [
        _tool(
            "list_agents",
            "List agent profiles configured on the hub, and which ones can be called.",
            {},
            [],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "delegate_task",
            "Queue a task for an agent profile and return its id. Poll task_status for the result. "
            "Omit agent to use the cheapest runnable profile. "
            "Set strength to strong to skip profiles below the strong cost tier. "
            "Pass wait_seconds to wait up to that long before returning.",
            {
                "task": {"type": "string", "minLength": 1, "maxLength": max_chars},
                "agent": {"type": "string", "minLength": 1, "maxLength": 32},
                "from_agent": {"type": "string", "minLength": 1, "maxLength": 32},
                "strength": {"type": "string", "enum": ["any", "strong"]},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": max_wait},
            },
            ["task"],
            read_only=False,
            open_world=True,
        ),
        _tool(
            "task_status",
            "Read one hub task, including the result and provider attempts when it has finished.",
            {"task_id": {"type": "string", "minLength": 4, "maxLength": 80}},
            ["task_id"],
            read_only=True,
            open_world=False,
        ),
        _tool(
            "complete_task",
            "Claim an inbox task for a grok or cursor profile, and store the result when result is set.",
            {
                "task_id": {"type": "string", "minLength": 4, "maxLength": 80},
                "result": {"type": "string", "minLength": 1, "maxLength": max_output},
            },
            ["task_id"],
            read_only=False,
            open_world=False,
        ),
    ]


def _hub_call(runtime: Runtime, owner: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if runtime.hub is None:
        return _tool_error("invalid_input")
    if name in {"list_agents", "task_status"}:
        if not runtime.limiter.allow(f"poll:{owner}", runtime.settings.limits.polls_per_minute, 60):
            return _tool_error("rate_limited")
    elif not runtime.limiter.allow(f"ask:{owner}", runtime.settings.limits.asks_per_hour, 3600):
        return _tool_error("rate_limited")
    try:
        result = runtime.hub.call(name, owner, arguments)
    except HubError as exc:
        return _tool_error(exc.code, exc.message)
    body = _ok(result.payload)
    body["isError"] = result.is_error
    return body


def _tool_error(code: str, message: str | None = None) -> dict[str, Any]:
    payload = {"error": {"code": code, "message": message or _MESSAGES.get(code, "The request failed.")}}
    body = _ok(payload)
    body["isError"] = True
    return body


def _rpc_error(rpc_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def _id_ok(value: object) -> bool:
    return value is None or isinstance(value, str | int) and not isinstance(value, bool)
