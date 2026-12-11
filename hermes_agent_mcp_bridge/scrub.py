"""Redact secrets that might otherwise land in a log line or a tool result."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable

_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_FORM = re.compile(
    r"(?i)\b(refresh_token|code_verifier|code|client_secret|password|access_token)\s*[=:]\s*[^&\s]+"
)
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")


TOKEN_ALPHABET = "A-Za-z0-9_-"
MIN_TOKEN_LENGTH = 32
_RUN = re.compile(rf"[{TOKEN_ALPHABET}]{{8,}}")
_TOKEN_OK = re.compile(rf"[{TOKEN_ALPHABET}]{{{MIN_TOKEN_LENGTH},}}")


def digest_of(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def valid_static_token(value: str) -> bool:
    return _TOKEN_OK.fullmatch(value) is not None


class DigestSet(frozenset):  # type: ignore[type-arg]
    """SHA-256 digests of static tokens plus the lengths of the tokens they came from. No plaintext is kept."""

    lengths: frozenset[int]

    def __new__(cls, tokens: Iterable[str]) -> DigestSet:
        values = [item for item in tokens if item]
        obj = super().__new__(cls, (digest_of(item) for item in values))
        obj.lengths = frozenset(len(item) for item in values)
        return obj


def _digest_spans(value: str, digests: frozenset[str]) -> list[tuple[int, int]]:
    lengths = getattr(digests, "lengths", None)
    spans: list[tuple[int, int]] = []
    for run in _RUN.finditer(value):
        text, base = run.group(0), run.start()
        wanted = [n for n in sorted(lengths) if n <= len(text)] if lengths else [len(text)]
        for size in wanted:
            for start in range(len(text) - size + 1):
                if digest_of(text[start : start + size]) in digests:
                    spans.append((base + start, base + start + size))
    return spans


class _State:
    secrets: list[str] = []
    digests: frozenset[str] = frozenset()


_state = _State()
_factory_installed = False


def _scrub_record(record: logging.LogRecord, secrets: list[str], digests: frozenset[str]) -> None:
    try:
        rendered = record.getMessage()
    except Exception:
        rendered = str(record.msg)
    record.msg = scrub_text(rendered, secrets, digests)
    record.args = ()
    if record.exc_info:
        if not record.exc_text:
            try:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            except Exception:
                record.exc_text = "[unformattable exception]"
        record.exc_info = None
    if record.exc_text:
        record.exc_text = scrub_text(record.exc_text, secrets, digests)
    if record.stack_info:
        record.stack_info = scrub_text(record.stack_info, secrets, digests)


class ScrubFilter(logging.Filter):
    def __init__(self, secrets: list[str], digests: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = [item for item in secrets if len(item) >= 8]
        self._digests = digests if isinstance(digests, frozenset) else frozenset(digests)

    def filter(self, record: logging.LogRecord) -> bool:
        _scrub_record(record, self._secrets, self._digests)
        return True


def remember_secrets(values: Iterable[str]) -> None:
    """Add secrets discovered after startup so later log lines are still scrubbed."""

    for item in values:
        if item and len(item) >= 8 and item not in _state.secrets:
            _state.secrets.append(item)


def install_scrubber(secrets: list[str], digests: Iterable[str] = ()) -> None:
    """Redact every log record at creation, so loggers of any name and every handler only see clean text."""

    global _factory_installed
    _state.secrets = [item for item in secrets if len(item) >= 8]
    _state.digests = digests if isinstance(digests, frozenset) else frozenset(digests)
    if _factory_installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = previous(*args, **kwargs)  # type: ignore[arg-type]
        _scrub_record(record, _state.secrets, _state.digests)
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True


def scrub_text(value: str, secrets: list[str], digests: Iterable[str] = ()) -> str:
    """Redact known secrets. Secrets given only as SHA-256 digests are matched by hashing token-shaped words."""

    cleaned = _PEM.sub("[redacted]", value)
    cleaned = _BEARER.sub("Bearer [redacted]", cleaned)
    cleaned = _FORM.sub(lambda match: match.group(1) + "=[redacted]", cleaned)
    for secret in secrets:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "[redacted]")
    known = digests if isinstance(digests, frozenset) else frozenset(digests)
    if known:
        spans = sorted(_digest_spans(cleaned, known))
        if spans:
            out: list[str] = []
            pos = 0
            for start, end in spans:
                if start < pos:
                    if end > pos:
                        pos = end
                    continue
                out.append(cleaned[pos:start])
                out.append("[redacted]")
                pos = end
            out.append(cleaned[pos:])
            cleaned = "".join(out)
    return cleaned
