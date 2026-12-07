"""Which declared integration checks a connector create or update must run.

Pure: no I/O. A connector type declares checks on its integration references
(``integration_checks`` in its template, :class:`domain.declaration.IntegrationCheck`).
:func:`due_checks` says, for one create or update, which are refused outright by the
rules this service can decide itself (a required value missing, the same integration
as one it must differ from) and which need the integrations service's connection test,
with the expectation to send it.

A check is due only when its value changed or it just became required. An update that
leaves the setting alone runs nothing, so a remote outage never blocks an unrelated
edit; the edit form sends every mutable setting on every save, so "named in the patch"
would not be enough.

A parameter with one check tests a set value even while the check is not required, so
a bad integration is caught when it is chosen. A parameter with several checks (one
per purpose: a TAMS write integration checked for ``write`` and for ``webhook``) runs
each only while its own ``required_when`` holds, because the purposes ask for
different scopes: a webhook-only integration (read and write) must not be refused by
the cut-writeback check (read, write and delete) its connector does not use.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .declaration import ConnectorDeclaration, IntegrationCheck

__all__ = ["DueCheck", "due_checks"]

MISSING = "MISSING"
SAME_INTEGRATION = "SAME_INTEGRATION"


@dataclass(frozen=True)
class DueCheck:
    """One check to apply: a refusal already decided, or a connection test to run."""

    check: IntegrationCheck
    #: The integration id to test (``None`` with a ``MISSING`` refusal).
    integration_id: str | None
    #: ``MISSING`` or ``SAME_INTEGRATION`` when refused without a test, else ``None``.
    refusal: str | None = None
    #: The ``expect`` body for ``POST /integrations/{id}/test``, when a test is due.
    expect: dict[str, Any] | None = None

    @property
    def field(self) -> str:
        return self.check.parameter

    @property
    def error_code(self) -> str:
        return self.check.error_code


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _holds(condition: tuple[str, Any] | None, config: Mapping[str, Any] | None) -> bool:
    """Whether ``required_when`` holds in ``config``: strict equality, as ``visible_when``
    (``True`` does not equal ``1``)."""
    if condition is None:
        return True
    if config is None:
        return False
    field, equals = condition
    value = config.get(field)
    return type(value) is type(equals) and value == equals


def due_checks(
    declaration: ConnectorDeclaration,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
) -> list[DueCheck]:
    """The checks a change from ``before`` (``None`` on create) to ``after`` must apply,
    in declaration order."""
    due: list[DueCheck] = []
    per_parameter: dict[str, int] = {}
    for check in declaration.integration_checks:
        per_parameter[check.parameter] = per_parameter.get(check.parameter, 0) + 1
    for check in declaration.integration_checks:
        value = _text(after.get(check.parameter))
        required = _holds(check.required_when, after)
        if per_parameter[check.parameter] > 1 and not required:
            continue
        newly_required = required and (before is None or not _holds(check.required_when, before))
        changed = before is None or _text(before.get(check.parameter)) != value
        if value is None:
            if required and (newly_required or changed):
                due.append(DueCheck(check=check, integration_id=None, refusal=MISSING))
            continue
        if not (changed or newly_required):
            continue
        if check.distinct_from and _text(after.get(check.distinct_from)) == value:
            due.append(DueCheck(check=check, integration_id=value, refusal=SAME_INTEGRATION))
            continue
        expect: dict[str, Any] = {"purpose": check.purpose}
        if check.same_endpoint_as:
            other = _text(after.get(check.same_endpoint_as))
            if other:
                expect["sameEndpointAs"] = other
        due.append(DueCheck(check=check, integration_id=value, expect=expect))
    return due
