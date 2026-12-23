"""Edge metadata against its contract — pure domain logic.

A relationship contract declares the fields its edges carry (``depictionScope``,
``startDate``, ``note`` …), and until now nothing compared an edge with that declaration:
``depictionScope: "other"`` was stored as readily as ``interior``, and the map legend and
timeline that colour by the field then showed a category nobody declared. The contract's
field summary rides its ``RELTYPE#`` row (``RelationshipType.edge_fields``), so the check
costs no read.

What is checked on every link write (single create, inline-on-create, batch, the asset
route, the OMC import and the depiction derivation all end in :func:`validate_edge_metadata`):

* **keys** — every key the edge carries is either a field the relationship type declares
  or one of the :data:`PLATFORM_EDGE_KEYS`. Anything else is refused and named: a writer
  that sends ``rol`` for ``role`` used to get a 201 and an empty Role cell, because the
  typo was stored beside the declared fields and nothing read it. The message lists what
  the type accepts. There is no warning mode and no grace list: a key a shipped writer
  sends is DECLARED on the type it is sent on;
* per DECLARED field present on the edge, its value: a closed vocabulary (``enum``, or
  any field with ``allowed_values``) holds one of the declared values; ``boolean`` is a
  boolean; ``number`` / ``integer`` is a number (an integer for ``integer``), never a
  boolean; ``date`` / ``datetime`` is an ISO-8601 calendar date at any precision
  (``2009``, ``2009-04``, ``2009-04-17``), optionally with a time.

What is deliberately NOT checked:

* **requiredness** — no contract declares a required edge field, and a writer that
  predates one could not satisfy it (``depictionScope`` stays optional by design);
* free-text, timecode, range, reference and structured types — their wire shapes vary by
  producer, and a type check here would refuse legitimate values.

A contract whose row carries no summary (``edge_fields is None``) is UNKNOWN and is not
checked at all, keys included: a projection miss must not refuse a link.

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


#: The keys legal on a link of EVERY relationship type, beside the fields the type declares.
#:
#: Only keys the platform's own code reads, derives an id from or stamps for every link
#: belong here, because no type can be expected to declare what the platform itself needs:
#:
#: * the calendar anchors (``startDate`` / ``endDate``) and the media-position anchors
#:   (``startTime`` / ``endTime``), which a link's id is derived from
#:   (``relationship_identity``) and the graph and the entity page read;
#: * ``parts`` (sub-ranges inside the position range) and ``guestStartTime`` (where the
#:   guest's first turn starts), which the read plane lifts off any link into its
#:   ``startTime`` / ``endTime`` / ``parts`` / ``guestStartTime`` cue (``edge_time``,
#:   ``get_entity``);
#: * the open-identity keys (``positionIdentity``, ``sourceAssetId``, ``hourAssetId``),
#:   which key a link written while its window is still running;
#: * ``live``, which ``RelationshipUpdated`` carries for an open link still running;
#: * ``confidence``, which ``RelationshipCreated`` / ``RelationshipUpdated`` carry onto the
#:   graph edge for every link;
#: * ``evidenceModality``, how the link was evidenced (voice, text, image, face). It
#:   describes the link rather than any one type, and four types already shared it.
#:
#: Each key has ONE spelling; there is no snake_case twin to accept. A key a single writer
#: sends is not platform: it is declared on the type it is sent on.
#:
#: The keys are string LITERALS on purpose: the node test suites cannot import the backend,
#: so they read this one assignment with ``ast`` to check every shipped writer against the
#: same set. A test pins the identity keys here to ``relationship_identity``'s constants.
PLATFORM_EDGE_KEYS: frozenset[str] = frozenset(
    {
        "startDate",
        "endDate",
        "startTime",
        "endTime",
        "parts",
        "guestStartTime",
        "positionIdentity",
        "sourceAssetId",
        "hourAssetId",
        "live",
        "confidence",
        "evidenceModality",
    }
)


class InvalidEdgeMetadataError(UnprocessableEntityError):
    """An edge key or value its contract does not accept (``ENT_EDGE_METADATA_INVALID``).

    Its own code rather than SCHEMA-023: "this link is not allowed" and "this link is
    allowed, but one of its keys or values is not" have different remedies — fix the
    endpoints, or fix the metadata.

    ``field_name`` is the offending key (the first one, when several are unknown);
    ``accepted`` says what it takes: a value description, or the list of keys the type
    accepts when the key itself is the problem.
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


def accepted_edge_keys(rel_type: RelationshipType) -> list[str]:
    """Every key a link of ``rel_type`` may carry: its declared fields, then the platform's."""
    declared = [summary.name for summary in rel_type.edge_fields or ()]
    return declared + sorted(PLATFORM_EDGE_KEYS - set(declared))


def validate_edge_metadata(rel_type: RelationshipType, metadata: dict | None) -> None:
    """Refuse an edge carrying a key the type does not declare, or an invalid declared value.

    Called AFTER the pair stamp (``apply_pair_edge_values``), so a stamped value is checked
    like any other — a pair stamping a value outside its field's vocabulary is a contract
    defect, and refusing the link surfaces it. Blank values (``None``, ``""``) are absent
    for the value check, but a blank value under an unknown key is still an unknown key.

    Raises:
        InvalidEdgeMetadataError: ``ENT_EDGE_METADATA_INVALID``, naming the unknown key(s)
            and what the type accepts, or the field and what it accepts.
    """
    if rel_type.edge_fields is None or not isinstance(metadata, dict):
        return
    declared = {summary.name for summary in rel_type.edge_fields}
    unknown = sorted(str(key) for key in metadata if key not in declared | PLATFORM_EDGE_KEYS)
    if unknown:
        accepted = ", ".join(accepted_edge_keys(rel_type))
        named = ", ".join(repr(key) for key in unknown)
        raise InvalidEdgeMetadataError(
            f"{named} {'is' if len(unknown) == 1 else 'are'} not "
            f"{'a field' if len(unknown) == 1 else 'fields'} of relationship '{rel_type.id}'; "
            f"it accepts: {accepted}",
            field_name=unknown[0],
            accepted=accepted,
        )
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
