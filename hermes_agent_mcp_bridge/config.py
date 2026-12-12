"""YAML configuration with environment overrides. No secret values live on the model."""

from __future__ import annotations

import ipaddress
import logging
import os
import re
from pathlib import Path
from typing import Literal, NoReturn
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from hermes_agent_mcp_bridge.errors import ConfigError
from hermes_agent_mcp_bridge.hub.config import HubSettings

_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
ALL_SCOPES = ("hermes:ask", "hermes:run", "hermes:status", "hermes:admin")
DEFAULT_USER_SCOPES = ("hermes:ask", "hermes:status")
DEFAULT_PROFILE = "default"
_log = logging.getLogger("hermes_agent_mcp_bridge.config")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bind_host: str = "127.0.0.1"
    bind_port: int = 8765
    issuer: str
    resource: str | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    allow_non_loopback_bind: bool = False
    dev_mode: bool = False


class ConsentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exposure: Literal["public", "tailnet"] = "tailnet"
    bind_host: str = "127.0.0.1"
    bind_port: int = 8766
    public_url: str | None = None
    # `public` is unsupported in the Kit MVP and needs this explicit owner acknowledgement.
    public_mode_acknowledged: bool = False
    owner_password_file: str = "secrets/owner_password"


class HermesSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["http", "cli"] = "http"
    base_url: str = "http://127.0.0.1:8642"
    api_key_file: str = "secrets/hermes_api_key"
    allow_non_loopback: bool = False
    poll_interval_seconds: float = 1.0
    run_timeout_seconds: int = 300
    cli_argv: list[str] = Field(default_factory=list)
    instructions: str = ""


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str = ""
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_USER_SCOPES))
    profiles: list[str] = Field(default_factory=list)
    token_file: str | None = None
    token_env: str | None = None


class ProfileSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    base_url: str = "http://127.0.0.1:8642"
    api_key_file: str | None = None
    api_key_env: str | None = None
    path_prefix: str = ""
    data_class: Literal["local_only", "normal"] = "normal"


class PlaybookSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: str
    profiles: list[str] = Field(default_factory=list)
    max_input_chars: int = 2000


class AuthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    static_tokens_enabled: bool = False


class TokenSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_ttl_seconds: int = 900
    refresh_ttl_seconds: int = 2_592_000
    code_ttl_seconds: int = 120
    clock_skew_seconds: int = 30


class LimitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_prompt_chars: int = 8000
    max_output_chars: int = 32_000
    max_queue: int = 8
    asks_per_hour: int = 30
    polls_per_minute: int = 120
    sync_ask_enabled: bool = False
    sync_timeout_seconds: int = 30
    job_retention_hours: int = 168
    worker_interval_seconds: float = 0.5


class RedirectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # `cursor` is listed so a desktop client's private-use redirect can be
    # registered beside its HTTPS redirect. Clear the list to refuse it.
    private_schemes: list[str] = Field(default_factory=lambda: ["cursor"])


_WAKE_SLUG = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_WAKE_ENV = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_WAKE_HEADER = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_WAKE_FORBIDDEN_HEADERS = frozenset(
    {"content-type", "content-length", "host", "transfer-encoding", "connection", "cookie", "trailer"}
)
DEFAULT_WAKE_SENDER_HEADER = "X-Hermes-Wake-Key"
WAKE_SENDER_SCHEMES = frozenset({"header", "bearer", "hmac_sha256"})


class WakeSettings(BaseModel):
    """POST /wake. Off by default. Paths and environment variable names only; never secret values."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    webhook_url_env: str = "HERMES_BRIDGE_WAKE_WEBHOOK_URL"
    webhook_url_file: str = "secrets/wake_webhook_url"
    sender_secret_env: str = "HERMES_BRIDGE_WAKE_SENDER_SECRET"
    sender_secret_file: str = "secrets/wake_sender_secret"
    sender_header: str = DEFAULT_WAKE_SENDER_HEADER
    sender_scheme: str = "header"
    token_env: str = "HERMES_BRIDGE_WAKE_TOKEN"
    token_file: str = "secrets/wake_token"
    timeout_seconds: float = 10
    event_types: list[str] = Field(default_factory=lambda: ["routine", "alert", "handoff"])
    sources: list[str] = Field(default_factory=lambda: ["local", "spark", "cron", "manual"])
    priorities: list[str] = Field(default_factory=lambda: ["low", "normal", "high", "urgent"])
    max_message_chars: int = 500
    cooldown_seconds: float = 60
    dedupe_seconds: float = 300
    daily_cap: int = 20
    min_priority: str | None = None

    @field_validator("sender_scheme", mode="before")
    @classmethod
    def _normalize_sender_scheme(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @model_validator(mode="after")
    def _semantics(self) -> WakeSettings:
        for name in (self.webhook_url_env, self.sender_secret_env, self.token_env):
            if not _WAKE_ENV.match(name):
                raise ConfigError("wake environment variable name is unsafe")
        for path in (self.webhook_url_file, self.sender_secret_file, self.token_file):
            if (
                not path
                or len(path) > 512
                or "://" in path
                or "\n" in path
                or "\r" in path
                or "\x00" in path
                or path != path.strip()
            ):
                raise ConfigError("wake secret file must be a path, not a URL or a secret")
        if not _WAKE_HEADER.match(self.sender_header) or self.sender_header.lower() in _WAKE_FORBIDDEN_HEADERS:
            raise ConfigError("wake sender_header is unsafe")
        if self.sender_scheme not in WAKE_SENDER_SCHEMES:
            raise ConfigError("wake sender_scheme must be header, bearer, or hmac_sha256")
        self.event_types = _wake_slugs(self.event_types, what="event_types")
        self.sources = _wake_slugs(self.sources, what="sources")
        self.priorities = _wake_slugs(self.priorities, what="priorities")
        if not 1 <= self.timeout_seconds <= 30:
            raise ConfigError("wake timeout_seconds must be between 1 and 30")
        if not 0 <= self.cooldown_seconds <= 86_400:
            raise ConfigError("wake cooldown_seconds is out of range")
        if not 0 <= self.dedupe_seconds <= 86_400:
            raise ConfigError("wake dedupe_seconds is out of range")
        if not 1 <= self.daily_cap <= 1000:
            raise ConfigError("wake daily_cap must be between 1 and 1000")
        if not 1 <= self.max_message_chars <= 4000:
            raise ConfigError("wake max_message_chars is out of range")
        if self.min_priority is not None and self.min_priority not in self.priorities:
            raise ConfigError("wake min_priority must be one of priorities")
        return self


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerSettings
    consent: ConsentSettings = Field(default_factory=ConsentSettings)
    hermes: HermesSettings = Field(default_factory=HermesSettings)
    tokens: TokenSettings = Field(default_factory=TokenSettings)
    limits: LimitSettings = Field(default_factory=LimitSettings)
    redirects: RedirectSettings = Field(default_factory=RedirectSettings)
    hub: HubSettings = Field(default_factory=HubSettings)
    wake: WakeSettings = Field(default_factory=WakeSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    users: list[UserSettings] = Field(default_factory=list)
    profiles: list[ProfileSettings] = Field(default_factory=list)
    playbooks: dict[str, PlaybookSettings] = Field(default_factory=dict)
    data_dir: str = "data"
    subject: str = "owner"

    def __repr__(self) -> str:
        return f"Settings(issuer={self.server.issuer!r}, resource={self.server.resource!r})"

    @model_validator(mode="after")
    def _semantics(self) -> Settings:
        dev = self.server.dev_mode
        self.server.issuer = _issuer(self.server.issuer, dev_mode=dev)
        resource = self.server.resource or (self.server.issuer + "/mcp")
        self.server.resource = _resource(resource, dev_mode=dev)
        if _origin(self.server.issuer) != _origin(self.server.resource):
            raise ConfigError("issuer and resource must share a scheme, host, and port")
        _bind(self.server.bind_host, allow_other=self.server.allow_non_loopback_bind)
        _port(self.server.bind_port)
        _bind(self.consent.bind_host, allow_other=False)
        _port(self.consent.bind_port)
        if self.consent.exposure == "public":
            if not self.consent.public_mode_acknowledged:
                raise ConfigError(
                    "consent.exposure public is not supported in the Kit MVP; "
                    "the default is tailnet. Set consent.public_mode_acknowledged: true only with the owner's approval"
                )
            _log.warning("PUBLIC MODE is unsupported in the Hermes Bridge Kit MVP; the consent page is exposed on the public listener")
        if self.consent.exposure == "tailnet":
            if not self.consent.public_url:
                raise ConfigError("consent.public_url is required when exposure is tailnet")
            self.consent.public_url = _issuer(self.consent.public_url, dev_mode=dev)
            if (self.consent.bind_port == self.server.bind_port) and (
                self.consent.bind_host == self.server.bind_host
            ):
                raise ConfigError("tailnet consent needs its own port")
        elif self.consent.public_url:
            raise ConfigError("consent.public_url is only used when exposure is tailnet")
        _hermes_url(self.hermes.base_url, allow_other=self.hermes.allow_non_loopback)
        if self.hermes.backend == "cli":
            if not self.hermes.cli_argv or "{prompt_file}" not in self.hermes.cli_argv:
                raise ConfigError("cli backend requires cli_argv containing {prompt_file}")
            if any("ignore-rules" in part or "\n" in part or "\x00" in part for part in self.hermes.cli_argv):
                raise ConfigError("cli argv is unsafe")
        if len(self.hermes.instructions) > 2000:
            raise ConfigError("hermes.instructions is too long")
        if not 60 <= self.tokens.access_ttl_seconds <= 900:
            raise ConfigError("access_ttl_seconds must be between 60 and 900")
        if not 3600 <= self.tokens.refresh_ttl_seconds <= 7_776_000:
            raise ConfigError("refresh_ttl_seconds out of range")
        if not 30 <= self.tokens.code_ttl_seconds <= 600:
            raise ConfigError("code_ttl_seconds out of range")
        if not 0 <= self.tokens.clock_skew_seconds <= 120:
            raise ConfigError("clock_skew_seconds out of range")
        if not 1 <= self.limits.max_prompt_chars <= 100_000:
            raise ConfigError("max_prompt_chars out of range")
        if not 1 <= self.limits.max_output_chars <= 200_000:
            raise ConfigError("max_output_chars out of range")
        if not 1 <= self.limits.max_queue <= 100:
            raise ConfigError("max_queue out of range")
        if not 1 <= self.limits.sync_timeout_seconds <= 120:
            raise ConfigError("sync_timeout_seconds must be between 1 and 120")
        schemes = []
        for item in self.redirects.private_schemes:
            lowered = item.lower()
            if not lowered.isascii() or not lowered.isalnum():
                raise ConfigError("private redirect scheme must be alphanumeric")
            schemes.append(lowered)
        self.redirects.private_schemes = schemes
        if not self.subject or len(self.subject) > 64 or any(ch.isspace() for ch in self.subject):
            raise ConfigError("subject is empty or unsafe")
        self._identity()
        return self

    def _identity(self) -> None:
        names = [item.name for item in self.profiles]
        for name in names:
            if not _NAME.match(name):
                raise ConfigError("profile name is empty or unsafe")
        if len(set(names)) != len(names):
            raise ConfigError("duplicate profile name")
        for profile in self.profiles:
            _hermes_url(profile.base_url, allow_other=self.hermes.allow_non_loopback)
            prefix = profile.path_prefix
            if prefix and (
                not prefix.startswith("/") or prefix.endswith("/") or ".." in prefix or not re.fullmatch(r"[A-Za-z0-9/_.-]+", prefix)
            ):
                raise ConfigError("profile path_prefix must look like /p/name")
            if profile.api_key_file and profile.api_key_env:
                raise ConfigError("profile sets both api_key_file and api_key_env")
        if self.profiles and self.hermes.backend == "cli":
            raise ConfigError("profiles are only supported with the http backend")
        known = set(self.profile_names)
        ids: set[str] = set()
        for user in self.users:
            if not _NAME.match(user.id):
                raise ConfigError("user id is empty or unsafe")
            if user.id in ids:
                raise ConfigError("duplicate user id")
            ids.add(user.id)
            if len(user.display_name) > 80:
                raise ConfigError("user display_name is too long")
            if not user.scopes or any(scope not in ALL_SCOPES for scope in user.scopes):
                raise ConfigError("user scopes must be a subset of " + ", ".join(ALL_SCOPES))
            if any(name not in known for name in user.profiles):
                raise ConfigError("user references an unknown profile")
            if user.token_file and user.token_env:
                raise ConfigError("user sets both token_file and token_env")
            if user.token_env and not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", user.token_env):
                raise ConfigError("token_env must be an environment variable name")
        if self.users and "subject" in self.model_fields_set and self.subject not in ids:
            raise ConfigError("subject must match a configured user id")
        if self.auth.static_tokens_enabled and not any(u.token_file or u.token_env for u in self.users):
            raise ConfigError("static_tokens_enabled needs at least one user with token_file or token_env")
        for name, book in self.playbooks.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name):
                raise ConfigError("playbook name is unsafe")
            if not book.template.strip() or len(book.template) > 4000:
                raise ConfigError("playbook template is empty or too long")
            if not 1 <= book.max_input_chars <= 8000:
                raise ConfigError("playbook max_input_chars out of range")
            if any(item not in known for item in book.profiles):
                raise ConfigError("playbook references an unknown profile")

    @property
    def profile_names(self) -> list[str]:
        return [item.name for item in self.profiles] or [DEFAULT_PROFILE]

    @property
    def oauth_subject(self) -> str:
        """User id carried as `sub` by tokens from the owner consent flow."""

        if self.users and "subject" not in self.model_fields_set:
            return self.users[0].id
        return self.subject

    def effective_users(self) -> list[UserSettings]:
        """Configured users, or the single v0.1.0-compatible owner with every scope."""

        if self.users:
            return list(self.users)
        return [UserSettings(id=self.subject, scopes=list(ALL_SCOPES))]

    @property
    def authorization_endpoint(self) -> str:
        if self.consent.exposure == "tailnet":
            assert self.consent.public_url is not None
            return self.consent.public_url + "/oauth/authorize"
        return self.server.issuer + "/oauth/authorize"

    @property
    def allowed_hostnames(self) -> set[str]:
        hosts = {_hostname(self.server.issuer), "localhost", "127.0.0.1", "::1"}
        if self.consent.public_url:
            hosts.add(_hostname(self.consent.public_url))
        hosts.update(item.lower() for item in self.server.allowed_hosts)
        return {item for item in hosts if item}


def load_settings(path: Path) -> Settings:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError("config file could not be read") from exc
    except yaml.YAMLError as exc:
        raise ConfigError("invalid config") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a mapping")
    _apply_env(raw)
    try:
        settings = Settings.model_validate(raw)
    except ValidationError as exc:
        _reraise_config(exc)
    except ConfigError:
        raise
    return _resolve_paths(settings, path.parent.resolve())


def _reraise_config(exc: ValidationError) -> NoReturn:
    for item in exc.errors():
        ctx = item.get("ctx") or {}
        original = ctx.get("error")
        if isinstance(original, ConfigError):
            raise original from None
    raise ConfigError("invalid config") from exc


def _apply_env(raw: dict[str, object]) -> None:
    def nest(section: str) -> dict[str, object]:
        current = raw.get(section)
        if current is None:
            current = {}
            raw[section] = current
        if not isinstance(current, dict):
            raise ConfigError(f"{section} must be a mapping")
        return current

    mapping: list[tuple[str, str, str, str]] = [
        ("HERMES_BRIDGE_BIND_HOST", "server", "bind_host", "str"),
        ("HERMES_BRIDGE_BIND_PORT", "server", "bind_port", "int"),
        ("HERMES_BRIDGE_ISSUER", "server", "issuer", "str"),
        ("HERMES_BRIDGE_RESOURCE", "server", "resource", "str"),
        ("HERMES_BRIDGE_DEV_MODE", "server", "dev_mode", "bool"),
        ("HERMES_BRIDGE_ALLOW_NON_LOOPBACK_BIND", "server", "allow_non_loopback_bind", "bool"),
        ("HERMES_BRIDGE_ALLOWED_HOSTS", "server", "allowed_hosts", "list"),
        ("HERMES_BRIDGE_CONSENT_EXPOSURE", "consent", "exposure", "str"),
        ("HERMES_BRIDGE_CONSENT_BIND_PORT", "consent", "bind_port", "int"),
        ("HERMES_BRIDGE_CONSENT_PUBLIC_URL", "consent", "public_url", "str"),
        ("HERMES_BRIDGE_PUBLIC_MODE_ACKNOWLEDGED", "consent", "public_mode_acknowledged", "bool"),
        ("HERMES_BRIDGE_STATIC_TOKENS_ENABLED", "auth", "static_tokens_enabled", "bool"),
        ("HERMES_BRIDGE_OWNER_PASSWORD_FILE", "consent", "owner_password_file", "str"),
        ("HERMES_BRIDGE_HERMES_BACKEND", "hermes", "backend", "str"),
        ("HERMES_BRIDGE_HERMES_BASE_URL", "hermes", "base_url", "str"),
        ("HERMES_BRIDGE_HERMES_API_KEY_FILE", "hermes", "api_key_file", "str"),
        ("HERMES_BRIDGE_HERMES_ALLOW_NON_LOOPBACK", "hermes", "allow_non_loopback", "bool"),
        ("HERMES_BRIDGE_SYNC_ASK", "limits", "sync_ask_enabled", "bool"),
        ("HERMES_BRIDGE_PRIVATE_SCHEMES", "redirects", "private_schemes", "list"),
        ("HERMES_BRIDGE_HUB_ENABLED", "hub", "enabled", "bool"),
        ("HERMES_BRIDGE_HUB_STRONG_COST_TIER", "hub", "strong_cost_tier", "int"),
        ("HERMES_BRIDGE_HUB_TIMEOUT_SECONDS", "hub", "request_timeout_seconds", "float"),
        ("HERMES_BRIDGE_WAKE_ENABLED", "wake", "enabled", "bool"),
        ("HERMES_BRIDGE_WAKE_TIMEOUT_SECONDS", "wake", "timeout_seconds", "float"),
        ("HERMES_BRIDGE_WAKE_DAILY_CAP", "wake", "daily_cap", "int"),
        ("HERMES_BRIDGE_WAKE_COOLDOWN_SECONDS", "wake", "cooldown_seconds", "float"),
        ("HERMES_BRIDGE_WAKE_DEDUPE_SECONDS", "wake", "dedupe_seconds", "float"),
        ("HERMES_BRIDGE_WAKE_MAX_MESSAGE_CHARS", "wake", "max_message_chars", "int"),
        ("HERMES_BRIDGE_WAKE_MIN_PRIORITY", "wake", "min_priority", "str"),
        ("HERMES_BRIDGE_WAKE_WEBHOOK_URL_FILE", "wake", "webhook_url_file", "str"),
        ("HERMES_BRIDGE_WAKE_TOKEN_FILE", "wake", "token_file", "str"),
        ("HERMES_BRIDGE_WAKE_SENDER_SECRET_FILE", "wake", "sender_secret_file", "str"),
        ("HERMES_BRIDGE_WAKE_SENDER_SCHEME", "wake", "sender_scheme", "str"),
        ("HERMES_BRIDGE_DATA_DIR", "", "data_dir", "str"),
    ]
    for env_name, section, key, kind in mapping:
        value = os.environ.get(env_name)
        if value is None or value == "":
            continue
        parsed: object
        if kind == "int":
            parsed = int(value)
        elif kind == "float":
            try:
                parsed = float(value)
            except ValueError as exc:
                raise ConfigError("invalid numeric environment value") from exc
        elif kind == "bool":
            parsed = _bool(value)
        elif kind == "list":
            parsed = [item.strip() for item in value.split(",") if item.strip()]
        else:
            parsed = value
        if section:
            nest(section)[key] = parsed
        else:
            raw[key] = parsed


def _resolve_paths(settings: Settings, base: Path) -> Settings:
    data_dir = _abs(base, settings.data_dir)
    consent = settings.consent.model_copy(
        update={"owner_password_file": str(_abs(base, settings.consent.owner_password_file))}
    )
    hermes = settings.hermes.model_copy(
        update={"api_key_file": str(_abs(base, settings.hermes.api_key_file))}
    )
    users = [
        user.model_copy(update={"token_file": str(_abs(base, user.token_file)) if user.token_file else None})
        for user in settings.users
    ]
    profiles = [
        item.model_copy(update={"api_key_file": str(_abs(base, item.api_key_file)) if item.api_key_file else None})
        for item in settings.profiles
    ]
    wake = settings.wake.model_copy(
        update={
            "webhook_url_file": str(_abs(base, settings.wake.webhook_url_file)),
            "sender_secret_file": str(_abs(base, settings.wake.sender_secret_file)),
            "token_file": str(_abs(base, settings.wake.token_file)),
        }
    )
    return settings.model_copy(
        update={
            "data_dir": str(data_dir),
            "consent": consent,
            "hermes": hermes,
            "users": users,
            "profiles": profiles,
            "wake": wake,
        }
    )


def render_playbook(book: PlaybookSettings, inputs: dict[str, str]) -> str:
    """Single-pass substitution of {name} placeholders. Input values are data and never re-expanded."""

    needed = set(_PLACEHOLDER.findall(book.template))
    missing = needed - inputs.keys()
    extra = inputs.keys() - needed
    if missing or extra:
        raise ConfigError("playbook inputs do not match the template")
    if any(len(value) > book.max_input_chars for value in inputs.values()):
        raise ConfigError("playbook input is too long")
    return _PLACEHOLDER.sub(lambda match: inputs[match.group(1)], book.template)


def _wake_slugs(items: list[str], *, what: str) -> list[str]:
    if not 1 <= len(items) <= 32 or len(set(items)) != len(items):
        raise ConfigError(f"wake {what} allowlist is empty, too long, or has duplicates")
    for item in items:
        if not _WAKE_SLUG.match(item):
            raise ConfigError(f"wake {what} entry is unsafe")
    return items


def _abs(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _bool(value: str) -> bool:
    lowered = value.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ConfigError("invalid boolean environment value")


def _issuer(value: str, *, dev_mode: bool) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"https", "http"}:
        raise ConfigError("issuer scheme must be https")
    if parts.scheme == "http" and not dev_mode:
        raise ConfigError("issuer scheme must be https")
    if parts.path not in {"", "/"} or parts.query or parts.fragment or parts.username:
        raise ConfigError("issuer must be an origin without a path, query, or userinfo")
    if value.endswith("/"):
        raise ConfigError("issuer must not have a trailing slash")
    if not parts.hostname:
        raise ConfigError("issuer host is missing")
    return value


def _resource(value: str, *, dev_mode: bool) -> str:
    parts = urlsplit(value)
    if parts.scheme == "http" and not dev_mode:
        raise ConfigError("resource must be https")
    if parts.scheme not in {"https", "http"}:
        raise ConfigError("resource must be https")
    if parts.query or parts.fragment or parts.username or value.endswith("/"):
        raise ConfigError("resource must not have a query, fragment, userinfo, or trailing slash")
    if not parts.hostname:
        raise ConfigError("resource host is missing")
    return value


def _origin(value: str) -> tuple[str, str, int | None]:
    parts = urlsplit(value)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def _hostname(value: str) -> str:
    return (urlsplit(value).hostname or "").lower()


def _port(value: int) -> None:
    if not 1 <= value <= 65535:
        raise ConfigError("port out of range")


def _bind(host: str, *, allow_other: bool) -> None:
    if host in {"0.0.0.0", "::", ""}:
        raise ConfigError("refusing an unspecified bind address")
    if host in _LOOPBACK_NAMES:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ConfigError("bind host must be an IP address") from exc
    if ip.is_loopback:
        return
    if allow_other and (ip.is_private or ip.is_link_local):
        return
    raise ConfigError("refusing non-loopback bind host")


def _hermes_url(value: str, *, allow_other: bool) -> None:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or parts.username or parts.query or parts.fragment:
        raise ConfigError("hermes base_url must be an http origin")
    if parts.path not in {"", "/"}:
        raise ConfigError("hermes base_url must not include a path")
    host = (parts.hostname or "").lower()
    if host in _LOOPBACK_NAMES:
        return
    if not allow_other:
        raise ConfigError("hermes base_url must be loopback unless allow_non_loopback is set")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return
    raise ConfigError("hermes base_url must not be a public address")
