"""Cross-asset relationships.

Typed edges between *different* assets (ATTACHES_TO / DERIVED_FROM /
DUPLICATE_OF / MEMBER_OF / REFERENCES / DEPENDS_ON / GROUPED_WITH). Intra-asset
variants are Representations, never relationships — the line is whether the CONTENT
changed: a different container or codec is a representation of the same asset, while
an edit that alters the content is a new asset with a ``DERIVED_FROM`` edge to its
source. The outgoing ``REL#`` row is the source-of-record; GSI1 ``REFASSET#`` serves
the synchronous delete-integrity guard.

**Identity is a minted ``relationship_id``**, not
``(edge_type, source, target)``. The old key made "two edges of one type to one
target" unrepresentable — the second write silently overwrote the first — which is
precisely E9: two independently revocable licence contracts from one asset to one
distributor are two edges, discriminated by contract, and both must exist.

Uniqueness does not disappear; it becomes a **declared per-type policy**. A
``single_instance`` type keeps exactly one edge per ``(edge_type, target)`` and so
behaves exactly as it does today. A ``multi_instance`` type permits N. That
distinction is a property of what the edge *means*: "is a duplicate of" is a
statement about identity and can only be true once, while "is licensed to" is a
contract and there can be several.
"""

from __future__ import annotations

from enum import StrEnum

from shared_utilities.id_utils import new_prefixed_id
from shared_utilities.time_utils import utc_iso

__all__ = [
    "RELATIONSHIP_UNIQUENESS",
    "RelationshipAlreadyExists",
    "RelationshipUniqueness",
    "add_relationship",
    "new_relationship",
    "uniqueness_for",
]


class RelationshipAlreadyExists(Exception):
    """A ``single_instance`` edge of this type already runs to this target.

    Raised from the **conditional put** on the claim row, never from a preceding
    read: two concurrent creates would both pass a read-based check and both
    succeed, and for ``DUPLICATE_OF`` that records one asset as a duplicate of two
    different canonicals — a state the dedup path has no way to resolve.

    Routes map this to 409. It is a distinct type rather than a ``ValueError``
    because "you asked for something impossible" and "you asked twice for
    something that may only exist once" are different answers for a caller: the
    second is idempotently satisfiable by reading the existing edge.
    """


class RelationshipUniqueness(StrEnum):
    """How many edges of one type may run from one source to one target."""

    #: Exactly one. A second create is a conflict, which is today's behaviour.
    SINGLE_INSTANCE = "single_instance"
    #: Any number, each independently addressable and revocable.
    MULTI_INSTANCE = "multi_instance"


#: The declared policy per edge type.
#:
#: ``DUPLICATE_OF`` is ``single_instance`` because it is a statement about
#: *identity*: an asset is a duplicate of exactly one canonical asset. The dedup path
#: reads it and assumes one answer.
#:
#: The rest are ``multi_instance``: "uses", "grouped with" and "part of package"
#: are relationships an asset can legitimately have several of to one target for
#: different reasons, and a rights or licence edge — E9's case — is the motivating
#: example.
#:
#: **The default for an unlisted type is ``multi_instance``**, deliberately: a new
#: edge type that silently inherited "exactly one" would drop writes, whereas one
#: that permits several merely stores more than needed until someone declares it.
RELATIONSHIP_UNIQUENESS: dict[str, RelationshipUniqueness] = {
    "DUPLICATE_OF": RelationshipUniqueness.SINGLE_INSTANCE,
    "ATTACHES_TO": RelationshipUniqueness.MULTI_INSTANCE,
    "DERIVED_FROM": RelationshipUniqueness.MULTI_INSTANCE,
    "MEMBER_OF": RelationshipUniqueness.MULTI_INSTANCE,
    "REFERENCES": RelationshipUniqueness.MULTI_INSTANCE,
    "DEPENDS_ON": RelationshipUniqueness.MULTI_INSTANCE,
    "GROUPED_WITH": RelationshipUniqueness.MULTI_INSTANCE,
}


def uniqueness_for(edge_type: str) -> RelationshipUniqueness:
    """The declared uniqueness policy for ``edge_type``.

    Unlisted types default to ``multi_instance`` — see the note on
    :data:`RELATIONSHIP_UNIQUENESS` for why that direction is the safe one.
    """
    return RELATIONSHIP_UNIQUENESS.get(edge_type, RelationshipUniqueness.MULTI_INSTANCE)


def new_relationship(
    *,
    source_asset_id: str,
    target_asset_id: str,
    edge_type: str,
    metadata: dict | None = None,
    user_id: str = "",
    relationship_id: str | None = None,
) -> dict:
    """Build an edge record, minting its identity.

    The single construction point, so every writer produces the same shape and
    nothing hand-builds an edge without a ``relationship_id``. The dedup paths
    (`create_asset`, `duplicate_review`) need this without
    :func:`add_relationship`'s existence checks, because they have just minted the
    asset they are linking and re-reading it would be a redundant round trip that
    can only fail spuriously.
    """
    return {
        # Minted, opaque, and the edge's identity. Prefixed so it is
        # recognisable in a log without being parseable for meaning.
        "relationship_id": relationship_id or new_prefixed_id("rel"),
        "source_asset_id": source_asset_id,
        "target_asset_id": target_asset_id,
        "edge_type": edge_type,
        "uniqueness": str(uniqueness_for(edge_type)),
        "metadata": metadata or {},
        "created_at": utc_iso(),
        "created_by": user_id,
    }


def add_relationship(
    repo,
    *,
    tenant_id: str,
    source_asset_id: str,
    target_asset_id: str,
    edge_type: str,
    metadata: dict,
    user_id: str,
    relationship_id: str | None = None,
) -> dict:
    """Create a cross-asset relationship edge.

    ``relationship_id`` is minted when absent. It may be supplied so a caller
    replaying a create is idempotent — the conditional put on the claim row then
    makes the retry a no-op rather than a conflict.

    Raises:
        ValueError: source or target asset does not exist, a self-reference, or an
            ``ATTACHES_TO`` synchronization that points at a representation not on
            the target asset.
        RelationshipAlreadyExists: the edge type is ``single_instance`` and an edge
            of that type already runs to this target.
    """
    if source_asset_id == target_asset_id:
        raise ValueError("an asset cannot relate to itself")
    if repo.find_meta_core(tenant_id, source_asset_id) is None:
        raise ValueError(f"source asset {source_asset_id} not found")
    if repo.find_meta_core(tenant_id, target_asset_id) is None:
        raise ValueError(f"target asset {target_asset_id} not found")

    # ATTACHES_TO with a timeline sync must point at a representation that actually
    # belongs to the TARGET asset. Without this a caption edge could name a
    # representation id on some other asset — the synchronization would then be
    # silently meaningless, and the "matched in captions at 12:43" projection would
    # align against a rendition that isn't there. Checked here rather than in the
    # request model because only the repository can answer "does this rep belong to
    # that asset".
    if edge_type == "ATTACHES_TO":
        sync = (metadata or {}).get("synchronization") or {}
        target_rep_id = sync.get("targetRepresentationId") or sync.get("target_representation_id")
        if (
            target_rep_id
            and repo.get_representation(tenant_id, target_asset_id, target_rep_id) is None
        ):
            raise ValueError(
                f"ATTACHES_TO synchronization targetRepresentationId {target_rep_id!r} "
                f"does not belong to target asset {target_asset_id}"
            )

    rel = new_relationship(
        source_asset_id=source_asset_id,
        target_asset_id=target_asset_id,
        edge_type=edge_type,
        metadata=metadata,
        user_id=user_id,
        relationship_id=relationship_id,
    )
    repo.put_relationship(tenant_id, rel)
    return rel
