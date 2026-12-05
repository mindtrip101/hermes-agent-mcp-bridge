# Hermes Bridge Kit

The Kit is this bridge plus the pieces a small team needs: tailnet-only exposure by default, users with scopes, per-user static tokens, Hermes profiles, `list_jobs` and `cancel_job`, a hash-chained audit log, `run_task` playbooks, and a bridge-doctor exposure check. See the Compatibility table in the README for what is tested and what is not.

The private tenant MCP is not part of this repository.

## Single-user quickstart (tailnet)

1. `hermes-agent-mcp-bridge init`, then edit `config.yaml`: set `server.issuer`, `server.resource` and `consent.public_url` to your tailnet HTTPS origins. Leave `consent.exposure` at its default, `tailnet`.
2. Start the bridge and a tailnet-only HTTPS front (see [SETUP.md](SETUP.md)).
3. Run `bridge-doctor`; its `exposure` check should pass or ask you to confirm the front is not public.

## Multi-user example

```yaml
auth:
  static_tokens_enabled: true
users:
  - id: alice
    scopes: [hermes:ask, hermes:status, hermes:run, hermes:admin]
    token_file: /path/to/alice.token
  - id: bob
    scopes: [hermes:ask, hermes:status]
    profiles: [default]
    token_file: /path/to/bob.token
profiles:
  - name: default
    base_url: http://127.0.0.1:8642
playbooks:
  summarize:
    template: "Summarize in three bullets: {text}"
    max_input_chars: 2000
```

Token files hold one line of at least 32 characters, mode `0600`. Create them yourself; never commit them. Bob cannot see Alice's jobs, cannot call `run_task` or `audit_tail`, and does not see those tools in `tools/list`.

Static bearer tokens are for MCP clients that can only send a fixed `Authorization` header. This is NOT verified with Grok Bot.

## Future work (not in the MVP)

- Per-user login through OIDC (for example Pocket ID).
- Public mode, which needs a separate owner approval and a security review.
- `memory_search`, `notify_on_done`, and hub passthrough.
- An external anchor for the audit chain, so removal of the newest entries is detectable.
