# Optional job completion notifications

The stock bridge at `37371fb` supports manual requests to `/wake`. It has no
job completion sender. The [opt-in patch](mcp-bridge-completion-opt-in.patch)
is for downstream builds that already register `CompletionWake` in the public
app lifespan and expose `Store.on_job_completion` (pre-patch `app.py` Git
blob `d3e42ec`). Skip this patch on a stock installation.

With the patch, enabling the endpoint alone leaves the callback disconnected.
Completed, failed and cancelled jobs consume no wake budget by default. To
restore notifications for **all** terminal jobs, set
`HERMES_BRIDGE_COMPLETION_WAKES=1` before startup with the endpoint enabled.
Other values keep notifications off. Explicit wake requests still use the
existing authentication, cooldown, deduplication and daily cap.

## Offline verification

Use a disposable copy of the downstream source with the development
dependencies available. The diff includes six cases using a mocked sender.
Stop on a preimage mismatch. Never force the diff onto stock source.

```sh
git apply --check --whitespace=error patches/mcp-bridge-completion-opt-in.patch
git apply --whitespace=error patches/mcp-bridge-completion-opt-in.patch
python -m pytest tests/test_completion_wake.py tests/test_wake.py
```

The repository change only supplies a patch. It performs no installation.
