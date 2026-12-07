"""Provenance of imported runtime resources — the ``LINEAGE#`` rows. Pure Python.

A lineage row answers "what catalog source did this runtime resource come from, and is
it still alive?" — asked from the resource's side, long after the job's retention
window. One row per ``(destination, runtime id)``; with shared installations
(``templates-shared-resources.md``) a runtime id is created exactly once per tenant, so
no second entry can overwrite its row. "Is this entry installed?" is answered by the
installation record (:mod:`domain.installations`), not here.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.import_plan import DESTINATION_BY_KIND
from domain.import_state import CreateStatus

from shared_utilities.models import InternalModel

__all__ = [
    "DESTINATIONS_WITH_REMOVAL_SIGNALS",
    "ENTRY_ID_FIELD_BY_PLANE",
    "IMPORTABLE_DESTINATIONS",
    "LIFECYCLE_EVENTS",
    "LINEAGE_SK_PREFIX",
    "REMOVED_BY_DESTINATION",
    "REMOVED_BY_ROLLBACK",
    "REMOVED_BY_SUPERSEDE",
    "LandedResource",
    "LifecycleSignal",
    "ResourceLineage",
    "classify_lifecycle_event",
    "entry_key",
    "entry_ref_for_doc",
    "landed_resources",
    "lineage_rows_for_job",
    "lineage_sk",
    "runtime_id_from_detail",
    "split_entry_key",
]

#: Sort-key prefix for the per-resource lineage item.
LINEAGE_SK_PREFIX = "LINEAGE#"


#: The creation outcomes that mean a resource exists in the tenant's account. Both
#: count: ``created_inactive`` is a resource that was created and then refused
#: activation, so it is every bit as much "already imported" as an active
#: one — and every bit as much in need of a cleanup path.
LANDED_CREATE_STATUSES = frozenset(
    {CreateStatus.CREATED.value, CreateStatus.CREATED_INACTIVE.value}
)


#: Which field carries the entry id, per plane.
#:
#: The plane names are byte-identical to the browse index's ``doc_type`` values, which
#: is what lets a catalog row be turned into an aggregate key without a translation
#: table. Declared here as **the** mapping — ``search_gateway.doc_id`` reads it too —
#: because three copies of "which field is the id for this kind of entry" is three
#: chances for a listing to look up the wrong aggregate and mark the wrong row.
ENTRY_ID_FIELD_BY_PLANE: dict[str, str] = {
    "package": "package_id",
    "resource": "standalone_resource_id",
    "internal_template": "template_id",
}


def entry_ref_for_doc(doc: dict[str, Any]) -> tuple[str, str] | None:
    """``(plane, entry_id)`` for one catalog row, or ``None`` if it has no identity.

    ``None`` rather than an exception: a listing that cannot key one row must still
    render the page. The row simply carries no imported answer, which is exactly what
    ``imported`` being absent means (as against ``false``).
    """
    plane = str(doc.get("doc_type") or doc.get("plane") or "")
    field = ENTRY_ID_FIELD_BY_PLANE.get(plane)
    if not field:
        return None
    entry_id = doc.get(field)
    return (plane, str(entry_id)) if entry_id else None


def entry_key(plane: str, entry_id: str) -> str:
    """Compose the plane-qualified entry key.

    **Qualified by plane on purpose**, though the design writes the key as
    ``IMPORTEDENTRY#{entryId}``. Entry ids are only unique *within* a plane: the
    catalog table namespaces them by sort-key prefix (``PACKAGE#`` / ``RESOURCE#`` /
    ``TEMPLATE#``), and the shipped library uses human-readable slugs rather than
    generated ids — so a package and a standalone resource may legitimately share
    one. Dropping the plane would conflate them into one aggregate, and the failure
    is invisible: the badge would simply be right for the wrong entry.
    """
    return f"{plane}:{entry_id}"


def split_entry_key(key: str) -> tuple[str, str]:
    """Inverse of :func:`entry_key`. Returns ``(plane, entry_id)``."""
    plane, _, entry_id = str(key).partition(":")
    return plane, entry_id


def lineage_sk(destination: str, runtime_resource_id: str) -> str:
    """Sort key for one runtime resource's lineage.

    Keyed by ``(destination, runtimeResourceId)`` rather than by the runtime id
    alone: ids are minted by five independent domains, so two destinations can
    legitimately hand back the same string. The pair is the platform-wide identity
    of a runtime resource.
    """
    return f"{LINEAGE_SK_PREFIX}{destination}#{runtime_resource_id}"


# ---------------------------------------------------------------------------
# What a job actually landed — stated once, folded twice
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LandedResource:
    """One resource that exists in the tenant's account because of an import."""

    resource_logical_id: str
    runtime_resource_id: str
    destination: str


def landed_resources(
    resource_states: dict[str, dict[str, Any]], plan: dict[str, Any] | None = None
) -> tuple[LandedResource, ...]:
    """Every row of a job that produced an addressable runtime resource.

    The **one** definition of "this import created something", folded by both the
    imported-entry aggregate and the lineage rows. Two copies would be two answers to
    "did this job import the entry", and the surfaces that disagree are the badge and
    the provenance record — the pair an auditor compares.

    Reads the **creation** axis only. Rollback state is ignored: liveness is
    maintained by explicit removal, and deriving it from ``rollback_status`` as well
    would give it two definitions that can disagree.

    A row with no ``runtime_resource_id`` is skipped even when its status says
    created. Without an id there is nothing to address, nothing to link to, and
    nothing a deletion event could ever match.
    """
    destination_by_id = {
        str(row.get("resource_logical_id")): str(row.get("destination", ""))
        for row in (plan or {}).get("resources") or []
    }

    landed: list[LandedResource] = []
    for logical_id, row in resource_states.items():
        if str(row.get("create_status", "")) not in LANDED_CREATE_STATUSES:
            continue
        runtime_id = row.get("runtime_resource_id")
        if not runtime_id:
            continue
        landed.append(
            LandedResource(
                resource_logical_id=str(logical_id),
                runtime_resource_id=str(runtime_id),
                destination=destination_by_id.get(str(logical_id), ""),
            )
        )
    return tuple(landed)


# ---------------------------------------------------------------------------
# Per-resource lineage — the reverse direction
# ---------------------------------------------------------------------------

#: Why a resource stopped being live. Two reasons, because they are two different
#: facts about the tenant's intent: the destination's own delete is the tenant acting
#: on the resource, a rollback is Templates cleaning up its own failed work. The design
#: requires a rolled-back mapping be *retained and marked*, never deleted, which is
#: why this is a reason on a surviving item rather than an absence.
REMOVED_BY_DESTINATION = "destination_removed"
REMOVED_BY_ROLLBACK = "rolled_back"
#: A deploy-time declared supersede: the stale hydrated resource was
#: removed so the declared version could be re-imported. Distinct from both
#: neighbours because the question a reader asks differs — "did someone delete
#: my pipeline?" (destination), "did a recovery clean it up?" (rollback), or
#: "did a redeploy update it?" (this) — and the mapping survives either way.
REMOVED_BY_SUPERSEDE = "superseded"


class ResourceLineage(InternalModel):
    """One runtime resource, and exactly what it was minted from.

    Deliberately **not** TTL'd, unlike the job item. Provenance has to outlive the
    job: "where did this pipeline come from" is asked of a resource that has been
    running for a year, long after its 90-day job record expired. That is also why the
    source coordinates are copied here rather than referenced through ``job_id`` — a
    reference into an expired item answers nothing.
    """

    destination: str
    runtime_resource_id: str
    #: The exact source, frozen at creation. ``entry_version`` is the resolved version
    #: the resource was minted from, never "latest" — a range would make provenance
    #: depend on when the question is asked.
    plane: str
    entry_id: str
    entry_version: str
    resource_logical_id: str
    #: The shared installed resource this runtime id is (``kind:resource_ref``). The
    #: lifecycle owner follows it to forget the installed resource when its
    #: destination deletes it.
    resource_key: str = ""
    #: The job that created it. Forward traceability reads the job; this is the link
    #: back, and it survives the job's expiry as a recorded id even when the item is
    #: gone.
    job_id: str
    created_at: str = ""
    #: When this row was last written, by any of its writers. Declared because it *is*
    #: written — the liveness owner, the rollback machine and the update recorder all
    #: stamp it — and a persisted attribute that no model declares is one the read path
    #: silently drops, which makes "when did this last change" unanswerable from the API.
    updated_at: str = ""

    #: The destination's **own** ``updatedAt``, read back after the import finished
    #: writing to the resource. This is the timestamp the modification check wants and
    #: ``created_at`` is not — see :attr:`modification_baseline`.
    destination_updated_at: str = ""

    #: The destination's own edit counter, read back at the same moment. The signal that
    #: actually answers "has the tenant changed this?" for a destination that publishes
    #: one — see ``DestinationSpec.revision_field`` for why the timestamp cannot.
    destination_revision: int | None = None

    #: Whether the resource is believed to still exist. Written by exactly one owner
    #: module and by the rollback machine; never derived from job state.
    live: bool = True
    removed_at: str | None = None
    removed_reason: str = ""

    #: Update provenance. ``entry_version`` above moves to the *target* when an
    #: update lands — the runtime id does not change, which is the entire point — and
    #: this records where it came from, so the chain is readable without the job.
    #:
    #: **``template_`` prefixed deliberately.** This row already carries ``updated_at``
    #: ("when this row was last written, by any writer") and ``destination_updated_at``
    #: ("the destination's own clock"), so a bare ``updated_at`` for template provenance
    #: would collide with one and read as the other. The prefix says whose act it was:
    #: the template's update path moved this resource, which is a different fact from the
    #: row having been touched.
    template_updated_from: str = ""
    template_updated_by_job: str = ""
    template_updated_at: str = ""
    #: The template stopped shipping this resource (``REMOVED_FROM_TEMPLATE``). The
    #: resource **keeps running** — the product rules out uninstall and the tenant may now
    #: depend on it — so this is a mark on a live row, not a removal. It is the honest
    #: answer to "why is this no longer being updated", and without it an unmaintained
    #: resource is indistinguishable from a maintained one.
    orphaned_by_template_update: bool = False
    #: The lifecycle event last applied. The dedupe key: a redelivery carrying the
    #: same id is refused by the conditional write rather than re-applied.
    last_event_id: str | None = None

    @property
    def modification_baseline(self) -> str:
        """The timestamp "has the tenant touched this?" must be measured against.

        Two clocks are on this record and only one of them can answer that question.

        ``created_at`` is **our** clock at the moment the runtime id landed. It is
        correct provenance and the wrong baseline, for a reason that is structural
        rather than incidental: an import does not stop writing to a resource when it
        creates it. Every hydrated pipeline is *deployed* as part of being hydrated, and
        that deploy is a second write, about 31 s later (for example: created
        ``22:51:20.900220Z``, this stamp ``22:51:21Z``, deploy ``22:51:52.635044Z``).
        Measured against ``created_at``, a resource nobody has ever opened reads as
        modified from the moment it exists, and reads that way forever — which is why
        no corrected default pipeline could ever reach a tenant that had the old one.

        ``destination_updated_at`` is the **destination's** clock, read back from the
        destination once the import had finished touching the resource. Comparing that
        service's later ``updatedAt`` against its own earlier one is the only
        apples-to-apples comparison available, and it is immune to both the activation
        write and to clock skew between us and it.

        Falls back to ``created_at`` when the read-back is absent — a row written before
        this field existed, or one whose read-back failed. That keeps the old, overly
        conservative behaviour for those rows, which errs towards retention.
        """
        return self.destination_updated_at or self.created_at

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


def lineage_rows_for_job(
    *,
    entry: dict[str, Any],
    resource_states: dict[str, dict[str, Any]],
    plan: dict[str, Any] | None = None,
    job_id: str,
    at: str,
) -> tuple[ResourceLineage, ...]:
    """The lineage rows a job's landed resources imply — the forward direction.

    Folds the same ``landed_resources`` the imported-entry aggregate does, so "what did this job
    create" has one answer whichever direction it is asked from.
    """
    key_by_id = {
        str(r.get("resource_logical_id")): str(r.get("resource_key") or "")
        for r in (plan or {}).get("resources") or []
    }
    return tuple(
        ResourceLineage(
            destination=row.destination,
            runtime_resource_id=row.runtime_resource_id,
            plane=str(entry.get("plane", "")),
            entry_id=str(entry.get("entry_id", "")),
            entry_version=str(entry.get("version", "")),
            resource_logical_id=row.resource_logical_id,
            resource_key=key_by_id.get(row.resource_logical_id, ""),
            job_id=job_id,
            created_at=at,
        )
        for row in landed_resources(resource_states, plan)
        # A row whose destination is unknown cannot be keyed, and a lineage item with
        # an empty destination segment would collide with every other such row.
        if row.destination
    )


# ---------------------------------------------------------------------------
# The destination lifecycle vocabulary — closed, and owned here
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LifecycleSignal:
    """What one destination event means for a resource's liveness."""

    destination: str
    #: Which ``detail`` key carries the runtime id. Each domain names it after its own
    #: resource, so this cannot be one field name.
    id_field: str
    #: ``False`` for a removal, ``True`` for a restore.
    live: bool
    reason: str


#: ``(source, detail-type)`` → what it means. **Closed**: a destination event this
#: table does not name is ignored, which is the right default because Templates sees
#: the whole bus and most of its traffic is about resources it never created.
#:
#: Three things this table records that are easy to get wrong:
#:
#: * **Prompts and schemas archive rather than delete.** An archived prompt is not
#:   live, so it counts as a removal — reading only ``*Deleted`` events would leave
#:   every archived prompt marked live forever.
#: * **Prompts can be restored**, so liveness is *not* monotonically decreasing. A
#:   consumer that only ever removed would leave a restored prompt's entry looking
#:   un-imported while it runs.
#: * **The schema domain's source is ``media-lake.schema``, singular**, while its
#:   destination here is ``schemas``. The mismatch is real and belongs in one table
#:   rather than in a reader's memory.
LIFECYCLE_EVENTS: dict[tuple[str, str], LifecycleSignal] = {
    ("media-lake.pipelines", "PipelineDeleted"): LifecycleSignal(
        destination="pipelines", id_field="pipeline_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
    ("media-lake.nodes", "NodeDeleted"): LifecycleSignal(
        destination="nodes", id_field="node_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
    # `AgentDeleted` / `SkillDeleted` are events on `DetailBase`
    # (contracts/events/agent-deleted.schema.json, skill-deleted.schema.json). There
    # `performed_by` replaces the former `deleted_by`, so the actor now rides the shared
    # `DetailBase` rather than an event-specific field. This consumer never read the actor
    # at all — it reads only `agent_id`/`skill_id` for liveness and `event_id` for dedup
    # (both DetailBase-compatible) — so the rename is transparent here; the signal below
    # is unchanged by it.
    ("media-lake.agents", "AgentDeleted"): LifecycleSignal(
        destination="agents", id_field="agent_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
    # Skills live in the Agents service but are their own destination: an
    # imported starter skill deleted from the registry must stop looking
    # imported, exactly like every other importable destination. Same
    # `DetailBase` (`performed_by`) note as `AgentDeleted` above.
    ("media-lake.agents", "SkillDeleted"): LifecycleSignal(
        destination="skills", id_field="skill_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
    # Entity views. Removal for a PUBLISHED view is the archive
    # lifecycle verb, not a delete — delete stays draft-only by design — so
    # `EntityViewArchived` is the removal signal, exactly as `BlockArchived` is for
    # schemas. The id is the `entity_type_id`: for this destination the addressable
    # id IS the entity type, so the aggregate's runtime id and the event's id field
    # are the same value.
    #
    # Liveness is NOT monotonically decreasing here either: a rollback re-promotes a
    # prior version and a re-publish mints a new one, both of which leave the view
    # live. Only archive removes it, which is why archive is the only listed event.
    ("media-lake.entities", "EntityViewArchived"): LifecycleSignal(
        destination="entity-views",
        id_field="entity_type_id",
        live=False,
        reason=REMOVED_BY_DESTINATION,
    ),
    ("media-lake.prompts", "PromptArchived"): LifecycleSignal(
        destination="prompts", id_field="prompt_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
    ("media-lake.prompts", "PromptRestored"): LifecycleSignal(
        destination="prompts", id_field="prompt_id", live=True, reason="destination_restored"
    ),
    # Schema imports create blocks, and an imported schema's runtime id is a **blockId**.
    # Without this row a tenant-archived imported block stayed marked live forever: the
    # orphaned-schema-imports bug. `BlockArchived` (block-level, terminal, every major
    # archived) is the removal —
    # deliberately NOT `BlockVersionArchived`, because archiving major 1 after an update
    # minted major 2 is routine housekeeping on a block that is as alive as ever, and
    # lineage is keyed by the block's runtime id, not the major's.
    ("media-lake.schema", "BlockArchived"): LifecycleSignal(
        destination="schemas", id_field="block_id", live=False, reason=REMOVED_BY_DESTINATION
    ),
}


def classify_lifecycle_event(source: str, detail_type: str) -> LifecycleSignal | None:
    """What an event means for liveness, or ``None`` if it means nothing here."""
    return LIFECYCLE_EVENTS.get((str(source), str(detail_type)))


def runtime_id_from_detail(detail: dict[str, Any], signal: LifecycleSignal) -> str:
    """Pull the runtime id out of an event detail, tolerating both casings.

    Events are published ``snake_case`` by convention, but the id is the one field
    whose absence turns this consumer into a silent no-op, so the camelCase spelling
    is accepted too rather than trusted to hold across six publishers.
    """
    camel = "".join(
        part if index == 0 else part.title()
        for index, part in enumerate(signal.id_field.split("_"))
    )
    for key in (signal.id_field, camel):
        value = detail.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


#: Every destination Templates can create into must have at least one removal signal,
#: or a resource in it would stay marked live forever. Asserted by a test rather than
#: left to review, because adding a destination is a one-line change in a different
#: module.
DESTINATIONS_WITH_REMOVAL_SIGNALS = frozenset(
    signal.destination for signal in LIFECYCLE_EVENTS.values() if not signal.live
)

#: The destinations an import can create into, from the planner's own map.
IMPORTABLE_DESTINATIONS = frozenset(DESTINATION_BY_KIND.values())
