"""Keeping credential values out of everything a node run writes.

A node that uses an API key holds it in memory for one invocation. It must not reach:
log lines (including exception tracebacks), ``error.json``, ``output.json`` or any
other S3 document, EventBridge events, the exception Lambda reports (which becomes the
Step Functions ``Cause``), or ``repr(ctx)``. Before this module, only
``resolved-config.json`` was protected.

## One redactor per invocation, held process-wide

:func:`activate` installs a :class:`Redactor` for the invocation and :func:`deactivate`
removes it. It is a module global rather than a ``contextvar`` on purpose: nodes log
from ``ThreadPoolExecutor`` workers, which do not inherit a context, so a contextvar
would silently stop scrubbing exactly where a node fans out. A Lambda or ECS task runs
one invocation at a time, so a process-wide value is also the correct scope.

## What is scrubbed, and in what forms

:meth:`Redactor.register` records a secret under a label (the integration field name,
or ``secret://NAME`` for a ``{{secrets.X}}`` value) and derives every form it is likely
to appear in: the raw value, its JSON-escaped form (inside a serialised document), and
its ``quote``/``quote_plus`` forms (inside a URL query string — DPLA and Flickr take the
key as ``?api_key=``). A JSON secret contributes each of its string leaves. Callers
register derived credentials themselves (``Bearer x``, ``Basic base64(u:p)``).

Values shorter than :data:`MIN_SECRET_LENGTH` are refused at registration: a two-letter
"key" would be scrubbed out of every word it occurs in, and no real API key is that
short.

## Sinks

* **Logs** — :class:`RedactingLogFilter` on every logging handler
  (:func:`install_log_filter`): message, arguments, structured extras, exception text
  and stack info. ``print()`` goes through a scrubbing ``sys.stdout``/``sys.stderr``
  for the length of the invocation.
* **S3** — :func:`assert_no_secret` is called by ``S3Helpers.put_bytes`` for every
  document the run writes, and REFUSES the write (:class:`CredentialLeakError`, a
  ``NodeContractError``). The middleware scrubs the documents it composes itself
  (``error.json``) before writing, so the refusal is reserved for a node putting its
  key in its own output — a bug that should fail loudly, not be papered over.
* **Events, errors, the raised exception** — :func:`scrub` / :func:`redact` at the
  call sites in the decorator and the event publisher.

"""

from __future__ import annotations

import json
import logging
import sys
import threading
import traceback
import urllib.parse
from typing import Any

from medialake_node_core.errors import NodeContractError

__all__ = [
    "MIN_SECRET_LENGTH",
    "CredentialLeakError",
    "RedactingLogFilter",
    "Redactor",
    "SecretTooShortError",
    "activate",
    "assert_no_secret",
    "current",
    "deactivate",
    "install_log_filter",
    "redact",
    "scrub",
    "scrubbed_exception",
]

#: Shortest value accepted as a secret. See the module doc.
MIN_SECRET_LENGTH = 6


class SecretTooShortError(ValueError):
    """A credential too short to be scrubbed safely — refused rather than half-hidden."""


class CredentialLeakError(NodeContractError):
    """A node tried to persist a credential. The write is refused; the step fails."""


def _replacement(label: str) -> str:
    return f"[REDACTED:{label}]"


class Redactor:
    """The secrets one invocation holds, and how to scrub them from anything."""

    def __init__(self) -> None:
        self._forms: dict[str, str] = {}
        self._ordered: list[tuple[str, str]] = []
        self._byte_forms: list[bytes] = []
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return bool(self._forms)

    def register(self, value: str, *, label: str) -> None:
        """Record ``value`` (and its derived forms) as a secret labelled ``label``."""
        if not isinstance(value, str):
            raise TypeError("a secret must be a string")
        candidates = [value]
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                candidates.extend(_string_leaves(json.loads(stripped)))
            except ValueError:
                pass
        forms: dict[str, str] = {}
        for candidate in candidates:
            if len(candidate) < MIN_SECRET_LENGTH:
                if candidate is value:
                    raise SecretTooShortError(
                        f"the credential for {label!r} is shorter than {MIN_SECRET_LENGTH} "
                        "characters and cannot be handled safely"
                    )
                continue
            for form in (
                candidate,
                json.dumps(candidate)[1:-1],
                urllib.parse.quote(candidate, safe=""),
                urllib.parse.quote_plus(candidate),
            ):
                if form:
                    forms.setdefault(form, _replacement(label))
        with self._lock:
            for form, replacement in forms.items():
                self._forms.setdefault(form, replacement)
            # Longest first, so a secret that contains another is replaced whole.
            self._ordered = sorted(self._forms.items(), key=lambda kv: len(kv[0]), reverse=True)
            self._byte_forms = [f.encode("utf-8") for f, _ in self._ordered]

    def contains(self, data: str | bytes) -> bool:
        if not self._forms or not data:
            return False
        if isinstance(data, bytes):
            return any(form in data for form in self._byte_forms)
        return any(form in data for form, _ in self._ordered)

    def scrub(self, text: str) -> str:
        if not self._forms or not isinstance(text, str) or not text:
            return text
        for form, replacement in self._ordered:
            if form in text:
                text = text.replace(form, replacement)
        return text

    def redact(self, value: Any) -> Any:
        """A copy of ``value`` with every secret scrubbed out of every string in it."""
        if not self._forms:
            return value
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, dict):
            return {self.redact(k): self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.redact(v) for v in value)
        return value


def _string_leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for v in value.values() for leaf in _string_leaves(v)]
    if isinstance(value, list):
        return [leaf for v in value for leaf in _string_leaves(v)]
    return []


# ---------------------------------------------------------------------------
# The invocation's redactor
# ---------------------------------------------------------------------------

_CURRENT: Redactor | None = None
_CURRENT_LOCK = threading.Lock()


def activate(redactor: Redactor | None = None) -> Redactor:
    """Install ``redactor`` (or a fresh one) as the current invocation's. Returns it.

    Also wraps ``sys.stdout``/``sys.stderr`` so a node's ``print()`` is scrubbed.
    """
    global _CURRENT
    with _CURRENT_LOCK:
        _CURRENT = redactor or Redactor()
        _wrap_std_streams()
        return _CURRENT


def deactivate() -> None:
    """Drop the current redactor — the invocation's secrets are no longer tracked."""
    global _CURRENT
    with _CURRENT_LOCK:
        _CURRENT = None
        _unwrap_std_streams()


def current() -> Redactor | None:
    return _CURRENT


def scrub(text: str) -> str:
    red = _CURRENT
    return red.scrub(text) if red is not None else text


def redact(value: Any) -> Any:
    red = _CURRENT
    return red.redact(value) if red is not None else value


def assert_no_secret(data: str | bytes, *, where: str) -> None:
    """Refuse to persist ``data`` if it contains a registered secret."""
    red = _CURRENT
    if red is not None and red.contains(data):
        # ``where`` is an S3 URI or a label — never the data.
        raise CredentialLeakError(
            f"refusing to write a credential to {where}: a node's output contained the "
            "value of an API key it was given"
        )


def scrubbed_exception(exc: BaseException) -> BaseException:
    """``exc`` if it carries no secret; otherwise a same-class copy with a clean message.

    The copy keeps the class (Step Functions matches ``errorType`` by class name) and
    the traceback frames, and drops the cause chain, whose messages are exactly where
    an HTTP library puts a URL with ``?api_key=`` in it.
    """
    red = _CURRENT
    if red is None or not red.active:
        return exc
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    if not red.contains(text):
        return exc
    clone: BaseException
    try:
        clone = type(exc).__new__(type(exc))
        BaseException.__init__(clone, red.scrub(str(exc)))
        str(clone)  # a class whose __str__ reads attributes __init__ never set
    except Exception:
        clone = RuntimeError(red.scrub(str(exc)))
    clone.__traceback__ = exc.__traceback__
    clone.__cause__ = None
    clone.__context__ = None
    clone.__suppress_context__ = True
    return clone


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

#: Attributes every LogRecord has. Anything else on a record is a structured extra.
_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__.keys() | {"message", "asctime"}
)


class RedactingLogFilter(logging.Filter):
    """Scrub the current invocation's secrets out of every record a handler emits."""

    def filter(self, record: logging.LogRecord) -> bool:
        red = _CURRENT
        if red is None or not red.active:
            return True
        try:
            if isinstance(record.msg, (dict, list, tuple)):
                redacted = red.redact(record.msg)
                if redacted != record.msg:
                    record.msg = redacted
            else:
                message = record.getMessage()
                clean = red.scrub(message)
                if clean != message:
                    record.msg = clean
                    record.args = None
            for key, value in list(record.__dict__.items()):
                if key in _STANDARD_RECORD_ATTRS:
                    continue
                if isinstance(value, (str, dict, list, tuple)):
                    redacted = red.redact(value)
                    if redacted != value:
                        setattr(record, key, redacted)
            if record.exc_info and record.exc_info[1] is not None:
                exc_type, exc, tb = record.exc_info
                text = "".join(traceback.format_exception(exc_type, exc, tb))
                if red.contains(text):
                    record.exc_info = (exc_type, scrubbed_exception(exc), tb)
                    record.exc_text = red.scrub(text)
            if record.exc_text and red.contains(record.exc_text):
                record.exc_text = red.scrub(record.exc_text)
            if record.stack_info and red.contains(record.stack_info):
                record.stack_info = red.scrub(record.stack_info)
        except Exception:  # pragma: no cover - a filter must never break logging
            # Failing closed: a record we could not inspect is dropped rather than
            # emitted unscrubbed.
            return False
        return True


_FILTER = RedactingLogFilter()


def install_log_filter(*loggers: Any) -> None:
    """Attach the redacting filter to every handler of every logger that exists now.

    On HANDLERS, not loggers: a logger's own filters do not see records propagated
    from its children, and every node logs through ``logging.getLogger(__name__)``.
    Every existing logger is walked, not just root: a node may build its own
    Powertools ``Logger``, whose handler sits on a non-propagating logger of its own.
    Idempotent and cheap, so it is called on every invocation to pick up handlers
    created since the last one. ``loggers`` may be stdlib loggers or Powertools
    ``Logger`` objects — useful for one whose logger was created after the walk.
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


# ---------------------------------------------------------------------------
# stdout / stderr
# ---------------------------------------------------------------------------


class _ScrubbingStream:
    """``sys.stdout``/``sys.stderr`` for one invocation: ``print()`` reaches CloudWatch too.

    Logging handlers keep a reference to the stream they were created with, so this
    catches only direct writes (``print``, ``traceback.print_exc``) — exactly the ones
    the log filter cannot see.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def write(self, text: Any) -> Any:
        if isinstance(text, str):
            text = scrub(text)
        return self._inner.write(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _wrap_std_streams() -> None:
    if not isinstance(sys.stdout, _ScrubbingStream):
        sys.stdout = _ScrubbingStream(sys.stdout)
    if not isinstance(sys.stderr, _ScrubbingStream):
        sys.stderr = _ScrubbingStream(sys.stderr)


def _unwrap_std_streams() -> None:
    # Only undo our own wrapper: something that replaced the stream since (a test's
    # capture fixture) owns it now.
    if isinstance(sys.stdout, _ScrubbingStream):
        sys.stdout = sys.stdout._inner
    if isinstance(sys.stderr, _ScrubbingStream):
        sys.stderr = sys.stderr._inner
