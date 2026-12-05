"""Bridge Kit: tailnet default, users and scopes, profiles, job tools, audit chain, playbooks."""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from hermes_agent_mcp_bridge.app import build_runtime, create_app
from hermes_agent_mcp_bridge.config import ConsentSettings, Settings, _reraise_config, load_settings, render_playbook
from hermes_agent_mcp_bridge.errors import ConfigError
from hermes_agent_mcp_bridge.hermes import FakeHermes, HttpHermes
from hermes_agent_mcp_bridge.runtime import Runtime
from hermes_agent_mcp_bridge.store import Store
from tests.conftest import ISSUER, PASSWORD, make_settings

ALICE = "alice-" + secrets.token_hex(20)
BOB = "bob-" + secrets.token_hex(20)
ROOT_TOKEN = "root-" + secrets.token_hex(20)


def validate(data: dict[str, Any]) -> Settings:
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        _reraise_config(exc)


def kit_settings(tmp_path: Path, **extra: Any) -> Settings:
    data = make_settings(tmp_path).model_dump()
    data.pop("subject")
    data["auth"] = {"static_tokens_enabled": True}
    data["users"] = [
        {"id": "alice", "scopes": ["hermes:ask", "hermes:status"], "profiles": ["main"], "token_env": "KIT_ALICE_TOKEN"},
        {"id": "bob", "scopes": ["hermes:ask", "hermes:run"], "profiles": ["main", "private"], "token_env": "KIT_BOB_TOKEN"},
        {"id": "root", "scopes": ["hermes:ask", "hermes:status", "hermes:run", "hermes:admin"], "token_file": "root_token"},
    ]
    data["profiles"] = [
        {"name": "main"},
        {"name": "private", "path_prefix": "/p/private", "data_class": "local_only"},
    ]
    data["playbooks"] = {
        "summarize": {"template": "Summarize: {text} (style {style})", "profiles": ["main"]},
    }
    data.update(extra)
    return validate(data)


TOKENS = {"alice": ALICE, "bob": BOB, "root": ROOT_TOKEN}


@pytest.fixture
def backends() -> dict[str, FakeHermes]:
    return {"main": FakeHermes(output="main-ok"), "private": FakeHermes(output="private-ok")}


@pytest.fixture
def kit(tmp_path: Path, backends: dict[str, FakeHermes]) -> Iterator[Runtime]:
    runtime = build_runtime(
        kit_settings(tmp_path),
        password=PASSWORD,
        backend=backends["main"],
        user_tokens=TOKENS,
        profile_backends=dict(backends),
    )
    yield runtime
    runtime.store.close()


def call(http: TestClient, token: str, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    response = http.post(
        "/mcp",
        headers={"authorization": f"Bearer {token}"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


def err(result: dict[str, Any]) -> str:
    assert result["isError"] is True
    return str(result["structuredContent"]["error"]["code"])


@pytest.fixture
def http(kit: Runtime) -> Iterator[TestClient]:
    # No lifespan: the worker stays stopped so jobs remain queued.
    yield TestClient(create_app(kit), base_url=ISSUER, follow_redirects=False)


# --- exposure ---------------------------------------------------------------------------------


def test_exposure_defaults_to_tailnet(tmp_path: Path) -> None:
    assert ConsentSettings().exposure == "tailnet"
    path = tmp_path / "config.yaml"
    path.write_text(
        "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\nconsent:\n  public_url: http://127.0.0.1:9000\n",
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.consent.exposure == "tailnet"
    assert settings.server.bind_host == "127.0.0.1"


def test_public_exposure_needs_the_acknowledgement(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    base = "server:\n  issuer: http://127.0.0.1:8765\n  dev_mode: true\nconsent:\n  exposure: public\n"
    path = tmp_path / "config.yaml"
    path.write_text(base, encoding="utf-8")
    with pytest.raises(ConfigError, match="public_mode_acknowledged"):
        load_settings(path)
    path.write_text(base + "  public_mode_acknowledged: true\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="hermes_agent_mcp_bridge.config"):
        settings = load_settings(path)
    assert settings.consent.exposure == "public"
    assert "unsupported" in caplog.text


# --- users and tokens -------------------------------------------------------------------------


def test_single_user_mode_synthesizes_the_subject_with_all_scopes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    users = settings.effective_users()
    assert [item.id for item in users] == ["owner"]
    assert set(users[0].scopes) == {"hermes:ask", "hermes:run", "hermes:status", "hermes:admin"}
    assert settings.oauth_subject == "owner"


def test_user_config_is_validated(tmp_path: Path) -> None:
    data = make_settings(tmp_path).model_dump()
    data.pop("subject")
    with pytest.raises(ConfigError, match="scopes"):
        validate({**data, "users": [{"id": "a", "scopes": ["hermes:root"]}]})
    with pytest.raises(ConfigError, match="unknown profile"):
        validate({**data, "users": [{"id": "a", "profiles": ["nope"]}]})
    with pytest.raises(ConfigError, match="duplicate"):
        validate({**data, "users": [{"id": "a"}, {"id": "a"}]})
    with pytest.raises(ConfigError, match="token_file"):
        validate({**data, "auth": {"static_tokens_enabled": True}, "users": [{"id": "a"}]})
    multi = validate({**data, "users": [{"id": "alice"}, {"id": "bob"}]})
    assert multi.oauth_subject == "alice"
    assert multi.users[0].scopes == ["hermes:ask", "hermes:status"]


def test_static_tokens_are_off_by_default(tmp_path: Path, fake: FakeHermes) -> None:
    runtime = build_runtime(make_settings(tmp_path), password=PASSWORD, backend=fake, user_tokens={"owner": ALICE})
    try:
        client = TestClient(create_app(runtime), base_url=ISSUER)
        response = client.post("/mcp", headers={"authorization": f"Bearer {ALICE}"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert response.status_code == 401
    finally:
        runtime.store.close()


def test_static_token_matches_one_user_and_unknown_is_rejected(http: TestClient) -> None:
    ok = call(http, ALICE, "list_profiles")
    assert [item["name"] for item in ok["structuredContent"]["profiles"]] == ["main"]
    bad = http.post("/mcp", headers={"authorization": "Bearer " + "x" * 40}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert bad.status_code == 401


def test_scopes_gate_each_tool(http: TestClient) -> None:
    assert err(call(http, BOB, "bridge_status")) == "forbidden"
    assert err(call(http, ALICE, "audit_tail")) == "forbidden"
    assert call(http, ALICE, "bridge_status")["isError"] is False
    listed = http.post(
        "/mcp",
        headers={"authorization": f"Bearer {ALICE}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    ).json()["result"]["tools"]
    names = {item["name"] for item in listed}
    assert "ask_hermes" in names and "bridge_status" in names
    assert "audit_tail" not in names and "run_task" not in names


def test_jobs_are_scoped_to_the_calling_user(http: TestClient) -> None:
    job_id = call(http, ALICE, "ask_hermes", {"prompt": "hello"})["structuredContent"]["job_id"]
    assert err(call(http, BOB, "get_job", {"job_id": job_id})) == "not_found"
    assert err(call(http, BOB, "cancel_job", {"job_id": job_id})) == "not_found"
    assert call(http, BOB, "list_jobs")["structuredContent"]["jobs"] == []
    own = call(http, ALICE, "list_jobs")["structuredContent"]["jobs"]
    assert [item["job_id"] for item in own] == [job_id]
    assert "prompt" not in own[0] and "result" not in own[0]
    assert own[0]["prompt_chars"] == 5 and own[0]["profile"] == "main"
    admin = call(http, ROOT_TOKEN, "list_jobs")["structuredContent"]["jobs"]
    assert admin[0]["user_id"] == "alice"
    assert call(http, ROOT_TOKEN, "get_job", {"job_id": job_id})["isError"] is False


def test_recent_calls_are_scoped_but_admin_sees_all(http: TestClient) -> None:
    call(http, ALICE, "ask_hermes", {"prompt": "x"})
    call(http, BOB, "ask_hermes", {"prompt": "y"})
    own = call(http, ALICE, "recent_calls")["structuredContent"]["calls"]
    assert [item["tool"] for item in own] == ["ask_hermes"]
    everyone = call(http, ROOT_TOKEN, "recent_calls")["structuredContent"]["calls"]
    assert len(everyone) >= 2


# --- profiles ---------------------------------------------------------------------------------


def test_profiles_are_allowlisted_and_recorded(http: TestClient, kit: Runtime) -> None:
    assert [i["name"] for i in call(http, BOB, "list_profiles")["structuredContent"]["profiles"]] == ["main", "private"]
    assert err(call(http, ALICE, "ask_hermes", {"prompt": "p", "profile": "private"})) == "forbidden"
    assert err(call(http, ALICE, "ask_hermes", {"prompt": "p", "profile": "missing"})) == "forbidden"
    queued = call(http, BOB, "ask_hermes", {"prompt": "p", "profile": "private"})["structuredContent"]
    assert queued["profile"] == "private"
    job = kit.store.get_job(queued["job_id"], "bob")
    assert job is not None and job.profile == "private" and job.user_id == "bob"
    default = call(http, BOB, "ask_hermes", {"prompt": "p"})["structuredContent"]
    assert default["profile"] == "main"


def test_worker_routes_each_job_to_its_profile(tmp_path: Path, backends: dict[str, FakeHermes]) -> None:
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=dict(backends)
    )
    try:
        with TestClient(create_app(runtime), base_url=ISSUER) as client:
            job_id = call(client, BOB, "ask_hermes", {"prompt": "route me", "profile": "private"})["structuredContent"]["job_id"]
            for _ in range(100):
                result = call(client, BOB, "get_job", {"job_id": job_id})["structuredContent"]
                if result["status"] == "succeeded":
                    break
                time.sleep(0.05)
        assert result["result"] == "private-ok"
        assert backends["private"].prompts == ["route me"] and backends["main"].prompts == []
    finally:
        runtime.store.close()


def test_profile_path_prefix_reaches_hermes() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"run_id": "run-1", "status": "completed", "output": "hi"})

    backend = HttpHermes("http://127.0.0.1:8642", "k" * 20, transport=httpx.MockTransport(handler), path_prefix="/p/private")
    assert backend.start("x", job_id="job_1") == "run-1"
    assert backend.poll("run-1").ok
    assert backend.stop("run-1", job_id="job_1") is True
    assert seen == [
        ("POST", "/p/private/v1/runs"),
        ("GET", "/p/private/v1/runs/run-1"),
        ("POST", "/p/private/v1/runs/run-1/stop"),
    ]


# --- cancel_job -------------------------------------------------------------------------------


def test_cancel_queued_job_is_immediate(http: TestClient, kit: Runtime) -> None:
    job_id = call(http, ALICE, "ask_hermes", {"prompt": "never runs"})["structuredContent"]["job_id"]
    done = call(http, ALICE, "cancel_job", {"job_id": job_id})["structuredContent"]
    assert done["status"] == "cancelled"
    assert kit.store.claim_next() is None
    assert err(call(http, ALICE, "cancel_job", {"job_id": job_id})) == "not_cancellable"


def test_cancel_running_job_stops_the_run_on_hermes(http: TestClient, kit: Runtime, backends: dict[str, FakeHermes]) -> None:
    job_id = call(http, ALICE, "ask_hermes", {"prompt": "long"})["structuredContent"]["job_id"]
    claimed = kit.store.claim_next()
    assert claimed is not None
    kit.store.set_backend_run(job_id, "run-abc")
    done = call(http, ALICE, "cancel_job", {"job_id": job_id})["structuredContent"]
    assert done["status"] == "cancelled"
    assert backends["main"].stopped == ["run-abc"]
    kit.store.finish_job(job_id, status="succeeded", result_text="late", error_code=None, truncated=False)
    job = kit.store.get_job(job_id, "alice")
    assert job is not None and job.status == "cancelled" and job.result_text is None


def test_cancel_marks_request_when_the_stop_fails(http: TestClient, kit: Runtime, backends: dict[str, FakeHermes]) -> None:
    backends["main"].stop = lambda run_id, *, job_id: False  # type: ignore[method-assign]
    job_id = call(http, ALICE, "ask_hermes", {"prompt": "long"})["structuredContent"]["job_id"]
    kit.store.claim_next()
    kit.store.set_backend_run(job_id, "run-abc")
    done = call(http, ALICE, "cancel_job", {"job_id": job_id})["structuredContent"]
    assert done == {"job_id": job_id, "status": "running", "cancel_requested": True}
    assert kit.store.cancel_requested(job_id)


# --- store migration --------------------------------------------------------------------------


def test_v010_database_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "data" / "bridge.sqlite3"
    path.parent.mkdir()
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY, owner_sub TEXT NOT NULL, status TEXT NOT NULL, prompt TEXT NOT NULL,
            result_text TEXT, error_code TEXT, backend_run_id TEXT, truncated INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE tool_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tool_name TEXT NOT NULL, ok INTEGER NOT NULL,
            error_code TEXT, job_id TEXT, created_at INTEGER NOT NULL
        );
        INSERT INTO jobs VALUES ('job_old', 'owner', 'succeeded', 'p', 'r', NULL, NULL, 0, 1, 2);
        INSERT INTO tool_calls (tool_name, ok, created_at) VALUES ('ask_hermes', 1, 1);
        """
    )
    conn.close()
    store = Store(path)
    try:
        job = store.get_job("job_old", "owner")
        assert job is not None and job.user_id == "owner" and job.profile == "default"
        assert store.get_job("job_old", "someone-else") is None
        assert store.recent_tool_calls(5)[0].user_id is None
        assert store.list_jobs("owner", limit=5)[0].job_id == "job_old"
        assert store.verify_audit_chain() == (True, None)
    finally:
        store.close()
    Store(path).close()


# --- audit chain ------------------------------------------------------------------------------


def test_audit_chain_records_sizes_not_content_and_detects_tampering(http: TestClient, kit: Runtime) -> None:
    secret_prompt = "very private prompt " + secrets.token_hex(8)
    call(http, ALICE, "ask_hermes", {"prompt": secret_prompt})
    call(http, BOB, "bridge_status")
    assert kit.store.verify_audit_chain() == (True, None)
    entries = kit.store.audit_tail(10)
    assert [item.outcome for item in entries] == ["forbidden", "ok"]
    assert entries[1].input_chars > len(secret_prompt)
    conn = sqlite3.connect(kit.store.path)
    dump = json.dumps(conn.execute("SELECT * FROM audit_log").fetchall())
    assert secret_prompt not in dump
    tail = call(http, ROOT_TOKEN, "audit_tail")["structuredContent"]
    assert tail["chain_ok"] is True and tail["entries"][-1]["tool"] == "ask_hermes"
    conn.execute("UPDATE audit_log SET outcome = 'ok' WHERE id = ?", (entries[0].audit_id,))
    conn.commit()
    assert kit.store.verify_audit_chain() == (False, entries[0].audit_id)
    conn.execute("UPDATE audit_log SET outcome = 'forbidden' WHERE id = ?", (entries[0].audit_id,))
    conn.execute("DELETE FROM audit_log WHERE id = ?", (entries[1].audit_id,))
    conn.commit()
    conn.close()
    assert kit.store.verify_audit_chain()[0] is False
    assert call(http, ROOT_TOKEN, "audit_tail")["structuredContent"]["chain_ok"] is False


# --- run_task ---------------------------------------------------------------------------------


def test_run_task_renders_inputs_as_data(http: TestClient, kit: Runtime) -> None:
    result = call(
        http, BOB, "run_task", {"playbook": "summarize", "inputs": {"text": "{style} {0} {__class__}", "style": "short"}}
    )["structuredContent"]
    job = kit.store.get_job(result["job_id"], "bob")
    assert job is not None
    assert job.prompt == "Summarize: {style} {0} {__class__} (style short)"
    assert job.profile == "main"


def test_run_task_errors_are_clear(http: TestClient) -> None:
    assert err(call(http, BOB, "run_task", {"playbook": "nope", "inputs": {}})) == "unknown_playbook"
    missing = call(http, BOB, "run_task", {"playbook": "summarize", "inputs": {"text": "x"}})
    assert err(missing) == "invalid_input"
    assert "inputs" in missing["structuredContent"]["error"]["message"]
    extra = call(http, BOB, "run_task", {"playbook": "summarize", "inputs": {"text": "x", "style": "y", "z": "1"}})
    assert err(extra) == "invalid_input"
    assert err(call(http, BOB, "run_task", {"playbook": "summarize", "inputs": {"text": 5, "style": "y"}})) == "invalid_input"
    assert err(call(http, BOB, "run_task", {"playbook": "summarize", "inputs": {"text": "a", "style": "b"}, "profile": "private"})) == "forbidden"


def test_run_task_needs_the_run_scope(http: TestClient) -> None:
    assert err(call(http, ALICE, "run_task", {"playbook": "summarize", "inputs": {}})) == "forbidden"


def test_playbook_inputs_are_length_capped(tmp_path: Path) -> None:
    settings = kit_settings(tmp_path)
    book = settings.playbooks["summarize"]
    with pytest.raises(ConfigError, match="too long"):
        render_playbook(book, {"text": "x" * (book.max_input_chars + 1), "style": "s"})


# --- review fixes: no plaintext static tokens -------------------------------------------------


def _holds(root: object, needle: str) -> bool:
    seen: set[int] = set()
    stack: list[object] = [root]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if needle in item:
                return True
            continue
        if isinstance(item, bytes | bytearray):
            if needle.encode() in bytes(item):
                return True
            continue
        if id(item) in seen or isinstance(item, int | float | bool | type(None) | type):
            continue
        seen.add(id(item))
        if isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list | tuple | set | frozenset):
            stack.extend(item)
        elif isinstance(item, logging.Filter | logging.Logger):
            stack.extend(vars(item).values())
        elif hasattr(item, "__dict__"):
            stack.extend(vars(item).values())
        elif hasattr(item, "__slots__"):
            stack.extend(getattr(item, name, None) for name in item.__slots__)
    return False


def test_runtime_object_graph_keeps_no_static_token_plaintext(tmp_path: Path, backends: dict[str, FakeHermes]) -> None:
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=dict(backends)
    )
    try:
        roots: list[object] = [runtime, runtime.worker, runtime.directory, runtime.secret_values]
        roots += [logging.getLogger(name).filters for name in ("hermes_agent_mcp_bridge", "uvicorn", "uvicorn.access")]
        for token in TOKENS.values():
            for root in roots:
                assert not _holds(root, token)
        assert _holds(runtime, PASSWORD)  # the walker does find retained secrets
        client = TestClient(create_app(runtime), base_url=ISSUER)
        assert call(client, ALICE, "list_profiles")["isError"] is False
    finally:
        runtime.store.close()


def test_hub_keeps_no_static_token_plaintext(tmp_path: Path) -> None:
    from hermes_agent_mcp_bridge.hub.service import Hub
    from hermes_agent_mcp_bridge.scrub import digest_of
    from tests.test_hub import sample_settings

    hub = Hub.open(
        sample_settings(), data_dir=tmp_path, secrets=[], secret_digests=frozenset({digest_of(ALICE)}), transport=None
    )
    try:
        assert not _holds(hub, ALICE)
    finally:
        hub.close()


def test_static_tokens_are_still_redacted_without_plaintext(
    tmp_path: Path, backends: dict[str, FakeHermes], caplog: pytest.LogCaptureFixture
) -> None:
    backends["main"].output = f"leaked {ALICE} and Authorization: Bearer {BOB}"
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=dict(backends)
    )
    try:
        with TestClient(create_app(runtime), base_url=ISSUER) as client:
            job_id = call(client, ALICE, "ask_hermes", {"prompt": "hi"})["structuredContent"]["job_id"]
            for _ in range(100):
                result = call(client, ALICE, "get_job", {"job_id": job_id})["structuredContent"]
                if result["status"] == "succeeded":
                    break
                time.sleep(0.05)
        assert ALICE not in result["result"] and BOB not in result["result"]
        with caplog.at_level(logging.DEBUG):
            logging.getLogger("hermes_agent_mcp_bridge").warning("token %s seen", ROOT_TOKEN)
            logging.getLogger("hermes_agent_mcp_bridge.config").warning("child token %s.", ROOT_TOKEN)
            logging.getLogger("hermes_agent_mcp_bridge.hub.service").warning('quoted "%s", (%s)', ALICE, BOB)
            logging.getLogger("hermes_agent_mcp_bridge.config").warning(f"glued x{ROOT_TOKEN}y{ALICE}z")
        assert len(caplog.records) >= 4
        for token in (ROOT_TOKEN, ALICE, BOB):
            assert token not in caplog.text
            assert all(token not in record.getMessage() for record in caplog.records)
    finally:
        runtime.store.close()


def test_formatted_log_output_never_contains_tokens_in_exceptions() -> None:
    import io

    from hermes_agent_mcp_bridge.scrub import install_scrubber

    install_scrubber([], DigestSetFor(TOKENS.values()))
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    parent = logging.getLogger("hermes_agent_mcp_bridge")
    child = logging.getLogger("hermes_agent_mcp_bridge.config")
    parent.addHandler(handler)
    try:
        for log in (parent, child):
            for text in (f"boom {ROOT_TOKEN}", f"({ALICE}).", f"x{BOB}y{ALICE}z", f'"{ROOT_TOKEN}",'):
                try:
                    raise RuntimeError(text)
                except RuntimeError:
                    log.exception("failed")
                    log.error("again", exc_info=True)
            log.warning("stack", stack_info=True)
            log.warning("stack %s", ALICE, stack_info=True, extra={})
        # tokens placed in the stack_info source line context
        out = stream.getvalue()
        assert "RuntimeError" in out and "Stack (most recent call last)" in out
        assert not any(token in out for token in TOKENS.values())
        assert "[redacted]" in out
    finally:
        parent.removeHandler(handler)
        install_scrubber([], frozenset())


def DigestSetFor(tokens):  # noqa: N802
    from hermes_agent_mcp_bridge.scrub import DigestSet

    return DigestSet(tokens)


def test_digest_redaction_handles_punctuation_and_concatenation() -> None:
    from hermes_agent_mcp_bridge.scrub import DigestSet, scrub_text

    digests = DigestSet([ALICE, BOB])
    cases = [
        f"{ALICE}.",
        f'"{ALICE}"',
        f"'{BOB}'",
        f"[{ALICE}] ({BOB}) <{ALICE}>",
        f"{ALICE},{BOB};{ALICE}:{BOB}!?",
        f"prefix{ALICE}",
        f"{ALICE}suffix",
        f"a{ALICE}{BOB}b",
        f"{ALICE}{ALICE}",
    ]
    for text in cases:
        out = scrub_text(text, [], digests)
        assert ALICE not in out and BOB not in out, text
        assert "[redacted]" in out
    assert scrub_text("plain words only", [], digests) == "plain words only"


def test_worker_and_hub_output_redact_punctuated_tokens(tmp_path: Path, backends: dict[str, FakeHermes]) -> None:
    from hermes_agent_mcp_bridge.scrub import DigestSet, scrub_text

    digests = DigestSet(TOKENS.values())
    hub_style = scrub_text(f"see ({ALICE}). Also '{BOB}'x{ROOT_TOKEN}", [], digests)
    assert not any(token in hub_style for token in TOKENS.values())

    backends["main"].output = f'leaked "{ALICE}." and [{BOB}], {ROOT_TOKEN}!'
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=dict(backends)
    )
    try:
        with TestClient(create_app(runtime), base_url=ISSUER) as client:
            job_id = call(client, ALICE, "ask_hermes", {"prompt": "hi"})["structuredContent"]["job_id"]
            for _ in range(100):
                result = call(client, ALICE, "get_job", {"job_id": job_id})["structuredContent"]
                if result["status"] == "succeeded":
                    break
                time.sleep(0.05)
        assert result["status"] == "succeeded"
        assert not any(token in result["result"] for token in TOKENS.values())
    finally:
        runtime.store.close()


def test_load_user_tokens_rejects_tokens_outside_the_documented_alphabet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hermes_agent_mcp_bridge.app import load_user_tokens
    from hermes_agent_mcp_bridge.config import ConfigError

    settings = kit_settings(tmp_path)
    monkeypatch.setenv("KIT_ALICE_TOKEN", ALICE)
    monkeypatch.setenv("KIT_BOB_TOKEN", BOB)
    (tmp_path / "root_token").write_text(ROOT_TOKEN)
    (tmp_path / "root_token").chmod(0o600)
    monkeypatch.chdir(tmp_path)
    assert load_user_tokens(settings)["alice"] == ALICE
    for bad in ("a" * 31, "a" * 31 + ".", "a" * 31 + " ", "a" * 40 + "!"):
        monkeypatch.setenv("KIT_ALICE_TOKEN", bad)
        with pytest.raises(ConfigError):
            load_user_tokens(settings)


def test_valid_static_token_predicate() -> None:
    from hermes_agent_mcp_bridge.scrub import valid_static_token

    assert valid_static_token("a" * 32)
    assert valid_static_token(ALICE)
    assert not valid_static_token("a" * 31)
    assert not valid_static_token("a" * 31 + ".")
    assert not valid_static_token("a" * 31 + " ")


# --- review fixes: removed profile fails closed -----------------------------------------------


def test_job_with_a_removed_profile_never_reaches_another_backend(tmp_path: Path, backends: dict[str, FakeHermes]) -> None:
    first = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=dict(backends)
    )
    job_id = first.store.create_job(owner_sub="bob", prompt="private prompt", profile="private")
    queued = first.store.create_job(owner_sub="bob", prompt="other prompt", profile="private")
    first.store.close()

    only_main = {"main": backends["main"]}
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends=only_main
    )
    try:
        assert call(TestClient(create_app(runtime), base_url=ISSUER), BOB, "cancel_job", {"job_id": queued})[
            "structuredContent"
        ]["status"] == "cancelled"
        with TestClient(create_app(runtime), base_url=ISSUER) as client:
            for _ in range(100):
                got = call(client, BOB, "get_job", {"job_id": job_id})["structuredContent"]
                if got["status"] == "failed":
                    break
                time.sleep(0.05)
        assert got["error"]["code"] == "profile_unavailable"
        assert backends["main"].prompts == [] and backends["main"].stopped == []
    finally:
        runtime.store.close()


def test_cancel_of_a_removed_profile_job_sends_no_stop(tmp_path: Path, backends: dict[str, FakeHermes]) -> None:
    runtime = build_runtime(
        kit_settings(tmp_path), password=PASSWORD, backend=backends["main"], user_tokens=TOKENS, profile_backends={"main": backends["main"]}
    )
    try:
        client = TestClient(create_app(runtime), base_url=ISSUER)
        job_id = runtime.store.create_job(owner_sub="bob", prompt="p", profile="private")
        runtime.store.claim_next()
        runtime.store.set_backend_run(job_id, "run-x")
        done = call(client, BOB, "cancel_job", {"job_id": job_id})["structuredContent"]
        assert done["status"] == "cancelled"
        assert backends["main"].stopped == [] and backends["main"].prompts == []
    finally:
        runtime.store.close()


# --- review fixes: no untrusted content in metadata -------------------------------------------


def test_untrusted_tool_names_and_job_ids_stay_out_of_metadata(
    http: TestClient, kit: Runtime
) -> None:
    from hermes_agent_mcp_bridge.mcp_rpc import status_document

    marker_tool = "leak-tool-" + secrets.token_hex(8)
    marker_job = "job_leak-" + secrets.token_hex(8)
    mine = call(http, ALICE, "ask_hermes", {"prompt": "x"})["structuredContent"]["job_id"]
    call(http, ALICE, "no_such_" + marker_tool, {})
    call(http, ALICE, "get_job", {"job_id": marker_job})
    call(http, ALICE, "cancel_job", {"job_id": marker_job})
    assert err(call(http, BOB, "get_job", {"job_id": mine})) == "not_found"
    call(http, ALICE, "get_job", {"job_id": mine})
    conn = sqlite3.connect(kit.store.path)
    for table in ("tool_calls", "audit_log"):
        dump = json.dumps(conn.execute(f"SELECT * FROM {table}").fetchall())
        assert marker_tool not in dump and marker_job not in dump
    bob_rows = [r for r in kit.store.recent_tool_calls(50) if r.user_id == "bob"]
    assert bob_rows and all(r.job_id is None for r in bob_rows)
    conn.close()
    public = json.dumps(status_document(kit))
    assert marker_tool not in public and marker_job not in public and "invalid" in public
    recent = json.dumps(call(http, ROOT_TOKEN, "recent_calls")["structuredContent"])
    assert marker_tool not in recent and mine in recent
