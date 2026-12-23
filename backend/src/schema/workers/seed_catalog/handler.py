"""Seed the catalog — the platform's fields, blocks and block settings — into DynamoDB.

`domain/catalog.py` declares the canonical fields and system blocks, and before this seeder
**nothing wrote any of it to a table**. On a deployed environment the effect was total:
`GET /schemas/fields|blocks` answered `items: 0`. A tenant could author its own fields (that
path works end to end), and everything the platform ships was absent.

What decides which
blocks show for a media type is each block's `applies_to` setting, written here with the block.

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
* a block's **settings** (`applies_to`, `loose_blob_index`) are written only if the block has no config row. They
  are changed in place afterwards by whoever may edit a system block, and a re-run must not
  undo that.
* a **new catalog major** is followed: when `catalog.py` declares a higher major for a system
  block, the new major is published beside the old one and the block's `latest_major` moves up.

So re-running on a later deploy adds what is new and leaves everything else alone. Nothing here
can produce a change that requires a reindex, which is the property that makes it safe to run
this on every deploy rather than once.

WHAT IT NEVER DOES
------------------
It removes nothing. Fields and blocks are never removed: a block's fields are pinned by
published majors that outlive any catalog edit, and stored metadata is keyed by block
namespace. See `openwiki/runbooks/runbook-schema-catalog-changes.md` for the procedure.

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
    SYSTEM_BLOCKS,
)
from domain.errors import StalePreconditionError
from domain.events import BlockVersionPublished
from domain.field_summary import summarise_major
from domain.mapping_generator import array_item_type, mapping_for_block_major
from domain.records import (
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Presentation,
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

_SEEDER = "system:catalog-seeder"


def _capability_floor(field: Any) -> Capability:
    """The declared capability, as the record's floor.

    A *floor* rather than a ceiling: the resolver may narrow it (`_capability_with_floor` forces
    `editable=False` for a technical group on a representation-scope block) but never widen it.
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
            # declared, published, and permanently unqueryable. `tags` and `keywords` shipped that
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
            display_names=dict(catalog_field.display_names),
            value_names={k: dict(v) for k, v in catalog_field.value_names.items()},
            item_label=list(catalog_field.item_label),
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
    settings_written = 0
    announced = announce_failures = announce_pending = 0
    names = {f.field_id: f.name for f in CANONICAL_FIELDS}

    for catalog_block in SYSTEM_BLOCKS:
        block_record = _block_record(catalog_block, now)
        stored_block = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
        if stored_block is None:
            # The catalog's major IS the published one, so the block's counter starts there
            # (`_block_record`). Left at 0 the next authored major would collide with the
            # seeded one and overwrite an immutable record. `expect_new`: a whole-item put
            # from a read that is already stale must not replace a block that exists by now.
            try:
                repository.put_block(SYSTEM_TENANT_ID, block_record, expect_new=True)
                blocks_added += 1
            except StalePreconditionError:
                blocks_skipped += 1
        else:
            if stored_block.latest_major < catalog_block.major:
                # A new seeded major is a publish, so the index reconcile must see it. One
                # update that only raises: a whole-item put from this read would LOWER
                # `publish_seq` or `latest_major` when a tenant publish landed since.
                repository.advance_seeded_major(
                    SYSTEM_TENANT_ID, catalog_block.block_id, catalog_block.major, updated_at=now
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

        # The block's settings, only when it has none: they are edited in place afterwards.
        if (
            catalog_block.applies_to or catalog_block.loose_blob_index
        ) and repository.get_block_config(SYSTEM_TENANT_ID, catalog_block.block_id) is None:
            repository.put_block_config(
                SYSTEM_TENANT_ID,
                catalog_block.block_id,
                BlockConfig(
                    applies_to=list(catalog_block.applies_to),
                    loose_blob_index=catalog_block.loose_blob_index,
                ),
                expected_revision=0,
            )
            settings_written += 1

        references = [
            BlockFieldReference(
                field_id=field_id,
                name=names[field_id],
                required=names[ref.field_id] in catalog_block.required,
                source_tag=ref.source_tag,
            )
            for ref in catalog_block.field_refs
            for field_id in (ref.field_id,)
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
        current = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
        announcement = _seeded_announcement(
            catalog_block,
            block_record,
            version,
            references,
            snapshot,
            publish_seq=max(current.publish_seq if current else 0, 1),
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
        "settings_written": settings_written,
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
        presentation=presentation,
        latest_major=catalog_block.major,
        # One published row so far; a platform publish of a later version raises it.
        publish_seq=1,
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
    """The one published row a catalog entry declares (``MAJOR.0.0``), with its artifact hash."""
    version = BlockVersion(
        block_id=catalog_block.block_id,
        major=catalog_block.major,
        minor=0,
        patch=0,
        # ACTIVE, not draft: a draft is not resolvable, so it would resolve nothing.
        status=VersionStatus.ACTIVE,
        fields=references,
        field_snapshot=snapshot,
        granularity_policy=catalog_block.granularity_policy,
        relationship=catalog_block.relationship,
        key_policy=list(catalog_block.key_policy),
        open=catalog_block.open,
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
    publish_seq: int = 1,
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
        mapping, queryable, _field_ids = mapping_for_block_major(
            references=references,
            resolved_fields=snapshot,
            loose_blob_index=catalog_block.loose_blob_index,
            open=catalog_block.open,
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
            version=f"{version.major}.{version.minor}.{version.patch}",
            major=version.major,
            minor=version.minor,
            patch=version.patch,
            publish_seq=publish_seq,
            plane=str(catalog_block.plane),
            field_types=_field_types(references, snapshot),
            open=catalog_block.open,
            loose_blob_index=catalog_block.loose_blob_index,
            mapping=mapping,
            queryable_fields=sorted(queryable),
            scope=str(block_record.scope),
            display_name=block_record.display_name,
            applies_to=list(catalog_block.applies_to),
            presentation=block_record.presentation.event_dict(),
            relationship=(
                version.relationship.model_dump(mode="json") if version.relationship else {}
            ),
            # The type catalog's field summary, from the one derivation the publish route
            # uses. Without it every shipped type reached the screens with no field formats.
            fields=summarise_major(block_record, version),
            updated_at=version.published_at or "",
        )
    )


def _field_types(references: list[Any], snapshot: list[Any]) -> dict[str, str]:
    """``{name: declared type}`` of a seeded major's fields; an array is ``array<item>``."""
    by_id = {record.field_id: record for record in snapshot}
    types: dict[str, str] = {}
    for reference in references:
        record = by_id.get(reference.field_id)
        if record is None:
            continue
        if record.type == "array":
            types[reference.name] = f"array<{array_item_type(record.constraints) or '?'}>"
        else:
            types[reference.name] = record.type
    return types


def seed(repository: RecordRepository) -> dict[str, Any]:
    """Seed the whole catalog. Idempotent and additive."""
    now = utc_iso()
    stored_fields: dict[str, Field] = {}
    result = {
        "fields": _seed_fields(repository, now, stored_fields),
        "blocks": _seed_blocks(repository, now, stored_fields),
    }
    logger.info("Seeded catalog", extra=result)
    return result


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """CloudFormation custom-resource entry point.

    Delete is a NO-OP: tearing the catalog out from under published majors and live assets
    would leave stored metadata without its block, and the stack being removed is not a decision to retire
    the platform's schema.
    """
    request_type = event.get("RequestType", "Create")
    if request_type == "Delete":
        logger.info("Delete is a no-op for the catalog seeder")
        return {"PhysicalResourceId": "catalog-seed", "Data": {"deleted": False}}

    repository = RecordRepository(os.environ[TABLE_NAME_ENV_VAR])
    result = seed(repository)
    return {"PhysicalResourceId": "catalog-seed", "Data": {"summary": str(result)}}
