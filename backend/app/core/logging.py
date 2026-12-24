"""Structured logging with hard redaction of secrets and upstream URLs.

Two guarantees are implemented here:

* a log record never contains an ``Authorization`` header, a value of an
  ``api_key``/``token``/``password`` query parameter, or a full upstream URL
  (only ``scheme://host`` survives);
* records can be emitted as one-line JSON for log collectors.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

REDACTED = "***"

_URL_RE = re.compile(r"https?://[^\s\"'<>\)\]]+")
# ``url=...``/``image_url=...``/``referer=...`` query parameters (plain or percent-encoded).
_URL_PARAM_RE = re.compile(r"(?i)(^|[?&\s,])((?:\w*_)?url|referer|source_url)=([^&\s\"']+)")
# ``Authorization: Bearer x``, ``X-Api-Key: y``, ``Cookie: ...``
_AUTH_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|x-api-key|api[-_]?key|cookie|set-cookie)"
    r"(\s*[:=]\s*)((?:bearer|basic|token)\s+)?([^\s,;\"']+)"
)
# Known secret query/form parameter names.
_SECRET_PARAM_RE = re.compile(
    r"(?i)(^|[?&\s,])(api[-_]?key|access[-_]?token|refresh[-_]?token|id[-_]?token|"
    r"token|password|passwd|pwd|secret|client[-_]?secret|signature|sig|device_id)"
    r"=([^&\s\"']+)"
)
# Path segments (uuids, hashes, filenames) are noise for debugging; keep the host only.
_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}


def _url_to_host(match: re.Match[str]) -> str:
    """Collapse a full URL to ``scheme://host`` (drops path, query and userinfo)."""
    raw = match.group(0)
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "<url>"
    if not parts.scheme or not parts.hostname:
        return "<url>"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}"


def redact(text: str) -> str:
    """Return ``text`` with secrets and full upstream URLs removed.

    Safe to call on any log message; returns the input unchanged when nothing
    matches.
    """
    if not text:
        return text
    out = _URL_PARAM_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}={REDACTED}", text)
    out = _URL_RE.sub(_url_to_host, out)
    out = _AUTH_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}{REDACTED}", out
    )
    out = _SECRET_PARAM_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}={REDACTED}", out)
    return out


def redact_value(value: Any) -> Any:
    """Recursively redact strings inside lists/dicts (used by the JSON formatter)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: redact_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(item) for item in value]
    return value


class RedactionFilter(logging.Filter):
    """Logging filter that applies :func:`redact` to the rendered message."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive, never break logging
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with redaction applied to every string value."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = redact_value(value)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """Human readable console formatter with a stable, greppable layout."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )


def configure_logging(level: str = "INFO", json_logs: bool = False) -> None:
    """Install the redaction filter and formatter on the root logger.

    Idempotent: calling it twice replaces the handler instead of stacking them.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(JsonFormatter() if json_logs else TextFormatter())
    handler.addFilter(RedactionFilter())
    root.addHandler(handler)
    root.setLevel(level.upper())
    # uvicorn keeps its own handlers; make sure its records get redacted too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger (``mangaflow.<name>``)."""
    return logging.getLogger(f"mangaflow.{name}")
