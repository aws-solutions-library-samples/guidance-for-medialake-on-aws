"""Content-free logging for the runtime.

Logs, traces and metrics may carry identifiers, SHA-256 digests, sizes, counts,
status and error codes, timings and enum values. They never carry user
messages, prompts, completions, tool arguments or results, memory records,
skill content or task text. ``safe_fields`` replaces each content field with
its digest and size; ``ContentFreeFilter`` drops content fields a log call
passed in ``extra`` anyway.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

#: Field names that hold content. Anything named here never reaches a log.
CONTENT_FIELDS = frozenset(
    {
        "prompt",
        "message",
        "messages",
        "completion",
        "content",
        "text",
        "arguments",
        "args",
        "input",
        "result",
        "output",
        "instructions",
        "memory",
        "task",
        "taskContent",
        "taskInstructions",
        "answer",
    }
)


def digest(value: Any) -> tuple[str, int]:
    raw = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    data = raw.encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest(), len(data)


def safe_fields(**fields: Any) -> dict[str, Any]:
    """Log-safe fields: content becomes ``{name}Digest`` and ``{name}Bytes``."""
    safe: dict[str, Any] = {}
    for name, value in fields.items():
        if name in CONTENT_FIELDS:
            safe[f"{name}Digest"], safe[f"{name}Bytes"] = digest(value)
        else:
            safe[name] = value
    return safe


class ContentFreeFilter(logging.Filter):
    """Drop content fields from a record's ``extra``; the message itself stays."""

    def filter(self, record: logging.LogRecord) -> bool:
        for name in CONTENT_FIELDS:
            if name in record.__dict__ and name not in ("message", "args"):
                delattr(record, name)
        return True


# -- the persistent run keys, as JSON fields (Gap 4)

import contextvars  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

#: The keys every line of a turn carries, set once per turn.
RUN_KEYS = ("runId", "traceId", "tenantId")

_CURRENT_KEYS: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "run_log_keys", default=None
)

#: A LogRecord's own attributes; anything else on a record came from ``extra``.
_RECORD_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "taskName",
}


def bind_run_keys(*, run_id: str | None, trace_id: str | None, tenant_id: str | None) -> None:
    """Set this turn's keys; the previous turn's never carry over."""
    keys = {"runId": run_id, "traceId": trace_id, "tenantId": tenant_id}
    _CURRENT_KEYS.set({k: str(v) for k, v in keys.items() if v})


class RunKeysFilter(logging.Filter):
    """Put the current turn's keys on every record a handler sees."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key in RUN_KEYS:
            if key in record.__dict__:
                delattr(record, key)
        for key, value in (_CURRENT_KEYS.get() or {}).items():
            setattr(record, key, value)
        return True


class JsonLineFormatter(logging.Formatter):
    """One JSON object per line: level, logger, message, the run keys and the
    record's ``extra`` fields (content fields are already gone)."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RECORD_ATTRS and key not in CONTENT_FIELDS and not key.startswith("_"):
                line[key] = value
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


_CONTENT_FREE = ContentFreeFilter()
_RUN_KEYS_FILTER = RunKeysFilter()
_JSON = JsonLineFormatter()


def install_runtime_logging(*loggers: logging.Logger) -> None:
    """Install the content filter, the run keys and JSON lines on every handler
    of the root logger and of ``loggers``. Idempotent."""
    for log in (logging.getLogger(), *loggers):
        for handler in log.handlers:
            for log_filter in (_CONTENT_FREE, _RUN_KEYS_FILTER):
                if log_filter not in handler.filters:
                    handler.addFilter(log_filter)
            handler.setFormatter(_JSON)
