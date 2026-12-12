# POST /wake

`POST /wake` lets a process on the same machine ask the bridge to call a remote bot webhook. The usual work stays local. The remote bot runs only when something here decides it should.

The route is off unless `wake.enabled` is true. A missing token or a missing webhook URL does not leave the route open. Compare that with `GET /status`, which is open when `HERMES_BRIDGE_STATUS_TOKEN` is unset. Wake never does that.

The consent listener does not mount this route.

## Secrets

The webhook URL, the caller token, and the optional sender secret are not config fields. `config.yaml` holds environment variable names and file paths only.

| Secret | Environment variable | File |
|---|---|---|
| Caller bearer | `HERMES_BRIDGE_WAKE_TOKEN` | `secrets/wake_token` |
| Webhook URL | `HERMES_BRIDGE_WAKE_WEBHOOK_URL` | `secrets/wake_webhook_url` |
| Sender header value (optional) | `HERMES_BRIDGE_WAKE_SENDER_SECRET` | `secrets/wake_sender_secret` |

A set variable wins over the file. A file must be one line, mode `0600` (skipped only when `server.dev_mode` is true). The token is at least 32 characters with no spaces. The sender secret, when set, is at least 14 characters with no spaces. The URL must be `https`, with no userinfo and no fragment. A loopback name or an IP that is not globally routable is refused. A hostname is allowed.

```bash
umask 077
printf '%s\n' "$HERMES_BRIDGE_WAKE_TOKEN" > secrets/wake_token
printf '%s\n' "$HERMES_BRIDGE_WAKE_WEBHOOK_URL" > secrets/wake_webhook_url
chmod 0600 secrets/wake_token secrets/wake_webhook_url
```

Leave the sender secret unset to omit that header. If it is set and too short, or its file is readable by the group, `POST /wake` returns 503 after the caller token checks out. It does not send the webhook.

Nothing in the response, including 202, contains the URL or either secret. The log line is one warning:

```text
wake correlation_id=… event_type=… source=… priority=… status=…
```

The message, the URL, the token, and the upstream body are not logged. uvicorn is already started with access logs off.

## Turn it on

In `config.yaml`:

```yaml
wake:
  enabled: true
```

`HERMES_BRIDGE_WAKE_ENABLED=true` does the same. Restart the bridge. The names of the variables and the allowlists are in [CONFIGURATION.md](CONFIGURATION.md).

## Call it

```bash
curl -sS \
  -H "Authorization: Bearer $HERMES_BRIDGE_WAKE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"event_type":"routine","source":"local","priority":"high","message":"review the queue"}' \
  http://127.0.0.1:8765/wake
```

The bearer is the wake token. It is not an OAuth access token and it is not a user scope. Do not add `hermes:wake` under `users:`.

A 202 body is only:

```json
{"status": "accepted", "correlation_id": "…"}
```

The bridge then POSTs this JSON to the webhook. `timestamp` is UTC. `correlation_id` matches the 202 body.

```json
{
  "event_type": "routine",
  "source": "local",
  "priority": "high",
  "message": "review the queue",
  "timestamp": "2026-12-11T15:04:05Z",
  "correlation_id": "…"
}
```

## How the webhook is authenticated

`wake.sender_scheme` chooses how the optional sender secret is attached. The default is `header`, which is the previous behavior. Matching is case-insensitive, and an unknown value is rejected when the config loads. `HERMES_BRIDGE_WAKE_SENDER_SCHEME` overrides the field. The sender secret itself is still optional: when it is unset, no auth header and no signature are sent, for every scheme. A secret that contains whitespace, or that is shorter than 14 characters, is not sent. The route returns 503 after the caller token matches.

| Scheme | What is sent when the sender secret is set |
|---|---|
| `header` | `<wake.sender_header>: <sender secret>`. The default header name is `X-Hermes-Wake-Key`. The value is the secret itself, with no prefix. |
| `bearer` | `Authorization: Bearer <sender secret>`. `wake.sender_header` is not used. |
| `hmac_sha256` | `X-Hub-Signature-256: sha256=<hex>`, unless `wake.sender_header` was changed away from `X-Hermes-Wake-Key`. A custom name is used as given. |

For `hmac_sha256` the body is serialized once: JSON with keys sorted, no extra whitespace, and non-ASCII characters left as UTF-8 (`ensure_ascii` off). `Content-Type` is `application/json`. The hex is `HMAC-SHA256` of those exact bytes, keyed by `sender_secret` encoded as UTF-8. The signature is over that body, and that body is what is posted.

The caller's `Authorization` header is never copied onto the webhook request. `bearer` sets a new `Authorization` value from the sender secret. That value is not the wake token. Redirects are not followed. The call ignores `HTTP_PROXY`.

The response and the log line do not include the sender secret, the wake token, or the signature header.

### Grok Bot webhook (`bearer`)

A Grok Bot webhook that checks `Authorization: Bearer <secret>` uses `sender_scheme: bearer`. Put the bot's webhook URL in `HERMES_BRIDGE_WAKE_WEBHOOK_URL` and the bot's webhook secret in `HERMES_BRIDGE_WAKE_SENDER_SECRET`.

```yaml
wake:
  enabled: true
  sender_scheme: bearer
```

```bash
HERMES_BRIDGE_WAKE_SENDER_SCHEME=bearer
HERMES_BRIDGE_WAKE_WEBHOOK_URL=https://hooks.example.test/grok/webhook
HERMES_BRIDGE_WAKE_SENDER_SECRET=replace-with-the-bot-webhook-secret
```

The bridge posts the JSON body with `Authorization: Bearer` and the sender secret. It does not send `X-Hermes-Wake-Key`, and it does not forward the wake caller token.

## What the body may contain

`event_type`, `source`, `priority`, and `message` are required. Any other field is rejected. Matching is case-sensitive.

| Field | Default allowlist |
|---|---|
| `event_type` | `routine`, `alert`, `handoff` |
| `source` | `local`, `spark`, `cron`, `manual` |
| `priority` | `low`, `normal`, `high`, `urgent` (lowest to highest) |
| `message` | 1–500 characters after trimming. No NUL or other control characters except tab and newline. |

`wake.min_priority`, when set, refuses anything lower. That request is not delivered and does not use a daily slot.

## Limits

| Check | Default | Result |
|---|---|---|
| Per-source cooldown | 60 seconds | 429 `cooldown` |
| Dedupe of the same source, event type, priority, and message | 300 seconds | 429 `dedupe` |
| UTC daily cap | 20 | 429 `daily_cap` |
| Below `min_priority` | unset | 429 `min_priority` |

Cooldown and dedupe are kept in the process and reset on restart. They are checked before a slot is taken, so a refused duplicate does not use the daily cap.

The daily cap is stored in `data/wake-daily.json` as the UTC day and a count. The file is mode `0600` and holds nothing else. It survives a restart. A call that is sent counts even when the webhook then returns an error or times out, because the request already left the machine. A counter file this process cannot parse returns 503 and is not delivered.

## Status codes

| Code | Meaning |
|---|---|
| 202 | The webhook returned a 2xx. Body is `status` and `correlation_id`. |
| 400 | The JSON body failed validation. `reason` is `body`, `event_type`, `source`, `priority`, or `message`. |
| 401 | No bearer, or the header is not exactly `Bearer <token>`. |
| 403 | A bearer was sent and it is not the wake token. |
| 429 | Cooldown, dedupe, daily cap, or minimum priority. `reason` says which. |
| 502 | The webhook returned a non-2xx, redirected, or timed out. The upstream body is discarded. |
| 503 | Wake is disabled, or the token, URL, or sender secret is missing or unsafe. `error` is `wake_disabled` or `wake_unconfigured`. |

401 and 403 include `WWW-Authenticate: Bearer realm="hermes-wake", scope="hermes:wake"`. Every wake response is `cache-control: no-store`.

When wake is disabled, the route returns 503 even if a token is configured. When it is enabled but the token is missing, every caller gets 503. The token is checked only after it is configured. The URL is checked after the token matches, so a caller without the token cannot tell whether the URL is set.
