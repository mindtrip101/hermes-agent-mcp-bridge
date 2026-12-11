# hermes-agent-mcp-bridge

Expose a local Hermes agent over remote MCP with OAuth 2.1 public-client auth (DCR, CIMD, PKCE).

## Hermes Bridge Kit

This is the **Hermes Bridge Kit** (0.2.0.dev0): the bridge plus the pieces needed to run it for one owner today and several users later.

- **Tailnet-only by default.** `consent.exposure` is `tailnet`. Public exposure is not supported in the Kit MVP and the bridge refuses to start in that mode without an explicit acknowledgement. See [docs/SECURITY.md](docs/SECURITY.md).
- **Multi-user ready.** `users:` with scopes (`hermes:ask`, `hermes:run`, `hermes:status`, `hermes:admin`), per-user profiles, and optional per-user static bearer tokens (at least 32 characters from `A-Za-z0-9_-`, otherwise the bridge refuses to start). With no `users:` section the bridge runs as one owner, like v0.1.0.
- **Profiles.** Several Hermes API servers or `/p/<profile>` prefixes behind one bridge, with `list_profiles`.
- **Job tools.** `list_jobs` and `cancel_job` next to `ask_hermes` and `get_job`. `run_task` runs configured playbooks.
- **Hash-chained audit log** of tool calls (sizes and outcomes, never prompts or replies).

Start at [docs/KIT.md](docs/KIT.md). Details are in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

### Compatibility

| Target | Status | How checked |
|---|---|---|
| Hermes 0.23.0 API server (/health) | Verified (read-only) | GET /health on the Spark loopback returned {"status":"ok","platform":"hermes-agent","version":"0.23.0"} |
| Hermes 0.23 /v1/runs routes (POST /v1/runs, GET /v1/runs/{id}, POST /v1/runs/{id}/stop, /p/{profile} prefix) | Route table matches; authenticated run round-trip UNVERIFIED | Read the Hermes route table; unauthenticated probes return 405/401, no API key was used |
| Spark port 8642 over the tailnet | Not reachable (API server binds 127.0.0.1 only) — the bridge must run on the Hermes host or behind an owner-approved forward | TCP connect from a tailnet peer refused |
| Grok Bot MCP connector flow (streamable HTTP, OAuth DCR/CIMD, or static bearer header) | UNVERIFIED | Not tested end to end |
| ChatGPT / Cursor | As in v0.1.0 docs (unit-tested expectations only) | Existing tests |

The run API shape is covered by unit tests against the 0.21/0.23 run API shape. Nothing above is verified end to end with an authenticated run.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-blue)](.github/workflows/ci.yml)

<!-- TODO: add a demo GIF of connecting a client here. Do not commit a fabricated screenshot. -->

## Why

Official Hermes [`mcp-serve`](https://hermes-agent.nousresearch.com/marketplace/mcp-serve) is local stdio only (`hermes mcp-serve`). This bridge exposes Hermes over remote MCP: streamable HTTP at `{issuer}/mcp`, with standards OAuth 2.1 public-client auth. There is no client secret. Clients register with Dynamic Client Registration or a Client ID Metadata Document, and the authorization-code flow uses PKCE S256. ChatGPT, Cursor, and other MCP clients can connect. The agent, its tools, and its credentials stay on loopback.

The remote client queues a prompt and reads the reply (`ask_hermes`, `get_job`, `bridge_status`, `recent_calls`, plus `list_jobs`, `cancel_job`, `list_profiles`, and `run_task` when playbooks are configured). It does not receive the agent's own tools. `GET /status` is a small HTML view of the same health data and recent tool-call metadata.

`POST /wake` is separate from MCP. A local process can ask the bridge to call a remote bot webhook when a routine should run somewhere else. It is off by default and fails closed when the wake token or webhook URL is missing. The URL is an environment variable or a mode `0600` file, not a config value, and it is not written to responses or logs. See [docs/WAKE.md](docs/WAKE.md).

## Architecture

```mermaid
flowchart LR
  client[Remote MCP client]
  proxy[HTTPS reverse proxy]
  bridge[Bridge on 127.0.0.1:8765]
  store[(SQLite and signing key)]
  hermes[Hermes API on 127.0.0.1:8642]
  client -->|OAuth and POST /mcp| proxy --> bridge
  bridge --> store
  bridge -->|POST /v1/runs| hermes
```

The public listener serves discovery, `POST /oauth/register`, `POST /oauth/token`, `GET /oauth/jwks`, and `POST /mcp`. With the default `consent.exposure: tailnet`, the approval page is served only on `consent.bind_port` and is not mounted on that listener. `consent.exposure: public` (unsupported in the Kit MVP, needs `consent.public_mode_acknowledged: true`) would mount it on the issuer origin. See [docs/SETUP.md](docs/SETUP.md) and [docs/SECURITY.md](docs/SECURITY.md).

## Quickstart: connect ChatGPT in 5 minutes

ChatGPT is expected to work with a developer-mode custom MCP connector. A live ChatGPT session is not part of this repository's tests. The checklist is in [docs/CLIENTS.md](docs/CLIENTS.md). Use a separate data directory, port, and issuer for a first test.

You need Python 3.11 or newer, a Hermes Agent API server on `127.0.0.1:8642` (tested in unit tests against the 0.21/0.23 run API shape; see Compatibility), and an HTTPS name that only your tailnet can reach and that forwards to the bridge. Docker and more detail are in [docs/SETUP.md](docs/SETUP.md).

1. On the Hermes host, enable the API server (the Hermes docs for 0.21 use `~/.hermes/.env` for these two variables; see Compatibility) and start the gateway:

   ```
   API_SERVER_ENABLED=true
   API_SERVER_KEY=replace-with-a-long-random-string
   ```

   ```bash
   hermes gateway
   ```

2. Install the bridge, point `server.issuer` and `server.resource` at that tailnet origin, set `consent.public_url` to the tailnet URL of the consent port, and start it. `resource` is the MCP URL. It defaults to `issuer + /mcp`. Neither value may have a trailing slash. Leave `consent.exposure: tailnet` (the default).

   ```bash
   python -m venv .venv
   .venv/bin/pip install -e .
   cp config.example.yaml config.yaml
   # edit server.issuer, server.resource and consent.public_url
   mkdir -p secrets
   umask 077
   printf '%s\n' 'replace-with-a-long-random-string' > secrets/hermes_api_key
   chmod 0600 secrets/hermes_api_key
   .venv/bin/hermes-agent-mcp-bridge init --config config.yaml
   .venv/bin/hermes-agent-mcp-bridge serve --config config.yaml
   ```

   `init` prints the owner password once. Store it in a password manager. `serve` binds `127.0.0.1:8765` and does not print the password.

3. Make the two loopback ports (`8765` for MCP and OAuth, `8766` for the approval page) reachable from your tailnet over HTTPS, using the tailnet-only front you already run. This kit does not publish anything for you and does not document commands that change your Tailscale configuration. Set `server.issuer` to the origin clients will use for `8765`, with no path and no trailing slash, `server.resource` to that origin plus `/mcp`, and `consent.public_url` to the origin for `8766`. Do not publish the Hermes port `8642`. Do not publish either bridge port to the public internet.

4. Check discovery from the bridge machine:

   ```bash
   curl -sS http://127.0.0.1:8765/healthz
   curl -sS http://127.0.0.1:8765/.well-known/oauth-protected-resource
   curl -sS http://127.0.0.1:8765/.well-known/oauth-authorization-server
   ```

   The authorization-server document includes `code_challenge_methods_supported: ["S256"]`, `registration_endpoint`, `client_id_metadata_document_supported: true`, `token_endpoint_auth_methods_supported: ["none"]`, and `authorization_response_iss_parameter_supported: true`.

5. In ChatGPT, enable developer mode and add a custom MCP connector. Paste the `resource` URL (`https://bridge.example.com/mcp` with your host). Do not paste a bearer token. You do not create a client id. CIMD and DCR are both advertised. When the approval page opens, deny the request if the redirect host is not `chatgpt.com`. Otherwise enter the owner password from `init`.

6. Call `bridge_status`, then `ask_hermes` with a short prompt, then `get_job` with the returned job id.

ChatGPT's stable redirect, when the server sends RFC 9207 `iss` on every redirect, is `https://chatgpt.com/connector_platform_oauth_redirect`, with the CIMD document `https://chatgpt.com/oauth/client.json`. Both that form and the per-connection `https://chatgpt.com/connector/oauth/{callback_id}` form are accepted. This server does not verify `private_key_jwt` client assertions. The public-client method is `none`.

## Connect Cursor

Cursor is expected to work through Dynamic Client Registration. A live Cursor session is not part of this repository's tests.

1. Use the same bridge as above. Leave `redirects.private_schemes` at the example default, `cursor`. A private-use URI is accepted when its authority contains a dot, which covers `cursor://anysphere.cursor-mcp/oauth/callback`. Set `redirects.private_schemes` to `[]` to refuse that scheme. HTTPS and loopback redirects still register.
2. Add a remote MCP server whose URL is `server.resource`. Cursor's user `mcp.json`, or a project `.cursor/mcp.json`, is:

   ```json
   {
     "mcpServers": {
       "hermes-agent": {
         "url": "https://bridge.example.com/mcp"
       }
     }
   }
   ```

   Omit `headers` and omit `auth`. This bridge does not accept a static bearer on `POST /mcp`, and it rejects a client secret at `POST /oauth/register`. Cursor registers itself. There is no client id to paste.
3. Registration may list `cursor://anysphere.cursor-mcp/oauth/callback`, `https://www.cursor.com/agents/mcp/oauth/callback`, and a loopback URI such as `http://localhost:8787/callback`. Unusable URIs are dropped. The rest are kept. Loopback HTTP ignores the port and treats `localhost`, `127.0.0.1`, and `[::1]` as the same host.
4. Approve `/oauth/authorize` with the owner password after you read the client name and the redirect URI. The only scope this server advertises is `hermes:ask`.
5. Call `bridge_status`, then `ask_hermes`, then `get_job`.

## Tools

| Tool | Effect |
|---|---|
| `ask_hermes` | Queue a prompt. Returns a job id. |
| `get_job` | Read that job. The reply is included when the job has succeeded. |
| `bridge_status` | Version, queue depth, and whether the local agent health check answered. |
| `recent_calls` | Recent tool-call metadata (name, outcome, job id). Prompts are not returned. |
| `ask_hermes_sync` | Optional. Waits up to `sync_timeout_seconds` (120 at most) and otherwise returns the job id so the client can poll. Off unless `limits.sync_ask_enabled` is true. |
| `list_agents` | Optional. Profiles configured on the hub. Off unless `hub.enabled` is true. |
| `delegate_task` | Optional. Queue a hub task and return its id. Off unless `hub.enabled` is true. |
| `task_status` | Optional. Read one hub task, including provider attempts. Off unless `hub.enabled` is true. |
| `complete_task` | Optional. Claim an inbox task and store the client's result. Off unless `hub.enabled` is true. |

Access tokens are short-lived RS256 JWTs. Refresh tokens rotate in SQLite. The signing key is created on first run at `data/signing-key.pem` with mode `0600`.

## Agent hub

The hub is a second set of tools on the same bridge. It stays off unless `hub.enabled` is true. Until then a client sees `ask_hermes`, `get_job`, `bridge_status`, and `recent_calls`.

Turn it on when you want one MCP client, such as Grok Bot, to hand work to other models. Each model is an agent profile: a name, a provider, a model, a system prompt, the tools it may advertise, and a cost tier. Profiles share a task inbox in `data/hub.sqlite3`. `delegate_task` queues the work and returns a task id. The same worker that runs Hermes jobs calls the providers. `task_status` polls. Pass `wait_seconds` to wait up to `hub.max_wait_seconds` (30 by default) before that first reply.

```mermaid
flowchart LR
  client[MCP client such as Grok Bot]
  bridge[Bridge]
  hub[Agent hub]
  worker[Job worker]
  inbox[(Task inbox)]
  local[OpenAI-compatible local model]
  hosted[OpenAI, Anthropic, or xAI]
  client -->|delegate_task and task_status| bridge --> hub
  hub --> inbox
  worker --> hub
  hub -->|POST /chat/completions| local
  hub -->|HTTPS| hosted
  client -->|complete_task| hub
```

| Provider | What this version does |
|---|---|
| `openai_compatible` | Calls `{base_url}/chat/completions`. This is OpenAI, and it is also Ollama, vLLM, and llama.cpp. |
| `anthropic` | Calls the Messages API at `{base_url}/v1/messages` with `anthropic-version: 2023-06-01`. |
| `grok` | With `api_key_env` set, calls the xAI API at `{base_url}/chat/completions` (default `https://api.x.ai/v1`). Use `XAI_API_KEY_PERSONAL` and `XAI_API_KEY_BUSINESS` on separate profiles. With no key, the profile is an inbox: status `waiting`, finished by `complete_task`. |
| `cursor` | Inbox profile. `delegate_task` leaves the task `waiting`. A connected client claims it with `complete_task` and writes the result. The hub does not call Cursor. |

`tools_allowed` is stored on the profile and returned by `list_agents`. This version does not execute those tools and does not send them to the provider.

### Routing

`delegate_task` takes `task`, and optionally `agent`, `from_agent`, `strength` (`any` or `strong`), and `wait_seconds`.

- Name `agent` and that profile is tried first. The cost tier is ignored for that first try.
- Omit `agent` and the hub orders runnable profiles by `cost_tier`, then by name.
- Set `strength` to `strong` and automatic routing only considers runnable profiles whose `cost_tier` is at least `hub.strong_cost_tier` (3 by default). A local profile at tier 0 is skipped. Naming `agent` still tries that profile first.
- If a call errors or times out, the worker tries the next profile in that order and appends each try to `attempts` on the task. An explicit inbox profile (`cursor`, or `grok` with no API key) is not failed over; it stays `waiting` for `complete_task`.
- `from_agent` must be another configured profile. It is excluded from automatic routing, and its name is added to the system prompt so the callee knows who delegated.
- A profile cannot delegate to itself.
- `daily_request_budget`, when set, is a UTC-day cap on provider calls for that profile. A profile at the cap is skipped and the attempt is recorded as `budget`. Omit the field for no cap.

`cost_tier` is an integer from 0 through 5. Use 0 for a local model, 2 for a cheaper hosted model, and 3 or more for a model you only want when the task is marked strong.

`delegate_task` returns as soon as the task is queued, unless `wait_seconds` is set. The wait cannot exceed `hub.max_wait_seconds`. Each provider call still uses `hub.request_timeout_seconds` (60 by default, 120 at most). `delegate_task` and `complete_task` share the `asks_per_hour` limit with `ask_hermes`. `list_agents` and `task_status` share the `polls_per_minute` limit with `get_job`. A task left `running` across a restart is stored as `failed` with `interrupted`. A `queued` task is picked up again.

### Secrets

Keys are environment variables. `api_key_env: OPENAI_API_KEY` means the process reads `OPENAI_API_KEY`. The config file holds the name. A loopback OpenAI-compatible server may leave `api_key_env` empty. Anthropic and any non-local OpenAI-compatible URL require a name. Copy `.env.example` to `.env` and leave `.env` untracked. The bridge scrubs key values it saw at startup, and values still present when a result is stored, out of the stored reply.

### Run it against a local OpenAI-compatible model

Install and start the bridge the same way as the quickstart above. The Hermes API key file is still required for `serve`, because the Hermes backend is still constructed. The hub does not send its tasks to Hermes. Hermes itself does not have to be running for a hub call to succeed. `ask_hermes` will fail until it is.

1. Start a local server that speaks the OpenAI chat-completions API. Any one of these is enough:

   ```bash
   ollama serve
   ```

   ```bash
   # vLLM, on this machine. The model id you pass here is the profile's model.
   vllm serve MODEL_ID --host 127.0.0.1 --port 8000
   ```

   ```bash
   # llama.cpp
   llama-server -m model.gguf --host 127.0.0.1 --port 8080
   ```

2. In `config.yaml`, set `hub.enabled: true`. Point the `local` profile at that server and at a model it has loaded.

   | Server | `base_url` |
   |---|---|
   | Ollama | `http://127.0.0.1:11434/v1` |
   | vLLM | `http://127.0.0.1:8000/v1` |
   | llama.cpp `llama-server` | `http://127.0.0.1:8080/v1` |

   `base_url` is the API root. The hub appends `/chat/completions`. Leave `api_key_env` empty for these loopback URLs. `token_param` stays `max_tokens`, which is what these servers expect. For a hosted OpenAI model that rejects `max_tokens`, set `token_param: max_completion_tokens` on that profile.

3. A model server on another machine on the LAN, such as vLLM on a DGX Spark, is the same shape with a private address and the extra flag:

   ```yaml
   - name: spark
     provider: openai_compatible
     model: local-model
     cost_tier: 0
     base_url: http://192.168.1.20:8000/v1
     allow_private_base_url: true
   ```

   `http` to a public address is refused. A hostname on `http` is refused. Use an IP, or use `https`.

4. Export keys only for profiles you will actually call. A missing Anthropic key does not stop the process. The local profile does not need one.

   ```bash
   export OPENAI_API_KEY=replace-me
   export ANTHROPIC_API_KEY=replace-me
   export XAI_API_KEY_PERSONAL=replace-me
   export XAI_API_KEY_BUSINESS=replace-me
   .venv/bin/hermes-agent-mcp-bridge serve --config config.yaml
   ```

5. Connect a client as in the quickstart, then call the tools. Omit `agent` and the tier-0 local profile is chosen.

   ```json
   {"task": "Summarize these notes in three sentences."}
   ```

   Mark a task that should skip the local model:

   ```json
   {"task": "Check this patch for a race.", "strength": "strong"}
   ```

   Hand a task from one profile to another:

   ```json
   {"task": "Rewrite this function.", "agent": "anthropic", "from_agent": "local"}
   ```

   The reply includes `task_id` and `status`. `status` is `queued` until the worker finishes, or `succeeded` when `wait_seconds` was long enough. Poll `task_status` for `result` and `attempts`. `isError` is true when the status is `failed`.

   To leave the task for a connected Grok Bot or coding client, name an inbox profile and then call `complete_task`:

   ```json
   {"task": "Look at this diff.", "agent": "cursor"}
   ```

   ```json
   {"task_id": "task_…", "result": "The patch is safe to merge."}
   ```

   Omit `result` on `complete_task` to claim the task first (`status` becomes `claimed`). Send `result` to finish it.

For a loopback-only experiment, set `server.dev_mode: true` and `server.issuer` to `http://127.0.0.1:8765` with no path and no trailing slash. Do not publish that port. The automated tests mock HTTP. They do not start a model server.

## Clients

| Client | Status |
|---|---|
| Grok Bot custom connector | The only remote client this design has been used with. The automated tests do not open a live Grok Bot session. |
| ChatGPT developer-mode custom MCP connector | Expected to work. Not yet verified live. See [docs/CLIENTS.md](docs/CLIENTS.md). |
| Claude custom connector | Expected to work (CIMD or DCR). Not yet verified live. |
| Cursor remote MCP | Expected to work (DCR). Not yet verified live. |

## How this differs from similar projects

| | This bridge | [mlennie/hermes-mcp](https://github.com/mlennie/hermes-mcp) | [iamsupersocks/grokbot-hermes-bridge](https://github.com/iamsupersocks/grokbot-hermes-bridge) |
|---|---|---|---|
| Who can connect | Any remote MCP client that can do OAuth 2.1 as a public client | OAuth clients that can hold a client secret you minted, plus an optional static bearer | OAuth clients, documented around Grok Bot |
| Client registration | DCR and Client ID Metadata Documents, both persisted | DCR disabled. Static client id and secret | DCR. Clients stored in a JSON file |
| Consent | Owner password. Separate consent listener, tailnet-only by default | Authorize auto-approves. The client secret is the gate | Owner code. Pending approvals and authorization codes are in memory |
| Tokens | Short-lived RS256 access tokens, rotating refresh tokens in SQLite, RFC 9207 `iss` on the redirect | Confidential client plus PKCE | Access and refresh tokens. Rotating the owner secret invalidates tokens |
| Tools | `ask_hermes`, `get_job`, `bridge_status`, `recent_calls`, optional bounded `ask_hermes_sync` | A synchronous ask tool (see that project's README) | `hermes_ask` and `hermes_status` |
| Agent API | Hermes runs API (0.21/0.23 shape) on loopback, or a CLI adapter you configure | Hermes OpenAI-compatible HTTP API | Hermes CLI |
| Exposure | Bind loopback. Tailnet-only by default; public mode is future work | A tunnel you configure | A tunnel you configure |

Those projects solve the same shape of problem. Read their READMEs for their current behavior. The rows above describe the public documentation as of November 2026.

## Companion apps

Three private companion apps live under [apps/](apps/README.md). They are not published, and this repository does not submit them to a marketplace.

- [Hermes PR Reviewer](apps/pr-reviewer/README.md) posts a risk-and-suggestion comment on a pull request.
- [Bridge Doctor](apps/bridge-doctor/README.md) checks a bridge install from the command line or CI.
- [Bridge Status Board](apps/status-board/README.md) is the `bridge_status` and `recent_calls` tools plus `GET /status`.

## Documentation

- [docs/WAKE.md](docs/WAKE.md) — `POST /wake`, the fail-closed remote-bot webhook
- [docs/SETUP.md](docs/SETUP.md) — install, Hermes API, Tailscale, connect, verify
- [docs/CLIENTS.md](docs/CLIENTS.md) — Grok Bot, ChatGPT, Claude, Cursor, and the ChatGPT test checklist
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — config file and environment variables
- [docs/SECURITY.md](docs/SECURITY.md) — threat model, allowlist, consent, keys, private vulnerability reports
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — `invalid_request`, redirect mismatch, stale client id
- [docs/RELEASE_NOTES_v0.1.0.md](docs/RELEASE_NOTES_v0.1.0.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [CHANGELOG.md](CHANGELOG.md)

## Help

- Bugs and feature requests: [Issues](https://github.com/mindtrip101/hermes-agent-mcp-bridge/issues)
- Questions and setup help: [Discussions](https://github.com/mindtrip101/hermes-agent-mcp-bridge/discussions)
- Security vulnerabilities: [report privately](https://github.com/mindtrip101/hermes-agent-mcp-bridge/security/advisories/new). Do not open a public issue.

## Tests

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check hermes_agent_mcp_bridge tests
.venv/bin/pytest -q
```

The tests use an in-memory Hermes double and, for the hub, `httpx.MockTransport`. They do not contact a live agent, a live model, or a live chat client. CI is [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (Python 3.12, ruff, pytest, gitleaks).

## License

MIT. See [LICENSE](LICENSE). The Python dependencies used here (`cryptography`, `httpx`, `PyJWT`, `pydantic`, `PyYAML`, `python-multipart`, `starlette`, `uvicorn`) are MIT, BSD, or Apache-2.0. Nothing in this tree is vendored from another project.

## Trademarks

Grok, Grok Bot, ChatGPT, OpenAI, Claude, Anthropic, Cursor, GitHub Copilot, NVIDIA, Tailscale, Hermes, and Nous are trademarks of their respective owners. This project is not affiliated with, endorsed by, or sponsored by those owners.
