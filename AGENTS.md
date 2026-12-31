# Working in hermes-agent-mcp-bridge

Apply these rules to every human and automated change. Read applicable nested instructions first.

- Start from `main` for current development. Use `codex/<ticket>-<slug>`, `feat/`, `fix/`, `chore/` or `release/` with a descriptive suffix. Open a draft PR by default. Never push directly to `main`, `preview-integration`, `preview`, the default branch (`main`) or the integration base.
- In the same PR, update [CHANGELOG.md](CHANGELOG.md), [docs/BRANCHES.md](docs/BRANCHES.md) and every affected doc, test guide and runbook. Use Keep a Changelog, newest first, with date and time in ET, ticket/ICP ID and deployment E-number when deployed. Never invent identifiers.
- Record branch purpose, base, status, owner, PR link and last update. Add the URL as soon as the draft opens. Refresh the records when scope, status or deployment changes. Mark unknowns explicitly.
- Require passing tests and review before merge. Report commands and results. Scan the diff. Never put secrets in code, docs, commits or logs. For trivial changes only, a reviewer may explain and apply `skip-changelog` to waive the two record checks. Always run the secret scan.
- Get Greg's explicit OK for each deploy. Back up first, record the backup and rollback steps, then verify and update [docs/REVISIONS.md](docs/REVISIONS.md) with environment, image, commit, time and evidence.
- **Freeze until Greg lifts it.** Make no hardware, disk, mount, VM/LXC resource or model-placement changes.

## Project constraints

- Preserve OAuth consent and PKCE, per-user job isolation, least-privilege profile scopes and audit integrity. Keep wake delivery opt-in and fail closed on missing configuration. Use mocked offline services. Keep private hostnames, inventory and deployment data out of this public repository.
- Keep the deployed Hermes version pinned. Never run `hermes config check`, `hermes config migrate` or `hermes doctor --fix`. Never boot Hermes 0.21.3 against migrated data.
