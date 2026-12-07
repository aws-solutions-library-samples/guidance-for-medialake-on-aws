"""The per-run redactor.

Keeps the values a run resolves — user/machine/gateway/external-client tokens,
server API keys, client secrets — out of everything the run writes. The runtime
and the API register each such value; then:

* **log lines, error strings and event payloads are scrubbed** — :meth:`scrub`
  for a string, :meth:`redact` for a nested structure;
* **presigned-URL signatures are stripped** — :meth:`strip_presigned_signature`
  removes ``X-Amz-Signature`` and the other sensitive SigV4 query parameters,
  keeping the object key so a log reader still sees what was signed;
* **a run-store write that still carries a registered value is refused and
  counted** — :meth:`assert_safe_to_store` raises :class:`RunContentWriteRefused`
  and increments ``RunContentWriteRefused`` through the injected metrics port,
  never scrubbing-then-writing.

Pure domain logic: the metrics port is injected, there is no boto3, and the
process-wide log-filter / stdout hijack of the pipelines model lives in the
infra adapter, not here. Modelled on
``layers/node-middleware-python/python/medialake_node_core/redaction.py``.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

import contextlib
import json
import re
import urllib.parse
from typing import Any, Protocol

from .metrics import RUN_CONTENT_WRITE_REFUSED

__all__ = [
    "MIN_SECRET_LENGTH",
    "MetricsPort",
    "RunContentWriteRefused",
    "RunRedactor",
    "SecretTooShortError",
]

#: Shortest value accepted as a secret. A two-letter "key" would be scrubbed out
#: of every word it occurs in, and no real token is that short. Matches the
#: pipelines model's ``redaction.MIN_SECRET_LENGTH``.
MIN_SECRET_LENGTH = 6

#: The SigV4 query parameters a presigned URL carries that must never be logged
#: or stored: the signature itself, the credential scope, and a session token.
_SENSITIVE_PRESIGN_PARAMS = ("X-Amz-Signature", "X-Amz-Security-Token", "X-Amz-Credential")

#: Matches ``X-Amz-Signature=<hex/opaque>`` (and the other sensitive params) in a
#: raw string that is not a parseable URL — a presigned URL embedded in a log
#: line. Value is any run of URL-safe, non-delimiter characters.
_SIGNATURE_IN_TEXT = re.compile(
    r"(" + "|".join(re.escape(p) for p in _SENSITIVE_PRESIGN_PARAMS) + r")=([^&\s\"'<>]+)"
)


class MetricsPort(Protocol):
    """The one metric the redactor emits: a refused run-store write."""

    def increment(self, name: str, *, dimensions: dict[str, str] | None = None) -> None: ...


class SecretTooShortError(ValueError):
    """A credential too short to be scrubbed safely — refused, not half-hidden."""


class RunContentWriteRefused(Exception):
    """A run-store write still carried a registered credential; the write is refused.

    The value is NEVER scrubbed and written. The message names the write
    location, never the data.
    """


def _replacement(label: str) -> str:
    return f"[REDACTED:{label}]"


def _string_leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for v in value.values() for leaf in _string_leaves(v)]
    if isinstance(value, list):
        return [leaf for v in value for leaf in _string_leaves(v)]
    return []


class RunRedactor:
    """The values one run holds, and how to keep them out of what the run writes.

    Args:
        metrics: the port the redactor increments on a refused write.
        component: the ``Component`` dimension on ``RunContentWriteRefused`` —
            ``"runtime"`` or ``"api"``.
    """

    def __init__(self, *, metrics: MetricsPort, component: str) -> None:
        self._metrics = metrics
        self._component = component
        self._forms: dict[str, str] = {}
        self._ordered: list[tuple[str, str]] = []
        self._byte_forms: list[bytes] = []

    def __len__(self) -> int:
        return len(self._forms)

    @property
    def active(self) -> bool:
        return bool(self._forms)

    def register(self, value: str, *, label: str) -> None:
        """Record ``value`` (and its derived forms) as a secret labelled ``label``.

        Each secret is scrubbed in its raw, JSON-escaped and URL-encoded forms, so
        a credential appears redacted whether it lands in a log line, inside a
        serialised document, or in a query string. A JSON secret contributes each
        of its string leaves.
        """
        if not isinstance(value, str):
            raise TypeError("a secret must be a string")
        candidates = [value]
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            with contextlib.suppress(ValueError):
                candidates.extend(_string_leaves(json.loads(stripped)))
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
        for form, replacement in forms.items():
            self._forms.setdefault(form, replacement)
        # Longest first, so a secret that contains another is replaced whole.
        self._ordered = sorted(self._forms.items(), key=lambda kv: len(kv[0]), reverse=True)
        self._byte_forms = [f.encode("utf-8") for f, _ in self._ordered]

    def contains(self, data: str | bytes) -> bool:
        """True if ``data`` still carries any registered value (in any form)."""
        if not self._forms or not data:
            return False
        if isinstance(data, bytes):
            return any(form in data for form in self._byte_forms)
        return any(form in data for form, _ in self._ordered)

    def scrub(self, text: str) -> str:
        """``text`` with every registered value AND every presigned signature gone."""
        if not isinstance(text, str) or not text:
            return text
        for form, replacement in self._ordered:
            if form in text:
                text = text.replace(form, replacement)
        # Signatures are stripped even when nothing is registered: a presigned
        # URL is sensitive whether or not the run resolved a named credential.
        return self.strip_presigned_signature(text)

    def redact(self, value: Any) -> Any:
        """A copy of ``value`` with every registered value scrubbed out of every string."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, dict):
            return {self.redact(k): self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.redact(v) for v in value)
        return value

    def strip_presigned_signature(self, text: str) -> str:
        """Replace the sensitive SigV4 query-parameter values in ``text``.

        Keeps the parameter name and the rest of the URL so a log reader still
        sees which object was signed; only the signature, credential scope and
        session token values are removed.
        """
        if not isinstance(text, str) or not text:
            return text
        return _SIGNATURE_IN_TEXT.sub(r"\1=[REDACTED:presigned]", text)

    def assert_safe_to_store(self, data: str | bytes, *, where: str) -> None:
        """Refuse and count a run-store write that still carries a registered value.

        The write is refused (``RunContentWriteRefused``), never scrubbed
        and written. ``where`` is a run-store key, never the data.
        """
        if self.contains(data):
            self._metrics.increment(
                RUN_CONTENT_WRITE_REFUSED, dimensions={"Component": self._component}
            )
            raise RunContentWriteRefused(
                f"refusing to write to {where}: the content still carries a registered "
                "credential; the write is refused, not scrubbed"
            )
