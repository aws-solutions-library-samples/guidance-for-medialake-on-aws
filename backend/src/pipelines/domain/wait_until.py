"""Wait-until timestamps for the ``delay`` node — pure domain logic, no AWS imports.

From ``delay`` 1.2.0 ``until`` may instead be ONE reference to an earlier step's output,
``{{nodes.<alias>.output.<path>}}`` (:func:`parse_until_reference`). The compiler reads
that step's ``output.json`` with an ``aws-sdk:s3:getObject`` state, keeps only the value
at ``<path>`` and waits with ``TimestampPath``. The value is checked when the run gets
there, not at save: a value that is not an RFC 3339 timestamp fails the run
(``States.Runtime``). The path is read verbatim from the step's output (no
snake_case aliases, unlike ``{{…}}`` in a node's config), with ``[n]`` indexes from 0,
and the referenced output must be under the 256 KB Step Functions payload limit.

``delay`` 1.1.0 can wait until a fixed date and time (``mode: until``). It compiles
to a native Step Functions ``Wait`` state with a ``Timestamp`` field, which Step
Functions requires in RFC 3339 form: an uppercase ``T`` between date and time, and
``Z`` or a numeric offset for the zone. A timestamp already past continues at once.

A Standard workflow execution lasts at most one year, so a wait further away than
that can never finish; validation (PIPE_026) refuses it at save, measured from the
save. The pipeline's own ``settings.timeout`` does not cut such a wait short: a wait
until a timestamp is a step with no limit of its own, so it lifts the run deadline
(``infra.sfn_generator.execution_timeout_seconds``).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

__all__ = [
    "MAX_WAIT",
    "WAIT_MODE_UNTIL",
    "UntilReference",
    "parse_until_reference",
    "parse_wait_timestamp",
    "wait_until_problem",
]

WAIT_MODE_UNTIL = "until"
#: Step Functions Standard workflows run for at most one year.
MAX_WAIT = timedelta(days=365)

_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")


def parse_wait_timestamp(value: object) -> datetime:
    """The aware datetime ``value`` names. Raises ``ValueError`` when it is not RFC 3339."""
    text = str(value or "").strip()
    if not _RFC3339.fullmatch(text):
        raise ValueError(
            f"'{text}' is not a date and time in RFC 3339 form, such as 2027-01-15T09:00:00Z"
        )
    # fromisoformat takes at most microseconds; Step Functions accepts nanoseconds.
    trimmed = re.sub(r"(\.\d{6})\d+", r"\1", text).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(trimmed)
    except ValueError as exc:
        raise ValueError(f"'{text}' is not a real date and time") from exc


def wait_until_problem(value: object, now: datetime | None = None) -> str | None:
    """Why ``value`` cannot be a fixed wait-until timestamp, or ``None`` when it can."""
    try:
        moment = parse_wait_timestamp(value)
    except ValueError as exc:
        return str(exc)
    now = now or datetime.now(UTC)
    if moment - now > MAX_WAIT:
        return (
            f"{value} is more than a year away; a run lasts at most one year, so it "
            "would never get there"
        )
    return None


_REFERENCE = re.compile(
    r"^\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+|\[[0-9]+\])*)\s*\}\}$"
)


class UntilReference(tuple):
    """``(alias, path)`` of a wait-until reference."""

    __slots__ = ()

    def __new__(cls, alias: str, path: str) -> UntilReference:
        return super().__new__(cls, (alias, path))

    @property
    def alias(self) -> str:
        return self[0]

    @property
    def path(self) -> str:
        return self[1]

    def json_path(self, root: str) -> str:
        """``<root>.data.<path>`` — the value inside the step's ``output.json``."""
        return f"{root}.data.{self.path}"


def parse_until_reference(value: object) -> UntilReference | None:
    """The reference ``value`` is, or ``None`` when it is not one reference.

    Only a whole-value reference with non-negative indexes: a JSONPath in the compiled
    state cannot count from the end, and a default (``??``) has nothing to fall back to
    once the run is waiting.
    """
    match = _REFERENCE.fullmatch(str(value or "").strip())
    return UntilReference(match.group(1), match.group(2)) if match else None
