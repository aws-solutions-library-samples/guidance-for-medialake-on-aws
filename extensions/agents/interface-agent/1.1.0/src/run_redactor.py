"""The runtime side of the per-run redactor.

Every token, secret and credential the run handles is registered here: the
user or machine token sent to C2, the gateway token, and any resolved server
credential. Registered values are scrubbed from log lines, error text and
ingest events; presigned-URL signatures are stripped; and a run-store body that
still carries a registered value is refused and counted
(``RunContentWriteRefused{Component=runtime}``), never scrubbed and written.

The same model as the API's ``domain/redactor.py``, kept separate because the
runtime container does not ship the agents domain.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from collections.abc import Callable

#: Shorter values are not registered: scrubbing them would mangle ordinary text.
MIN_SECRET_LENGTH = 6
MASK = "[REDACTED]"
REFUSED_METRIC = "RunContentWriteRefused"

_SIGNATURE_PARAMS = re.compile(
    r"([?&](?:X-Amz-Signature|X-Amz-Security-Token|X-Amz-Credential|Signature)=)[^&#\s\"']*",
    re.IGNORECASE,
)


def _no_count(name: str, dimensions: dict[str, str]) -> None:  # noqa: ARG001 — the port's shape
    return None


class RunContentWriteRefused(Exception):
    """A run-store write still carried a registered value."""


class RunRedactor:
    """Holds one run's registered values and applies them."""

    def __init__(self, *, count: Callable[[str, dict[str, str]], None] | None = None) -> None:
        self._values: set[str] = set()
        self._count = count or _no_count

    def register(self, value: str | None) -> None:
        if not value or len(value) < MIN_SECRET_LENGTH:
            return
        self._values.add(value)
        # The forms a value takes once it is JSON-encoded or URL-encoded.
        self._values.add(json.dumps(value)[1:-1])
        self._values.add(urllib.parse.quote(value, safe=""))

    def _sorted(self) -> list[str]:
        return sorted((v for v in self._values if v), key=len, reverse=True)

    def contains(self, text: str) -> bool:
        return any(value in text for value in self._sorted())

    def scrub(self, text: str) -> str:
        """Mask every registered value and strip presigned-URL signatures."""
        for value in self._sorted():
            text = text.replace(value, MASK)
        return _SIGNATURE_PARAMS.sub(r"\1" + MASK, text)

    def scrub_json(self, value):
        """Scrub every string inside a JSON-shaped value; keys are kept."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, dict):
            return {k: self.scrub_json(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.scrub_json(v) for v in value]
        return value

    def assert_safe_to_store(self, body: bytes | str) -> None:
        """Refuse a run-store body that carries a registered value, and count it."""
        text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
        if self.contains(text):
            self._count(REFUSED_METRIC, {"Component": "runtime"})
            raise RunContentWriteRefused("a run-store write still carries a registered value")

    def logging_filter(self) -> logging.Filter:
        """A filter that scrubs every record's rendered message and args."""
        redactor = self

        class _Scrub(logging.Filter):
            def filter(self, record: logging.LogRecord) -> bool:
                record.msg = redactor.scrub(record.getMessage())
                record.args = ()
                return True

        return _Scrub()
