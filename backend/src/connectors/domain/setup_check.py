"""What a ``setup`` type's worker answers to the bounded ``check_setup`` action.

The worker answers, within 25 seconds and read-only::

    {"ok": bool, "checks": [{"name", "status": "pass" | "warn" | "fail", "code", "message"}]}

one row per check (sign-in, read, events). A connector passes when no check is ``fail``;
a ``warn`` (for example "no event has arrived yet") never blocks it. The platform reads
the answer here and refuses any other shape, so a worker that answers something else
fails the check visibly instead of passing by accident.

Pure: no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CHECK_STATUSES",
    "FAIL",
    "PASS",
    "WARN",
    "SetupCheck",
    "SetupCheckInvalid",
    "SetupCheckResult",
    "parse_setup_check",
]

PASS = "pass"
WARN = "warn"
FAIL = "fail"
CHECK_STATUSES = (PASS, WARN, FAIL)

MAX_CHECKS = 16
_MAX_MESSAGE_CHARS = 500
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
#: A machine code; empty for a check that has nothing to add (a pass).
_CODE = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]{0,63})?$")
_ANSWER_KEYS = frozenset({"ok", "checks"})
_CHECK_KEYS = frozenset({"name", "status", "code", "message"})


class SetupCheckInvalid(ValueError):
    """A ``check_setup`` answer in a shape the platform refuses."""


@dataclass(frozen=True)
class SetupCheck:
    name: str
    status: str
    code: str
    message: str

    def as_wire(self) -> dict[str, str]:
        return {
            "name": self.name,
            "status": self.status,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class SetupCheckResult:
    """A parsed answer."""

    checks: tuple[SetupCheck, ...]

    @property
    def passed(self) -> bool:
        """No check is ``fail``."""
        return not self.failures

    @property
    def failures(self) -> tuple[SetupCheck, ...]:
        return tuple(c for c in self.checks if c.status == FAIL)

    @property
    def warnings(self) -> tuple[SetupCheck, ...]:
        return tuple(c for c in self.checks if c.status == WARN)

    def as_wire(self) -> dict[str, Any]:
        return {"ok": self.passed, "checks": [c.as_wire() for c in self.checks]}


def _text(value: Any, where: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise SetupCheckInvalid(f"{where} must be a short name of letters, digits and _ . -")
    return value


def parse_setup_check(payload: Any) -> SetupCheckResult:
    """The worker's answer, validated, or :class:`SetupCheckInvalid`.

    ``ok`` must agree with the checks (true exactly when none is ``fail``): an answer
    that contradicts itself is a worker bug, and passing a connector on it would hide it.
    """
    if not isinstance(payload, Mapping):
        raise SetupCheckInvalid("the answer must be an object")
    if set(payload) != _ANSWER_KEYS:
        raise SetupCheckInvalid("the answer must have exactly the keys ok and checks")
    ok = payload["ok"]
    if not isinstance(ok, bool):
        raise SetupCheckInvalid("ok must be true or false")
    rows = payload["checks"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CHECKS:
        raise SetupCheckInvalid(f"checks must be a list of 1 to {MAX_CHECKS} rows")
    checks: list[SetupCheck] = []
    for index, row in enumerate(rows):
        where = f"checks[{index}]"
        if not isinstance(row, Mapping) or set(row) != _CHECK_KEYS:
            raise SetupCheckInvalid(f"{where} must have exactly the keys {sorted(_CHECK_KEYS)}")
        status = row["status"]
        if status not in CHECK_STATUSES:
            raise SetupCheckInvalid(f"{where}.status must be one of {list(CHECK_STATUSES)}")
        message = row["message"]
        if not isinstance(message, str):
            raise SetupCheckInvalid(f"{where}.message must be a string")
        name = _text(row["name"], f"{where}.name", _NAME)
        if any(c.name == name for c in checks):
            raise SetupCheckInvalid(f"{where}.name {name!r} is listed twice")
        checks.append(
            SetupCheck(
                name=name,
                status=status,
                code=_text(row["code"], f"{where}.code", _CODE),
                message=message[:_MAX_MESSAGE_CHARS],
            )
        )
    result = SetupCheckResult(checks=tuple(checks))
    if ok is not result.passed:
        raise SetupCheckInvalid("ok contradicts the checks: it is true exactly when none fails")
    return result
