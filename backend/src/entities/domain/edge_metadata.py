"""Edge metadata against its contract — pure domain logic.

A relationship contract declares the fields its edges carry (``depictionScope``,
``startDate``, ``note`` …), and until now nothing compared an edge with that declaration:
``depictionScope: "other"`` was stored as readily as ``interior``, and the map legend and
timeline that colour by the field then showed a category nobody declared. The contract's
field summary rides its ``RELTYPE#`` row (``RelationshipType.edge_fields``), so the check
costs no read.

What is checked, per DECLARED field present on the edge:

* a closed vocabulary (``enum``, or any field with ``allowed_values``) — the value is one
  of the declared values;
* ``boolean`` — a boolean; ``number`` / ``integer`` — a number (an integer for
  ``integer``), never a boolean;
* ``date`` — an ISO-8601 calendar date at any precision (``2009``, ``2009-04``,
  ``2009-04-17``), optionally with a time; ``datetime`` — the same.

What is deliberately NOT checked:

* **undeclared keys** — pipelines write anchors no contract lists (``startTime``,
  ``confidence``, ``evidenceRef``), and refusing them would break every producer that
  predates a contract's field list;
* **requiredness** — no contract declares a required edge field, and a writer that
  predates one could not satisfy it (``depictionScope`` stays optional by design);
* free-text, timecode, range, reference and structured types — their wire shapes vary by
  producer, and a type check here would refuse legitimate values.

A contract whose row carries no summary (``edge_fields is None``) is UNKNOWN and is not
checked: a projection miss must not refuse a link.

"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from domain.field_summary import FieldSummary
from domain.relationship_types import RelationshipType

from shared_utilities.exceptions import UnprocessableEntityError

#: An ISO-8601 calendar date at reduced precision, then an optional time part.
_ISO_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?(?:[T ](.+))?$")

_NUMBER_TYPES = frozenset({"number", "integer", "float", "decimal"})
_DATE_TYPES = frozenset({"date", "datetime", "dateTime"})


class InvalidEdgeMetadataError(UnprocessableEntityError):
    """An edge value its contract does not accept (``ENT_EDGE_METADATA_INVALID``).

    Its own code rather than SCHEMA-023: "this link is not allowed" and "this link is
    allowed, but one of its values is not" have different remedies — fix the endpoints, or
    fix the value.
    """

    def __init__(self, message: str, *, field_name: str, accepted: str) -> None:
        super().__init__(message)
        self.error_code = "ENT_EDGE_METADATA_INVALID"
        self.field_name = field_name
        self.accepted = accepted


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def _is_integral(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return value.is_integer()
    if isinstance(value, Decimal):
        return value == value.to_integral_value()
    return False


def is_iso_date(value: Any) -> bool:
    """Whether ``value`` is an ISO-8601 calendar date at any precision (time optional)."""
    if not isinstance(value, str):
        return False
    match = _ISO_DATE.match(value.strip())
    if match is None:
        return False
    year, month, day, time_part = match.groups()
    try:
        date(int(year), int(month or 1), int(day or 1))
    except ValueError:
        return False
    if time_part is None:
        return True
    if month is None or day is None:
        return False  # a time needs a full date to hang off
    try:
        datetime.fromisoformat(value.strip().replace(" ", "T").replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _refusal(summary: FieldSummary, value: Any) -> str | None:
    """What ``summary`` accepts, when ``value`` is not it; ``None`` when it is."""
    if summary.allowed_values:
        if isinstance(value, str) and value in summary.allowed_values:
            return None
        return "one of " + ", ".join(summary.allowed_values)
    field_type = summary.type
    if field_type == "boolean":
        return None if isinstance(value, bool) else "true or false"
    if field_type in _NUMBER_TYPES:
        if not _is_number(value):
            return "a number"
        if field_type == "integer" and not _is_integral(value):
            return "a whole number"
        return None
    if field_type in _DATE_TYPES:
        return None if is_iso_date(value) else "an ISO-8601 date such as 2009 or 2009-04-17"
    return None


def validate_edge_metadata(rel_type: RelationshipType, metadata: dict | None) -> None:
    """Refuse an edge whose declared fields hold values the contract does not accept.

    Called AFTER the pair stamp (``apply_pair_edge_values``), so a stamped value is checked
    like any other — a pair stamping a value outside its field's vocabulary is a contract
    defect, and refusing the link surfaces it. Blank values (``None``, ``""``) are absent.

    Raises:
        InvalidEdgeMetadataError: ``ENT_EDGE_METADATA_INVALID``, naming the field and what
            it accepts.
    """
    if rel_type.edge_fields is None or not isinstance(metadata, dict):
        return
    for summary in rel_type.edge_fields:
        value = metadata.get(summary.name)
        if value is None or value == "":
            continue
        accepted = _refusal(summary, value)
        if accepted is not None:
            raise InvalidEdgeMetadataError(
                f"{summary.name} on relationship '{rel_type.id}' must be {accepted}, not {value!r}",
                field_name=summary.name,
                accepted=accepted,
            )
