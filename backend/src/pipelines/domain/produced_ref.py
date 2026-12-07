"""Typed produced-asset refs — what a run actually registered in the catalog.

This is the CATALOG axis of "what did this run produce", and it is deliberately
distinct from the raw-bytes axis (``StepExecution.artifacts`` /
``document_uris``, surfaced per-step by the step inspector). A run can write an
S3 object without registering it, and it can register a representation whose
bytes a previous run wrote — so the two counts legitimately differ and must not
be conflated in a UI. A produced ref means "this exists in the catalog now,
because of this run".

Three things a run can produce, and they are genuinely different facts:

- ``asset`` — a NET-NEW asset was minted (``AssetCreated``).
- ``representation`` — a new variant was added to an existing asset
  (``RepresentationRegistered``), e.g. a proxy.
- ``version`` — an existing variant got new bytes
  (``RepresentationSuperseded``), e.g. "run -> a new Proxy version".

Previously all three collapsed into an untyped ``dict``, so a reader could not
tell them apart and rendered them identically.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel


class ProducedKind(StrEnum):
    """What the run actually created. See module docstring."""

    ASSET = "asset"
    REPRESENTATION = "representation"
    VERSION = "version"


#: Rank used when merging refs for the same artifact. A net-new ASSET is the
#: strongest statement about an artifact and must not be downgraded by a
#: REPRESENTATION ref that describes the same rep — the mint path publishes both
#: ``AssetCreated`` and ``RepresentationRegistered`` for one artifact, and SQS
#: gives no ordering guarantee between them.
_KIND_RANK: dict[str, int] = {
    ProducedKind.VERSION.value: 0,
    ProducedKind.REPRESENTATION.value: 1,
    ProducedKind.ASSET.value: 2,
}


class ProducedComponentRef(InternalModel):
    """One essence unit of a produced representation.

    ``kind``/``format`` are carried so a reader can label and choose a viewer for
    the component without re-reading the asset tree. ``kind`` is the Asset
    Service's essence kind (video / audio / image / subtitle); mapping it to a
    renderable media kind is the reader's job (``domain.media_kinds.classify``).
    """

    component_id: str
    kind: str | None = None
    format: str | None = None


class ProducedAssetRef(InternalModel):
    """One catalog artifact a run produced.

    Typed rather than a bare dict so the fields are validated at the boundary and
    additions cannot silently drift from what the frontend expects.
    """

    asset_id: str
    kind: ProducedKind
    representation_id: str | None = None
    #: Classification snapshot AT PRODUCTION TIME. Deliberately not a live read:
    #: if the rep is later reclassified, the run record should still say what the
    #: run made. That is a different question from "what is this rep now", which
    #: the asset detail surface answers.
    purposes: list[str] = Field(default_factory=list)
    structure: str | None = None
    #: The representation version this artifact is: the
    #: opaque id the producing event names.
    version_id: str | None = None
    size_bytes: int | None = None
    components: list[ProducedComponentRef] = Field(default_factory=list)
    #: Finer-grained lineage: the node run that produced this artifact.
    node_run_id: str | None = None
    #: When this artifact came into being, taken from the
    #: producing domain event's timestamp (workflow_eventbridge provenance).
    #: Merge policy is EARLIEST-WINS: the artifact was produced once, and the
    #: first moment any event attests to is the honest one — a later sibling
    #: event re-describing the same artifact must not shift it.
    produced_at: str | None = None
    #: The Step Functions state name of that node run, resolved at ingest. This is
    #: what makes "made by <step>" a link into the step inspector — the step deep
    #: link is keyed on step name, not node-run id.
    step_name: str | None = None
    #: Whether the viewer may see this asset (asset-level ACL).
    #:
    #: DECLARED BUT NOT ENFORCED. The decision function exists
    #: (``domain.authorization.can_view_asset_content``) but nothing on the
    #: execution read path resolves the viewer's readable asset ids yet, so this
    #: is never populated and a reader must treat ``None`` as "unknown", not
    #: "allowed". Wiring it is a separate change: it needs a readable-asset-ids
    #: resolver, and the same rule has to apply to REST, WS subscribe and
    #: media-sign together or the three diverge.
    permitted: bool | None = None

    def identity(self) -> tuple[str, str | None, str | None]:
        """The merge key for this artifact: ``(asset_id, representation_id, version_id)``.

        Two versions of one representation are distinct artifacts, while every event
        about one version is the same artifact: a mint's ``AssetCreated`` and
        ``RepresentationRegistered`` both name its first version, so they merge.
        """
        return (self.asset_id, self.representation_id, self.version_id)


def merge_refs(existing: ProducedAssetRef, incoming: ProducedAssetRef) -> ProducedAssetRef:
    """Merge two refs for the same artifact, preferring present over absent.

    Needed because one artifact is described by MORE THAN ONE event and SQS gives
    no ordering guarantee between them:

    - the mint path publishes ``AssetCreated`` AND ``RepresentationRegistered``
      for the same (asset, rep);
    - ``RepresentationSuperseded`` intentionally omits ``components`` (a version
      bump re-stamps the same set), so a version ref must inherit the components
      an earlier registration ref already carried.

    An append-if-absent set-union drops whichever event lost the race, which is
    why this is a merge. ``kind`` resolves by rank so a net-new ASSET is never
    downgraded to REPRESENTATION by a later-arriving sibling event.
    """
    merged = existing.model_dump()
    for field, value in incoming.model_dump().items():
        if field == "kind":
            continue
        if field == "produced_at":
            # Earliest-wins: one artifact is produced at ONE moment; whichever
            # sibling event attests to the earlier time holds the fact.
            # (ISO-8601 Z strings compare correctly as strings.)
            current = merged.get("produced_at")
            if value and (not current or value < current):
                merged["produced_at"] = value
            continue
        # Absent means "this event did not know", never "unset it".
        if value in (None, [], ""):
            continue
        merged[field] = value
    merged["kind"] = max(
        (existing.kind.value, incoming.kind.value),
        key=lambda k: _KIND_RANK.get(k, -1),
    )
    return ProducedAssetRef.model_validate(merged)


def upsert_ref(
    refs: list[ProducedAssetRef], incoming: ProducedAssetRef
) -> tuple[list[ProducedAssetRef], bool]:
    """Merge ``incoming`` into ``refs`` by identity.

    Returns ``(refs, changed)``. ``changed`` is False when the incoming ref adds
    nothing — that is the idempotent no-op an at-least-once redelivery must
    produce, and it is what lets the caller skip a needless write.
    """
    key = incoming.identity()
    for index, existing in enumerate(refs):
        if existing.identity() != key:
            continue
        merged = merge_refs(existing, incoming)
        if merged == existing:
            return refs, False
        updated = list(refs)
        updated[index] = merged
        return updated, True
    return [*refs, incoming], True


def refs_to_wire(refs: list[ProducedAssetRef]) -> list[dict[str, Any]]:
    """Serialize refs for an API response — the ONE produced-asset serializer.

    Both the execution detail read and the ``include=produced`` list hydration go
    through here, so the two surfaces cannot drift into different shapes (which is
    the problem collapsing the old ``produced[]`` projection was meant to solve).

    ``exclude_none`` is deliberate: an absent field means the fact does not apply
    — a net-new asset has no ``representationId`` at all, rather than a null one —
    so a reader tests presence instead of distinguishing null from missing.
    """
    return [ref.model_dump(mode="json", exclude_none=True) for ref in refs]


def refs_from_items(items: list[Any] | None) -> list[ProducedAssetRef]:
    """Hydrate persisted rows into typed refs, skipping unusable records.

    A row that cannot be validated is DROPPED rather than defaulted: a ref
    without an asset id cannot be rendered or linked, and inventing one would put
    a dead chip on the screen.
    """
    refs: list[ProducedAssetRef] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            refs.append(ProducedAssetRef.model_validate(item))
        except Exception:  # noqa: BLE001 — one bad row must not fail the read
            continue
    return refs
