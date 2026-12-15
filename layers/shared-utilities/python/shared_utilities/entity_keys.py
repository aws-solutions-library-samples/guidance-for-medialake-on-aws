"""Key layout for the two entity tables, the ONE definition every reader and writer uses.

The entity domain stores its data in two DynamoDB tables:

``entities-data``
    One partition per entity (``TENANT#{t}#ENTITY#{e}``) holding everything whose
    lifetime is the entity's: ``CORE``, core snapshots, metadata versions and aliases,
    relationship copies, faces, evidence, match exclusions, rollups and their ledgers,
    key art, Activity, merge redirects and per-entity run provenance. One partition
    per asset (``TENANT#{t}#ASSET#{a}``) holds the asset side of asset-to-entity links
    and the asset's entity rollups. Purging an entity is therefore a query on one
    partition, never a scan, and an entity's history cannot outlive it.

``entities-control``
    Tenant- and system-lifetime records that keep the tenant-rooted
    ``PK = TENANT#{t}`` layout: type catalogs, schema pointers, uniqueness pointers,
    face-index state, leases, purge/erasure tombstones, durable jobs and idempotency.

It lives in the core ``shared_utilities`` layer because the assets domain and the
pipeline-facing readers need the same key shapes as the entity service, and a second
copy of a key layout is how two readers silently disagree.

Every id segment is validated: keys are ``#``-delimited, so an id containing ``#``
could address another entity's rows.
"""

from __future__ import annotations

import hashlib
import os
from typing import Final

__all__ = [
    "ACT",
    "AROLLUP",
    "ART",
    "CONTROL_TABLE_ENV",
    "CORE",
    "CORE_VERSION",
    "DATA_TABLE_ENV",
    "ENUM_INDEX",
    "EVIDENCE",
    "FACE",
    "FACE_PROFILE",
    "JOB_INDEX",
    "LEDGER",
    "MATCH_EXCLUSION",
    "MERGED",
    "META",
    "META_ALIAS",
    "META_VERSION",
    "REL",
    "RELAY_EVENT_INDEX",
    "RELAY_INDEX_INDEX",
    "ROLLUP",
    "RUN",
    "SHARDS",
    "TRASH_INDEX",
    "act_sk",
    "art_sk",
    "asset_pk",
    "asset_rollup_sk",
    "control_table_name",
    "core_version_sk",
    "data_table_name",
    "entity_id_from_pk",
    "entity_pk",
    "enum_keys",
    "evidence_prefix",
    "evidence_sk",
    "face_sk",
    "idempotency_key",
    "job_keys",
    "ledger_prefix",
    "ledger_sk",
    "match_exclusion_sk",
    "merged_sk",
    "meta_alias_sk",
    "meta_namespace_prefix",
    "meta_version_sk",
    "rel_sk",
    "relay_keys",
    "rollup_prefix",
    "rollup_sk",
    "run_sk",
    "shard_of",
    "tenant_pk",
    "trash_keys",
    "trash_pk",
]

# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

DATA_TABLE_ENV: Final[str] = "ENTITIES_DATA_TABLE_NAME"
CONTROL_TABLE_ENV: Final[str] = "ENTITIES_CONTROL_TABLE_NAME"


def data_table_name() -> str:
    name = os.environ.get(DATA_TABLE_ENV, "")
    if not name:
        raise RuntimeError(f"{DATA_TABLE_ENV} is not set")
    return name


def control_table_name() -> str:
    name = os.environ.get(CONTROL_TABLE_ENV, "")
    if not name:
        raise RuntimeError(f"{CONTROL_TABLE_ENV} is not set")
    return name


# ---------------------------------------------------------------------------
# Sort-key families in an entity partition
# ---------------------------------------------------------------------------

CORE: Final[str] = "CORE"
CORE_VERSION: Final[str] = "CORE#V#"
#: The entity's search projection counter (``doc_seq``). A separate item, never on
#: ``CORE``: a counter there would turn every reindex into a CORE write.
SEQ: Final[str] = "SEQ"
#: The entity's local copy of the collections that hold it (``collection_items``,
#: ``shared_utilities.collection_membership``). A separate item, never on ``CORE``: a
#: membership change is not an entity edit, so it must not bump the core version or
#: write an Activity row.
COLLECTIONS: Final[str] = "COLLECTIONS"
META: Final[str] = "META#"
#: Every namespace's alias row (pointers plus the production value).
META_ALIAS: Final[str] = "META#A#"
#: Every namespace's immutable version rows.
META_VERSION: Final[str] = "META#V#"
REL: Final[str] = "REL#"
FACE_PROFILE: Final[str] = "FACE#PROFILE"
FACE: Final[str] = "FACE#"
EVIDENCE: Final[str] = "EVIDENCE#"
MATCH_EXCLUSION: Final[str] = "MATCH-EXCLUSION#"
ROLLUP: Final[str] = "ROLLUP#"
LEDGER: Final[str] = "LEDGER#"
ART: Final[str] = "ART#"
ACT: Final[str] = "ACT#"
MERGED: Final[str] = "MERGED#"
RUN: Final[str] = "RUN#"
#: In an ASSET partition: the asset's per-entity rollup.
AROLLUP: Final[str] = "AROLLUP#"

# ---------------------------------------------------------------------------
# Sparse maintenance indexes
# ---------------------------------------------------------------------------

#: Hash shards for every sparse maintenance index. Sixteen keeps each shard well
#: under DynamoDB's per-partition throughput at the tenant sizes we target, and the
#: readers (sweepers, rebuilds) fan out over a fixed, small number of queries.
SHARDS: Final[int] = 16

#: Complete enumeration of a tenant's entities (maintenance/erasure only; product
#: browse is OpenSearch). Projected from ``CORE``.
ENUM_INDEX: Final[str] = "GSI_ENTITY_ENUM"
#: Deleted entities by purge time. Projected from deleted ``CORE``.
TRASH_INDEX: Final[str] = "GSI_TRASH"
#: Activity rows whose domain event has not been published.
RELAY_EVENT_INDEX: Final[str] = "GSI_RELAY_EVENT"
#: Activity rows whose Activity document has not been indexed.
RELAY_INDEX_INDEX: Final[str] = "GSI_RELAY_INDEX"
#: Control table: nonterminal purge jobs by next attempt.
JOB_INDEX: Final[str] = "GSI_JOB"

#: (index name, partition attribute, sort attribute). The CDK stack and the test
#: table factory both build their indexes from this, so they cannot drift.
DATA_INDEXES: Final[tuple[tuple[str, str, str], ...]] = (
    (ENUM_INDEX, "ENUM_PK", "ENUM_SK"),
    (TRASH_INDEX, "TRASH_PK", "TRASH_SK"),
    (RELAY_EVENT_INDEX, "RELAY_EVENT_PK", "RELAY_EVENT_SK"),
    (RELAY_INDEX_INDEX, "RELAY_INDEX_PK", "RELAY_INDEX_SK"),
)
CONTROL_INDEXES: Final[tuple[tuple[str, str, str], ...]] = ((JOB_INDEX, "JOB_PK", "JOB_SK"),)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _check(*parts: str) -> None:
    for part in parts:
        if not isinstance(part, str) or not part or "#" in part:
            raise ValueError(f"key segment {part!r} must be a non-empty string without '#'")


def shard_of(identifier: str) -> int:
    """A stable shard in ``[0, SHARDS)``. sha256 rather than ``hash()``, which is salted
    per process and would put the same entity in different shards on different Lambdas."""
    return int(hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:8], 16) % SHARDS


def tenant_pk(tenant_id: str) -> str:
    """Control-table partition for tenant-lifetime records."""
    _check(tenant_id)
    return f"TENANT#{tenant_id}"


def entity_pk(tenant_id: str, entity_id: str) -> str:
    _check(tenant_id, entity_id)
    return f"TENANT#{tenant_id}#ENTITY#{entity_id}"


def asset_pk(tenant_id: str, asset_id: str) -> str:
    _check(tenant_id, asset_id)
    return f"TENANT#{tenant_id}#ASSET#{asset_id}"


def entity_id_from_pk(pk: str) -> str | None:
    """Inverse of :func:`entity_pk`; ``None`` for any other partition."""
    parts = pk.split("#")
    if len(parts) == 4 and parts[0] == "TENANT" and parts[2] == "ENTITY" and parts[3]:
        return parts[3]
    return None


def core_version_sk(version: int) -> str:
    if version < 1:
        raise ValueError("core versions start at 1")
    return f"{CORE_VERSION}{version:012d}"


def meta_namespace_prefix(namespace: str | None = None) -> str:
    """Prefix of a namespace's VERSION rows (every version row when *namespace* is None).

    Versions and aliases use separate second segments (``V``/``A``) so reading an
    entity's aliases never touches its version rows, which can be large.
    """
    if namespace is None:
        return META_VERSION
    _check(namespace)
    return f"{META_VERSION}{namespace}#"


def meta_version_sk(namespace: str, version: int) -> str:
    _check(namespace)
    if version < 1:
        raise ValueError("metadata versions start at 1")
    return f"{META_VERSION}{namespace}#{version:012d}"


def meta_alias_sk(namespace: str) -> str:
    _check(namespace)
    return f"{META_ALIAS}{namespace}"


def rel_sk(relationship_id: str) -> str:
    _check(relationship_id)
    return f"{REL}{relationship_id}"


def face_sk(face_id: str) -> str:
    _check(face_id)
    if face_id == "PROFILE":
        raise ValueError("'PROFILE' is reserved for the face profile row")
    return f"{FACE}{face_id}"


def evidence_prefix(modality: str | None = None) -> str:
    if modality is None:
        return EVIDENCE
    _check(modality)
    return f"{EVIDENCE}{modality}#"


def evidence_sk(modality: str, evidence_key: str) -> str:
    _check(modality, evidence_key)
    return f"{EVIDENCE}{modality}#{evidence_key}"


def match_exclusion_sk(other_entity_id: str) -> str:
    _check(other_entity_id)
    return f"{MATCH_EXCLUSION}{other_entity_id}"


def rollup_prefix(dimension_type: str | None = None) -> str:
    if dimension_type is None:
        return ROLLUP
    _check(dimension_type)
    return f"{ROLLUP}{dimension_type}#"


def rollup_sk(dimension_type: str, dimension_id: str) -> str:
    _check(dimension_type, dimension_id)
    return f"{ROLLUP}{dimension_type}#{dimension_id}"


def ledger_prefix(dimension_type: str | None = None, dimension_id: str | None = None) -> str:
    if dimension_type is None:
        return LEDGER
    _check(dimension_type)
    if dimension_id is None:
        return f"{LEDGER}{dimension_type}#"
    _check(dimension_id)
    return f"{LEDGER}{dimension_type}#{dimension_id}#"


def ledger_sk(dimension_type: str, dimension_id: str, run_id: str) -> str:
    _check(dimension_type, dimension_id, run_id)
    return f"{LEDGER}{dimension_type}#{dimension_id}#{run_id}"


def art_sk(slot: str) -> str:
    _check(slot)
    return f"{ART}{slot}"


def act_sk(occurred_at: str, activity_id: str) -> str:
    """``ACT#{occurredAt}#{activityId}``. ``activityId`` is ``{operationId}#{entityId}``,
    so it is the one segment allowed to contain ``#``; it is always the last segment."""
    _check(occurred_at)
    op, _, ent = activity_id.partition("#")
    _check(op, ent)
    return f"{ACT}{occurred_at}#{activity_id}"


def merged_sk(loser_entity_id: str) -> str:
    _check(loser_entity_id)
    return f"{MERGED}{loser_entity_id}"


def run_sk(batch_id: str) -> str:
    _check(batch_id)
    return f"{RUN}{batch_id}"


def asset_rollup_sk(entity_id: str) -> str:
    _check(entity_id)
    return f"{AROLLUP}{entity_id}"


# ---------------------------------------------------------------------------
# Sparse index attributes
# ---------------------------------------------------------------------------


def enum_keys(tenant_id: str, entity_id: str) -> dict[str, str]:
    _check(tenant_id, entity_id)
    return {
        "ENUM_PK": f"TENANT#{tenant_id}#SHARD#{shard_of(entity_id):02d}",
        "ENUM_SK": f"ENTITY#{entity_id}",
    }


def trash_keys(tenant_id: str, entity_id: str, purge_at: str) -> dict[str, str]:
    _check(tenant_id, entity_id, purge_at)
    return {
        "TRASH_PK": f"TENANT#{tenant_id}#TRASH#{shard_of(entity_id):02d}",
        "TRASH_SK": f"{purge_at}#{entity_id}",
    }


def relay_keys(sink: str, activity_id: str, occurred_at: str, entity_id: str) -> dict[str, str]:
    """Sparse pending-delivery attributes for one sink (``event`` or ``index``)."""
    if sink not in ("event", "index"):
        raise ValueError(f"unknown relay sink {sink!r}")
    prefix = "RELAY_EVENT" if sink == "event" else "RELAY_INDEX"
    return {
        f"{prefix}_PK": f"RELAY#{sink}#{shard_of(activity_id):02d}",
        f"{prefix}_SK": f"{occurred_at}#{entity_id}#{activity_id}",
    }


def idempotency_key(tenant_id: str, actor_id: str, key: str) -> dict[str, str]:
    """Control-table key for one batch idempotency record.

    Scoped to tenant, actor and the caller's key. The actor and key are hashed into
    the sort key, so a key may contain any character and two actors reusing one key
    never collide; the hash also picks one of :data:`SHARDS` partitions per tenant,
    so a large batch does not concentrate on one partition.
    """
    _check(tenant_id)
    if not actor_id or not key:
        raise ValueError("idempotency records need an actor and a key")
    digest = hashlib.sha256(f"{actor_id}\x00{key}".encode()).hexdigest()
    return {
        "PK": f"TENANT#{tenant_id}#IDEM#{int(digest[:8], 16) % SHARDS:02d}",
        "SK": f"IDEM#{digest}",
    }


def trash_pk(tenant_id: str, shard: int) -> str:
    """One of a tenant's :data:`SHARDS` Trash index partitions (for queries)."""
    _check(tenant_id)
    return f"TENANT#{tenant_id}#TRASH#{shard:02d}"


#: The only nonterminal purge-job state. A job carries its ``GSI_JOB`` keys until it
#: completes; the next-attempt time in the sort key is pushed forward on every
#: checkpoint, so a job whose worker died becomes due again.
JOB_PENDING: Final[str] = "pending"


def job_keys(tenant_id: str, entity_id: str, next_attempt_epoch: int) -> dict[str, str]:
    """Sparse ``GSI_JOB`` attributes for a nonterminal purge job.

    Global across tenants so the resumer finds every due job with :data:`SHARDS`
    queries: ``JOB#{shard}`` → ``pending#{nextAttempt:012d}#{tenant}#{entity}``.
    """
    _check(tenant_id, entity_id)
    return {
        "JOB_PK": f"JOB#{shard_of(entity_id):02d}",
        "JOB_SK": f"{JOB_PENDING}#{int(next_attempt_epoch):012d}#{tenant_id}#{entity_id}",
    }
