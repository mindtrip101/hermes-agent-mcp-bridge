"""Process-wide objects shared by the public listener and the optional consent listener."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa

from hermes_agent_mcp_bridge.config import Settings
from hermes_agent_mcp_bridge.hermes import HermesBackend
from hermes_agent_mcp_bridge.hub.service import Hub
from hermes_agent_mcp_bridge.identity import Directory
from hermes_agent_mcp_bridge.jobs import JobWorker
from hermes_agent_mcp_bridge.store import Store
from hermes_agent_mcp_bridge.wake import WakeMemory


class Limiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int, window: float) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [item for item in self._hits.get(key, []) if now - item < window]
            if len(hits) >= limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


@dataclass
class Runtime:
    settings: Settings
    store: Store
    key: rsa.RSAPrivateKey
    kid: str
    backend: HermesBackend
    password: str
    secret_values: list[str]
    limiter: Limiter = field(default_factory=Limiter)
    cimd_transport: httpx.BaseTransport | None = None
    worker: JobWorker | None = None
    hub: Hub | None = None
    directory: Directory | None = None
    backends: dict[str, HermesBackend] = field(default_factory=dict)
    wake: WakeMemory = field(default_factory=WakeMemory)
    approval_replays: dict[str, tuple[str, float]] = field(default_factory=dict)
    approval_replay_lock: threading.Lock = field(default_factory=threading.Lock)

    def __repr__(self) -> str:
        return "Runtime(redacted)"
