"""Producer-owned relationship sets.

A producer that DERIVES an asset's edges from a document — an edit decision list naming a
cut's sources — has to be able to say "these, and only these": a re-cut drops clips, and an
edge nobody can retire is a lie the graph keeps telling. One edge at a time cannot say it
(deleting is ``assets:delete``, which a pipeline must not hold), so the set is the unit:

* ``PUT /assets/{id}/relationship-sets {type, producer, edges[]}`` makes the asset's edges of
  that type FROM THAT PRODUCER exactly ``edges`` — new ones created, changed ones rewritten,
  unchanged ones left alone, the rest removed. Other producers' edges, and hand-made ones,
  are never touched.
* An edge's id is derived from ``(tenant, type, source, target, producer)``, so a redrive of
  the same document changes nothing and announces nothing.
* Multi-instance types only: a single-instance type (``DUPLICATE_OF``, ``VERSION_OF``) is a
  statement about identity with a claim row behind it, not a derivation a producer owns.

Pure: the route reads, this decides, the repository writes.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from domain.models import RelationshipType
from domain.relationship_service import RelationshipUniqueness, new_relationship, uniqueness_for
from pydantic import Field, field_validator, model_validator

from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

__all__ = [
    "EVENT_METADATA_BUDGET",
    "MAX_SET_EDGES",
    "EditEvent",
    "PutRelationshipSetRequest",
    "SetEdgeIn",
    "SetPlan",
    "event_metadata",
    "plan_set",
    "set_relationship_id",
]

#: Edges in one set. An EDL's distinct sources on a feature cut are a few hundred; the cap
#: bounds the request's writes and the events it publishes.
MAX_SET_EDGES = 500

#: The most of an edge's metadata (serialised bytes) its ``AssetRelationshipAdded`` carries.
#: A source an EDL uses hundreds of times has hundreds of events, which would push the
#: event past EventBridge's 256 KB entry limit — and a create whose event is dropped is
#: never announced again, because its redrive is "unchanged".
EVENT_METADATA_BUDGET = 32_000

#: The platform-wide identity separator (see ``representation_service``).
_SEPARATOR = "\x1f"


class MsRange(BaseRequest):
    """A half-open span in milliseconds."""

    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> MsRange:
        if self.end_ms <= self.start_ms:
            raise ValueError("a range must end after it starts")
        return self


class EditEvent(BaseRequest):
    """One edit event a ``DERIVED_FROM`` edge carries: where the source's span lands in the
    cut (OTIO's record and source ranges, in ms)."""

    event: str = Field(min_length=1, max_length=16)
    track: str = Field(min_length=1, max_length=16)
    edit_type: str = Field(min_length=1, max_length=16)
    record_range: MsRange
    source_range: MsRange
    #: Playback speed (an EDL's M2 line); absent at normal speed.
    speed: float | None = None


class SetEdgeIn(BaseRequest):
    """One edge of a set: its target and what it says."""

    target_asset_id: str = Field(min_length=1, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PutRelationshipSetRequest(BaseRequest):
    """``PUT /assets/{id}/relationship-sets``."""

    type: RelationshipType
    #: Who owns the set, e.g. ``edl:{asset id}`` — each document its own set.
    producer: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][\w.:\-/]*$")
    edges: list[SetEdgeIn] = Field(max_length=MAX_SET_EDGES)

    @field_validator("type")
    @classmethod
    def _multi_instance(cls, value: RelationshipType) -> RelationshipType:
        if uniqueness_for(value.value) is not RelationshipUniqueness.MULTI_INSTANCE:
            raise ValueError(
                f"{value.value} is single_instance — a statement about identity, not a set a "
                "producer derives; link it with POST /assets/{id}/relationships"
            )
        return value

    @model_validator(mode="after")
    def _one_edge_per_target(self) -> PutRelationshipSetRequest:
        counts = Counter(edge.target_asset_id for edge in self.edges)
        repeated = sorted(target for target, n in counts.items() if n > 1)
        if repeated:
            raise ValueError(
                f"a set has one edge per target; repeated: {repeated[:5]} — put a source's "
                "several uses in its edge's metadata"
            )
        if self.type is RelationshipType.DERIVED_FROM:
            for edge in self.edges:
                for event in edge.metadata.get("events") or []:
                    EditEvent.model_validate(event)
        return self


def set_relationship_id(
    tenant_id: str, edge_type: str, source_asset_id: str, target_asset_id: str, producer: str
) -> str:
    """The derived id of one set edge — the same document always names the same edge."""
    material = _SEPARATOR.join((tenant_id, edge_type, source_asset_id, target_asset_id, producer))
    return "rel_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def _size(value: Any) -> int:
    return len(json.dumps(value, default=str).encode("utf-8"))


def event_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """What of an edge's metadata its ``AssetRelationshipAdded`` carries.

    All of it when it fits :data:`EVENT_METADATA_BUDGET`. Otherwise the ``events`` list —
    the only part that grows with use — gives way to its length, and if what is left is
    still too big, nothing but the flag does: the edge row always has everything, and the
    event's one consumer (the graph projection) reads only the edge's identity.
    """
    if _size(metadata) <= EVENT_METADATA_BUDGET:
        return metadata
    slim: dict[str, Any] = {k: v for k, v in metadata.items() if k != "events"}
    if isinstance(metadata.get("events"), list):
        slim["eventCount"] = len(metadata["events"])
    slim["metadataTruncated"] = True
    return slim if _size(slim) <= EVENT_METADATA_BUDGET else {"metadataTruncated": True}


@dataclass
class SetPlan:
    """What a set write must do."""

    creates: list[dict] = field(default_factory=list)
    updates: list[dict] = field(default_factory=list)
    unchanged: list[dict] = field(default_factory=list)
    removes: list[dict] = field(default_factory=list)


def _plain(value: Any) -> Any:
    """Stored numbers come back as ``Decimal``; compare them as the numbers they are, or a
    redrive would read every float in an edge's metadata as a change."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def plan_set(
    *,
    tenant_id: str,
    source_asset_id: str,
    edge_type: str,
    producer: str,
    edges: list[SetEdgeIn],
    existing: list[dict],
    user_id: str,
) -> SetPlan:
    """Diff the requested set against the producer's edges already on the asset."""
    current = {str(row.get("relationship_id")): row for row in existing}
    plan = SetPlan()
    wanted: set[str] = set()
    for edge in edges:
        relationship_id = set_relationship_id(
            tenant_id, edge_type, source_asset_id, edge.target_asset_id, producer
        )
        wanted.add(relationship_id)
        metadata = _plain(edge.metadata)
        row = current.get(relationship_id)
        if row is None:
            rel = new_relationship(
                source_asset_id=source_asset_id,
                target_asset_id=edge.target_asset_id,
                edge_type=edge_type,
                metadata=metadata,
                user_id=user_id,
                relationship_id=relationship_id,
            )
            plan.creates.append({**rel, "producer": producer})
        elif _plain(row.get("metadata") or {}) != metadata:
            plan.updates.append(
                {
                    **{k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")},
                    "metadata": metadata,
                    "updated_at": utc_iso(),
                    "updated_by": user_id,
                }
            )
        else:
            plan.unchanged.append(row)
    plan.removes = [
        row for relationship_id, row in current.items() if relationship_id not in wanted
    ]
    return plan
