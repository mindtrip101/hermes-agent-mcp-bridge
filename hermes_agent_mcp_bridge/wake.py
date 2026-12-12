"""POST /wake. Fail closed: disabled and missing secrets never deliver a webhook."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import stat
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from hermes_agent_mcp_bridge.config import DEFAULT_WAKE_SENDER_HEADER, WAKE_SENDER_SCHEMES, Settings, WakeSettings
from hermes_agent_mcp_bridge.scrub import remember_secrets

WAKE_SCOPE = "hermes:wake"
_MAX_BODY = 16_384
_MIN_TOKEN = 32
_MIN_SENDER = 14
_HMAC_SIGNATURE_HEADER = "X-Hub-Signature-256"
_log = logging.getLogger("hermes_agent_mcp_bridge.wake")
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


class _Unconfigured(Exception):
    """A required wake secret is missing or unsafe. The message is intentionally empty."""


@dataclass(frozen=True)
class WakeRequest:
    event_type: str
    source: str
    priority: str
    message: str


class WakeMaterial:
    """Values needed for one delivery. Never log this object."""

    def __init__(
        self,
        url: str,
        token_digest: bytes,
        sender_secret: str | None,
        sender_header: str,
        sender_scheme: str,
    ) -> None:
        self.url = url
        self.token_digest = token_digest
        self.sender_secret = sender_secret
        self.sender_header = sender_header
        self.sender_scheme = sender_scheme

    def __repr__(self) -> str:
        return "WakeMaterial(redacted)"


class WakeMemory:
    """In-process cooldown and dedupe, plus the on-disk UTC daily counter."""

    def __init__(self) -> None:
        self.transport: httpx.BaseTransport | None = None
        self.clock: Callable[[], float] = time.monotonic
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._lock = threading.Lock()
        self._last_source: dict[str, float] = {}
        self._dedupe: dict[str, float] = {}

    def __repr__(self) -> str:
        return "WakeMemory(redacted)"

    def reserve(self, settings: Settings, event: WakeRequest) -> str | None:
        """Return a limit reason, or None after reserving one daily slot."""

        with self._lock:
            return self._reserve_locked(settings, event)

    def _reserve_locked(self, settings: Settings, event: WakeRequest) -> str | None:
        wake = settings.wake
        if wake.min_priority is not None:
            if wake.priorities.index(event.priority) < wake.priorities.index(wake.min_priority):
                return "min_priority"
        now_m = self.clock()
        if wake.cooldown_seconds > 0:
            previous = self._last_source.get(event.source)
            if previous is not None and now_m - previous < wake.cooldown_seconds:
                return "cooldown"
        fingerprint = _fingerprint(event)
        if wake.dedupe_seconds > 0:
            cutoff = now_m - wake.dedupe_seconds
            self._dedupe = {key: seen for key, seen in self._dedupe.items() if seen >= cutoff}
            seen = self._dedupe.get(fingerprint)
            if seen is not None and now_m - seen < wake.dedupe_seconds:
                return "dedupe"
        reserved = _reserve_daily(Path(settings.data_dir), _utc_day(self.now()), wake.daily_cap)
        if reserved != "ok":
            return reserved
        self._last_source[event.source] = now_m
        self._dedupe[fingerprint] = now_m
        return None


async def handle_wake(request: Request, runtime: object) -> Response:
    settings = getattr(runtime, "settings", None)
    memory = getattr(runtime, "wake", None)
    if not isinstance(settings, Settings) or not isinstance(memory, WakeMemory):
        return _finish(503, {"error": "wake_unconfigured"}, cid=str(uuid.uuid4()), event_type="-", source="-", priority="-")
    return await _handle(request, settings, memory)


async def _handle(request: Request, settings: Settings, memory: WakeMemory) -> Response:
    cid = str(uuid.uuid4())
    blank = {"cid": cid, "event_type": "-", "source": "-", "priority": "-"}
    if not settings.wake.enabled:
        return _finish(503, {"error": "wake_disabled", "correlation_id": cid}, **blank)
    try:
        token_digest = _load_token_digest(settings)
    except _Unconfigured:
        return _finish(503, {"error": "wake_unconfigured", "correlation_id": cid}, **blank)
    presented = _bearer(request)
    if presented is None:
        return _unauthorized(401, cid)
    if not hmac.compare_digest(hashlib.sha256(presented.encode("utf-8")).digest(), token_digest):
        return _unauthorized(403, cid)
    try:
        url = _load_url(settings)
        sender = _load_sender(settings)
    except _Unconfigured:
        return _finish(503, {"error": "wake_unconfigured", "correlation_id": cid}, **blank)
    if not url:
        return _finish(503, {"error": "wake_unconfigured", "correlation_id": cid}, **blank)
    declared = request.headers.get("content-length", "")
    if declared:
        try:
            too_big = int(declared) > _MAX_BODY
        except ValueError:
            too_big = True
        if too_big:
            return _finish(400, {"error": "invalid_wake", "reason": "body", "correlation_id": cid}, **blank)
    raw = await request.body()
    event, reason = _body_from(request, raw, settings.wake)
    if event is None:
        return _finish(400, {"error": "invalid_wake", "reason": reason, "correlation_id": cid}, **blank)
    limited = memory.reserve(settings, event)
    if limited == "unconfigured":
        return _finish(
            503,
            {"error": "wake_unconfigured", "correlation_id": cid},
            cid=cid,
            event_type=event.event_type,
            source=event.source,
            priority=event.priority,
        )
    if limited is not None:
        return _finish(
            429,
            {"error": "wake_limited", "reason": limited, "correlation_id": cid},
            cid=cid,
            event_type=event.event_type,
            source=event.source,
            priority=event.priority,
        )
    material = WakeMaterial(url, token_digest, sender, settings.wake.sender_header, settings.wake.sender_scheme)
    if not _deliver(material, event, cid, settings.wake.timeout_seconds, memory.transport, memory.now):
        return _finish(
            502,
            {"error": "wake_upstream", "correlation_id": cid},
            cid=cid,
            event_type=event.event_type,
            source=event.source,
            priority=event.priority,
        )
    return _finish(
        202,
        {"status": "accepted", "correlation_id": cid},
        cid=cid,
        event_type=event.event_type,
        source=event.source,
        priority=event.priority,
    )


def _load_token_digest(settings: Settings) -> bytes:
    token = _load_value(settings.wake.token_env, settings.wake.token_file, dev_mode=settings.server.dev_mode)
    if token is None or not _valid_token(token):
        raise _Unconfigured()
    remember_secrets([token])
    return hashlib.sha256(token.encode("utf-8")).digest()


def _load_url(settings: Settings) -> str | None:
    url = _load_value(settings.wake.webhook_url_env, settings.wake.webhook_url_file, dev_mode=settings.server.dev_mode)
    if url is None:
        return None
    remember_secrets([url])
    if not _valid_webhook_url(url):
        return None
    return url


def _load_sender(settings: Settings) -> str | None:
    sender = _load_optional(settings.wake.sender_secret_env, settings.wake.sender_secret_file, dev_mode=settings.server.dev_mode)
    if sender is None:
        return None
    if not _valid_sender(sender):
        raise _Unconfigured()
    remember_secrets([sender])
    return sender


def tokens_match(presented: str, expected: str) -> bool:
    """Constant-time SHA-256 comparison, same construction as Directory.match_static."""

    given = hashlib.sha256(presented.encode("utf-8")).digest()
    digest = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(given, digest)


def parse_wake_body(raw: bytes, settings: WakeSettings) -> tuple[WakeRequest | None, str]:
    if not raw or len(raw) > _MAX_BODY:
        return None, "body"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return None, "body"
    if not isinstance(data, dict) or set(data) != {"event_type", "source", "priority", "message"}:
        return None, "body"
    event_type = data["event_type"]
    source = data["source"]
    priority = data["priority"]
    message = data["message"]
    if not isinstance(event_type, str) or event_type not in settings.event_types:
        return None, "event_type"
    if not isinstance(source, str) or source not in settings.sources:
        return None, "source"
    if not isinstance(priority, str) or priority not in settings.priorities:
        return None, "priority"
    if not isinstance(message, str):
        return None, "message"
    cleaned = message.strip()
    if not cleaned or len(cleaned) > settings.max_message_chars:
        return None, "message"
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in cleaned):
        return None, "message"
    return WakeRequest(event_type, source, priority, cleaned), ""


def _body_from(request: Request, raw: bytes, settings: WakeSettings) -> tuple[WakeRequest | None, str]:
    ctype = request.headers.get("content-type", "")
    if ctype.split(";", 1)[0].strip().lower() != "application/json":
        return None, "body"
    return parse_wake_body(raw, settings)


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    prefix = "Bearer "
    if not header.startswith(prefix) or header != header.strip() or "\n" in header or "\r" in header:
        return None
    given = header[len(prefix) :]
    if not given or len(given) > 512 or any(ch.isspace() for ch in given):
        return None
    return given


def _deliver(
    material: WakeMaterial,
    event: WakeRequest,
    correlation_id: str,
    timeout: float,
    transport: httpx.BaseTransport | None,
    now: Callable[[], datetime],
) -> bool:
    if not material.url:
        return False
    scheme = material.sender_scheme.strip().lower()
    if scheme not in WAKE_SENDER_SCHEMES:
        return False
    payload = {
        "event_type": event.event_type,
        "source": event.source,
        "priority": event.priority,
        "message": event.message,
        "timestamp": _timestamp(now()),
        "correlation_id": correlation_id,
    }
    headers = {"accept": "application/json"}
    if scheme == "hmac_sha256":
        body = _canonical_json(payload)
        headers["content-type"] = "application/json"
        headers.update(_sender_headers(material, scheme, body))
        send: dict[str, object] = {"content": body}
    else:
        headers.update(_sender_headers(material, scheme, b""))
        send = {"json": payload}
    if transport is None:
        client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)
    else:
        client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False, transport=transport)
    try:
        response = client.post(material.url, headers=headers, **send)
        return 200 <= response.status_code < 300
    except httpx.HTTPError:
        return False
    finally:
        client.close()


def _canonical_json(payload: dict[str, str]) -> bytes:
    """One deterministic UTF-8 encoding. HMAC covers these exact bytes."""

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _sender_headers(material: WakeMaterial, scheme: str, body: bytes) -> dict[str, str]:
    """Auth headers for the outbound webhook. Empty when no sender secret is configured."""

    secret = material.sender_secret
    if not secret:
        return {}
    if scheme == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    if scheme == "hmac_sha256":
        name = _HMAC_SIGNATURE_HEADER if material.sender_header == DEFAULT_WAKE_SENDER_HEADER else material.sender_header
        digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        return {name: f"sha256={digest}"}
    return {material.sender_header: secret}


def _finish(
    status: int,
    body: dict[str, str],
    *,
    cid: str,
    event_type: str,
    source: str,
    priority: str,
) -> JSONResponse:
    _log.warning(
        "wake correlation_id=%s event_type=%s source=%s priority=%s status=%s",
        cid,
        event_type,
        source,
        priority,
        status,
    )
    return JSONResponse(body, status_code=status, headers={"cache-control": "no-store"})


def _unauthorized(status: int, cid: str) -> JSONResponse:
    code = "unauthorized" if status == 401 else "forbidden"
    response = _finish(
        status,
        {"error": code, "correlation_id": cid},
        cid=cid,
        event_type="-",
        source="-",
        priority="-",
    )
    response.headers["www-authenticate"] = f'Bearer realm="hermes-wake", scope="{WAKE_SCOPE}"'
    return response


def _load_value(env_name: str, file_path: str, *, dev_mode: bool) -> str | None:
    env = os.environ.get(env_name, "")
    if env:
        return env
    return _line_from_file(Path(file_path), dev_mode=dev_mode)


def _load_optional(env_name: str, file_path: str, *, dev_mode: bool) -> str | None:
    env = os.environ.get(env_name, "")
    if env:
        return env
    path = Path(file_path)
    if not path.exists():
        return None
    return _line_from_file(path, dev_mode=dev_mode)


def _line_from_file(path: Path, *, dev_mode: bool) -> str | None:
    if not path.is_file():
        return None
    if not dev_mode:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError as exc:
            raise _Unconfigured() from exc
        if mode & 0o077:
            raise _Unconfigured()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _Unconfigured() from exc
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if b"\n" in raw or b"\r" in raw or b"\x00" in raw:
        raise _Unconfigured()
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise _Unconfigured() from exc


def _valid_token(value: str) -> bool:
    return _MIN_TOKEN <= len(value) <= 512 and not any(ch.isspace() or ord(ch) < 32 for ch in value)


def _valid_sender(value: str) -> bool:
    return _MIN_SENDER <= len(value) <= 512 and not any(ch.isspace() or ord(ch) < 32 for ch in value)


def _valid_webhook_url(value: str) -> bool:
    if not value or len(value) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    parts = urlsplit(value)
    if parts.scheme != "https" or parts.username or parts.password or parts.fragment:
        return False
    host = (parts.hostname or "").lower()
    if not host or host in _LOOPBACK:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        return False
    return True


def _fingerprint(event: WakeRequest) -> str:
    digest = hashlib.sha256(event.message.encode("utf-8")).hexdigest()
    return f"{event.source}\n{event.event_type}\n{event.priority}\n{digest}"


def _utc_day(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC).date().isoformat()


def _timestamp(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _daily_path(data_dir: Path) -> Path:
    return data_dir / "wake-daily.json"


def _reserve_daily(data_dir: Path, day: str, cap: int) -> str:
    """`ok` after incrementing, `daily_cap` when the cap is met, or `unconfigured` when the counter cannot be trusted."""

    path = _daily_path(data_dir)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(data_dir, 0o700)
    except OSError:
        return "unconfigured"
    state = _read_daily(path)
    if state is None:
        return "unconfigured"
    seen_day, count = state
    if seen_day != day:
        count = 0
    if count >= cap:
        return "daily_cap"
    try:
        _write_daily(path, day, count + 1)
    except OSError:
        return "unconfigured"
    return "ok"


def _read_daily(path: Path) -> tuple[str, int] | None:
    if not path.exists():
        return "", 0
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or set(raw) != {"day", "count"}:
        return None
    day = raw.get("day")
    count = raw.get("count")
    if not isinstance(day, str) or not isinstance(count, int) or isinstance(count, bool):
        return None
    if count < 0 or count > 100_000 or len(day) > 32:
        return None
    return day, count


def _write_daily(path: Path, day: str, count: int) -> None:
    payload = json.dumps({"day": day, "count": count}, separators=(",", ":")).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
