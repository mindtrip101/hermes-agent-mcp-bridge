## Checklist

- [ ] Tests pass (`pytest`)
- [ ] Ruff is clean (`ruff check hermes_agent_mcp_bridge tests apps`)
- [ ] Docs updated, if behavior or setup changed
- [ ] No secrets (tokens, keys, client secrets, hostnames, or personal data)

## Maintenance

- [ ] Start as a draft. State the ticket, base, scope and dependencies.
- [ ] Update CHANGELOG.md with ET date/time, ticket and deployment E-number where applicable.
- [ ] Update docs/BRANCHES.md with purpose, base, status, owner, PR link and last update.
- [ ] Update affected docs, runbooks and docs/REVISIONS.md in this PR.
- [ ] List the tests run and confirm they pass. Check CI and review the diff.
- [ ] Record rollback steps and, for deployment, Greg's approval and the backup location.
- [ ] Scan for secrets and private data, including docs and logs.
- [ ] If trivial, explain any reviewer-applied `skip-changelog` waiver. It covers only the two record updates.
