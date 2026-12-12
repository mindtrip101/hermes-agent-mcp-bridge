"""POST /wake is fail-closed, authenticated, and does not echo secrets."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hermes_agent_mcp_bridge.app import build_runtime, create_app
from hermes_agent_mcp_bridge.config import ServerSettings, WakeSettings, load_settings
from hermes_agent_mcp_bridge.errors import ConfigError
from hermes_agent_mcp_bridge.hermes import FakeHermes
from hermes_agent_mcp_bridge.wake import parse_wake_body, tokens_match
from tests.conftest import ISSUER, PASSWORD, make_settings

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "w" * 32
OTHER = "x" * 32
SENDER = "s" * 32
WEBHOOK = "https://hooks.example.test/wake/hook"
MESSAGE = "queue is ready for a local pass"
_LOG = re.compile(
    r"wake correlation_id=[0-9a-f-]{36} event_type=\S+ source=\S+ priority=\S+ status=\d{3}"
)


def _clear(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "HERMES_BRIDGE_WAKE_TOKEN",
        "HERMES_BRIDGE_WAKE_WEBHOOK_URL",
        "HERMES_BRIDGE_WAKE_SENDER_SECRET",
        "HERMES_BRIDGE_WAKE_SENDER_SCHEME",
        "HERMES_BRIDGE_STATUS_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)


def _body(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "event_type": "routine",
        "source": "local",
        "priority": "high",
        "message": MESSAGE,
    }
    payload.update(overrides)
    return payload


def _post(http: TestClient, body: dict[str, object] | None = None, token: str | None = TOKEN, **kwargs: object) -> httpx.Response:
    headers = dict(kwargs.pop("headers", {}))  # type: ignore[arg-type]
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    if body is None:
        return http.post("/wake", headers=headers, **kwargs)  # type: ignore[arg-type]
    return http.post("/wake", json=body, headers=headers)


def _settings(tmp_path: Path, **wake_overrides: object) -> object:
    base = make_settings(tmp_path)
    wake = base.wake.model_copy(
        update={
            "enabled": True,
            "cooldown_seconds": 0,
            "dedupe_seconds": 0,
            "daily_cap": 20,
            "timeout_seconds": 2,
            "token_file": str(tmp_path / "no-wake-token"),
            "webhook_url_file": str(tmp_path / "no-wake-url"),
            "sender_secret_file": str(tmp_path / "no-wake-sender"),
            **wake_overrides,
        }
    )
    return base.model_copy(update={"wake": wake})


@contextmanager
def _app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: httpx.BaseTransport | None,
    *,
    envs: dict[str, str] | None = None,
    settings: object | None = None,
    base_url: str = ISSUER,
) -> Iterator[tuple[TestClient, object]]:
    _clear(monkeypatch)
    if envs is None:
        envs = {
            "HERMES_BRIDGE_WAKE_TOKEN": TOKEN,
            "HERMES_BRIDGE_WAKE_WEBHOOK_URL": WEBHOOK,
            "HERMES_BRIDGE_WAKE_SENDER_SECRET": SENDER,
        }
    for key, value in envs.items():
        monkeypatch.setenv(key, value)
    chosen = settings if settings is not None else _settings(tmp_path)
    runtime = build_runtime(chosen, password=PASSWORD, backend=FakeHermes(), wake_transport=transport)  # type: ignore[arg-type]
    try:
        with TestClient(create_app(runtime), base_url=base_url, follow_redirects=False) as http:
            yield http, runtime
    finally:
        runtime.store.close()


def _capture(status: int = 204) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"echo": WEBHOOK, "token": TOKEN, "sender": SENDER})

    return httpx.MockTransport(handler), seen


def _assert_quiet(response: httpx.Response, caplog: pytest.LogCaptureFixture) -> None:
    blob = response.text + json.dumps(dict(response.headers))
    for secret in (WEBHOOK, TOKEN, SENDER, OTHER, MESSAGE):
        assert secret not in blob
        assert secret not in caplog.text
    for record in caplog.records:
        if record.name == "hermes_agent_mcp_bridge.wake":
            assert _LOG.fullmatch(record.getMessage())
            assert "http" not in record.getMessage()


def test_tokens_match_uses_digests() -> None:
    assert tokens_match(TOKEN, TOKEN)
    assert not tokens_match(TOKEN, OTHER)
    assert not tokens_match(TOKEN, TOKEN[:-1] + "q")
    assert not tokens_match("short", TOKEN)


def test_parse_wake_body_rejects_anything_outside_the_allowlists() -> None:
    settings = WakeSettings()
    good, reason = parse_wake_body(json.dumps(_body()).encode(), settings)
    assert reason == ""
    assert good is not None and good.message == MESSAGE
    for raw, expected in (
        (b"", "body"),
        (b"{", "body"),
        (json.dumps({**_body(), "note": "x"}).encode(), "body"),
        (json.dumps(_body(event_type="Routine")).encode(), "event_type"),
        (json.dumps(_body(source="laptop")).encode(), "source"),
        (json.dumps(_body(priority="critical")).encode(), "priority"),
        (json.dumps(_body(message="  ")).encode(), "message"),
        (json.dumps(_body(message="m" * 501)).encode(), "message"),
        (json.dumps(_body(message=1)).encode(), "message"),
    ):
        parsed, why = parse_wake_body(raw, settings)
        assert parsed is None and why == expected


def test_disabled_by_default_does_not_call_the_webhook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    settings = make_settings(tmp_path)
    assert settings.wake.enabled is False
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, _runtime):
        response = _post(http, _body())
        assert response.status_code == 503
        assert response.json()["error"] == "wake_disabled"
        assert response.headers["cache-control"] == "no-store"
        assert http.get("/healthz").status_code == 200
        assert http.get("/.well-known/oauth-authorization-server").json()["scopes_supported"] == ["hermes:ask"]
        assert http.get("/status.json").status_code == 200
    assert seen == []
    _assert_quiet(response, caplog)


def test_missing_token_is_unconfigured_not_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    with _app(tmp_path, monkeypatch, transport, envs={"HERMES_BRIDGE_WAKE_WEBHOOK_URL": WEBHOOK}) as (http, _runtime):
        denied = _post(http, _body(), token=TOKEN)
        anonymous = _post(http, _body(), token=None)
    assert denied.status_code == 503
    assert denied.json()["error"] == "wake_unconfigured"
    assert anonymous.status_code == 503
    assert TOKEN not in denied.text
    assert WEBHOOK not in denied.text
    assert seen == []


def test_auth_fails_closed_and_missing_url_stays_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    with _app(tmp_path, monkeypatch, transport, envs={"HERMES_BRIDGE_WAKE_TOKEN": TOKEN}) as (http, _runtime):
        missing = _post(http, _body(), token=None)
        assert missing.status_code == 401
        assert missing.json()["error"] == "unauthorized"
        assert 'scope="hermes:wake"' in missing.headers["www-authenticate"]
        malformed = http.post("/wake", json=_body(), headers={"authorization": "bearer " + TOKEN})
        assert malformed.status_code == 401
        spaced = http.post("/wake", json=_body(), headers={"authorization": "Bearer  " + TOKEN})
        assert spaced.status_code == 401
        wrong = _post(http, _body(), token=OTHER)
        assert wrong.status_code == 403
        assert wrong.json()["error"] == "forbidden"
        unconfigured = _post(http, _body())
        assert unconfigured.status_code == 503
        assert unconfigured.json()["error"] == "wake_unconfigured"
        assert WEBHOOK not in unconfigured.text
    assert seen == []


def test_validation_allowlists_and_no_secret_echo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    with _app(tmp_path, monkeypatch, transport) as (http, _runtime):
        cases = [
            (_body(event_type="nope"), "event_type"),
            (_body(source="laptop"), "source"),
            (_body(priority="critical"), "priority"),
            (_body(message="m" * 501), "message"),
            ({**_body(), "webhook_url": WEBHOOK}, "body"),
        ]
        for body, reason in cases:
            response = _post(http, body)
            assert response.status_code == 400
            assert response.json()["reason"] == reason
            assert WEBHOOK not in response.text
            assert TOKEN not in response.text
        plain = http.post(
            "/wake",
            content=b"not-json",
            headers={"authorization": f"Bearer {TOKEN}", "content-type": "text/plain"},
        )
        assert plain.status_code == 400
        assert plain.json()["reason"] == "body"
    assert seen == []
    for secret in (WEBHOOK, TOKEN, SENDER):
        assert secret not in caplog.text


def test_accepted_delivery_is_minimal_and_logged_without_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    frozen = datetime(2026, 12, 11, 15, 4, 5, tzinfo=UTC)
    secret_message = f"please look at {WEBHOOK} using {TOKEN} and {SENDER}"
    with _app(tmp_path, monkeypatch, transport) as (http, runtime):
        runtime.wake.now = lambda: frozen  # type: ignore[attr-defined]
        assert runtime.settings.wake.sender_scheme == "header"  # type: ignore[attr-defined]
        response = _post(http, _body(message=secret_message))
        assert response.status_code == 202
        payload = response.json()
        assert set(payload) == {"status", "correlation_id"}
        assert payload["status"] == "accepted"
        assert re.fullmatch(r"[0-9a-f-]{36}", payload["correlation_id"])
        _assert_quiet(response, caplog)
        lines = [record.getMessage() for record in caplog.records if record.name == "hermes_agent_mcp_bridge.wake"]
        assert lines == [
            f"wake correlation_id={payload['correlation_id']} event_type=routine source=local priority=high status=202"
        ]
    assert len(seen) == 1
    outbound = json.loads(seen[0].content)
    assert set(outbound) == {"event_type", "source", "priority", "message", "timestamp", "correlation_id"}
    assert outbound["message"] == secret_message
    assert outbound["timestamp"] == "2026-12-11T15:04:05Z"
    assert outbound["correlation_id"] == payload["correlation_id"]
    assert seen[0].headers["x-hermes-wake-key"] == SENDER
    assert "authorization" not in seen[0].headers
    assert seen[0].url.host == "hooks.example.test"


@pytest.mark.parametrize("scheme", ["header", "bearer", "hmac_sha256"])
def test_sender_header_is_omitted_when_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheme: str) -> None:
    transport, seen = _capture()
    settings = _settings(tmp_path, sender_scheme=scheme)
    with _app(
        tmp_path,
        monkeypatch,
        transport,
        envs={"HERMES_BRIDGE_WAKE_TOKEN": TOKEN, "HERMES_BRIDGE_WAKE_WEBHOOK_URL": WEBHOOK},
        settings=settings,
    ) as (http, _runtime):
        assert _post(http, _body()).status_code == 202
    assert "x-hermes-wake-key" not in seen[0].headers
    assert "authorization" not in seen[0].headers
    assert "x-hub-signature-256" not in seen[0].headers
    assert SENDER not in seen[0].content.decode()


def test_upstream_error_timeout_and_redirect_are_502(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")

    def error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=WEBHOOK + TOKEN + SENDER)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": WEBHOOK})

    with _app(tmp_path, monkeypatch, httpx.MockTransport(error)) as (http, _runtime):
        failed = _post(http, _body())
    assert failed.status_code == 502
    assert failed.json()["error"] == "wake_upstream"
    assert set(failed.json()) == {"error", "correlation_id"}
    _assert_quiet(failed, caplog)

    with _app(tmp_path, monkeypatch, httpx.MockTransport(timeout)) as (http, _runtime):
        timed = _post(http, _body())
    assert timed.status_code == 502
    assert WEBHOOK not in timed.text
    assert TOKEN not in caplog.text

    seen: list[httpx.Request] = []

    def once(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return redirect(request)

    with _app(tmp_path, monkeypatch, httpx.MockTransport(once)) as (http, _runtime):
        bounced = _post(http, _body())
    assert bounced.status_code == 502
    assert len(seen) == 1
    assert WEBHOOK not in bounced.text


def test_cooldown_dedupe_and_daily_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    clock = [1_000.0]
    settings = _settings(tmp_path / "cool", cooldown_seconds=60, dedupe_seconds=300, daily_cap=5)
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, runtime):
        runtime.wake.clock = lambda: clock[0]  # type: ignore[attr-defined]
        assert _post(http, _body(message="one")).status_code == 202
        cooled = _post(http, _body(message="two"))
        assert cooled.status_code == 429
        assert cooled.json()["reason"] == "cooldown"
        other_source = _post(http, _body(message="two", source="spark"))
        assert other_source.status_code == 202
        clock[0] = 1_060.0
        duplicate = _post(http, _body(message="one", source="local"))
        assert duplicate.status_code == 429
        assert duplicate.json()["reason"] == "dedupe"
        clock[0] = 1_400.0
        assert _post(http, _body(message="one", source="local")).status_code == 202
    assert len(seen) == 3

    transport, seen = _capture()
    capped = _settings(tmp_path / "cap", daily_cap=2)
    with _app(tmp_path / "cap", monkeypatch, transport, settings=capped) as (http, runtime):
        frozen = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
        runtime.wake.now = lambda: frozen  # type: ignore[attr-defined]
        assert _post(http, _body(message="a")).status_code == 202
        assert _post(http, _body(message="b")).status_code == 202
        limited = _post(http, _body(message="c"))
        assert limited.status_code == 429
        assert limited.json()["reason"] == "daily_cap"
        counter = Path(runtime.settings.data_dir) / "wake-daily.json"  # type: ignore[attr-defined]
        text = counter.read_text(encoding="utf-8")
        assert text == '{"day":"2026-12-11","count":2}'
        assert WEBHOOK not in text and TOKEN not in text
        assert stat.S_IMODE(counter.stat().st_mode) == 0o600
        data_dir = runtime.settings.data_dir  # type: ignore[attr-defined]
    assert len(seen) == 2
    transport, seen = _capture()
    runtime = build_runtime(capped, password=PASSWORD, backend=FakeHermes(), wake_transport=transport)  # type: ignore[arg-type]
    try:
        with TestClient(create_app(runtime), base_url=ISSUER, follow_redirects=False) as http:
            runtime.wake.now = lambda: datetime(2026, 12, 11, 2, 0, tzinfo=UTC)
            again = _post(http, _body(message="d"))
            assert again.status_code == 429
            assert again.json()["reason"] == "daily_cap"
            assert Path(data_dir, "wake-daily.json").read_text(encoding="utf-8").endswith('"count":2}')
    finally:
        runtime.store.close()
    assert seen == []


def test_duplicate_does_not_burn_a_daily_slot_and_upstream_failure_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, seen = _capture()
    settings = _settings(tmp_path, dedupe_seconds=300, daily_cap=3)
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, runtime):
        assert _post(http, _body()).status_code == 202
        assert _post(http, _body()).status_code == 429
        text = (Path(runtime.settings.data_dir) / "wake-daily.json").read_text(encoding="utf-8")  # type: ignore[attr-defined]
        assert text.endswith('"count":1}')
    assert len(seen) == 1

    def error(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    settings = _settings(tmp_path / "other", daily_cap=1)
    with _app(tmp_path / "other", monkeypatch, httpx.MockTransport(error), settings=settings) as (http, runtime):
        assert _post(http, _body(message="a")).status_code == 502
        blocked = _post(http, _body(message="b"))
        assert blocked.status_code == 429
        assert blocked.json()["reason"] == "daily_cap"


def test_min_priority_gate_does_not_deliver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    settings = _settings(tmp_path, min_priority="high")
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, runtime):
        low = _post(http, _body(priority="low"))
        assert low.status_code == 429
        assert low.json()["reason"] == "min_priority"
        assert not (Path(runtime.settings.data_dir) / "wake-daily.json").exists()  # type: ignore[attr-defined]
        assert _post(http, _body(priority="urgent")).status_code == 202
    assert len(seen) == 1


def test_corrupt_daily_counter_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    with _app(tmp_path, monkeypatch, transport) as (http, runtime):
        path = Path(runtime.settings.data_dir) / "wake-daily.json"  # type: ignore[attr-defined]
        path.write_text(json.dumps({"day": "2026-12-11", "count": 1, "webhook_url": WEBHOOK}), encoding="utf-8")
        response = _post(http, _body())
        assert response.status_code == 503
        assert response.json()["error"] == "wake_unconfigured"
        assert WEBHOOK not in response.text
    assert seen == []


def test_secret_files_must_be_mode_0600_outside_dev_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    token_path = tmp_path / "wake_token"
    url_path = tmp_path / "wake_url"
    token_path.write_text(TOKEN + "\n", encoding="utf-8")
    url_path.write_text(WEBHOOK + "\n", encoding="utf-8")
    token_path.chmod(0o644)
    url_path.chmod(0o600)
    settings = make_settings(tmp_path).model_copy(
        update={
            "server": ServerSettings(
                issuer="https://bridge.example.com",
                resource="https://bridge.example.com/mcp",
                dev_mode=False,
            ),
            "wake": WakeSettings(
                enabled=True,
                cooldown_seconds=0,
                dedupe_seconds=0,
                token_file=str(token_path),
                webhook_url_file=str(url_path),
                sender_secret_file=str(tmp_path / "missing-sender"),
            ),
        }
    )
    with _app(
        tmp_path,
        monkeypatch,
        transport,
        envs={},
        settings=settings,
        base_url="https://bridge.example.com",
    ) as (http, _runtime):
        assert _post(http, _body()).status_code == 503
    assert seen == []
    token_path.chmod(0o600)
    with _app(
        tmp_path,
        monkeypatch,
        transport,
        envs={},
        settings=settings,
        base_url="https://bridge.example.com",
    ) as (http, _runtime):
        response = _post(http, _body())
        assert response.status_code == 202
        assert WEBHOOK not in response.text
        assert TOKEN not in response.text
    assert len(seen) == 1
    assert "x-hermes-wake-key" not in seen[0].headers


def test_weak_sender_secret_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    with _app(
        tmp_path,
        monkeypatch,
        transport,
        envs={
            "HERMES_BRIDGE_WAKE_TOKEN": TOKEN,
            "HERMES_BRIDGE_WAKE_WEBHOOK_URL": WEBHOOK,
            "HERMES_BRIDGE_WAKE_SENDER_SECRET": "too-short",
        },
    ) as (http, _runtime):
        assert _post(http, _body(), token=None).status_code == 401
        assert _post(http, _body()).status_code == 503
    assert seen == []


def test_consent_listener_does_not_mount_wake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_TOKEN", TOKEN)
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_WEBHOOK_URL", WEBHOOK)
    runtime = build_runtime(_settings(tmp_path), password=PASSWORD, backend=FakeHermes())  # type: ignore[arg-type]
    try:
        with TestClient(create_app(runtime, role="consent"), base_url="http://127.0.0.1:8766", follow_redirects=False) as http:
            assert http.post("/wake", json=_body(), headers={"authorization": f"Bearer {TOKEN}"}).status_code == 404
    finally:
        runtime.store.close()


def test_config_rejects_secret_values_and_loads_the_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pasted = tmp_path / "config.yaml"
    pasted.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n"
        "wake:\n  enabled: true\n  webhook_url: https://hooks.example.test/secret\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="invalid config"):
        load_settings(pasted)
    url_path = tmp_path / "config-url.yaml"
    url_path.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n"
        "wake:\n  webhook_url_file: https://hooks.example.test/wake\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="path"):
        load_settings(url_path)
    priority = tmp_path / "config-priority.yaml"
    priority.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n"
        "wake:\n  min_priority: critical\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="min_priority"):
        load_settings(priority)
    for key in list(os.environ):
        if key.startswith("HERMES_BRIDGE_"):
            monkeypatch.delenv(key)
    example = load_settings(ROOT / "config.example.yaml")
    assert example.wake.enabled is False
    assert example.wake.daily_cap == 20
    assert example.wake.sender_scheme == "header"
    assert example.wake.webhook_url_env == "HERMES_BRIDGE_WAKE_WEBHOOK_URL"
    assert example.wake.token_file.endswith("secrets/wake_token")
    text = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    assert "webhook_url:" not in text
    assert WEBHOOK not in text
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_ENABLED", "true")
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_DAILY_CAP", "7")
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_MIN_PRIORITY", "high")
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_TIMEOUT_SECONDS", "nope")
    minimal = tmp_path / "minimal.yaml"
    minimal.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="numeric"):
        load_settings(minimal)
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_TIMEOUT_SECONDS", "12")
    loaded = load_settings(minimal)
    assert loaded.wake.enabled is True
    assert loaded.wake.daily_cap == 7
    assert loaded.wake.min_priority == "high"
    assert loaded.wake.timeout_seconds == 12
    assert loaded.wake.sender_scheme == "header"


def _canonical(payload: dict[str, str]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def test_sender_scheme_header_sends_the_secret_verbatim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    settings = _settings(tmp_path, sender_scheme="HEADER", sender_header="X-Custom-Wake-Key")
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, _runtime):
        response = _post(http, _body())
    assert response.status_code == 202
    assert seen[0].headers["x-custom-wake-key"] == SENDER
    assert "authorization" not in seen[0].headers
    assert "x-hub-signature-256" not in seen[0].headers
    assert seen[0].headers["content-type"].startswith("application/json")
    assert json.loads(seen[0].content)["message"] == MESSAGE
    _assert_quiet(response, caplog)


def test_sender_scheme_bearer_sends_authorization_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    settings = _settings(tmp_path, sender_scheme="BeArEr", sender_header="X-Custom-Wake-Key")
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, _runtime):
        response = _post(http, _body())
    assert response.status_code == 202
    assert seen[0].headers["authorization"] == f"Bearer {SENDER}"
    assert TOKEN not in seen[0].headers["authorization"]
    assert "x-custom-wake-key" not in seen[0].headers
    assert "x-hermes-wake-key" not in seen[0].headers
    assert "x-hub-signature-256" not in seen[0].headers
    assert seen[0].headers["content-type"].startswith("application/json")
    outbound = json.loads(seen[0].content)
    assert outbound["message"] == MESSAGE
    assert set(outbound) == {"event_type", "source", "priority", "message", "timestamp", "correlation_id"}
    _assert_quiet(response, caplog)
    assert f"Bearer {SENDER}" not in response.text
    assert f"Bearer {SENDER}" not in caplog.text


def test_sender_scheme_hmac_signs_the_exact_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    transport, seen = _capture()
    frozen = datetime(2026, 12, 11, 15, 4, 5, tzinfo=UTC)
    message = "café queue"
    settings = _settings(tmp_path, sender_scheme="hmac_sha256")
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, runtime):
        runtime.wake.now = lambda: frozen  # type: ignore[attr-defined]
        response = _post(http, _body(message=message))
        correlation_id = response.json()["correlation_id"]
    assert response.status_code == 202
    body = seen[0].content
    expected = _canonical(
        {
            "event_type": "routine",
            "source": "local",
            "priority": "high",
            "message": message,
            "timestamp": "2026-12-11T15:04:05Z",
            "correlation_id": correlation_id,
        }
    )
    assert body == expected
    assert "café".encode() in body
    digest = hmac.new(SENDER.encode("utf-8"), body, hashlib.sha256).hexdigest()
    signature = f"sha256={digest}"
    assert seen[0].headers["x-hub-signature-256"] == signature
    assert seen[0].headers["content-type"] == "application/json"
    assert "authorization" not in seen[0].headers
    assert "x-hermes-wake-key" not in seen[0].headers
    assert SENDER not in response.text
    assert signature not in response.text
    assert SENDER not in caplog.text
    assert signature not in caplog.text
    assert TOKEN not in caplog.text


def test_sender_scheme_hmac_uses_a_custom_header_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, seen = _capture()
    frozen = datetime(2026, 12, 11, 15, 4, 5, tzinfo=UTC)
    settings = _settings(tmp_path, sender_scheme="hmac_sha256", sender_header="X-Custom-Signature")
    with _app(tmp_path, monkeypatch, transport, settings=settings) as (http, runtime):
        runtime.wake.now = lambda: frozen  # type: ignore[attr-defined]
        response = _post(http, _body())
        correlation_id = response.json()["correlation_id"]
    body = bytes(seen[0].content)
    digest = hmac.new(SENDER.encode("utf-8"), body, hashlib.sha256).hexdigest()
    assert seen[0].headers["x-custom-signature"] == f"sha256={digest}"
    assert "x-hub-signature-256" not in seen[0].headers
    assert body == _canonical(
        {
            "correlation_id": correlation_id,
            "event_type": "routine",
            "message": MESSAGE,
            "priority": "high",
            "source": "local",
            "timestamp": "2026-12-11T15:04:05Z",
        }
    )


def test_sender_scheme_hmac_upstream_error_does_not_leak_the_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="hermes_agent_mcp_bridge.wake")
    seen: list[httpx.Request] = []

    def error(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        signature = request.headers.get("x-hub-signature-256", "")
        return httpx.Response(500, text=signature + SENDER + TOKEN + WEBHOOK)

    settings = _settings(tmp_path, sender_scheme="hmac_sha256")
    with _app(tmp_path, monkeypatch, httpx.MockTransport(error), settings=settings) as (http, _runtime):
        failed = _post(http, _body())
    assert failed.status_code == 502
    signature = seen[0].headers["x-hub-signature-256"]
    assert signature.startswith("sha256=")
    blob = failed.text + caplog.text
    assert signature not in blob
    assert SENDER not in blob
    assert TOKEN not in blob
    assert WEBHOOK not in blob


def test_sender_scheme_bearer_rejects_whitespace_in_the_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, seen = _capture()
    spaced = ("s" * 16) + " " + ("s" * 16)
    settings = _settings(tmp_path, sender_scheme="bearer")
    with _app(
        tmp_path,
        monkeypatch,
        transport,
        envs={
            "HERMES_BRIDGE_WAKE_TOKEN": TOKEN,
            "HERMES_BRIDGE_WAKE_WEBHOOK_URL": WEBHOOK,
            "HERMES_BRIDGE_WAKE_SENDER_SECRET": spaced,
        },
        settings=settings,
    ) as (http, _runtime):
        response = _post(http, _body())
    assert response.status_code == 503
    assert response.json()["error"] == "wake_unconfigured"
    assert spaced not in response.text
    assert seen == []


def test_sender_scheme_is_rejected_when_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bogus = "s" * 40
    pasted = tmp_path / "config.yaml"
    pasted.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n"
        f"wake:\n  sender_scheme: {bogus}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="sender_scheme must be header, bearer, or hmac_sha256") as caught:
        load_settings(pasted)
    assert bogus not in str(caught.value)
    for key in list(os.environ):
        if key.startswith("HERMES_BRIDGE_"):
            monkeypatch.delenv(key)
    minimal = tmp_path / "minimal.yaml"
    minimal.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\n"
        "consent:\n  public_url: http://127.0.0.1:9000\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_SENDER_SCHEME", "query")
    with pytest.raises(ConfigError, match="sender_scheme") as from_env:
        load_settings(minimal)
    assert "query" not in str(from_env.value)
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_SENDER_SCHEME", "  HMAC_SHA256  ")
    loaded = load_settings(minimal)
    assert loaded.wake.sender_scheme == "hmac_sha256"
    monkeypatch.setenv("HERMES_BRIDGE_WAKE_SENDER_SCHEME", "bearer")
    loaded = load_settings(minimal)
    assert loaded.wake.sender_scheme == "bearer"
