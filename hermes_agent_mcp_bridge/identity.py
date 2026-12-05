"""Users, scopes, and static bearer tokens. Only SHA-256 digests of static tokens are kept in memory."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from hermes_agent_mcp_bridge.config import Settings


@dataclass(frozen=True)
class Principal:
    user_id: str
    display_name: str
    scopes: frozenset[str]
    profiles: tuple[str, ...]

    def has(self, scope: str) -> bool:
        return scope in self.scopes

    @property
    def admin(self) -> bool:
        return "hermes:admin" in self.scopes


class Directory:
    def __init__(self, settings: Settings, tokens: dict[str, str] | None = None) -> None:
        all_profiles = tuple(settings.profile_names)
        self._users: dict[str, Principal] = {}
        for user in settings.effective_users():
            allowed = tuple(user.profiles) if user.profiles else all_profiles
            self._users[user.id] = Principal(
                user_id=user.id,
                display_name=user.display_name,
                scopes=frozenset(user.scopes),
                profiles=allowed,
            )
        self._digests: list[tuple[bytes, str]] = []
        if settings.auth.static_tokens_enabled:
            for user_id, token in (tokens or {}).items():
                if user_id in self._users:
                    self._digests.append((hashlib.sha256(token.encode("utf-8")).digest(), user_id))

    def get(self, user_id: str) -> Principal | None:
        return self._users.get(user_id)

    @property
    def static_enabled(self) -> bool:
        return bool(self._digests)

    def match_static(self, token: str) -> Principal | None:
        """Constant-time comparison against every configured digest."""

        given = hashlib.sha256(token.encode("utf-8")).digest()
        found: str | None = None
        for digest, user_id in self._digests:
            if hmac.compare_digest(given, digest):
                found = user_id
        return self._users.get(found) if found is not None else None
