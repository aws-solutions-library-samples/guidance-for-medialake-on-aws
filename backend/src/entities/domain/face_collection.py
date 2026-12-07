"""Tenant face-collection identity — the sanitized id and its rules.

A Rekognition collection is **per tenant**: not global, not per run. The external
stack got this wrong in a way worth naming, because the shape of the mistake is what
this module prevents. Its ``DefaultCollectionId`` was a build-time CloudFormation
mapping — "not overridable per deployment" — so the shipped preset sent ``"data": {}``
and every tenant's faces went into one shared collection. A cross-tenant biometric
pool, from a default nobody chose.

That cannot recur here because the id is **derived from the tenant context at call
time** and never configured. Two properties make the derivation safe:

**It is sanitized, not raw.** Rekognition requires ``[a-zA-Z0-9_.\\-]+`` at ≤ 255
characters and nothing guarantees a tenant id qualifies. So the id is
``{prefix}-{env}-t-{tenant_slug}-{tenant_hash8}`` where ``tenant_slug`` is the tenant
id lowercased with disallowed characters stripped and truncated, and ``tenant_hash8``
is the first 8 hex characters of SHA-256 over the **raw** tenant id. The hash is not
decoration: the slug is lossy, so ``tenant/A`` and ``tenant?A`` slug identically, and
without the hash two tenants would share a collection — the same defect by a different
route.

**The ``t-`` infix is load-bearing.** It is what makes the tenant pattern
``{prefix}-{env}-t-*`` and the transient (per-run clustering) pattern
``{prefix}-{env}-transient-*`` non-overlapping, so the IAM can grant
``SearchFacesByImage`` on one and ``IndexFaces`` on the other without either wildcard
reaching the other's collections. A ``-`` must follow the ``t``, and ``transient``
begins ``tr``, so the two are disjoint — but only as long as a slug cannot begin with
``ransient-``. :func:`sanitize_tenant_slug` refuses that rather than producing an id
that lands in the wrong IAM namespace.

Nothing here touches AWS. The registry row is the authoritative mapping and
code resolves ids through it; this module exists so the row can be *created* with an
id that is legal and correctly namespaced.

"""

from __future__ import annotations

import hashlib
import re

from shared_utilities.identity_features import (
    FACE_CLUSTER_COLLECTION_INFIX,
    TRANSIENT_HOUR_INFIX,
    TRANSIENT_RUN_INFIX,
    TRANSIENT_SCOPED_INFIX,
)
from shared_utilities.identity_features import tenant_hash8 as _shared_tenant_hash8

__all__ = [
    "CLAIM_LEASE_SECONDS",
    "DEFAULT_INDEX_SLUG",
    "FACE_CLUSTER_COLLECTION_INFIX",
    "MAX_COLLECTION_ID_LENGTH",
    "MAX_CUSTOM_FACE_INDEXES",
    "MAX_INDEX_SLUG_LENGTH",
    "MAX_TENANT_SLUG_LENGTH",
    "TENANT_COLLECTION_INFIX",
    "TRANSIENT_COLLECTION_INFIX",
    "TRANSIENT_HOUR_INFIX",
    "TRANSIENT_RUN_INFIX",
    "TRANSIENT_SCOPED_INFIX",
    "TRANSIENT_SCOPES",
    "CollectionIdError",
    "build_cluster_collection_id",
    "build_custom_collection_id",
    "build_tenant_collection_id",
    "build_transient_collection_id",
    "build_transient_scoped_collection_id",
    "is_cluster_collection_id",
    "is_scoped_transient_collection_id",
    "index_slug_of",
    "is_tenant_collection_id",
    "is_transient_collection_id",
    "sanitize_index_slug",
    "sanitize_tenant_slug",
    "tenant_hash8",
]

#: Rekognition's own ceiling. Enforced here so an over-long deployment prefix fails
#: with a message naming the prefix rather than as a ValidationException from
#: CreateCollection at first face attachment.
MAX_COLLECTION_ID_LENGTH = 255

#: The slug is truncated to this. Short on purpose: the hash restores uniqueness, so
#: slug length buys only human readability, and the deployment prefix plus
#: environment plus hash all have to fit alongside it.
MAX_TENANT_SLUG_LENGTH = 32

#: A custom index's slug is truncated to this. Unlike the
#: tenant slug it is NOT backed by a hash — the slug IS the identity of the index
#: within the tenant — so two raw slugs that sanitize identically are a conflict the
#: create path refuses, never two rows.
MAX_INDEX_SLUG_LENGTH = 32

#: The reserved slug for the un-suffixed tenant collection. Refused as a custom
#: slug so ``index_slug_of`` is a bijection.
DEFAULT_INDEX_SLUG = "default"

#: Custom indexes per tenant (tenant-face-indexes). Rekognition publishes no
#: per-account collection-count quota and a collection holds 20M faces, so this
#: bounds ``identify``'s fan-out cost and latency — one ``SearchFacesByImage`` per
#: index per probe — rather than storage. Mirrored in
#: ``shared_utilities.identity_features``; the drift test keeps them equal.
MAX_CUSTOM_FACE_INDEXES = 10

#: How long a ``provisioning`` claim is honoured before another caller may take it
#: over. Long enough for a slow ``CreateCollection`` plus the registry writes; short
#: enough that a claimant that died mid-provision does not wedge the tenant.
CLAIM_LEASE_SECONDS = 120

#: The two namespaces the IAM statements scope to. Disjoint because a ``-`` follows
#: the ``t`` and ``transient`` continues with ``r``.
TENANT_COLLECTION_INFIX = "t-"
TRANSIENT_COLLECTION_INFIX = "transient-"

#: What would have to prefix a slug for ``…-t-{slug}`` to read as ``…-transient-…``.
_FORBIDDEN_SLUG_PREFIX = "ransient-"

_DISALLOWED = re.compile(r"[^a-z0-9_.\-]")
_LEGAL_COLLECTION_ID = re.compile(r"^[a-zA-Z0-9_.\-]+$")


class CollectionIdError(ValueError):
    """A collection id could not be derived, or was derived into the wrong namespace.

    Raised rather than falling back to something legal-looking: a collection id is
    the boundary of a tenant's biometric data, and a "best effort" id that lands
    somewhere unintended is worse than a failed attachment.
    """


def sanitize_tenant_slug(tenant_id: str) -> str:
    """Lowercase, strip characters Rekognition refuses, and truncate.

    Args:
        tenant_id: The raw tenant id.

    Returns:
        The slug — legal for a collection id, and lossy.

    Raises:
        CollectionIdError: When the tenant id contains nothing usable (so the slug
            would be empty and every such tenant would share one slug), or when the
            slug would begin ``ransient-`` and so put the collection inside the
            transient IAM namespace.
    """
    if not tenant_id or not tenant_id.strip():
        raise CollectionIdError("a face collection id requires a tenant id")

    slug = _DISALLOWED.sub("", tenant_id.strip().lower()).strip("-.")[:MAX_TENANT_SLUG_LENGTH]
    slug = slug.strip("-.")
    if not slug:
        raise CollectionIdError(
            f"tenant id {tenant_id!r} contains no characters Rekognition permits in a "
            "collection id; the derived slug would be empty and every such tenant "
            "would collide on it"
        )
    if slug.startswith(_FORBIDDEN_SLUG_PREFIX):
        # `…-t-ransient-x-hash` matches the transient IAM wildcard, which grants
        # IndexFaces. A tenant collection reachable by that grant is a hole in the
        # only boundary the IAM actually enforces.
        raise CollectionIdError(
            f"tenant id {tenant_id!r} sanitizes to {slug!r}, which would make the "
            f"collection id read as a TRANSIENT collection "
            f"({TRANSIENT_COLLECTION_INFIX}…) and fall inside the IAM namespace that "
            "grants IndexFaces. Rename the tenant."
        )
    return slug


def tenant_hash8(tenant_id: str) -> str:
    """First 8 hex characters of SHA-256 over the RAW tenant id.

    Over the raw id, not the slug — the slug is lossy, and hashing it would carry the
    collision forward instead of resolving it. Re-exported from
    ``shared_utilities.identity_features`` (person-faces), the one implementation
    the pipelines provisioner also uses for the tenant-scoped transient statement.
    """
    if not tenant_id or not tenant_id.strip():
        raise CollectionIdError("a face collection id requires a tenant id")
    return _shared_tenant_hash8(tenant_id)


def build_tenant_collection_id(resource_prefix: str, environment: str, tenant_id: str) -> str:
    """``{prefix}-{env}-t-{slug}-{hash8}`` — the tenant's persistent collection.

    Raises:
        CollectionIdError: on a missing prefix/environment, an unusable tenant id, an
            id over Rekognition's length ceiling, or an id that would not match the
            tenant IAM pattern.
    """
    prefix = _require("resource_prefix", resource_prefix)
    environment = _require("environment", environment)
    collection_id = (
        f"{prefix}-{environment}-{TENANT_COLLECTION_INFIX}"
        f"{sanitize_tenant_slug(tenant_id)}-{tenant_hash8(tenant_id)}"
    )
    _assert_legal(collection_id)
    if not is_tenant_collection_id(collection_id, prefix, environment):
        # Unreachable by construction; asserted because the IAM scoping is
        # only as good as this claim, and a future edit to the format above should
        # fail here rather than at an AccessDenied nobody can trace.
        raise CollectionIdError(
            f"derived collection id {collection_id!r} does not match the tenant "
            f"pattern {prefix}-{environment}-{TENANT_COLLECTION_INFIX}*"
        )
    return collection_id


def build_transient_collection_id(resource_prefix: str, environment: str, run_id: str) -> str:
    """``{prefix}-{env}-transient-{run}`` — the per-run clustering sandbox.

    Separate namespace from the tenant collection because this is the only place
    ``IndexFaces`` is granted to a pipeline role, and the vectors in it are deleted
    when the run ends (the identity sweeper reaps any that leak).
    """
    prefix = _require("resource_prefix", resource_prefix)
    environment = _require("environment", environment)
    run = _DISALLOWED.sub("", _require("run_id", run_id).strip().lower()).strip("-.")
    if not run:
        raise CollectionIdError(
            f"run id {run_id!r} contains no characters Rekognition permits; a "
            "transient collection must be uniquely named per run or two concurrent "
            "runs would cluster into each other's vectors"
        )
    collection_id = f"{prefix}-{environment}-{TRANSIENT_COLLECTION_INFIX}{run}"
    _assert_legal(collection_id)
    return collection_id


#: Scopes of an entities-owned transient collection (person-faces).
TRANSIENT_SCOPES: dict[str, str] = {"hour": TRANSIENT_HOUR_INFIX, "run": TRANSIENT_RUN_INFIX}

_TRANSIENT_KEY = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def build_transient_scoped_collection_id(
    resource_prefix: str, environment: str, tenant_id: str, scope: str, key: str
) -> str:
    """``{prefix}-{env}-ft-{hour|run}-{tenant_hash8}-{k}`` (person-faces).

    ``k`` is *key* when the whole id fits Rekognition's 255-character limit, otherwise
    ``sha256(key)[:32]``. The id always carries the caller's tenant hash, so two tenants
    can never address one collection, and the ``ft-`` infix keeps it outside the tenant
    (``t-``), registry (``fc-``) and legacy per-run (``transient-``) IAM namespaces.

    Raises:
        CollectionIdError: on an unknown scope, a key outside ``^[A-Za-z0-9_-]{1,128}$``,
            a missing prefix, environment or tenant, or an id that would read as
            another namespace.
    """
    prefix = _require("resource_prefix", resource_prefix)
    environment = _require("environment", environment)
    infix = TRANSIENT_SCOPES.get(scope)
    if infix is None:
        raise CollectionIdError(f"transient scope must be hour or run, not {scope!r}")
    if not key or not _TRANSIENT_KEY.match(key):
        raise CollectionIdError(f"transient key {key!r} is not [A-Za-z0-9_-]{{1,128}}")
    head = f"{prefix}-{environment}-{infix}{tenant_hash8(tenant_id)}-"
    collection_id = f"{head}{key}"
    if len(collection_id) > MAX_COLLECTION_ID_LENGTH:
        collection_id = f"{head}{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}"
    _assert_legal(collection_id)
    if (
        is_tenant_collection_id(collection_id, prefix, environment)
        or is_transient_collection_id(collection_id, prefix, environment)
        or collection_id.startswith(f"{prefix}-{environment}-fc-")
        or not is_scoped_transient_collection_id(collection_id, prefix, environment)
    ):
        raise CollectionIdError(
            f"derived transient collection id {collection_id!r} left the "
            f"{prefix}-{environment}-{TRANSIENT_SCOPED_INFIX}* namespace"
        )
    return collection_id


def build_cluster_collection_id(resource_prefix: str, environment: str, tenant_id: str) -> str:
    """``{prefix}-{env}-fc-{slug}-{hash8}`` — the tenant's face-cluster registry collection.

    Person-faces. The same slug and hash as the
    tenant's default index, under the ``fc-`` infix, so it is never read as a tenant index
    (``t-``), an entities-owned transient collection (``ft-``) or a legacy per-run one
    (``transient-``). It holds unnamed-face vectors only and is never searched by
    ``identify``.

    Raises:
        CollectionIdError: on a missing prefix/environment, an unusable tenant id, an id
            over the length ceiling, or an id that would read as another namespace.
    """
    prefix = _require("resource_prefix", resource_prefix)
    environment = _require("environment", environment)
    collection_id = (
        f"{prefix}-{environment}-{FACE_CLUSTER_COLLECTION_INFIX}"
        f"{sanitize_tenant_slug(tenant_id)}-{tenant_hash8(tenant_id)}"
    )
    _assert_legal(collection_id)
    if (
        is_tenant_collection_id(collection_id, prefix, environment)
        or is_transient_collection_id(collection_id, prefix, environment)
        or is_scoped_transient_collection_id(collection_id, prefix, environment)
        or not is_cluster_collection_id(collection_id, prefix, environment)
    ):
        raise CollectionIdError(
            f"derived face-cluster collection id {collection_id!r} left the "
            f"{prefix}-{environment}-{FACE_CLUSTER_COLLECTION_INFIX}* namespace"
        )
    return collection_id


def is_cluster_collection_id(collection_id: str, resource_prefix: str, environment: str) -> bool:
    """Whether *collection_id* is a face-cluster registry collection (``fc-``)."""
    return collection_id.startswith(
        f"{resource_prefix}-{environment}-{FACE_CLUSTER_COLLECTION_INFIX}"
    )


def is_scoped_transient_collection_id(
    collection_id: str, resource_prefix: str, environment: str
) -> bool:
    """Whether *collection_id* is an entities-owned transient collection (``ft-``)."""
    return collection_id.startswith(f"{resource_prefix}-{environment}-{TRANSIENT_SCOPED_INFIX}")


def sanitize_index_slug(index_slug: str) -> str:
    """Lowercase, strip characters Rekognition refuses, truncate — for a CUSTOM index.

    Unlike :func:`sanitize_tenant_slug` there is no hash behind this: the slug is the
    index's identity within the tenant, and the create path refuses a collision
    rather than papering over it.

    Raises:
        CollectionIdError: When the slug would be empty, or equals the reserved
            :data:`DEFAULT_INDEX_SLUG` (the un-suffixed collection).
    """
    if not index_slug or not index_slug.strip():
        raise CollectionIdError("a custom face index requires a slug")
    slug = _DISALLOWED.sub("", index_slug.strip().lower()).strip("-.")[:MAX_INDEX_SLUG_LENGTH]
    slug = slug.strip("-.")
    if not slug:
        raise CollectionIdError(
            f"index slug {index_slug!r} contains no characters Rekognition permits in a "
            "collection id"
        )
    if slug == DEFAULT_INDEX_SLUG:
        raise CollectionIdError(
            f"{DEFAULT_INDEX_SLUG!r} is reserved for the tenant's default face index"
        )
    return slug


def build_custom_collection_id(
    resource_prefix: str, environment: str, tenant_id: str, index_slug: str
) -> str:
    """``{default collection id}-{index_slug}`` — a custom index inside the tenant namespace.

    Appended AFTER the tenant hash, so the tenant prefix — and therefore every IAM
    pattern scoped to ``…-t-*`` and every isolation argument built on it — is
    unchanged. The ``ransient-`` guard is not needed here: the suffix follows
    ``{hash8}-`` and can never move the id out of the ``t-`` namespace.
    """
    base = build_tenant_collection_id(resource_prefix, environment, tenant_id)
    collection_id = f"{base}-{sanitize_index_slug(index_slug)}"
    _assert_legal(collection_id)
    if not is_tenant_collection_id(collection_id, resource_prefix.strip(), environment.strip()):
        raise CollectionIdError(
            f"derived custom collection id {collection_id!r} left the tenant namespace"
        )
    return collection_id


def index_slug_of(
    collection_id: str, resource_prefix: str, environment: str, tenant_id: str
) -> str:
    """The inverse of the two builders: ``"default"`` or the custom suffix.

    Raises:
        CollectionIdError: When *collection_id* is not one of this tenant's ids.
    """
    base = build_tenant_collection_id(resource_prefix, environment, tenant_id)
    if collection_id == base:
        return DEFAULT_INDEX_SLUG
    if collection_id.startswith(f"{base}-") and len(collection_id) > len(base) + 1:
        return collection_id[len(base) + 1 :]
    raise CollectionIdError(
        f"collection id {collection_id!r} does not belong to tenant {tenant_id!r}"
    )


def is_tenant_collection_id(collection_id: str, resource_prefix: str, environment: str) -> bool:
    """Whether *collection_id* is in the tenant namespace for this deployment."""
    return collection_id.startswith(f"{resource_prefix}-{environment}-{TENANT_COLLECTION_INFIX}")


def is_transient_collection_id(collection_id: str, resource_prefix: str, environment: str) -> bool:
    """Whether *collection_id* is in the transient (per-run) namespace."""
    return collection_id.startswith(f"{resource_prefix}-{environment}-{TRANSIENT_COLLECTION_INFIX}")


def _require(label: str, value: str) -> str:
    if not value or not value.strip():
        raise CollectionIdError(f"a face collection id requires {label}")
    return value.strip()


def _assert_legal(collection_id: str) -> None:
    if len(collection_id) > MAX_COLLECTION_ID_LENGTH:
        raise CollectionIdError(
            f"derived collection id is {len(collection_id)} characters, over "
            f"Rekognition's {MAX_COLLECTION_ID_LENGTH} limit: {collection_id!r}. "
            "Shorten the deployment resource prefix."
        )
    if not _LEGAL_COLLECTION_ID.match(collection_id):
        raise CollectionIdError(
            f"derived collection id {collection_id!r} is not [a-zA-Z0-9_.-]+ — the "
            "deployment prefix or environment carries a character Rekognition refuses"
        )
