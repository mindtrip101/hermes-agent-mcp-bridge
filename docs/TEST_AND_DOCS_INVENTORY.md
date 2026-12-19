# Test and documentation inventory

Reviewed for issue #6 against `main` at `e6258d834653834cb2526e87271f077fdbe08c9f`.

The nine test modules define **121 test functions**. One Wake test uses three parameter values, giving an estimated **123 cases** before filtering.

This review counted definitions and checked paths against the source tree. It did not run pytest collection, tests, Ruff, Gitleaks or Bridge Doctor. **Pass rates and code coverage are unknown.** The [0.1.0 release notes](RELEASE_NOTES_v0.1.0.md) cite 18 tests for that release. The reviewed files contain no results for this revision.

## Running offline

Start at the repository root in a clean checkout with no deployment settings or secrets. No running bridge, agent or provider account is needed.

- Use Python 3.11+ with the runtime and `dev` dependencies in [pyproject.toml](../pyproject.toml) already available, including pytest 8+ and Ruff 0.6+. CI uses Python 3.12.
- The tree scan calls Git. The tests use temporary files, SQLite, Unix file permissions and a Python subprocess. Bridge Doctor checks that the configured data directory or its parent is writable.
- Root pytest discovery includes all four test directories and adds the companion packages to the import path. Specifying `tests` alone selects only the core suite.

**To run without starting a listener**, exclude the [PR Reviewer test](../apps/pr-reviewer/tests/test_review.py) that opens a temporary loopback port and sends HTTP requests to its own webhook and health routes. The two `test_live_bridge_*` tests in that file use Starlette's in-process client, `FakeHermes` and mocked forge requests.

```sh
python -m pytest -q -k 'not test_webhook_server_reviews_a_signed_github_event'
```

For individual suites and checks, choose one command below. You can also pass any test file in the table to pytest. Keep the exclusion for PR Reviewer if listeners are unavailable.

```sh
python -m pytest -q tests
python -m pytest -q apps/bridge-doctor/tests
python -m pytest -q apps/pr-reviewer/tests -k 'not test_webhook_server_reviews_a_signed_github_event'
python -m pytest -q apps/status-board/tests
python -m pytest -q tests/test_sanitization.py
python -m ruff check hermes_agent_mcp_bridge tests apps
PYTHONPATH=apps/bridge-doctor python -m hermes_bridge_doctor check --config config.example.yaml
```

- The [Makefile](../Makefile) maps `make test` to the full `python -m pytest -q` run **including the loopback test**. With Make available, `make scan` runs just the sanitization module and `make lint` runs the Ruff command above.
- [CI](../.github/workflows/ci.yml) runs Ruff, pytest and a separate Gitleaks scan with [.gitleaks.toml](../.gitleaks.toml). The workflow downloads tools, so it requires network access.
- The last command matches the offline step in the [Bridge Doctor workflow](../.github/workflows/bridge-doctor.yml). [Doctor](../apps/bridge-doctor/hermes_bridge_doctor/checks.py) skips remote probes. The [test](../apps/bridge-doctor/tests/test_doctor.py) expects exit 0 for the example and exit 1 with `--strict`, which [treats skips as failures](../apps/bridge-doctor/hermes_bridge_doctor/report.py). Leave online checks and publishing disabled.

## What the tests exercise

[tests/conftest.py](../tests/conftest.py) provides temporary settings, a fake backend, runtime and client fixtures, plus registration and login helpers. The counts below are function definitions. The descriptions summarize assertions in the linked files.

| Test file | Functions | Behaviors checked |
| --- | ---: | --- |
| [tests/test_oauth.py](../tests/test_oauth.py) | 8 | Discovery, registration, PKCE, resource checks, refresh rotation and replay, restart persistence, client metadata, redirects and expiry. |
| [tests/test_mcp_and_backends.py](../tests/test_mcp_and_backends.py) | 8 | Tool allowlist, queued jobs, sync timeout and redaction, consent separation, mocked runs API, CLI prompt handling, configuration and initialization. |
| [tests/test_kit.py](../tests/test_kit.py) | 32 | Exposure defaults, user scopes and job isolation, profile routing and removal, cancellation, database migration, audit tampering, playbook inputs and token redaction. |
| [tests/test_hub.py](../tests/test_hub.py) | 29 | Routing and cost tiers, mocked provider requests and failures, inbox persistence, delegation, tool registration, failover and daily budgets. |
| [tests/test_wake.py](../tests/test_wake.py) | 24 | Disabled and missing settings, authorization, payload rules, file permissions, sender authentication, mocked delivery failures, cooldown, deduplication and daily limits. |
| [tests/test_sanitization.py](../tests/test_sanitization.py) | 2 | Scans working-tree files for private identifiers, key markers and email addresses with explicit exclusions and `git check-ignore`. Checks ignore rules for local files. |
| [apps/bridge-doctor/tests/test_doctor.py](../apps/bridge-doctor/tests/test_doctor.py) | 6 | Example and broken configs, strict mode, missing secrets, exposure warnings, in-process login and mocked check publication. |
| [apps/pr-reviewer/tests/test_review.py](../apps/pr-reviewer/tests/test_review.py) | 9 | Event signatures and filtering, prompt redaction, duplicate delivery, async handling, loopback webhook, comment-only reviews and configuration. |
| [apps/status-board/tests/test_status_board.py](../apps/status-board/tests/test_status_board.py) | 3 | HTML and JSON status privacy, invalid inputs, bearer access, consent route separation, connector output and CLI. |

## Documentation map

| Start here | What to look for |
| --- | --- |
| [README](../README.md) · [Kit](KIT.md) | Architecture, compatibility, tools, hub routing and quickstarts for single and multiple users. |
| [Setup](SETUP.md) · [Clients](CLIENTS.md) | Installation options, verification, client registration, redirects and a manual connector checklist. |
| [Configuration](CONFIGURATION.md) · [Example YAML](../config.example.yaml) · [Environment example](../.env.example) | Settings and overrides, profiles, users, playbooks, limits and audit behavior. |
| [Security](SECURITY.md) · [Wake](WAKE.md) | Threat model, reporting, consent, tool restrictions, webhook authentication, request limits and responses. |
| [Troubleshooting](TROUBLESHOOTING.md) | OAuth errors, consent, jobs, request routing and Kit errors. |
| [Companion apps](../apps/README.md) | App overview and packaging notes. Each guide covers setup, tests and a demo. |
| [Bridge Doctor](../apps/bridge-doctor/README.md) · [Environment example](../apps/bridge-doctor/.env.example) | Configuration checks, optional probes and CI integration. |
| [PR Reviewer](../apps/pr-reviewer/README.md) · [Environment example](../apps/pr-reviewer/.env.example) | Webhook handling and review comments for GitHub and Origin. |
| [Status Board](../apps/status-board/README.md) · [Environment example](../apps/status-board/.env.example) | Status tools, page access and connector setup. |
| [Contributing](../CONTRIBUTING.md) · [Issue templates](../.github/ISSUE_TEMPLATE/) · [PR checklist](../.github/pull_request_template.md) · [License](../LICENSE) | Reporting, development checks, contribution rules and licensing. |
| [Changelog](../CHANGELOG.md) · [0.1.0 notes](RELEASE_NOTES_v0.1.0.md) | Unreleased changes and the initial release's installation and verification notes. |

## Follow-up candidates

- **Test revocation and key discovery in process.** The [routes](../hermes_agent_mcp_bridge/app.py) and [handlers](../hermes_agent_mcp_bridge/oauth.py) include `POST /oauth/revoke` and `GET /oauth/jwks`. No direct requests to those routes were found in the tests.
- **Align the lint examples.** The README and contributing guide omit `apps` from their Ruff commands. The Makefile, PR checklist and CI include it.
- **Consider testing the minimum Python version and reporting coverage.** The project declares Python 3.11+ while the test workflow selects only 3.12 and reports no coverage percentage.
- **Track live compatibility separately.** The README and setup guide flag the authenticated Hermes round trip as unverified. Mocked requests cannot establish live compatibility or replace the manual client checklist.
