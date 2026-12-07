"""Run identity on every log line a node invocation emits, in one JSON shape.

Before this, only lines written through ``ctx.logger`` carried the run's identity
(``node_run_id``, ``correlation_id``, ...): Powertools ``append_keys`` stamps them on
its own logger and nowhere else. 224 node handler modules log through
``logging.getLogger(__name__)`` instead; their lines went through the Lambda
runtime's root handler as plain text with no identity, so the per-step log reader —
which filters on ``node_run_id`` — never showed them, although they were in the log
group the whole time.

Two pieces:

* :class:`RunIdentityFilter`, installed on the root logger's handlers (and on any
  logger with handlers of its own, like Powertools'), copies the current
  invocation's identity onto every record. The identity is held PROCESS-wide for the
  invocation, like the redactor in :mod:`medialake_node_core.redaction` and for the
  same reason: nodes log from ``ThreadPoolExecutor`` workers, which do not inherit a
  ``contextvars`` context, so a ContextVar dropped the identity exactly where a node
  fans out. A Lambda or ECS task runs one invocation at a time, so process scope is
  correct, and :func:`bind_run_identity` clears it when the invocation ends.
* :class:`JsonLineFormatter` renders a record as one JSON object with the same keys
  Powertools emits (``level``, ``location``, ``message``, ``timestamp``,
  ``service``), plus the identity and any ``extra`` fields, so Logs Insights reads
  every line the same way regardless of which logger wrote it.

Runtime-agnostic: no Lambda imports. The Lambda decorator and the ECS entrypoint both
use it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import traceback
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "IDENTITY_FIELDS",
    "JsonLineFormatter",
    "RunIdentityFilter",
    "bind_run_identity",
    "current_identity",
    "install_json_logging",
]

#: Identity keys stamped on every record, in the order they appear on the line.
IDENTITY_FIELDS: tuple[str, ...] = (
    "service",
    "correlation_id",
    "node_run_id",
    "pipeline_id",
    "execution_id",
    "tenant_id",
    "node_id",
    "instance_id",
    "step_name",
)

_IDENTITY: Mapping[str, str] | None = None

#: Attributes every ``LogRecord`` has; anything else on a record came from ``extra``.
_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__.keys()
    | {"message", "asctime", "taskName"}
)


def current_identity() -> Mapping[str, str]:
    """The identity bound for the current invocation (empty outside one)."""
    return _IDENTITY or {}


@contextlib.contextmanager
def bind_run_identity(**identity: Any) -> Iterator[None]:
    """Bind the run's identity for the duration of the ``with`` block.

    Empty values are dropped so a line never carries ``"node_run_id": ""``.
    """
    clean = {key: str(value) for key, value in identity.items() if value not in (None, "")}
    global _IDENTITY
    previous = _IDENTITY
    _IDENTITY = clean
    try:
        yield
    finally:
        _IDENTITY = previous


class RunIdentityFilter(logging.Filter):
    """Copy the current invocation's identity onto every record.

    A field the caller already set (via ``extra`` or Powertools ``append_keys``) is
    left alone, so a deliberate override wins. Never drops a record.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        identity = _IDENTITY
        if identity:
            for key, value in identity.items():
                if not hasattr(record, key):
                    setattr(record, key, value)
        return True


class JsonLineFormatter(logging.Formatter):
    """One JSON object per record, keyed like Powertools' structured lines."""

    def format(self, record: logging.LogRecord) -> str:
        # The stdlib Formatter sets this, and handlers that read records after
        # formatting (pytest's capture, for one) rely on it.
        record.message = record.getMessage()
        line: dict[str, Any] = {
            "level": record.levelname,
            "location": f"{record.funcName}:{record.lineno}",
            "message": record.message,
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "logger": record.name,
        }
        for key in IDENTITY_FIELDS:
            value = getattr(record, key, None)
            if value not in (None, ""):
                line[key] = value
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key in line or key.startswith("_"):
                continue
            line[key] = value
        if record.exc_info and record.exc_info[1] is not None:
            line["exception_name"] = type(record.exc_info[1]).__name__
            line["exception"] = record.exc_text or "".join(
                traceback.format_exception(*record.exc_info)
            )
        elif record.exc_text:
            line["exception"] = record.exc_text
        if record.stack_info:
            line["stack_info"] = record.stack_info
        return json.dumps(line, default=str)


_FILTER = RunIdentityFilter()
_FORMATTER = JsonLineFormatter()


def _is_plain_formatter(formatter: logging.Formatter | None) -> bool:
    """A handler with no formatter or the stdlib default — what Lambda's runtime installs.

    Any formatter SUBCLASS was chosen on purpose (Powertools' JSON, a test
    harness's) and is left alone; those handlers only gain the identity filter.
    """
    return formatter is None or type(formatter) is logging.Formatter


def install_json_logging(*loggers: Any) -> None:
    """Put the identity filter on every handler, and JSON formatting on plain ones.

    Walks the root logger and every existing logger (a node may build its own
    Powertools ``Logger``, whose handler sits on a non-propagating logger), plus any
    ``loggers`` given. Only a handler with no formatter, or the stdlib default
    (what the Lambda runtime installs on root), is switched to JSON; any other
    formatter was chosen deliberately and is kept. Idempotent and cheap,
    so it is called on every invocation to pick up handlers created since.
    """
    targets: list[logging.Logger] = [logging.getLogger()]
    for existing in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(existing, logging.Logger):
            targets.append(existing)
    for candidate in loggers:
        inner = getattr(candidate, "_logger", candidate)
        if isinstance(inner, logging.Logger):
            targets.append(inner)
    for target in targets:
        for handler in list(target.handlers):
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)
            if _is_plain_formatter(handler.formatter):
                handler.setFormatter(_FORMATTER)
