"""Control-table sort keys for the identity feature (PersonaIdentity, tenant face indexes).

These rows live in ``entities-control`` under ``PK = TENANT#{tenant_id}`` (or the
reserved ``SYSTEM#TENANTS`` partition): they have a tenant or system lifetime, not
one entity's. Everything that belongs to a single entity — face profile and faces,
rollups and their ledger, evidence bindings, match exclusions, key art — lives in
that entity's ``entities-data`` partition with keys from
``shared_utilities.entity_keys``.

| Question | Path |
|---|---|
| Which index does an entity type enroll into | ``GetItem FACEINDEXROUTE#{type}`` |
| Is this vector registered, and to whom | ``Query FACEPTR#{collection}#`` |
| Which identities are homed in an index | ``Query FACEMEMBER#{collection}#`` |
| Whose evidence is this pointer | ``GetItem EVPTR#{modality}#{key}`` |
| Unowned vectors awaiting cleanup | ``Query ORPHANFACE#`` |
"""

from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------------------
# Prefixes
# ---------------------------------------------------------------------------

#: Tenant Rekognition collection registry. Code resolves collection ids through
#: this row, never by re-deriving them — the id is lossy (a sanitised slug plus a
#: hash), so re-derivation is not guaranteed to round-trip.
FACECOLLECTION: Final[str] = "FACECOLLECTION#"

#: Erasure completion record — the proof of completion an auditor asks for, and
#: what makes re-running an erasure idempotent.
ERASED: Final[str] = "ERASED#"

#: Reverse pointer — whose evidence is this. Doubles as the uniqueness constraint:
#: the attach transaction conditionally creates it, so one pointer binds one
#: identity per tenant, and "look up the person by the celebrity id" is a GetItem.
EVPTR: Final[str] = "EVPTR#"

#: Entity-type → face-index routing row. ONE row per
#: entity type is the uniqueness constraint: a type enrolls into at most one index,
#: and moving it is a delete + conditional put in one transaction rather than a
#: read-modify-write over a list on every index row.
FACEINDEXROUTE: Final[str] = "FACEINDEXROUTE#"

#: Index-erasure checkpoint / completion record. Separate
#: from ``ERASED#`` because that key is per ENTITY and this one is per COLLECTION;
#: sharing the prefix would let an entity id collide with a collection id.
FACEINDEXERASED: Final[str] = "FACEINDEXERASED#"

#: Tenant lifecycle projection. Lives on the reserved
#: :data:`SYSTEM_TENANTS_PK` partition — never under a tenant PK — because the
#: sweep enumerates ACROSS tenants and a tenant-partitioned row would need a scan.
#: Maintained from the tenants domain's lifecycle events; the entities service
#: never reads the tenants table.
TENANTLIFECYCLE: Final[str] = "TENANTLIFECYCLE#"

#: The per-tenant face-mint lease (a single row per tenant). ``POST
#: /entities/faces/resolve`` holds it while it re-searches the tenant's indexes and,
#: only on a miss, mints and enrolls — so two pipeline runs that both saw an unknown
#: person cannot BOTH mint them. Expiry is a field the acquire condition compares, not
#: a DynamoDB TTL (the table has none): a crashed holder's row is simply taken over.
FACEMINTLEASE: Final[str] = "FACEMINTLEASE#"

#: A face VECTOR with no ``FACE#`` row — stored in a tenant collection, owned by no
#: registered face. One row per (collection, face id). Written by the attach path when
#: it knows it left one (``IndexFaces`` succeeded, the row transaction did not; or the
#: post-index ambiguity backstop fired) and by the retention sweeper when its
#: collection scan finds one nothing reported. Erasure deletes an identity's recorded
#: orphans; the sweeper deletes any whose grace period has passed and that are still
#: unregistered. Without these rows a vector with no row was invisible to erasure —
#: "we erased that person" while their vector still matched every search.
ORPHANFACE: Final[str] = "ORPHANFACE#"

#: The tenant's voiceprint settings: one row per tenant,
#: ``identity.voiceprints`` and ``identity.voiceprintRetentionDays``. Under the tenant
#: PK, so a tenant's purge and erasure find it with the rest of its partition.
VOICESETTINGS: Final[str] = "VOICESETTINGS#"

#: The tenant's face switch (person-faces): one row per tenant with
#: ``faces``, ``face_retention_days``, ``face_cluster_unbound_retention_days`` and
#: ``identity_review_team_id``. Like ``VOICESETTINGS#`` it is never deleted by the purge
#: it triggers.
FACESETTINGS: Final[str] = "FACESETTINGS#"

#: One completion row per finished tenant face purge (person-faces), keyed by the
#: request time of the ``FacePurgeRequested`` it answers.
FACEPURGE: Final[str] = "FACEPURGE#"

#: One row per REGISTERED vector (collection, face id) naming its identity. Written
#: in the attach transaction and deleted on deactivation or erasure, so the orphan
#: sweeper reads registrations with one query instead of visiting every entity.
FACEPTR: Final[str] = "FACEPTR#"

#: One row per identity homed in a collection. Written with the first attach into
#: the collection and deleted when the profile is cleared, so index erasure and the
#: management count page members without visiting every entity.
FACEMEMBER: Final[str] = "FACEMEMBER#"

# --- The tenant voice registry ------------------------------------------
#
# One id per voice cluster across the tenant (``vs_{n}``). Every row below is purged
# together, by exactly :data:`VOICE_REGISTRY_PREFIXES`, when the switch leaves
# ``persistent`` and on tenant erasure. ``VOICESETTINGS#`` also starts with ``VOICE`` and
# is deliberately NOT one of them: it holds the switch the purge was triggered by.

#: One voice cluster: number, status (active, merging, merged, deleted), bound person,
#: folded card names, counts and a revision for conditional updates.
VOICECLUSTER: Final[str] = "VOICECLUSTER#"
#: One hour speaker's centroid contribution to a cluster (capped at 50 per cluster).
VOICECONTRIB: Final[str] = "VOICECONTRIB#"
#: One hour speaker ever resolved to a cluster, uncapped, so deletion finds every member.
VOICEMEMBER: Final[str] = "VOICEMEMBER#"
#: One hour speaker's resolution: its cluster at resolve time and its windows. The
#: idempotency key of a mint, the co-occurrence set and what the labels read starts from.
VOICEHOUR: Final[str] = "VOICEHOUR#"
#: Reverse pointer from an asset (hour or source) to its hour speakers, for asset purge.
VOICEASSET: Final[str] = "VOICEASSET#"
#: Cannot-link: two clusters whose hour speakers were heard in one window.
VOICECOOC: Final[str] = "VOICECOOC#"
#: Cannot-link: a person's "keep distinct" decision, or a split.
VOICENOTSAME: Final[str] = "VOICENOTSAME#"
#: Reverse pointer from a person to the clusters bound to them.
VOICEPERSON: Final[str] = "VOICEPERSON#"
#: An open question for a reviewer (same voice, name conflict, refused merge, …).
VOICEPROPOSAL: Final[str] = "VOICEPROPOSAL#"
#: The tenant's cluster-number counter (``ADD``).
VOICECOUNTER: Final[str] = "VOICECOUNTER#"
#: The per-tenant mint lease, with the clusters minted in the last 120 s.
VOICEMINTLEASE: Final[str] = "VOICEMINTLEASE#"

#: Exactly the rows the registry purge deletes. Never ``VOICESETTINGS#``.
VOICE_REGISTRY_PREFIXES: Final[tuple[str, ...]] = (
    VOICECLUSTER,
    VOICECONTRIB,
    VOICEMEMBER,
    VOICEHOUR,
    VOICEASSET,
    VOICECOOC,
    VOICENOTSAME,
    VOICEPERSON,
    VOICEPROPOSAL,
    VOICECOUNTER,
    VOICEMINTLEASE,
)

# --- The tenant face-cluster registry (person-faces) ---------------------
#
# One id per face cluster across the tenant (``fc_{n}``). Every row below is purged
# together, by exactly :data:`FACE_REGISTRY_PREFIXES`, when the face switch leaves
# ``persistent`` and on tenant erasure. ``FACESETTINGS#`` is not one of them, and
# ``FACEPROPOSAL#`` is closed (``close_all_open``) and deleted separately.
# ``FCMEMBER#`` is not ``FACEMEMBER#``, which the face indexes use per collection.

#: One face cluster: number, status, merged_into, bound person, folded card names, counts
#: and a revision for conditional updates.
FACECLUSTER: Final[str] = "FACECLUSTER#"
#: One hour or asset face's share of a cluster: up to 3 Rekognition face ids and crops.
FACECONTRIB: Final[str] = "FACECONTRIB#"
#: A Rekognition face id in the registry collection → its current cluster.
FACEVEC: Final[str] = "FACEVEC#"
#: Uncapped membership of one hour or asset face, so deletion finds every member.
FCMEMBER: Final[str] = "FCMEMBER#"
#: One hour or asset face's resolution: its cluster at resolve time, frames and status.
FACEHOURREF: Final[str] = "FACEHOURREF#"
#: Reverse pointer from an asset (scope or source) to its faces, for asset purge.
FACEASSET: Final[str] = "FACEASSET#"
#: Cannot-link: two clusters seen in one frame.
FACECOOC: Final[str] = "FACECOOC#"
#: Cannot-link: a reviewer's keep-distinct, or a split.
FACENOTSAME: Final[str] = "FACENOTSAME#"
#: A reviewer's "this face is not that person".
FACENOTPERSON: Final[str] = "FACENOTPERSON#"
#: Reverse pointer from a person to the clusters bound to them.
FACEPERSON: Final[str] = "FACEPERSON#"
#: The tenant's face-cluster number counter (``ADD``) and active-cluster count.
FACECOUNTER: Final[str] = "FACECOUNTER#"
#: The per-tenant mint lease, with the clusters minted in the last 120 s.
FACECLUSTERLEASE: Final[str] = "FACECLUSTERLEASE#"
#: The registry collection's claim and status row.
FACECLUSTERCOLL: Final[str] = "FACECLUSTERCOLL#"

#: Exactly the rows the face-registry purge deletes. Never ``FACESETTINGS#``.
FACE_REGISTRY_PREFIXES: Final[tuple[str, ...]] = (
    FACECLUSTER,
    FACECONTRIB,
    FACEVEC,
    FCMEMBER,
    FACEHOURREF,
    FACEASSET,
    FACECOOC,
    FACENOTSAME,
    FACENOTPERSON,
    FACEPERSON,
    FACECOUNTER,
    FACECLUSTERLEASE,
    FACECLUSTERCOLL,
)

# --- Identity proposals (person-faces) ---------------------------------------------
#
# Every proposal row is the domain record of an open question for a reviewer; the Reviews
# service's ``identity.proposal`` item is the queue entry, created from
# ``IdentityProposalOpened`` (the outbox in ``infra/proposal_outbox.py``).

#: A face proposal (``face.*`` kinds), written by the face-cluster registry.
FACEPROPOSAL: Final[str] = "FACEPROPOSAL#"
#: A ``name.variant`` proposal, keyed by the two person ids sorted and joined with ``~``.
NAMEPROPOSAL: Final[str] = "NAMEPROPOSAL#"
#: An ``evidence.conflict`` proposal, keyed by scope and subject (the decision point).
EVIDENCEPROPOSAL: Final[str] = "EVIDENCEPROPOSAL#"
#: A reviewer's decision for one subject under one assignment id:
#: ``HUMANDECISION#{scope}#{assignmentId}#{subject}``, read by the decision point.
HUMANDECISION: Final[str] = "HUMANDECISION#"

#: The proposal prefixes a purge or an erasure closes before it deletes.
IDENTITY_PROPOSAL_PREFIXES: Final[tuple[str, ...]] = (
    VOICEPROPOSAL,
    FACEPROPOSAL,
    NAMEPROPOSAL,
    EVIDENCEPROPOSAL,
)

#: The partition the lifecycle projection lives on. ``SYSTEM#`` rather than
#: ``TENANT#`` so no tenant id can ever collide with it (tenant ids are
#: ``[a-z0-9-]+``; ``#`` is not permitted).
SYSTEM_TENANTS_PK: Final[str] = "SYSTEM#TENANTS"
#: The partition of entities-owned transient face collections (person-faces):
#: ``TRANSIENTFACE#{collectionId}`` rows, one per collection, so the sweeper lists
#: them across tenants in one query. Each row carries its ``tenant_id``.
SYSTEM_TRANSIENT_FACES_PK: Final[str] = "SYSTEM#TRANSIENTFACES"
TRANSIENTFACE: Final[str] = "TRANSIENTFACE#"

#: A face crop the retention sweeper (pass 7) still owes a delete: written before the
#: face is detached and removed once the crop is gone, so a failed crop delete is retried
#: on every later run whatever the tenant's retention setting becomes.
FACECROPPENDING: Final[str] = "FACECROPPENDING#"
#: Every prefix above. The disjointness test asserts against this list, so a new
#: prefix is covered the moment it is added here.
ALL_IDENTITY_PREFIXES: Final[tuple[str, ...]] = (
    FACECOLLECTION,
    ERASED,
    EVPTR,
    FACEINDEXROUTE,
    FACEINDEXERASED,
    TENANTLIFECYCLE,
    FACEMINTLEASE,
    ORPHANFACE,
    VOICESETTINGS,
    FACESETTINGS,
    FACEPURGE,
    FACEPTR,
    FACEMEMBER,
    *VOICE_REGISTRY_PREFIXES,
    *FACE_REGISTRY_PREFIXES,
    FACEPROPOSAL,
    NAMEPROPOSAL,
    EVIDENCEPROPOSAL,
    HUMANDECISION,
    TRANSIENTFACE,
    FACECROPPENDING,
)

# ---------------------------------------------------------------------------
# Key builders
# ---------------------------------------------------------------------------


def _reject_hash(*parts: str) -> None:
    """Refuse an id containing ``#``.

    Every key below is ``#``-delimited, so an id carrying one can forge a
    different key — an id of ``a#FACEPTR#b`` would write into another
    tenant's face registrations. Cheap to check, and the alternative is a tenant-scoped
    injection.
    """
    for part in parts:
        if not part or "#" in part:
            raise ValueError(f"id segment {part!r} must be non-empty and contain no '#'")


def face_settings_sk() -> str:
    """The tenant's face switch row (one per tenant, under the tenant PK)."""
    return FACESETTINGS


def face_purge_sk(requested_at: str) -> str:
    """The completion row of one tenant face purge."""
    _reject_hash(requested_at)
    return f"{FACEPURGE}{requested_at}"


def name_pair_key(entity_a: str, entity_b: str) -> str:
    """The two person ids sorted and joined with ``~``, so a pair is proposed once."""
    _reject_hash(entity_a, entity_b)
    if "~" in entity_a or "~" in entity_b:
        raise ValueError("an entity id may not contain '~'")
    first, second = sorted((entity_a, entity_b))
    return f"{first}~{second}"


def name_proposal_sk(pair_key: str) -> str:
    _reject_hash(pair_key)
    return f"{NAMEPROPOSAL}{pair_key}"


def face_proposal_sk(proposal_id: str) -> str:
    _reject_hash(proposal_id)
    return f"{FACEPROPOSAL}{proposal_id}"


def evidence_proposal_sk(scope: str, subject: str) -> str:
    """``EVIDENCEPROPOSAL#{hour or asset}#{subject}``; *subject* names the hour speaker or
    face and the persons in conflict (the caller builds it from its own ids)."""
    _reject_hash(scope, subject)
    return f"{EVIDENCEPROPOSAL}{scope}#{subject}"


def human_decision_sk(scope: str, assignment_id: str, subject: str) -> str:
    """``HUMANDECISION#{scope}#{assignmentId}#{subject}`` (``S{h}`` or ``F{n}``)."""
    _reject_hash(scope, assignment_id, subject)
    return f"{HUMANDECISION}{scope}#{assignment_id}#{subject}"


def voice_settings_sk() -> str:
    """The tenant's single voiceprint-settings row."""
    return VOICESETTINGS


def face_collection_sk(collection_id: str) -> str:
    _reject_hash(collection_id)
    return f"{FACECOLLECTION}{collection_id}"


def erased_sk(entity_id: str) -> str:
    _reject_hash(entity_id)
    return f"{ERASED}{entity_id}"


def evidence_pointer_sk(modality: str, evidence_key: str) -> str:
    """Reverse pointer row — whose evidence is this. A GetItem, not a Query:
    the pointer is exact by construction, so there is nothing to range over.
    """
    _reject_hash(modality, evidence_key)
    return f"{EVPTR}{modality}#{evidence_key}"


def face_index_route_sk(entity_type_id: str) -> str:
    """The routing row for one entity type — a GetItem, because there is one."""
    _reject_hash(entity_type_id)
    return f"{FACEINDEXROUTE}{entity_type_id}"


def face_index_erased_sk(collection_id: str) -> str:
    _reject_hash(collection_id)
    return f"{FACEINDEXERASED}{collection_id}"


def tenant_lifecycle_sk(tenant_id: str) -> str:
    _reject_hash(tenant_id)
    return f"{TENANTLIFECYCLE}{tenant_id}"


def face_mint_lease_sk() -> str:
    """The tenant's one face-mint lease row. The tenant is already the partition key."""
    return f"{FACEMINTLEASE}mint"


def orphan_face_sk(collection_id: str, face_id: str) -> str:
    """One orphaned vector — keyed by where it lives, since its owner may be unknown."""
    _reject_hash(collection_id, face_id)
    return f"{ORPHANFACE}{collection_id}#{face_id}"


def face_crop_pending_sk(entity_id: str, face_id: str) -> str:
    _reject_hash(entity_id, face_id)
    return f"{FACECROPPENDING}{entity_id}#{face_id}"


def face_pointer_sk(collection_id: str, face_id: str) -> str:
    _reject_hash(collection_id, face_id)
    return f"{FACEPTR}{collection_id}#{face_id}"


def face_pointer_prefix(collection_id: str | None = None) -> str:
    if collection_id is None:
        return FACEPTR
    _reject_hash(collection_id)
    return f"{FACEPTR}{collection_id}#"


def face_member_sk(collection_id: str, entity_id: str) -> str:
    _reject_hash(collection_id, entity_id)
    return f"{FACEMEMBER}{collection_id}#{entity_id}"


def face_member_prefix(collection_id: str) -> str:
    _reject_hash(collection_id)
    return f"{FACEMEMBER}{collection_id}#"


# --- Voice registry ----------------------------------------------------


def voice_cluster_sk(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{VOICECLUSTER}{cluster_id}"


def voice_contrib_sk(cluster_id: str, hour_id: str, assignment_id: str, speaker: str) -> str:
    _reject_hash(cluster_id, hour_id, assignment_id, speaker)
    return f"{VOICECONTRIB}{cluster_id}#{hour_id}#{assignment_id}#{speaker}"


def voice_contrib_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{VOICECONTRIB}{cluster_id}#"


def voice_member_sk(cluster_id: str, hour_id: str, assignment_id: str, speaker: str) -> str:
    _reject_hash(cluster_id, hour_id, assignment_id, speaker)
    return f"{VOICEMEMBER}{cluster_id}#{hour_id}#{assignment_id}#{speaker}"


def voice_member_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{VOICEMEMBER}{cluster_id}#"


def voice_hour_sk(hour_id: str, assignment_id: str, speaker: str) -> str:
    _reject_hash(hour_id, assignment_id, speaker)
    return f"{VOICEHOUR}{hour_id}#{assignment_id}#{speaker}"


def voice_hour_prefix(hour_id: str) -> str:
    _reject_hash(hour_id)
    return f"{VOICEHOUR}{hour_id}#"


def voice_asset_sk(asset_id: str, hour_id: str, assignment_id: str, speaker: str) -> str:
    _reject_hash(asset_id, hour_id, assignment_id, speaker)
    return f"{VOICEASSET}{asset_id}#{hour_id}#{assignment_id}#{speaker}"


def voice_asset_prefix(asset_id: str) -> str:
    _reject_hash(asset_id)
    return f"{VOICEASSET}{asset_id}#"


def voice_cooc_sk(cluster_a: str, cluster_b: str) -> str:
    """One direction of the cannot-link row of a pair heard in one window.

    Directional: the registry writes both directions, so a cluster's rows are one prefix
    query and a merge can carry them to its survivor.
    """
    _reject_hash(cluster_a, cluster_b)
    return f"{VOICECOOC}{cluster_a}#{cluster_b}"


def voice_notsame_sk(cluster_a: str, cluster_b: str) -> str:
    """One direction of a "keep distinct" or split row (written in both directions)."""
    _reject_hash(cluster_a, cluster_b)
    return f"{VOICENOTSAME}{cluster_a}#{cluster_b}"


def voice_cooc_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{VOICECOOC}{cluster_id}#"


def voice_notsame_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{VOICENOTSAME}{cluster_id}#"


def voice_person_sk(person_id: str, cluster_id: str) -> str:
    _reject_hash(person_id, cluster_id)
    return f"{VOICEPERSON}{person_id}#{cluster_id}"


def voice_person_prefix(person_id: str) -> str:
    _reject_hash(person_id)
    return f"{VOICEPERSON}{person_id}#"


def voice_proposal_sk(proposal_id: str) -> str:
    _reject_hash(proposal_id)
    return f"{VOICEPROPOSAL}{proposal_id}"


def voice_counter_sk() -> str:
    """The tenant's one cluster-number counter row."""
    return f"{VOICECOUNTER}clusters"


def voice_mint_lease_sk() -> str:
    """The tenant's one voice-mint lease row."""
    return f"{VOICEMINTLEASE}mint"


# --- Face-cluster registry (person-faces) -------------------------------------------


def face_cluster_sk(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FACECLUSTER}{cluster_id}"


def face_contrib_sk(cluster_id: str, scope: str, assignment_id: str, face: str) -> str:
    _reject_hash(cluster_id, scope, assignment_id, face)
    return f"{FACECONTRIB}{cluster_id}#{scope}#{assignment_id}#{face}"


def face_contrib_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FACECONTRIB}{cluster_id}#"


def face_vec_sk(face_id: str) -> str:
    _reject_hash(face_id)
    return f"{FACEVEC}{face_id}"


def fc_member_sk(cluster_id: str, scope: str, assignment_id: str, face: str) -> str:
    _reject_hash(cluster_id, scope, assignment_id, face)
    return f"{FCMEMBER}{cluster_id}#{scope}#{assignment_id}#{face}"


def fc_member_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FCMEMBER}{cluster_id}#"


def face_hour_ref_sk(scope: str, assignment_id: str, face: str) -> str:
    _reject_hash(scope, assignment_id, face)
    return f"{FACEHOURREF}{scope}#{assignment_id}#{face}"


def face_hour_ref_prefix(scope: str) -> str:
    _reject_hash(scope)
    return f"{FACEHOURREF}{scope}#"


def face_asset_sk(asset_id: str, scope: str, assignment_id: str, face: str) -> str:
    _reject_hash(asset_id, scope, assignment_id, face)
    return f"{FACEASSET}{asset_id}#{scope}#{assignment_id}#{face}"


def face_asset_prefix(asset_id: str) -> str:
    _reject_hash(asset_id)
    return f"{FACEASSET}{asset_id}#"


def face_cooc_sk(cluster_a: str, cluster_b: str) -> str:
    """One direction of the cannot-link row of two clusters seen in one frame."""
    _reject_hash(cluster_a, cluster_b)
    return f"{FACECOOC}{cluster_a}#{cluster_b}"


def face_cooc_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FACECOOC}{cluster_id}#"


def face_notsame_sk(cluster_a: str, cluster_b: str) -> str:
    """One direction of a keep-distinct or split row (written in both directions)."""
    _reject_hash(cluster_a, cluster_b)
    return f"{FACENOTSAME}{cluster_a}#{cluster_b}"


def face_notsame_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FACENOTSAME}{cluster_id}#"


def face_notperson_sk(cluster_id: str, person_id: str) -> str:
    _reject_hash(cluster_id, person_id)
    return f"{FACENOTPERSON}{cluster_id}#{person_id}"


def face_notperson_prefix(cluster_id: str) -> str:
    _reject_hash(cluster_id)
    return f"{FACENOTPERSON}{cluster_id}#"


def face_person_sk(person_id: str, cluster_id: str) -> str:
    _reject_hash(person_id, cluster_id)
    return f"{FACEPERSON}{person_id}#{cluster_id}"


def face_person_prefix(person_id: str) -> str:
    _reject_hash(person_id)
    return f"{FACEPERSON}{person_id}#"


def face_counter_sk() -> str:
    """The tenant's one face-cluster counter row."""
    return f"{FACECOUNTER}clusters"


def face_cluster_lease_sk() -> str:
    """The tenant's one face-cluster mint lease row."""
    return f"{FACECLUSTERLEASE}mint"


def face_cluster_coll_sk() -> str:
    """The tenant's one registry-collection row."""
    return f"{FACECLUSTERCOLL}registry"


def human_decision_prefix(scope: str, assignment_id: str) -> str:
    """Every human decision of one scope under one assignment id."""
    _reject_hash(scope, assignment_id)
    return f"{HUMANDECISION}{scope}#{assignment_id}#"


def human_decision_scope_prefix(scope: str) -> str:
    """Every human decision of one scope (asset purge)."""
    _reject_hash(scope)
    return f"{HUMANDECISION}{scope}#"


def transient_face_pk() -> str:
    """``SYSTEM#TRANSIENTFACES`` — the reserved partition of transient face collections."""
    return SYSTEM_TRANSIENT_FACES_PK


def transient_face_sk(collection_id: str) -> str:
    """``TRANSIENTFACE#{collectionId}``."""
    return f"{TRANSIENTFACE}{collection_id}"
