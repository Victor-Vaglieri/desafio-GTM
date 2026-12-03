from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

REDACTED_PLACEHOLDER = "[REDACTED]"

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "password",
    "passwd",
    "token",
    "secret",
    "authorization",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "signature",
)

_BEARER_PATTERN = re.compile(r"(?i)(Bearer\s+)([^\s,;\"']+)")
_KEY_VALUE_PATTERN = re.compile(
    r"(?i)\b(password|passwd|token|secret|authorization|api_key|apikey|x-webhook-signature|webhook_signature|signature)"
    r"(\s*[:=]\s*)(?!\[REDACTED\])([^\s,;\"']+)"
)

_STANDARD_LOG_RECORD_ATTRS: frozenset[str] = frozenset(
    logging.LogRecord(
        name="",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    ).__dict__.keys()
    | {"message", "asctime", "taskName"}
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def redact_string(text: str) -> str:
    """Redact Bearer tokens and inline secret key=value pairs from text."""
    redacted = _BEARER_PATTERN.sub(rf"\1{REDACTED_PLACEHOLDER}", text)
    redacted = _KEY_VALUE_PATTERN.sub(rf"\1\2{REDACTED_PLACEHOLDER}", redacted)
    return redacted


def redact_value(value: Any, key_name: str | None = None) -> Any:
    """Recursively redact sensitive keys and secret patterns in arbitrary log values."""
    if key_name is not None and _is_sensitive_key(key_name):
        return REDACTED_PLACEHOLDER

    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}

    if isinstance(value, list):
        return [redact_value(item) for item in value]

    if isinstance(value, tuple):
        return [redact_value(item) for item in value]

    if isinstance(value, str):
        return redact_string(value)

    if isinstance(value, (int, float, bool)) or value is None:
        return value

    return redact_string(str(value))


class JsonFormatter(logging.Formatter):
    """Structured JSON log formatter with recursive secret redaction."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_string(record.getMessage()),
        }

        for key, value in record.__dict__.items():
            if key in _STANDARD_LOG_RECORD_ATTRS or key.startswith("_"):
                continue
            log_entry[key] = redact_value(value, key_name=key)

        if record.exc_info:
            log_entry["exception"] = redact_string(self.formatException(record.exc_info))

        return json.dumps(log_entry, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure root logging with either structured JSON or plain text output."""
    root_logger = logging.getLogger()
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger.setLevel(numeric_level)

    handler = logging.StreamHandler()
    handler.setLevel(numeric_level)
    if log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))

    root_logger.handlers.clear()
    root_logger.addHandler(handler)
