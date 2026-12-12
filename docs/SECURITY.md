# Security

The bridge is a prompt queue in front of a local agent, with OAuth in front of the queue. It is not a sandbox.

## Reporting a vulnerability

Report vulnerabilities privately with [GitHub private vulnerability reporting](https://github.com/mindtrip101/hermes-agent-mcp-bridge/security/advisories/new).

Do not report a vulnerability in a public issue, a pull request, or a discussion.

Include:

- The bridge version or commit, and the Hermes Agent version
- How the bridge is exposed (loopback, tailnet-only proxy, or another proxy)
- What an attacker gains, and the steps that show it
- Config and logs with tokens, keys, client secrets, hostnames, and personal data removed

Supported versions are the latest `main` and the `0.1.x` line.

This is a best-effort response. The maintainers aim to acknowledge a report within 7 days.

## Threat model

## Threat model

You are the owner of one machine. A remote MCP client, and anyone who can drive that client, can submit prompts that the local Hermes agent will run with whatever tools you have enabled on the agent. The bridge does not see those tools and cannot take them away.

What the bridge does:

- Hides the agent API. The API key and the loopback port are not given to the remote client.
- Requires OAuth 2.1 with PKCE S256 before any tool call. There is no anonymous mode and no static bearer on `/mcp`.
- Requires the owner password before an authorization code is issued. A stolen authorization request is not enough.
- Binds to loopback unless you explicitly allow a private address. `0.0.0.0` and `::` are refused.
- Stores the signing key, the owner password file, the API key file, and the SQLite database with mode `0600` (the data directory is `0700`).
- Stores refresh tokens and authorization codes as SHA-256 hashes.
- Rotates refresh tokens. Presenting a token that was already used revokes that token's family, including access-token IDs already issued.
- Rejects a `resource` value that is not the exact configured resource, and puts that resource in the token audience.
- Fetches Client ID Metadata Documents over HTTPS only, with certificate verification, no redirects, a size cap, and a DNS check that refuses addresses that are not globally routable. TLS still has to match the hostname.
- Drops redirect URIs that are not HTTPS, loopback HTTP, or an allowed private-use scheme. One rejected URI does not discard the rest of a registration.
- Scrubs the owner password, the agent API key, bearer tokens, and PEM blocks from logs and from text stored as a job result.
- Does not write an access log, so authorization query strings are not recorded by this process.
- Ignores `X-Forwarded-For`. uvicorn is started with proxy headers disabled. Behind a local proxy every peer looks like loopback, so per-IP limits are global on that path. The owner password and PKCE are the controls that still work there.

What it does not do:

- It does not restrict Hermes tools. A prompt can ask the agent to use the terminal, the network, or any other tool that agent profile allows. Tighten that on the Hermes side before you expose the bridge.
- It does not log multiple people in. Everyone who knows the owner password can approve a client, and they sign in as the one OAuth user. Other users use static tokens. Per-user login (OIDC) is future work.
- It does not terminate mutual TLS. ChatGPT can present a client certificate to an HTTPS server that is configured for it. A TLS-terminating front means this process speaks HTTP on loopback, so that certificate is not visible here.
- It does not implement `private_key_jwt`. Metadata advertises only `none`.
- It does not expire a refresh token when you change the owner password. Delete `data/bridge.sqlite3` (and expect every client to register again) or call the revocation endpoint with the refresh token.

## Tool allowlist

The MCP server registers only:

- `ask_hermes`
- `get_job`
- `bridge_status`
- `recent_calls`
- `ask_hermes_sync` when `limits.sync_ask_enabled` is true
- `list_agents`, `delegate_task`, `task_status`, and `complete_task` when `hub.enabled` is true

Any other `tools/call` name returns an error result. Job ids and task ids are unguessable. `get_job`, `list_jobs`, `cancel_job`, and `recent_calls` only return the calling user's rows; a user with `hermes:admin` sees all. `task_status` only returns a row for the token's subject. Without a `users:` section there is one user, `owner` by default. Tool scopes are listed in CONFIGURATION.md.

`recent_calls` stores the tool name, a fixed error code, a timestamp, and the job id when the call has one. It does not store the prompt or the reply. The bridge keeps the newest 200 rows.

`GET /status` and `GET /status.json` repeat `bridge_status` plus that metadata, and they leave job ids out. Set `HERMES_BRIDGE_STATUS_TOKEN` to require `Authorization: Bearer` on those two routes. When the variable is unset, the routes are reachable by anyone who can reach the bridge, which includes anything that can reach the loopback port through a proxy. The routes do not accept a token in the query string.

`POST /wake` does not use that pattern. It is off unless `wake.enabled` is true. If the wake token is missing, too short, or the token file is not mode `0600`, the route returns 503 and does not accept a bearer. A configured token is checked with a constant-time SHA-256 compare. The webhook URL is loaded the same way as other secrets and is never written to the response or the log line. The outbound call uses `wake.sender_scheme` (`header`, `bearer`, or `hmac_sha256`). The caller's `Authorization` header is not forwarded. The sender secret and any signature header are not logged or returned. Cooldown, dedupe, and the daily cap are there so a local loop cannot call the remote bot without a bound. See [WAKE.md](WAKE.md).

Prompts are length-capped. The queue is depth-capped. Asks are rate-limited. One worker runs one agent call at a time. Output stored in SQLite is truncated to `max_output_chars`. Job rows are deleted after `job_retention_hours`.

## Consent

The approval page shows the client name, the exact redirect URI, and the scope (`hermes:ask`). Approving requires the owner password. A wrong password discards that request. Denying redirects back to the client with `access_denied` and `iss`.

`consent.exposure: tailnet` is the default. It does not mount `/oauth/authorize` on the MCP port. The approval page runs on a second loopback listener that the owner exposes only inside the tailnet. The metadata authorization endpoint then uses `consent.public_url`, which may be a different origin from the issuer. Some clients insist that every endpoint share the issuer origin; those clients are not supported in the Kit MVP.

The consent page warns when the redirect is not HTTPS, because a local process can bind a loopback port and receive the code. That is inherent to desktop OAuth. Approve those only when you just started the login.

Private-use schemes such as `cursor` are off the strict reading of RFC 8252 section 8.4 when the scheme name has no dot. They are accepted only if you list the scheme and the URI authority contains a dot. Remove `cursor` from `redirects.private_schemes` to refuse it.

## Tokens and keys

Access tokens are RS256 JWTs (`typ: at+jwt`) with a default lifetime of 15 minutes, and never longer than 15 minutes. The resource server checks the signature, `iss`, `aud`, `exp`, `nbf`, `scope`, and that the `jti` is not revoked. Headers that embed a key (`jwk`, `jku`, and the `x5*` variants) are rejected.

Refresh tokens are opaque, stored hashed, and rotated on every use. Default lifetime is 30 days, capped at 90.

The signing key is created on first run at `data/signing-key.pem` if it is missing. If that file is group- or world-readable, the process refuses to start. To rotate it, stop the bridge, move the pem aside, and start again. Every existing access token stops verifying. Refresh tokens in SQLite will still be accepted and will be signed with the new key, so delete the SQLite file at the same time if you want a full cut-over. Clients must register and consent again.

Do not commit `data/`, `secrets/`, `.env`, or any `*.pem`.

## Public mode (future, not supported in the Kit MVP; needs a separate approval by the owner)

The Kit is tailnet-only by default. `consent.exposure: public` is refused at startup unless `consent.public_mode_acknowledged: true` is also set, and even then the bridge logs a warning that public mode is unsupported. It exists only so a v0.1.0 deployment can be carried forward deliberately. Do not enable it without the owner's separate approval.

If the bridge were reachable from the public internet, these would be reachable too: the discovery documents, the unauthenticated (rate-limited, public-client-only) DCR endpoint, the token and revocation endpoints, JWKS, `/mcp` (still behind a valid token), and the consent page. The Hermes port, the signing key, and the database must never be published. The Kit has not been reviewed for that exposure.

## Agent hub

The hub is off unless `hub.enabled` is true. A push profile sends the task text and the system prompt to that provider. A loopback OpenAI-compatible URL stays on the machine. Any other URL, including the xAI API, sends the prompt off the machine. API keys are read from the environment variables named on the profiles. They are not config fields, and a provider response that echoes a key is scrubbed before it is stored.

A failed provider call is tried against the next eligible profile. Each try is stored as an attempt (profile, outcome, error code), not the prompt or the reply body.

An inbox profile (`cursor`, or `grok` with no API key) is not called. `complete_task` stores text the connected client sends. The same owner token can finish any waiting task. The hub does not give the remote client the Hermes agent's tools, and it does not give a provider the bridge's OAuth tokens or the Hermes API key.

Task rows live in `data/hub.sqlite3` (mode `0600`). `delegate_task` and `complete_task` count toward `limits.asks_per_hour`. `list_agents` and `task_status` count toward `limits.polls_per_minute`. A task left `running` across a restart is marked failed with `interrupted`. A `queued` task is run after the restart.
