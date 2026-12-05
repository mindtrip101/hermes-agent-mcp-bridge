# Setup

Use a separate data directory, port, and issuer URL for any client you have not verified yet. Do not point a new client at an issuer a live connector already uses. ChatGPT in particular should be tried on its own instance. See [CLIENTS.md](CLIENTS.md).

## Prerequisites

- Python 3.11 or newer, or Docker
- A Hermes Agent API server on the same machine as the bridge (tested in unit tests against the 0.21/0.23 run API shape; see Compatibility in the README)
- An HTTPS name that only your tailnet can reach, for remote clients. A reverse proxy you already run is one way to get it
- The remote client's OAuth redirect URI, if it does not register one itself

The bridge binds to loopback. Do not publish the Hermes API port. Expose only the bridge, and only to the tailnet.

## Hermes API

The supported backend is the Hermes runs API (`POST /v1/runs`, `GET /v1/runs/{id}`, `POST /v1/runs/{id}/stop`). It is covered by unit tests against the 0.21/0.23 run API shape; an authenticated run round-trip against a real Hermes is unverified (see Compatibility in the README). On the Hermes host, enable it and start the gateway. The listener is `http://127.0.0.1:8642`, and it binds loopback only, so the bridge must run on the Hermes host or behind a forward the owner approves.

In the Hermes environment file (the Hermes docs refer to `~/.hermes/.env`):

```
API_SERVER_ENABLED=true
API_SERVER_KEY=replace-with-a-long-random-string
```

Then start the gateway with the Hermes CLI (`hermes gateway`). A health check on that machine:

```bash
curl -sS -H "Authorization: Bearer $API_SERVER_KEY" http://127.0.0.1:8642/health
```

Write the same key to `secrets/hermes_api_key` with mode `0600`, or set `HERMES_BRIDGE_HERMES_API_KEY`. The bridge sends it only to that loopback URL.

The CLI adapter is a fallback when you cannot run the API server. It is off unless `hermes.backend` is `cli` and you set `hermes.cli_argv`. Confirm the argv against the Hermes version you installed. The prompt is written to a mode-`0600` file. The bridge refuses an argv that contains `ignore-rules`.

## Install with pip or uv

```bash
python -m venv .venv
.venv/bin/pip install -e .
```

With uv:

```bash
uv venv
uv pip install -e .
```

Copy the example config and set `server.issuer`, `server.resource`, and `consent.public_url` to the exact tailnet URLs you will give the client. `resource` defaults to `issuer + /mcp` when omitted. Neither value may have a trailing slash. Clients compare them as exact strings.

```bash
cp config.example.yaml config.yaml
cp .env.example .env   # optional
.venv/bin/hermes-agent-mcp-bridge init --config config.yaml
```

`init` creates the data directory, the signing key, and the owner password file. It prints the password once. Put the Hermes API key in place, then:

```bash
.venv/bin/hermes-agent-mcp-bridge serve --config config.yaml
```

Check from the same machine:

```bash
curl -sS http://127.0.0.1:8765/healthz
curl -sS http://127.0.0.1:8765/.well-known/oauth-protected-resource
curl -sS http://127.0.0.1:8765/.well-known/oauth-authorization-server
```

The authorization-server document must include `S256`, `registration_endpoint`, `client_id_metadata_document_supported: true`, `token_endpoint_auth_methods_supported: ["none"]`, and `authorization_response_iss_parameter_supported: true`.

## Install with Docker Compose

The compose file publishes `127.0.0.1:8765` only and sets `HERMES_BRIDGE_CONSENT_EXPOSURE=tailnet` (the consent port stays inside the container unless you publish it). Create the config, the owner password, and the signing key on the host with `init` first (the section above). The Hermes API is reached at `host.docker.internal:8642`, so the compose file sets `HERMES_BRIDGE_HERMES_ALLOW_NON_LOOPBACK`. Do not change that URL to a public address.

```bash
cp config.example.yaml config.yaml
# edit issuer, resource and consent.public_url, then init, then write secrets/hermes_api_key
BRIDGE_UID="$(id -u)" BRIDGE_GID="$(id -g)" docker compose up --build
```

`BRIDGE_UID` and `BRIDGE_GID` make the container run as your user, which is what can read the mode-`0600` files `init` wrote. Use a different checkout directory for a test instance so it does not share `data/` with a live connector. The environment variable `HERMES_BRIDGE_DATA_DIR=/data` overrides `data_dir` inside the container and points at the mounted `./data` directory.

## Tailnet-only exposure

The Kit default is `consent.exposure: tailnet`. Bind stays `127.0.0.1`. Put a tailnet-only HTTPS front (a reverse proxy or your tailnet's own HTTPS feature, configured by the owner) in front of two loopback ports:

- `8765`: MCP and OAuth. Set `server.issuer` to the HTTPS origin clients use for it, with no path and no trailing slash, and `server.resource` to that origin plus `/mcp`.
- `8766`: the approval page. Set `consent.public_url` to its HTTPS origin. The metadata `authorization_endpoint` points there.

This repository does not tell you to run any Tailscale serve, funnel, or ACL command. Whatever you configure must keep both ports reachable only from your tailnet, and must not publish the Hermes port `8642`. Clients that require every OAuth endpoint on the issuer origin may not work with the separate consent origin; that has not been verified against a live client.

Public exposure (Funnel or any other public route) is not part of the Kit MVP. See "Public mode (future, not supported in the Kit MVP; needs a separate approval by the owner)" in [SECURITY.md](SECURITY.md).

## Connect from Grok Bot

1. Use the tailnet URL that ends in `/mcp`. Example shape: `https://bridge.example.com/mcp`.
2. Add it as a custom connector. The OAuth flow (discovery, code flow with PKCE) is the default path. For a connector that can only send a fixed `Authorization` header, enable `auth.static_tokens_enabled` and give that user a token file; see [KIT.md](KIT.md). Neither path is verified with Grok Bot.
3. When the browser opens the approval page, compare the client name and the redirect URI, then enter the owner password.
4. Ask the connector to call `ask_hermes`, then `get_job` with the returned job id. When `hub.enabled` is true, the same connector can call `list_agents`, `delegate_task`, and `task_status`. See the Agent hub section of the README.

The Grok Bot connector flow is UNVERIFIED: it was not tested end to end. This repository's tests do not open a live session.

## Verify

From a second shell on the bridge machine, after you have an access token from the flow above:

```bash
curl -sS http://127.0.0.1:8765/healthz
```

A remote check of discovery, from a machine on your tailnet:

```bash
curl -sS "https://bridge.example.com/.well-known/oauth-protected-resource"
curl -sS "https://bridge.example.com/.well-known/oauth-authorization-server"
```

Replace the host with yours. An unauthenticated `POST` to `/mcp` must return `401` and a `WWW-Authenticate` header whose `resource_metadata` URL is the protected-resource document.

Then, in the client, submit a short prompt through `ask_hermes` and poll `get_job` until `status` is `succeeded`. `bridge_status` should report `hermes_reachable: true` while the gateway is up. `recent_calls` lists those tool calls without the prompt text.

On the bridge machine, `GET /status` renders the same health data as HTML. Set `HERMES_BRIDGE_STATUS_TOKEN` before exposing that route past the machine, and send it as `Authorization: Bearer`. See [docs/CONFIGURATION.md](CONFIGURATION.md).
