"""Relationship identity — what makes two link writes "the same link".

A typed link is identified by ``(tenant, relationship_type, source, target)`` plus
its **time anchor** (``start_date`` / ``end_date``), and its ``relationship_id`` is
derived from exactly that tuple. Writing the same link twice therefore addresses
the same row, and the repository's conditional put turns the second write into a
no-op instead of a second row.

Why derived and not minted
--------------------------
Ids used to be ``rel-{uuid}`` per POST with no uniqueness check anywhere, so every
replay — a pipeline redrive, two concurrent per-interview materialisations, a user
clicking Link twice — added another row and bumped both endpoints' counters again.
Callers were expected to read before writing, which cannot close the race between
two concurrent writers and was also done against the wrong entity in
``materialize-entity-graph`` for asset-sourced edges. On one real programme that
left 11 ``has-participant`` rows from the asset to each host.

The graph projection already treated a link as one edge per
``(source, label, target)``, so the rows and the graph disagreed about how many
links existed, and deleting any row but the newest left the graph unchanged.
Deriving the id makes "one link" mean the same thing in both stores.

Why the time anchors are part of identity
-----------------------------------------
Two kinds of anchor make two links between one pair legitimately different facts:

- a CALENDAR anchor (``start_date`` / ``end_date``), the only edge properties the
  graph read contract exposes — two stints at one organisation are two
  ``affiliated-with`` links;
- a MEDIA-POSITION anchor (``startTime`` / ``endTime``), where in the asset the
  link applies — a person appearing in two interviews of one programme, written
  as one asset edge per interview window, is two positioned facts, and the entity
  page cues its player to the earliest of them. Leaving position out of identity
  would collapse those into whichever window happened to be written first.

Every other metadata key (confidence, notes, speaker handles) is description of
the link, not identity, so a replay carrying different values is still the same
link. A replay of the same window carries the same position, so a pipeline
redrive converges rather than doubling.

Open position identity (opt-in)
-------------------------------
A link written while its window is still running (a live interview's participant
links, pipeline-state spec) does not know its ``endTime`` yet, so the
closed identity above would mint a new id every time the end moved. A link whose
metadata carries ``positionIdentity: "open"`` is therefore keyed on ``startTime``
plus two required fields, ``sourceAssetId`` (the live source) and ``hourAssetId``,
because several sources or channels can carry different interviews that start at
the same instant. Its ``endTime`` and ``live`` are description, updated in place.
The open material carries its own marker, so an open and a closed link of one pair
can never hash to the same id. A link without ``positionIdentity`` keeps the
closed identity exactly, so no existing id changes.

Pure — no AWS imports.

"""

from __future__ import annotations

import hashlib
from decimal import Decimal

#: Same key ladder as the graph read contract and ``_time_anchor_from_metadata``.
_START_KEYS = ("start_date", "startDate")
_END_KEYS = ("end_date", "endDate")

#: Media-position anchors: WHERE in the asset the link applies. Same ladder as
#: ``get_entity._EDGE_START_KEYS`` / the frontend's ``relationshipStartSeconds``.
_POSITION_START_KEYS = ("startTime", "start_time")
_POSITION_END_KEYS = ("endTime", "end_time")

#: Field separator for the hashed material. A control character no id, type slug
#: or ISO date can contain, so ``("a#b", "c")`` and ``("a", "b#c")`` never collide.
_SEP = "\x1f"

#: The metadata key and value that opt a link into the open position identity.
POSITION_IDENTITY_KEY = "positionIdentity"
OPEN_POSITION_IDENTITY = "open"

#: Identity fields of an open link besides the endpoints and type. ``startTime`` is
#: read through the position ladder (``start_time`` also counts).
OPEN_IDENTITY_SOURCE_KEY = "sourceAssetId"
OPEN_IDENTITY_HOUR_KEY = "hourAssetId"

#: Marker that starts the open material, so it never equals closed material.
_OPEN_MARKER = "position:open"


def is_open_identity(metadata: dict | None) -> bool:
    """True when the link opts into the open position identity."""
    return (
        isinstance(metadata, dict) and metadata.get(POSITION_IDENTITY_KEY) == OPEN_POSITION_IDENTITY
    )


def _identity_string(metadata: dict, key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def open_identity_missing(metadata: dict | None) -> list[str]:
    """The identity fields an open-identity link lacks, empty when it is complete.

    Empty for a link that does not opt in. An unknown ``positionIdentity`` value is
    reported too, because a typo would otherwise silently fall back to the closed
    identity and mint a new id each time the end moves.
    """
    if not isinstance(metadata, dict) or POSITION_IDENTITY_KEY not in metadata:
        return []
    if metadata.get(POSITION_IDENTITY_KEY) != OPEN_POSITION_IDENTITY:
        return [POSITION_IDENTITY_KEY]
    missing: list[str] = []
    if position_anchor(metadata)[0] is None:
        missing.append("startTime")
    for key in (OPEN_IDENTITY_SOURCE_KEY, OPEN_IDENTITY_HOUR_KEY):
        if _identity_string(metadata, key) is None:
            missing.append(key)
    return missing


def time_anchor(metadata: dict | None) -> tuple[str | None, str | None]:
    """The link's ``(start_date, end_date)`` from its metadata, trimmed, else None.

    Only non-empty strings count, matching what the graph projection writes.
    """
    if not isinstance(metadata, dict):
        return None, None

    def _first(keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    return _first(_START_KEYS), _first(_END_KEYS)


def position_anchor(metadata: dict | None) -> tuple[str | None, str | None]:
    """The link's media ``(startTime, endTime)`` as canonical strings, else None.

    Producers write a timecode string or a number (DynamoDB hands numbers back as
    ``Decimal``), so non-strings are rendered with ``str`` after normalising
    ``Decimal`` — the same link replayed with ``12.5`` or ``Decimal("12.5")`` must
    derive the same id.
    """
    if not isinstance(metadata, dict):
        return None, None

    def _first(keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = metadata.get(key)
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, str):
                if value.strip():
                    return value.strip()
                continue
            if isinstance(value, int | float | Decimal):
                return format(Decimal(str(value)).normalize(), "f")
        return None

    return _first(_POSITION_START_KEYS), _first(_POSITION_END_KEYS)


def relationship_id_for(
    *,
    tenant_id: str,
    relationship_type: str,
    source_id: str,
    target_id: str,
    metadata: dict | None = None,
) -> str:
    """Deterministic ``rel-…`` id for a link, from its identity tuple.

    The tenant is included even though rows are already tenant-partitioned, so the
    same pair of ids in two tenants never shares a graph edge id.

    An open-identity link (``positionIdentity: "open"``) is keyed on ``startTime``,
    ``sourceAssetId`` and ``hourAssetId`` instead of the anchors; a missing field
    raises ``ValueError`` (the routes refuse it with 400 before reaching here).
    """
    for name, value in (
        ("tenant_id", tenant_id),
        ("relationship_type", relationship_type),
        ("source_id", source_id),
        ("target_id", target_id),
    ):
        if not value:
            raise ValueError(f"relationship identity needs {name}")
    if is_open_identity(metadata):
        missing = open_identity_missing(metadata)
        if missing:
            raise ValueError(f"open relationship identity needs {', '.join(missing)}")
        meta = metadata if isinstance(metadata, dict) else {}
        open_material = _SEP.join(
            [
                _OPEN_MARKER,
                tenant_id,
                relationship_type,
                source_id,
                target_id,
                position_anchor(meta)[0] or "",
                _identity_string(meta, OPEN_IDENTITY_SOURCE_KEY) or "",
                _identity_string(meta, OPEN_IDENTITY_HOUR_KEY) or "",
            ]
        )
        return "rel-" + hashlib.sha256(open_material.encode("utf-8")).hexdigest()[:32]
    start, end = time_anchor(metadata)
    pos_start, pos_end = position_anchor(metadata)
    material = _SEP.join(
        [
            tenant_id,
            relationship_type,
            source_id,
            target_id,
            start or "",
            end or "",
            pos_start or "",
            pos_end or "",
        ]
    )
    return "rel-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
