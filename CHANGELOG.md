# Changelog

## Unreleased

Hermes Bridge Kit MVP (0.2.0.dev0).

- `POST /wake` asks a remote bot webhook to run a routine. It is off unless `wake.enabled` is true, and it fails closed: a missing wake token or webhook URL returns 503 and does not deliver. The caller authenticates with a dedicated bearer token (`hermes:wake`) compared as a SHA-256 digest. Event type, source, priority, and message are allowlisted. Per-source cooldown, a dedupe window, a UTC daily cap (20 by default), and an optional minimum priority gate limit how often it fires. The webhook URL and secrets come from the environment or mode `0600` files, never from `config.yaml`, and they are not returned or logged. See [docs/WAKE.md](docs/WAKE.md).
- `wake.sender_scheme` (`header`, `bearer`, or `hmac_sha256`, default `header`) chooses how the optional sender secret is attached to that webhook. `bearer` sends `Authorization: Bearer`. `hmac_sha256` sends `X-Hub-Signature-256: sha256=<hex>` over the exact JSON bytes. An unset secret still sends no auth header. The caller's wake token is not forwarded.

- **Breaking default:** `consent.exposure` is now `tailnet` (was `public`). `exposure: public` refuses to start unless `consent.public_mode_acknowledged: true` is set, and then logs a warning. Tailscale Funnel is removed from the quickstart and setup docs; public mode is future work needing a separate owner approval.
- `users:` with scopes (`hermes:ask`, `hermes:run`, `hermes:status`, `hermes:admin`), profile allowlists, and per-user static bearer tokens (`auth.static_tokens_enabled`, off by default). Without `users:` the single `subject` user keeps every scope, so v0.1.0 configs still work.
- Jobs and tool calls record the user. `get_job`, `recent_calls`, `list_jobs`, and `cancel_job` are scoped to the caller; admin sees all. The SQLite schema upgrades in place.
- `profiles:` with per-profile Hermes URL, key, and `/p/<profile>` prefix; `list_profiles`; `ask_hermes` takes `profile`.
- New tools: `list_jobs`, `cancel_job` (calls `POST /v1/runs/{id}/stop` on the http backend), `list_profiles`, `run_task` (playbooks), and admin-only `audit_tail`.
- Hash-chained audit log with `verify_audit_chain()`.
- bridge-doctor `exposure` check.
- Docs: Hermes Bridge Kit intro, Compatibility table, `docs/KIT.md`.

- Hub tasks run on the Hermes job worker. `delegate_task` returns a task id immediately. `wait_seconds` can wait up to `hub.max_wait_seconds`. `task_status` polls.
- A failed or timed-out provider call is tried on the next eligible profile. Attempts are stored on the task.
- A `grok` profile with `api_key_env` calls the xAI chat-completions API. `XAI_API_KEY_PERSONAL` and `XAI_API_KEY_BUSINESS` keep the two accounts apart. A grok profile with no key, and every `cursor` profile, is an inbox finished with `complete_task`.
- Optional `daily_request_budget` on a profile. Routing skips a profile that has used its UTC-day cap.
- MCP tool `recent_calls` records tool name, outcome, and job id. It does not store prompts.
- `GET /status` and `GET /status.json` show bridge health and recent tool-call metadata, with job ids omitted. `HERMES_BRIDGE_STATUS_TOKEN` locks those routes when set.
- Companion apps under `apps/`: PR reviewer, bridge doctor, and status board. They are private builds and are not submitted to a marketplace.

## 0.1.0

Initial public release.

- Streamable HTTP MCP server with `ask_hermes`, `get_job`, `bridge_status`, and an optional bounded `ask_hermes_sync`
- OAuth 2.1 authorization server for a public client: discovery (RFC 8414 and RFC 9728), dynamic client registration, Client ID Metadata Documents, PKCE S256, resource indicators, refresh-token rotation, RFC 9207 `iss`, and an owner consent page
- SQLite persistence for clients, refresh tokens, and jobs
- RSA signing key generated on first run and stored mode `0600`
- Hermes 0.21 runs API backend (`POST /v1/runs` on loopback), plus a CLI adapter
- Optional second listener so the consent page can stay off a public funnel
- Commands: `hermes-agent-mcp-bridge init` and `hermes-agent-mcp-bridge serve`
