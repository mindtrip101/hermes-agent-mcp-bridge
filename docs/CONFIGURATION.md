# Configuration

Copy `config.example.yaml` to `config.yaml`. Paths inside the file are resolved relative to the file, and `~` is expanded. Environment variables override the file. An empty environment variable is ignored.

`hermes-agent-mcp-bridge init --config config.yaml` creates the signing key and the owner password. `serve` reads both and will not start if the password is missing.

Secrets are not fields on the config model. The owner password is `HERMES_BRIDGE_OWNER_PASSWORD` or the password file. The Hermes API key is `HERMES_BRIDGE_HERMES_API_KEY` or `hermes.api_key_file`. Both files must be a single line, mode `0600` (the mode check is skipped when `server.dev_mode` is true), and at least 14 characters with no spaces.

## server

| Field | Default | Meaning |
|---|---|---|
| `bind_host` | `127.0.0.1` | Loopback, or a private address if `allow_non_loopback_bind` is true. `0.0.0.0` and `::` are refused. |
| `bind_port` | `8765` | Public listener. |
| `issuer` | required | Exact origin of this process. No path, no trailing slash. HTTPS unless `dev_mode`. |
| `resource` | `issuer + /mcp` | Exact resource indicator and token audience. No trailing slash. Same scheme, host, and port as the issuer. |
| `allowed_hosts` | empty | Extra `Host` header names. The issuer host and loopback names are always allowed. |
| `allow_non_loopback_bind` | false | Allow a private or link-local bind address. |
| `dev_mode` | false | Allow an `http://` issuer for local tests. |

`HERMES_BRIDGE_BIND_HOST`, `HERMES_BRIDGE_BIND_PORT`, `HERMES_BRIDGE_ISSUER`, `HERMES_BRIDGE_RESOURCE`, `HERMES_BRIDGE_DEV_MODE`, `HERMES_BRIDGE_ALLOW_NON_LOOPBACK_BIND`, `HERMES_BRIDGE_ALLOWED_HOSTS` (comma-separated).

## consent

| Field | Default | Meaning |
|---|---|---|
| `exposure` | `tailnet` | `tailnet` serves the approval page only on the consent port. `public` mounts it on the issuer, is unsupported in the Kit MVP, and needs `public_mode_acknowledged`. |
| `bind_host` | `127.0.0.1` | Consent listener. Loopback only. |
| `bind_port` | `8766` | Must differ from the public port when exposure is `tailnet`. |
| `public_url` | unset | Required for `tailnet`. Forbidden for `public`. Exact origin, no trailing slash. |
| `public_mode_acknowledged` | false | Must be `true` for `exposure: public`, or the bridge refuses to start. Even then it logs a warning. See SECURITY.md. |
| `owner_password_file` | `secrets/owner_password` | Created by `init`. |

`HERMES_BRIDGE_CONSENT_EXPOSURE`, `HERMES_BRIDGE_CONSENT_BIND_PORT`, `HERMES_BRIDGE_CONSENT_PUBLIC_URL`, `HERMES_BRIDGE_PUBLIC_MODE_ACKNOWLEDGED`, `HERMES_BRIDGE_OWNER_PASSWORD_FILE`, `HERMES_BRIDGE_OWNER_PASSWORD`.

## hermes

| Field | Default | Meaning |
|---|---|---|
| `backend` | `http` | `http` calls `POST /v1/runs` and `GET /v1/runs/{id}`. `cli` runs `cli_argv`. |
| `base_url` | `http://127.0.0.1:8642` | Hermes API origin. No path. Loopback unless `allow_non_loopback`. Public IP addresses are refused even then. |
| `api_key_file` | `secrets/hermes_api_key` | Bearer token for the Hermes API. Required for `http` unless the env var is set. |
| `allow_non_loopback` | false | Allow a hostname or a private address, for a bridge running in a container. |
| `poll_interval_seconds` | `1` | Delay between run polls. |
| `run_timeout_seconds` | `300` | Wall clock for one run. |
| `instructions` | empty | Optional string sent as the runs API `instructions` field. 2000 characters at most. |
| `cli_argv` | empty | Required for `cli`. Must include the literal `{prompt_file}`. Must not contain `ignore-rules`. Config file only. |

`HERMES_BRIDGE_HERMES_BACKEND`, `HERMES_BRIDGE_HERMES_BASE_URL`, `HERMES_BRIDGE_HERMES_API_KEY_FILE`, `HERMES_BRIDGE_HERMES_ALLOW_NON_LOOPBACK`, `HERMES_BRIDGE_HERMES_API_KEY`.

The HTTP backend sends `Idempotency-Key` set to the bridge job id and does not trust `HTTP_PROXY` for that call.

## tokens

| Field | Default | Range |
|---|---|---|
| `access_ttl_seconds` | `900` | 60–900 |
| `refresh_ttl_seconds` | `2592000` (30 days) | 3600–7776000 |
| `code_ttl_seconds` | `120` | 30–600. Also how long the consent page stays valid. |
| `clock_skew_seconds` | `30` | 0–120 |

## limits

| Field | Default | Meaning |
|---|---|---|
| `max_prompt_chars` | `8000` | Reject longer prompts. |
| `max_output_chars` | `32000` | Truncate stored replies. `truncated` is true on the job. |
| `max_queue` | `8` | Queued plus running jobs. Further asks return `busy`. |
| `asks_per_hour` | `30` | Per subject. |
| `polls_per_minute` | `120` | `get_job` rate. |
| `sync_ask_enabled` | false | Register `ask_hermes_sync`. |
| `sync_timeout_seconds` | `30` | 1–120. The job keeps running after a sync timeout. |
| `job_retention_hours` | `168` | Delete finished jobs older than this at startup. |
| `worker_interval_seconds` | `0.5` | Idle delay in the worker. |

`HERMES_BRIDGE_SYNC_ASK` overrides `sync_ask_enabled`.

## Status page

`GET /status` renders a small HTML page. `GET /status.json` returns the same document as JSON. Both report version, queue depth, Hermes reachability, whether sync ask is enabled, and recent tool-call metadata. They do not include prompts or job ids. `recent_calls` on `POST /mcp` is the authenticated view and does include job ids.

`HERMES_BRIDGE_STATUS_TOKEN`, when set, requires `Authorization: Bearer` on both routes. The value is not a config-file field. Leave it unset only when the listener is not reachable beyond the machine. This is not how `POST /wake` behaves. Wake fails closed when its token is unset. See [WAKE.md](WAKE.md).

## wake

Off unless `enabled` is true. `POST /wake` delivers one small JSON body to a remote bot webhook. The webhook URL, the caller token, and the optional sender secret are not fields on this model. The file fields are paths. The `*_env` fields are environment variable names. See [WAKE.md](WAKE.md).

| Field | Default | Meaning |
|---|---|---|
| `enabled` | false | Mount a working wake endpoint. When false, `POST /wake` returns 503. |
| `webhook_url_env` | `HERMES_BRIDGE_WAKE_WEBHOOK_URL` | Name of the variable that holds the `https` URL. |
| `webhook_url_file` | `secrets/wake_webhook_url` | Single-line URL file, mode `0600` unless `dev_mode`. Used when the variable is unset. |
| `token_env` | `HERMES_BRIDGE_WAKE_TOKEN` | Name of the variable that holds the caller bearer. |
| `token_file` | `secrets/wake_token` | Bearer file. At least 32 characters, no spaces. |
| `sender_secret_env` | `HERMES_BRIDGE_WAKE_SENDER_SECRET` | Optional header value sent to the webhook. Unset means the header is omitted. |
| `sender_secret_file` | `secrets/wake_sender_secret` | Optional sender secret file. A missing file is fine. A present but unsafe file fails closed. |
| `sender_header` | `X-Hermes-Wake-Key` | Header name for scheme `header`, and for `hmac_sha256` when this is not the default. Not `Content-Type`, `Host`, or `Cookie`. Ignored by scheme `bearer`. |
| `sender_scheme` | `header` | `header`, `bearer`, or `hmac_sha256`. Case-insensitive. See [WAKE.md](WAKE.md). |
| `timeout_seconds` | `10` | 1–30. Outbound timeout. |
| `event_types` | `routine`, `alert`, `handoff` | Allowlist. |
| `sources` | `local`, `spark`, `cron`, `manual` | Allowlist. Cooldown is per source. |
| `priorities` | `low`, `normal`, `high`, `urgent` | Lowest to highest. |
| `max_message_chars` | `500` | 1–4000. |
| `cooldown_seconds` | `60` | Per source. 0 disables. 86400 at most. |
| `dedupe_seconds` | `300` | Same source, event type, priority, and message. 0 disables. |
| `daily_cap` | `20` | UTC-day cap for the whole process, 1–1000. Stored in `data/wake-daily.json`. |
| `min_priority` | unset | When set, a lower priority is refused and not delivered. |

`HERMES_BRIDGE_WAKE_ENABLED`, `HERMES_BRIDGE_WAKE_TIMEOUT_SECONDS`, `HERMES_BRIDGE_WAKE_DAILY_CAP`, `HERMES_BRIDGE_WAKE_COOLDOWN_SECONDS`, `HERMES_BRIDGE_WAKE_DEDUPE_SECONDS`, `HERMES_BRIDGE_WAKE_MAX_MESSAGE_CHARS`, `HERMES_BRIDGE_WAKE_MIN_PRIORITY`, `HERMES_BRIDGE_WAKE_WEBHOOK_URL_FILE`, `HERMES_BRIDGE_WAKE_TOKEN_FILE`, `HERMES_BRIDGE_WAKE_SENDER_SECRET_FILE`, `HERMES_BRIDGE_WAKE_SENDER_SCHEME`.

`HERMES_BRIDGE_WAKE_TOKEN`, `HERMES_BRIDGE_WAKE_WEBHOOK_URL`, and `HERMES_BRIDGE_WAKE_SENDER_SECRET` are the secret values. They override the files. They are not copied into the settings object.

## redirects

`private_schemes` defaults to `["cursor"]`. A private-use URI is accepted only when its authority contains a dot. HTTPS URIs and loopback HTTP URIs do not need to be listed. Set the list to `[]` to refuse private-use schemes.

`HERMES_BRIDGE_PRIVATE_SCHEMES` is a comma-separated override.

Loopback matching ignores the port and treats `localhost`, `127.0.0.1`, and `::1` as the same host. HTTPS URIs match exactly.

## hub

Off unless `enabled` is true. When it is on, the bridge registers `list_agents`, `delegate_task`, `task_status`, and `complete_task` in addition to the Hermes tools. `delegate_task` and `complete_task` count toward `asks_per_hour`. `list_agents` and `task_status` count toward `polls_per_minute`. The Hermes job worker also runs queued hub tasks.

| Field | Default | Meaning |
|---|---|---|
| `enabled` | false | Register the hub tools. |
| `policy` | `prefer_cheap` | The only policy. Lowest `cost_tier` among profiles the hub can call. |
| `strong_cost_tier` | `3` | A task with `strength: strong` is routed only to runnable profiles at or above this tier. 0–5. |
| `request_timeout_seconds` | `60` | 1–120. One provider call. A timeout is recorded and the next eligible profile is tried. |
| `max_wait_seconds` | `30` | 0–120. Ceiling for `delegate_task`'s `wait_seconds`. 0 returns as soon as the task is queued. |
| `max_task_chars` | `8000` | Reject a longer task. |
| `max_output_chars` | `32000` | Truncate the stored reply. |

`HERMES_BRIDGE_HUB_ENABLED`, `HERMES_BRIDGE_HUB_STRONG_COST_TIER`, `HERMES_BRIDGE_HUB_TIMEOUT_SECONDS`.

Each entry in `agents` is a profile:

| Field | Meaning |
|---|---|
| `name` | Lowercase slug, unique. This is the `agent` and `from_agent` value. |
| `provider` | `openai_compatible`, `anthropic`, `grok`, or `cursor`. |
| `model` | Model name sent to a push provider. For an inbox profile it is a label. |
| `system_prompt` | Optional. 4000 characters at most. Sent with the task. |
| `tools_allowed` | Tool names the profile is allowed to advertise. This version does not execute tools and does not send the list to the provider. |
| `cost_tier` | 0–5. Lower is cheaper. The cheap path picks the lowest tier. |
| `base_url` | Required for `openai_compatible` (include `/v1`). Optional for Anthropic, default `https://api.anthropic.com`. Optional for a grok profile that has `api_key_env`, default `https://api.x.ai/v1`. Forbidden on inbox profiles. |
| `api_key_env` | Name of the environment variable that holds the key. Empty is allowed for a loopback or private OpenAI-compatible URL, and it makes a `grok` profile an inbox. Required for Anthropic, for any non-local OpenAI-compatible URL, and for an outbound grok profile. Use `XAI_API_KEY_PERSONAL` and `XAI_API_KEY_BUSINESS` for the two xAI accounts. |
| `allow_private_base_url` | Allow an `http` URL whose host is a private or link-local IP. Use this for a model server on the LAN. |
| `account` | `personal` or `business`, and only on `provider: grok`. It labels which account the profile is for. The key still comes from `api_key_env`. |
| `max_tokens` | 16–8192, default 1024. |
| `token_param` | `max_tokens` (default, local servers and xAI), `max_completion_tokens` (some hosted OpenAI models), or `omit`. Push OpenAI-compatible profiles, including outbound grok. |
| `daily_request_budget` | Optional UTC-day cap on provider calls for this profile. Omit it for no cap. `0` means the profile is never called. |

`http` base URLs must be loopback, or a private IP with `allow_private_base_url`. `https` base URLs are allowed. The hub appends `/chat/completions` or `/v1/messages`. Do not put that path in `base_url`.

A `cursor` profile, and a `grok` profile with no `api_key_env`, is an inbox. `delegate_task` stores it as `waiting`. The client claims it with `complete_task` (omit `result` to claim, send `result` to finish). A grok profile with `api_key_env` is called like any other OpenAI-compatible endpoint.

## users

Optional. When absent, one user is synthesized from `subject` with all scopes, which keeps v0.1.0 configs working. Nothing else hardcodes a user id.

| Field | Default | Meaning |
|---|---|---|
| `id` | required | Letters, digits, `_`, `.`, `-`. Unique. Becomes the token `sub` and the job owner. |
| `display_name` | empty | Label only. |
| `scopes` | `[hermes:ask, hermes:status]` | Subset of `hermes:ask`, `hermes:run`, `hermes:status`, `hermes:admin`. |
| `profiles` | empty (all profiles) | Profile names this user may use. The first is the default for `ask_hermes`. |
| `token_file` / `token_env` | unset | Per-user static bearer token, used only when `auth.static_tokens_enabled` is true. The value is never in the config. At least 32 characters, one line, mode `0600` for files. |

Scope per tool: `hermes:ask` for `ask_hermes`, `ask_hermes_sync`, `get_job`, `list_jobs`, `cancel_job`, `list_profiles`. `hermes:status` for `bridge_status` and `recent_calls`. `hermes:run` for `run_task`. `hermes:admin` for `audit_tail` and the hub tools (`list_agents`, `delegate_task`, `task_status`, `complete_task`); it also lets a user see every user's jobs and calls. Tools the caller may not use are hidden from `tools/list` and refused with `forbidden`. Scopes come from this config, so editing them takes effect for existing OAuth tokens. OAuth access tokens still carry `hermes:ask`.

The OAuth owner-consent flow signs in the single owner password as the `subject` user (or the first user). Other users reach the bridge only with static tokens in the Kit MVP; per-user login (OIDC) is future work.

## auth

| Field | Default | Meaning |
|---|---|---|
| `static_tokens_enabled` | false | Accept `Authorization: Bearer <token>` on `/mcp` when it matches a user's token. Built for MCP clients that can only send a fixed header (for example Grok Bot custom connectors). Not verified with Grok Bot. Tokens are loaded at startup, only SHA-256 digests are kept in memory, comparison is constant time, and tokens are never logged. |

`HERMES_BRIDGE_STATIC_TOKENS_ENABLED`.

## profiles

Optional. When absent, the `hermes` block is the single profile `default`. Needs the `http` backend.

| Field | Default | Meaning |
|---|---|---|
| `name` | required | Unique. |
| `base_url` | `http://127.0.0.1:8642` | Same rules as `hermes.base_url`. |
| `api_key_file` / `api_key_env` | unset | This profile's Hermes key. If neither is set the default Hermes key is used. |
| `path_prefix` | empty | For multiplexed Hermes profiles, such as `/p/work` (Hermes 0.23 route shape; unverified end to end). |
| `data_class` | `normal` | `local_only` or `normal`. Stored and shown by `list_profiles` only. It does not change routing yet. |

Jobs record their profile. `ask_hermes` takes an optional `profile`; the default is the user's first allowed profile.

## playbooks

Optional. Each entry maps a name to a prompt template for `run_task`:

```yaml
playbooks:
  summarize:
    template: "Summarize in three bullets: {text}"
    profiles: [default]   # optional allowlist
    max_input_chars: 2000
```

`{name}` placeholders are the required inputs. Values are inserted as data in a single pass, so braces inside an input are never expanded. Missing or extra inputs, non-string inputs, and inputs over `max_input_chars` are refused. `run_task` needs `hermes:run`.

## Audit log

Every tool call appends a row to `audit_log` in `bridge.sqlite3`: time, user id, tool, outcome, job id, input and output sizes, and a SHA-256 chain over the entry and the previous hash. Prompts and replies are not stored. `Store.verify_audit_chain()` and the admin tool `audit_tail` report whether the chain verifies. The chain detects edits and deletions in the middle of the log; it cannot detect removal of the newest rows, so copy the latest hash somewhere else if you need that.

## data_dir and subject

`data_dir` (default `data`, env `HERMES_BRIDGE_DATA_DIR`) holds `signing-key.pem` and `bridge.sqlite3`. Moving it is a new bridge: old clients and tokens will not be found, and a new key will not verify old access tokens.

`subject` defaults to `owner`. Without a `users:` section it is the one user, with every scope, and the only `sub` this process issues. Keep it a short token with no spaces. With `users:`, `subject` is optional; if set it must be a configured user id, and if unset the first user is the one the owner consent flow signs in as.

## Host header

Requests whose `Host` name is not the issuer host, an `allowed_hosts` entry, or a loopback name are rejected with 400. This is the DNS-rebinding check. The tailnet name must be the issuer host (or listed in `allowed_hosts`).
