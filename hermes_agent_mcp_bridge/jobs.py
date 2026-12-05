"""One worker. Queued jobs survive a restart; a run id that was already issued is polled again."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from hermes_agent_mcp_bridge.errors import HermesFailed
from hermes_agent_mcp_bridge.hermes import HermesBackend
from hermes_agent_mcp_bridge.scrub import scrub_text
from hermes_agent_mcp_bridge.store import Store


class JobWorker:
    def __init__(
        self,
        store: Store,
        backend: HermesBackend,
        *,
        interval: float,
        poll_interval: float,
        run_timeout: int,
        max_output: int,
        secrets: list[str],
        secret_digests: frozenset[str] = frozenset(),
        retention_hours: int,
        profile_backends: dict[str, HermesBackend] | None = None,
    ) -> None:
        self._store = store
        self._backend = backend
        self._backends = dict(profile_backends or {})
        self._interval = interval
        self._poll_interval = poll_interval
        self._run_timeout = run_timeout
        self._max_output = max_output
        self._secrets = secrets
        self._digests = secret_digests
        self._retention_hours = retention_hours
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._hub_step: Callable[[], bool] | None = None

    def set_hub_step(self, step: Callable[[], bool]) -> None:
        """Run at most one queued hub task when no Hermes job is waiting."""

        self._hub_step = step

    def start(self) -> None:
        self._store.recover()
        self._store.purge_jobs(older_than=int(time.time()) - self._retention_hours * 3600)
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="hermes-bridge-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for backend in {id(item): item for item in [self._backend, *self._backends.values()]}.values():
            backend.request_stop()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self._store.claim_next()
            if job is not None:
                backend = self._backends.get(job.profile)
                if backend is None:
                    self._store.finish_job(
                        job.job_id,
                        status="failed",
                        result_text=None,
                        error_code="profile_unavailable",
                        truncated=False,
                    )
                else:
                    self._run_one(job.job_id, job.prompt, job.backend_run_id, backend)
                continue
            if self._run_hub_step():
                continue
            self._stop.wait(self._interval)

    def _run_hub_step(self) -> bool:
        step = self._hub_step
        if step is None:
            return False
        try:
            return bool(step())
        except Exception:
            return False

    def _run_one(self, job_id: str, prompt: str, backend_run_id: str | None, backend: HermesBackend) -> None:
        try:
            run_id = backend_run_id or backend.start(prompt, job_id=job_id)
            if backend_run_id is None:
                self._store.set_backend_run(job_id, run_id)
            deadline = time.monotonic() + self._run_timeout
            while not self._stop.is_set():
                if self._store.cancel_requested(job_id):
                    if backend.stop(run_id, job_id=job_id):
                        self._store.mark_cancelled(job_id)
                        return
                view = backend.poll(run_id)
                if view.done:
                    if view.ok:
                        text = scrub_text(view.output or "", self._secrets, self._digests)
                        truncated = len(text) > self._max_output
                        if truncated:
                            text = text[: self._max_output]
                        self._store.finish_job(
                            job_id,
                            status="succeeded",
                            result_text=text,
                            error_code=None,
                            truncated=truncated,
                        )
                    else:
                        self._store.finish_job(
                            job_id,
                            status="failed",
                            result_text=None,
                            error_code=view.error_code or "hermes_error",
                            truncated=False,
                        )
                    return
                if time.monotonic() > deadline:
                    self._store.finish_job(
                        job_id,
                        status="failed",
                        result_text=None,
                        error_code="timeout",
                        truncated=False,
                    )
                    return
                self._stop.wait(self._poll_interval)
        except HermesFailed as exc:
            if exc.code == "cancelled":
                self._store.mark_cancelled(job_id)
                return
            self._store.finish_job(
                job_id,
                status="failed",
                result_text=None,
                error_code=exc.code,
                truncated=False,
            )
