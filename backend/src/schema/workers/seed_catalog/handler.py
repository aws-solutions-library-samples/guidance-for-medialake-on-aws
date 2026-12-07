"""Seed the catalog — the platform's fields, blocks, profiles and axis — into DynamoDB.

`domain/catalog.py` declares the canonical fields, system blocks and `mediaType` profiles, and
before this seeder **nothing wrote any of it to a table**. On a deployed environment the effect was total:
`GET /schemas/fields|blocks|profiles` answered `items: 0` and
`POST /schemas/compositions/resolve` refused with `SCHEMA-001` because no profile resolved. A
tenant could author its own fields (that path works end to end), and everything the platform
ships was absent.

WHERE THE RECORDS GO
--------------------
Into the ``SYSTEM`` sentinel partition — **once**, not once per tenant. That is the whole point
of the redesign: one declaration of `duration`, not fifty. The repository's
`_get_with_system_fallback` / `_list_with_system` merge it into every tenant's reads, with the
tenant's own records shadowing the catalog's.

Writing a copy per tenant was the alternative and it is the duplication this service exists to
remove: a platform field addition would then have to touch every tenant partition, and the
copies would drift the first time one write failed.

ADDITIVE, WITH ONE DECLARED EXCEPTION
------------------------------------
Every write is a conditional put or an idempotent no-op:

* a **field** is written only if absent — never updated. A published major snapshots its
  fields, so mutating a field in place would change what an already-published major means, and
  a type change is a breaking mapping change that would need a reindex. New fields are added;
  existing ones are left exactly as they are.
* a **block version** is written only if absent, and published majors are immutable by
  contract (`SCHEMA-048`). Re-running never rewrites one.
* a **profile's mounts** are added, never removed. A mount removal is a breaking change to the
  compiled artifact for every asset of that media type.
* a **new catalog major** is followed: when `catalog.py` declares a higher major for a system
  block, the new major is published beside the old one, the block's `latest_major` moves up,
  and the SYSTEM profiles' mounts of that block move to it. Never down, and never a tenant's
  mount — a tenant pinning the old major keeps it. Without this a major bump deployed inert:
  the new version was written and nothing pointed at it.
* the **mediaType axis's value set** is kept equal to the catalog's profile values. It is
  platform-owned and derived (one value per profile), and it was written once and never again:
  an environment seeded before a profile was added never learned its value, and one seeded
  before a profile was retired kept offering it.

So re-running on a later deploy adds what is new and leaves everything else alone. Nothing here
can produce a change that requires a reindex, which is the property that makes it safe to run
this on every deploy rather than once.

WHAT IT REMOVES, AND WHAT IT NEVER WILL
---------------------------------------
It removes exactly the profiles listed in `catalog.RETIRED_PROFILES` — the profile row and every
mount under it, in the SYSTEM partition — and nothing else. Removal is DECLARED, never inferred:
the retired seeder's reverse pass (archive whatever the catalog no longer mentions) is the shape that
cannot be safe here, because a typo or a partial deploy would read as "retire everything".

Fields and blocks are never removed. A block's fields are pinned by published majors that
outlive any catalog edit, and stored metadata is keyed by block namespace; see
`RETIRED_PROFILES` for why profiles are the one kind that can go, and
`openwiki/runbooks/runbook-schema-catalog-changes.md` for the procedure.

Traceability: SCHEMA-048.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.block_compiler import compile_block_major, compute_artifact_hash
from domain.catalog import (
    CANONICAL_FIELDS,
    PROFILES,
    RETIRED_PROFILES,
    SEGMENT_LANE_MOUNTS,
    SYSTEM_BLOCKS,
    block_by_namespace,
    lane_mount_id,
)
from domain.events import BlockVersionPublished
from domain.mapping_generator import mapping_for_block_major
from domain.records import (
    Axis,
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Mount,
    Presentation,
    SchemaProfile,
)
from domain.vocabulary import Origin, Scope, VersionStatus
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.events import publish_recorded
from infra.events import record as record_event
from infra.record_repository import RecordRepository

from shared_utilities import background_middleware
from shared_utilities.outbox import OutboxEntry
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The axis every seeded profile binds. A stable, OPAQUE id.
#:
#: `catalog.CatalogProfile.axis` is the readable string `"mediaType"`, and the axis route
#: refuses a readable id (`SCHEMA-040`: "an id derivable from a block and a field name is one
#: that code will eventually parse"). So the catalog as declared could NOT be created through
#: the API it seeds; found by asking whether the shipped catalog satisfies the shipped
#: validators.
#:
#: Resolved here rather than in `catalog.py` because the readable name is what the catalog
#: *means* (`axis="mediaType"` is legible to a reader) while the stored record needs an opaque
#: key. Fixed rather than random so re-running is idempotent and every environment agrees.
MEDIA_TYPE_AXIS_ID = "axs-00000000-0000-4000-8000-00000000ed1a"

_SEEDER = "system:catalog-seeder"


def _capability_floor(field: Any) -> Capability:
    """The declared capability, as the record's floor.

    A *floor* rather than a ceiling: a mount may narrow it (`_capability_with_floor` forces
    `editable=False` for a technical group at a representation position) but never widen it.
    """
    return Capability(
        editable=field.editable,
        searchable=field.searchable,
        filterable=field.filterable,
        sortable=field.sortable,
        match_strategies=list(field.match or ()),
    )


def _needs_item_type_backfill(catalog_field: Any, stored: Any) -> bool:
    """Whether a stored array field is missing the ``items`` the catalog now declares.

    Deliberately narrow. It returns True only when the catalog declares an item type, the stored
    record is the same array type, and the stored record has no ``items`` at all — so it can complete
    an unmappable declaration and can never retype or re-narrow a complete one.
    """
    wanted = (catalog_field.constraints or {}).get("items")
    if not wanted:
        return False
    if str(getattr(stored, "type", "")) != "array":
        return False
    return not (stored.constraints or {}).get("items")


def _needs_vocabulary_widening(catalog_field: Any, stored: Any) -> bool:
    """Whether a stored closed ``enum`` lacks values the catalog now declares for it.

    The second COMPLETION, as narrow as the first. True only when both are ``enum`` fields,
    both are closed, and the stored values are a strict subset of the catalog's: every value
    that was valid stays valid, so no published major's meaning narrows and no stored row
    becomes invalid. A removed or renamed value never matches, so this cannot retype or
    re-narrow anything. Majors already published keep their own snapshot; a new major snapshots
    the widened record (``audio.speaker-turns`` 2 gained ``name_card`` and ``voice_match``).
    """
    if str(getattr(stored, "type", "")) != "enum" or catalog_field.field_type != "enum":
        return False
    wanted = (catalog_field.constraints or {}).get("enum")
    have = (stored.constraints or {}).get("enum")
    if not wanted or not have:
        return False
    return set(have) < set(wanted)


def _seed_fields(
    repository: RecordRepository, now: str, stored_fields: dict[str, Field]
) -> dict[str, int]:
    """Write every canonical field that is not already present, and complete an incomplete one.

    ``stored_fields`` is filled with the record each field id now has in the table (read,
    completed or written by this pass), which is what the block pass snapshots.
    """
    added = skipped = completed = 0
    for catalog_field in CANONICAL_FIELDS:
        stored = repository.get_field(SYSTEM_TENANT_ID, catalog_field.field_id)
        if stored is not None:
            # Never updated in place: a published major snapshots its fields, so changing a
            # field's type or capability would change what that major already means — and a
            # type change is a breaking mapping change needing a reindex.
            #
            # **One exception, and it is a COMPLETION rather than a change.** An ``array`` field
            # with no ``items`` constraint cannot be mapped at all — arrays are implicit in
            # OpenSearch, so an array's mapping IS its item's mapping — so such a field is stored,
            # declared, mounted, and permanently unqueryable. `tags` and `keywords` shipped that
            # way, and the announcement introduced above failed on both of their blocks: the
            # catalog declaration was corrected, the stored records were skipped as "already
            # present", and the mapping still could not be generated.
            #
            # Backfilling ``items`` changes no type and no capability. It does not alter what any
            # published major means, because a major that could not be mapped described nothing
            # queryable to begin with. Restricted to a MISSING items on an array: a field that
            # already declares one is left alone, so this can never silently retype anything.
            #
            # The same holds for an additive widening of a closed vocabulary
            # (`_needs_vocabulary_widening`): a superset changes no type and invalidates no value.
            if _needs_item_type_backfill(catalog_field, stored) or _needs_vocabulary_widening(
                catalog_field, stored
            ):
                stored = stored.model_copy(
                    update={
                        "constraints": {
                            **(stored.constraints or {}),
                            **catalog_field.constraints,
                        },
                        "updated_at": now,
                    }
                )
                repository.put_field(
                    SYSTEM_TENANT_ID,
                    stored,
                    # An UPDATE of a record that exists. `expect_new=True` (the default) is a
                    # conditional put that refuses an existing id with SCHEMA-042, which is right
                    # for a create and wrong for the one completion this seeder is allowed to make.
                    expect_new=False,
                )
                completed += 1
            else:
                skipped += 1
            stored_fields[catalog_field.field_id] = stored
            continue
        constraints: dict[str, Any] = {}
        # An array's item type, spelled the way `Field.constraints` spells it. Without it the
        # mapping generator refuses the declaration — correctly, since an array's mapping IS its
        # item's mapping — and the field is stored, declared, and permanently unqueryable.
        constraints.update(catalog_field.constraints)
        record = Field(
            field_id=catalog_field.field_id,
            type=catalog_field.field_type,
            origin=Origin.SYSTEM,
            display_name=catalog_field.display_name,
            description=catalog_field.description,
            unit=catalog_field.unit,
            constraints=constraints,
            capability_floor=_capability_floor(catalog_field),
            # Immutable: a tenant may not edit a platform field, and the seeder may not
            # either — that is what makes a published major's snapshot trustworthy.
            immutable=True,
            created_at=now,
            updated_at=now,
            created_by=_SEEDER,
        )
        repository.put_field(SYSTEM_TENANT_ID, record)
        stored_fields[catalog_field.field_id] = record
        added += 1
    return {
        "added": added,
        "skipped": skipped,
        # Reported separately from `added` and `skipped`, because it is neither: the record existed
        # and was corrected in a way that changes no type and no capability.
        "completed": completed,
    }


def _seed_blocks(
    repository: RecordRepository, now: str, stored_fields: dict[str, Field]
) -> dict[str, int]:
    """Write every system block and its single published major.

    ``stored_fields`` is the field pass's record per id, so a major snapshots exactly what
    that pass left in the table.
    """
    blocks_added = blocks_skipped = versions_added = versions_skipped = majors_advanced = 0
    claims_added = claims_skipped = 0
    announced = announce_failures = announce_pending = 0
    names = {f.field_id: f.name for f in CANONICAL_FIELDS}

    for catalog_block in SYSTEM_BLOCKS:
        block_record = _block_record(catalog_block, now)
        if repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id) is None:
            # The catalog's major IS the published one, so the block's counter starts there
            # (`_block_record`). Left at 0 the next authored major would collide with the
            # seeded one and overwrite an immutable record.
            repository.put_block(SYSTEM_TENANT_ID, block_record)
            blocks_added += 1
        else:
            stored_block = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
            if stored_block is not None and stored_block.latest_major < catalog_block.major:
                repository.put_block(
                    SYSTEM_TENANT_ID,
                    stored_block.model_copy(
                        update={"latest_major": catalog_block.major, "updated_at": now}
                    ),
                )
                majors_advanced += 1
                logger.info(
                    "Advanced system block to the catalog's major",
                    extra={
                        "namespace": catalog_block.namespace,
                        "from_major": stored_block.latest_major,
                        "to_major": catalog_block.major,
                    },
                )
            else:
                blocks_skipped += 1

        # The namespace CLAIM, always — not only alongside a fresh block.
        #
        # **The claim row is the only thing that reserves a namespace, and the seeder used to skip
        # it entirely.** `claim_namespace` is what `POST /schemas/blocks` calls, so every
        # API-authored block held one and none of the fourteen catalog blocks did. The platform's
        # namespaces were therefore unreserved: a tenant could create its own block at
        # `technical.video` and the guard that exists to refuse that had nothing to read. Verified
        # live — `201`, twice, once before the guard was written and once after, because the guard
        # was never the missing half.
        #
        # A namespace IS the identity and the generated mapping path, so two blocks at one
        # namespace write into the same `metadata.{namespace}.*` path in a shared index.
        #
        # Outside the `blocks_added` branch on purpose. Claims and blocks are separate rows and an
        # environment seeded before this existed has the blocks and not the claims, so gating the
        # claim on the block being new would leave exactly those environments unreserved forever.
        #
        # Read-before-write so a re-run writes NOTHING, which is the seeder's whole contract — a
        # re-claim is idempotent at the conditional put, but it is still a write, and fourteen of
        # them on every deploy would break the "second run changes nothing" property the tests
        # assert and an operator reads the counters for. The read is an optimisation only:
        # `claim_namespace`'s conditional put is still what makes it correct, so losing a race here
        # costs a refused claim, not a wrong one. A claim held by a DIFFERENT block is passed
        # through to `claim_namespace` rather than skipped, so it raises instead of being ignored.
        if repository.get_namespace_claim(SYSTEM_TENANT_ID, catalog_block.namespace) != (
            catalog_block.block_id
        ):
            repository.claim_namespace(
                SYSTEM_TENANT_ID, catalog_block.namespace, catalog_block.block_id
            )
            claims_added += 1
        else:
            claims_skipped += 1

        references = [
            BlockFieldReference(
                field_id=field_id,
                name=names[field_id],
                required=names[field_id] in catalog_block.required,
            )
            for field_id in catalog_block.field_ids
        ]
        snapshot = _snapshot_or_refuse(stored_fields, catalog_block, references)

        existing = repository.get_block_version(
            SYSTEM_TENANT_ID, catalog_block.block_id, catalog_block.major
        )
        version = (
            _version_record(catalog_block, block_record, references, snapshot, now)
            if existing is None
            else existing
        )
        # The announcement is recorded in the outbox in the SAME transaction as a new major
        # ; for a major an earlier run wrote, the row is recorded alone. Either way the
        # outbox relay publishes whatever this run's publish below could not.
        announcement = _seeded_announcement(
            catalog_block, block_record, version, references, snapshot
        )
        outbox = [announcement] if announcement is not None else []
        if existing is None:
            repository.put_block_version(SYSTEM_TENANT_ID, version, outbox=outbox)
            versions_added += 1
        else:
            versions_skipped += 1
            repository.record_events(outbox)

        # ── Announce the major, ALWAYS ────────────────────────────────────────────────
        #
        # **This is what makes the seeded catalog actually work, and it was missing entirely.**
        # Writing the records is not publishing them. `BlockVersionPublished` is the one signal
        # that drives both consumers, and the seeder emitted nothing — so on a fresh deployment:
        #
        #   * the projections are `dynamic: false` and the static mapping declares only
        #     `metadata.technical.*`, so **none** of the other seeded namespaces' fields were in the
        #     index mapping. A value written to an undeclared path is accepted, stored in `_source`,
        #     and never indexed — it reads as missing data, not as a failure.
        #   * the four seeded SEGMENT lanes had **no eligibility row**, so the segment indexer
        #     refused every row with `NamespaceEligibilityUnknown` and no segment could ever be
        #     indexed. Verified live: zero rows in the eligibility partition on a from-zero deploy.
        #
        # Both consumers were already built and wired to this event. Only the platform's own
        # fourteen blocks never sent it, because the seeder writes records directly rather than
        # going through the publish route that announces.
        #
        # Emitted OUTSIDE the `existing is None` branch, for the same reason the namespace claim is:
        # an environment seeded before this existed has the versions and neither the mappings nor
        # the eligibility, so gating the announcement on the version being new would leave exactly
        # those environments dark forever. Both consumers are idempotent — `put_mapping` plus a
        # read-back verify, and a revision-guarded conditional upsert — so re-announcing is a
        # no-op that self-heals.
        if announcement is None:
            announce_failures += 1
        else:
            announced += 1
            announce_pending += publish_recorded(outbox)

    return {
        "blocks_added": blocks_added,
        "blocks_skipped": blocks_skipped,
        # A system block whose catalog major is now higher than the stored latest_major.
        "majors_advanced": majors_advanced,
        "versions_added": versions_added,
        "versions_skipped": versions_skipped,
        # Reported separately from blocks because they are separate rows with separate histories:
        # an environment seeded before the claim existed reports `blocks_skipped: 14` alongside
        # `claims_added: 14`, which is exactly the backfill an operator wants to see happen once.
        "claims_added": claims_added,
        "claims_skipped": claims_skipped,
        # The propagation counters. `announced` is what makes the catalog queryable and its
        # segment lanes indexable; a non-zero `announce_failures` means some namespace will
        # silently accept values it never indexes, which is the failure mode worth an alarm.
        "announced": announced,
        "announce_failures": announce_failures,
        # Recorded but refused by the bus on this run: the outbox relay publishes them.
        "announce_pending": announce_pending,
    }


def _block_record(catalog_block: Any, now: str) -> Block:
    """The block record a catalog entry describes, ontology half included.

    An ontology block's display name and presentation come from the catalog; an asset or
    segment block is labelled by its namespace and carries only its presentation group.
    """
    if catalog_block.presentation is not None:
        presentation = catalog_block.presentation.model_copy(
            update={"group": catalog_block.presentation_group}
        )
    else:
        presentation = Presentation(group=catalog_block.presentation_group)
    return Block(
        block_id=catalog_block.block_id,
        namespace=catalog_block.namespace,
        plane=catalog_block.plane,
        origin=Origin.SYSTEM,
        scope=Scope(catalog_block.scope),
        display_name=catalog_block.display_name or catalog_block.namespace,
        description=catalog_block.description,
        extension_slot=catalog_block.extension_slot,
        presentation=presentation,
        latest_major=catalog_block.major,
        created_at=now,
        updated_at=now,
        created_by=_SEEDER,
    )


def _snapshot_or_refuse(
    stored_fields: dict[str, Field], catalog_block: Any, references: list[Any]
) -> list[Any]:
    """The stored field records a block major freezes. Refuses a missing one.

    A reference that resolved to no stored field used to be dropped, which published a major
    with fewer fields than the catalog declares and no error anywhere. The field pass runs
    first and records every field it read or wrote, so a miss is a seeder or catalog defect.
    """
    snapshot = []
    for reference in references:
        record = stored_fields.get(reference.field_id)
        if record is None:
            raise RuntimeError(
                f"Seeded block {catalog_block.namespace!r} references field "
                f"{reference.name!r} ({reference.field_id}) that is not stored"
            )
        snapshot.append(record)
    return snapshot


def _version_record(
    catalog_block: Any,
    block_record: Block,
    references: list[Any],
    snapshot: list[Any],
    now: str,
) -> BlockVersion:
    """The single published major a catalog entry declares, with its artifact hash."""
    version = BlockVersion(
        block_id=catalog_block.block_id,
        major=catalog_block.major,
        # ACTIVE, not draft: the catalog's majors are what profiles mount, and a draft
        # is not pinnable or resolvable — a mount against one would resolve nothing.
        status=VersionStatus.ACTIVE,
        fields=references,
        field_snapshot=snapshot,
        granularity_policy=catalog_block.granularity_policy,
        relationship=catalog_block.relationship,
        key_policy=list(catalog_block.key_policy),
        published_at=now,
        created_at=now,
        created_by=_SEEDER,
    )
    return version.model_copy(
        update={"content_hash": compute_artifact_hash(compile_block_major(block_record, version))}
    )


def _seeded_announcement(
    catalog_block: Any,
    block_record: Block,
    version: BlockVersion,
    references: list[Any],
    snapshot: list[Any],
) -> OutboxEntry | None:
    """The ``BlockVersionPublished`` outbox entry for one seeded major, or None if unmappable.

    Pure: nothing is written or sent here. The caller records the entry with the version row
    (or alone, for a major an earlier run wrote) and publishes it after the commit; the bus
    refusing it leaves the row for the outbox relay instead of a silently inert catalog.

    The mapping is derived through the SAME domain function the publish route uses
    (:func:`mapping_for_block_major`), so a seeded namespace and a tenant-authored one are queryable
    in identical ways. A second derivation here would be the Bug-1 shape: two rules for one fact,
    disagreeing silently.
    """
    try:
        mapping, queryable, field_ids = mapping_for_block_major(
            namespace_extension_slot=catalog_block.extension_slot,
            references=references,
            resolved_fields=snapshot,
        )
    except ValueError:
        # An unmappable declaration in the PLATFORM catalog. Logged loudly with the namespace
        # named: this is a catalog bug, not a tenant one, and the affected namespace will accept
        # values it never indexes until it is fixed.
        logger.exception(
            "Cannot generate mapping for seeded %s@%s; its fields will not become queryable",
            catalog_block.namespace,
            catalog_block.major,
        )
        return None

    return record_event(
        BlockVersionPublished(
            block_id=catalog_block.block_id,
            # The SYSTEM sentinel, not a real tenant. The consumers fan out per tenant from
            # here; scoping the announcement to whichever tenant happened to deploy would
            # apply the platform's mapping to one tenant's projection only.
            tenant_id=SYSTEM_TENANT_ID,
            namespace=catalog_block.namespace,
            major=catalog_block.major,
            plane=str(catalog_block.plane),
            mapping=mapping,
            queryable_fields=sorted(queryable),
            field_ids=field_ids,
            scope=str(block_record.scope),
            display_name=block_record.display_name,
            presentation=block_record.presentation.model_dump(mode="json"),
            relationship=(
                version.relationship.model_dump(mode="json") if version.relationship else {}
            ),
            key_policy=list(version.key_policy),
            content_hash=version.content_hash,
            updated_at=version.published_at or "",
        )
    )


def _seed_axis(repository: RecordRepository, now: str) -> str:
    """The `mediaType` axis, under an opaque id (see :data:`MEDIA_TYPE_AXIS_ID`).

    Created once, then its **value set** is reconciled to the catalog on every run —
    `"created"`, `"updated"` or `"skipped"`. Only `values` is touched; the rest of the
    record is left as first written.
    """
    wanted = [profile.axis_value for profile in PROFILES]
    existing = repository.get_axis(SYSTEM_TENANT_ID, MEDIA_TYPE_AXIS_ID)
    if existing is not None:
        if existing.values == wanted:
            return "skipped"
        repository.put_axis(
            SYSTEM_TENANT_ID,
            existing.model_copy(update={"values": wanted, "updated_at": now}),
        )
        logger.info(
            "Reconciled the mediaType axis value set",
            extra={
                "added": sorted(set(wanted) - set(existing.values)),
                "removed": sorted(set(existing.values) - set(wanted)),
            },
        )
        return "updated"
    repository.put_axis(
        SYSTEM_TENANT_ID,
        Axis(
            axis_id=MEDIA_TYPE_AXIS_ID,
            display_name="Media Type",
            # Exclusive: an asset is one media type. Derived: the platform assigns it at
            # registration from the probe, never a client.
            exclusive=True,
            assignment="derived",
            origin=Origin.SYSTEM,
            values=wanted,
            fallback_value="other",
            created_at=now,
            updated_at=now,
        ),
    )
    return "created"


def _seed_profiles(repository: RecordRepository, now: str) -> dict[str, int]:
    """Write the media profiles and their mounts — asset mounts and segment lanes."""
    profiles_added = profiles_skipped = mounts_added = mounts_skipped = mounts_advanced = 0

    for catalog_profile in PROFILES:
        existing = repository.get_profile(SYSTEM_TENANT_ID, catalog_profile.profile_id)
        if existing is None:
            repository.put_profile(
                SYSTEM_TENANT_ID,
                SchemaProfile(
                    profile_id=catalog_profile.profile_id,
                    display_name=catalog_profile.name,
                    axis_id=MEDIA_TYPE_AXIS_ID,
                    axis_value=catalog_profile.axis_value,
                    assignment="derived",
                    origin=Origin.SYSTEM,
                    created_at=now,
                    updated_at=now,
                    created_by=_SEEDER,
                ),
            )
            profiles_added += 1
        else:
            profiles_skipped += 1

        stored_mounts = {(m.block_id, m.path): m for m in (existing.mounts if existing else ())}
        mounted = set(stored_mounts)

        # Asset/representation mounts, straight from the catalog.
        for catalog_mount in catalog_profile.mounts:
            if (catalog_mount.block_id, catalog_mount.path) in mounted:
                stored_mount = stored_mounts[(catalog_mount.block_id, catalog_mount.path)]
                block = next(b for b in SYSTEM_BLOCKS if b.block_id == catalog_mount.block_id)
                if stored_mount.major < block.major:
                    # A SYSTEM profile follows the catalog to a new major of its own block.
                    # Same mount id and key (a path mount keys on the path), so this moves the
                    # pin rather than adding a second mount of the block.
                    repository.put_mount(
                        SYSTEM_TENANT_ID,
                        catalog_profile.profile_id,
                        stored_mount.model_copy(update={"major": block.major}),
                    )
                    mounts_advanced += 1
                else:
                    mounts_skipped += 1
                continue
            block = next(b for b in SYSTEM_BLOCKS if b.block_id == catalog_mount.block_id)
            repository.put_mount(
                SYSTEM_TENANT_ID,
                catalog_profile.profile_id,
                Mount(
                    mount_id=catalog_mount.mount_id,
                    kind="path",
                    block_id=catalog_mount.block_id,
                    major=block.major,
                    path=catalog_mount.path,
                    purposes=list(catalog_mount.purposes),
                    cardinality=catalog_mount.cardinality,
                ),
            )
            mounts_added += 1

        # Segment lanes reach profiles through their own table, and a segment mount carries NO
        # position: spans sit on the asset timeline, which is shared across representations.
        # The lane's path is its namespace.
        for namespace, profile_names in SEGMENT_LANE_MOUNTS.items():
            if catalog_profile.name not in profile_names:
                continue
            lane = block_by_namespace(namespace)
            if (lane.block_id, namespace) in mounted:
                stored_mount = stored_mounts[(lane.block_id, namespace)]
                if stored_mount.major < lane.major:
                    # As for asset mounts above: a system profile follows its lane to the
                    # catalog's new major (`audio.speaker-turns` 2), moving the pin in place.
                    repository.put_mount(
                        SYSTEM_TENANT_ID,
                        catalog_profile.profile_id,
                        stored_mount.model_copy(update={"major": lane.major}),
                    )
                    mounts_advanced += 1
                else:
                    mounts_skipped += 1
                continue
            repository.put_mount(
                SYSTEM_TENANT_ID,
                catalog_profile.profile_id,
                Mount(
                    mount_id=lane_mount_id(catalog_profile.name, namespace),
                    kind="path",
                    block_id=lane.block_id,
                    major=lane.major,
                    path=namespace,
                    cardinality="many",
                ),
            )
            mounts_added += 1

    return {
        "profiles_added": profiles_added,
        "profiles_skipped": profiles_skipped,
        "mounts_added": mounts_added,
        "mounts_skipped": mounts_skipped,
        "mounts_advanced": mounts_advanced,
    }


def _retire_profiles(repository: RecordRepository) -> dict[str, int]:
    """Remove every profile in :data:`RETIRED_PROFILES` that this environment still has.

    The profile row and all of its mounts, SYSTEM partition only — the IAM fence allows no
    other, and tenants cannot hold mounts on a system profile. Idempotent: on an environment
    that never had the profile, or already lost it, this does nothing.
    """
    retired = mounts_removed = already_absent = 0
    for entry in RETIRED_PROFILES:
        if repository.get_profile(SYSTEM_TENANT_ID, entry.profile_id) is None:
            already_absent += 1
            continue
        mounts_removed += repository.delete_profile(SYSTEM_TENANT_ID, entry.profile_id)
        retired += 1
        logger.info(
            "Retired catalog profile",
            extra={
                "profile_id": entry.profile_id,
                "profile_name": entry.name,
                "retired_on": entry.retired_on,
            },
        )
    return {
        "profiles_retired": retired,
        "mounts_removed": mounts_removed,
        "already_absent": already_absent,
    }


def seed(repository: RecordRepository) -> dict[str, Any]:
    """Seed the whole catalog. Idempotent; additive except for declared retirements."""
    now = utc_iso()
    stored_fields: dict[str, Field] = {}
    result = {
        "fields": _seed_fields(repository, now, stored_fields),
        "blocks": _seed_blocks(repository, now, stored_fields),
        "axis": _seed_axis(repository, now),
        "profiles": _seed_profiles(repository, now),
        # Last: a retired profile is never also an active one (guarded in the catalog tests),
        # so the order is not load-bearing — but retiring after seeding means a failure here
        # can never leave an environment with fewer ACTIVE profiles than the catalog declares.
        "retired": _retire_profiles(repository),
    }
    logger.info("Seeded catalog", extra=result)
    return result


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """CloudFormation custom-resource entry point.

    Delete is a NO-OP: tearing the catalog out from under published majors and live assets
    would leave every mount dangling, and the stack being removed is not a decision to retire
    the platform's schema.
    """
    request_type = event.get("RequestType", "Create")
    if request_type == "Delete":
        logger.info("Delete is a no-op for the catalog seeder")
        return {"PhysicalResourceId": "catalog-seed", "Data": {"deleted": False}}

    repository = RecordRepository(os.environ[TABLE_NAME_ENV_VAR])
    result = seed(repository)
    return {"PhysicalResourceId": "catalog-seed", "Data": {"summary": str(result)}}
