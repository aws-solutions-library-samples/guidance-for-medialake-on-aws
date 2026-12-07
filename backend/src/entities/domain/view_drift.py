"""The drift plane's pure half: what an event invalidates, and what a check concluded.

Pure Python, no AWS imports. Three subjects, none of which needs a table:

1. **Trigger routing** — given one Schema event, WHICH published views have to be
   re-checked ({@link plan_revalidation}). This is the only thing standing between a
   busy schema-publish stream and a revalidation of the whole tenant.
2. **The flag vocabulary** — the small closed set of things the management surface can
   say about a view, derived from a revalidation result ({@link flags_for}).
3. **The FLAGS carrier row** — its shape and its one writer ({@link build_flags_row}).

## Why flags are not findings

`SemanticFinding` (see `view_semantics.py`) is a rule that fired at a JSON path. That is
the right currency for an *editor*, which has a control to mark. It is the wrong currency
for a *list* of every type in the tenant, which needs one glance per row — and it cannot
express the two things this story is mostly about, because neither is a rule about the
document:

* the bound entity type **stopped existing**, so the definition is fine and unresolvable;
* the check **could not be performed**, so "no findings" is not a clean bill of health.

So a flag is a *conclusion* with a severity the surface can rank, and the findings ride
along underneath it as the detail. The requirement's "flagged 'needs attention' with specific stale
bindings" is exactly that pairing: the flag is the attention, the findings are the
specifics.

## Two severities, and the second one is load-bearing

{@link SEVERITY_ATTENTION} means a tenant admin has something to fix.
{@link SEVERITY_INFO} means they do not — either because nothing is wrong, or because the
thing that is wrong **is not theirs**. The AC's last clause names the second case
directly: findings on a `scope: platform` view are the platform's problem, so they route
to the ops plane and "the tenant surface shows an informational state". A tenant admin
cannot edit a platform seed, so telling them to fix it would be an alarm with no action
behind it.

## Never false-flag

Inherited wholesale from the validator and re-stated here because this module is where a
sloppy default would do the most damage: an *unresolvable* input produces
{@link FLAG_UNCHECKED}, never a clean row and never an accusation. `field_set_resolved`
rides on the row for the same reason it rides on the semantic-gate response — so a reader
can tell "checked, clean" from "not checked".

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.schema_events import (
    PUBLISH_DETAIL_TYPES,
    RETIRE_DETAIL_TYPES,
)
from domain.view_definitions import (
    ROW_KIND_FLAGS,
    SCOPE_PLATFORM,
    flags_sk,
)
from domain.view_semantics import SEVERITY_BLOCKING, SemanticFinding

__all__ = [
    "DETAIL_BLOCK_PUBLISHED",
    "DETAIL_BLOCK_DEPRECATED",
    "DETAIL_BLOCK_ARCHIVED",
    "FLAG_KINDS",
    "FLAG_STALE_BINDINGS",
    "FLAG_TYPE_DEPRECATED",
    "FLAG_TYPE_REMOVED",
    "FLAG_UNCHECKED",
    "FLAG_WORKFLOW_MISSING",
    "MAX_STORED_FINDINGS",
    "SCHEMA_DETAIL_TYPES",
    "SCOPE_ASSET",
    "SCOPE_ENTITY",
    "SCOPE_RELATIONSHIP",
    "SEVERITY_ATTENTION",
    "SEVERITY_INFO",
    "TRIGGER_ENTITY_TYPE",
    "TRIGGER_NONE",
    "TRIGGER_PARTITION",
    "TRIGGER_SWEEP",
    "TYPE_STATE_DEPRECATED",
    "TYPE_STATE_PRESENT",
    "TYPE_STATE_REMOVED",
    "RevalidationTrigger",
    "ViewFlag",
    "build_flags_row",
    "deleted_workflow_refs",
    "flags_for",
    "needs_attention",
    "plan_revalidation",
    "referenced_workflow_ids",
    "type_state_for_detail_type",
]

# ---------------------------------------------------------------------------
# The wire vocabulary we consume (not ours — the Schema Service's)
# ---------------------------------------------------------------------------

#: The three block events this plane distinguishes. The routing below keys on the shared
#: tuples of `domain.schema_events`, which owns the vocabulary; these name the states.
DETAIL_BLOCK_PUBLISHED = "BlockVersionPublished"
DETAIL_BLOCK_DEPRECATED = "BlockDeprecated"
DETAIL_BLOCK_ARCHIVED = "BlockArchived"

#: Every Schema detail-type this plane reacts to. Identical to the set
#: ``project_schema_types`` consumes, deliberately: the two workers answer different
#: questions about the same facts, and a rule that fires for one and not the other
#: would mean a view judged against a catalog nobody updated.
#:
#: ``BlockPresentationUpdated`` is the notable ABSENCE, and the reason is that nothing it
#: reports can invalidate a published view: labels and field-role bindings, none of which a
#: definition binds. Field edits land on a DRAFT major, and a view resolves against the
#: PUBLISHED one, so a draft edit changes nothing it can see; the
#: ``BlockVersionPublished`` that eventually promotes that draft is what matters, and it is
#: subscribed. Subscribing anyway would fan a full partition re-check out of
#: every metadata tweak and every keystroke-level draft save.
#:
#: A type's SLUG is not in that mutable set either, so a "rename" is an archive plus a
#: create — and the archive is subscribed, so the orphaned view is flagged ``type-removed``
#: rather than left silently pointing at a slug nobody uses.
SCHEMA_DETAIL_TYPES = PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES

#: ``BlockVersionPublished.scope`` values that matter here. The event carries others
#: (``collection``, ``segment``, ``observation``) and they invalidate nothing a view
#: definition binds.
SCOPE_ENTITY = "entity"
SCOPE_RELATIONSHIP = "relationship"
SCOPE_ASSET = "asset"

# ---------------------------------------------------------------------------
# Trigger routing
# ---------------------------------------------------------------------------

#: One named entity type has to be re-checked, and the event said which.
TRIGGER_ENTITY_TYPE = "entity-type"
#: Every published view in the partition has to be re-checked.
TRIGGER_PARTITION = "partition"
#: Nothing a view definition binds changed.
TRIGGER_NONE = "none"
#: The scheduled backstop, which has no event behind it.
TRIGGER_SWEEP = "reconciliation-sweep"


@dataclass(frozen=True)
class RevalidationTrigger:
    """What one event asks the drift plane to re-check.

    ``kind`` decides the fan-out and nothing else does:

    * {@link TRIGGER_ENTITY_TYPE} — the event named an entity-type slug, so exactly one
      view is affected. The common case, and the cheap one.
    * {@link TRIGGER_PARTITION} — the change is one a view can bind *without naming the
      schema*: a relationship type (bound by slug, and the slug is not the entity type),
      an asset schema (which moves the saved-filter predicate set), or a deprecate /
      archive whose event carries **no scope and no slug at all**.
    * {@link TRIGGER_NONE} — nothing to do. Returned rather than raising, because an
      unrelated schema publish is not an error and must not enter a retry loop.
    """

    tenant_id: str
    kind: str
    detail_type: str
    #: The entity-type slug, set iff ``kind`` is {@link TRIGGER_ENTITY_TYPE}.
    entity_type_id: str | None = None
    #: The schema id the event carried, when it carried one. Kept for the audit trail
    #: on the row, and for the deprecate/archive case where it is the ONLY identifier.
    schema_id: str | None = None


def plan_revalidation(detail_type: Any, detail: Any) -> RevalidationTrigger:
    """Route one Schema event to the views it invalidates.

    ## Why deprecate and archive fan out to the whole partition

    They carry ``schema_id`` and ``tenant_id`` and **nothing else** — no ``scope``, no
    slug (which is why ``project_schema_types`` deletes from both type projections
    blind). So the affected entity type cannot be named from the event, and resolving it
    from the projection is a race the drift plane would lose about half the time: the
    other worker consumes the same event on its own queue and *deletes* the row this one
    would read.

    Re-checking the partition is the answer that does not depend on winning that race. It
    is affordable because a tenant has entity types in the single digits, and because
    these two events are rare — a schema is archived once, not once per save.

    ## Why an asset publish fans out too

    Saved-filter predicates are ASSET fields (`ASSETPRED#`), so an asset-schema publish
    can retire a predicate a gallery section filters on. The view names no schema, so
    every published view in the partition is a candidate.
    """
    detail = detail if isinstance(detail, dict) else {}
    tenant_id = str(detail.get("tenant_id") or "")
    schema_id = str(detail.get("schema_id") or "") or None
    name = str(detail.get("name") or "") or None

    def _trigger(kind: str, entity_type_id: str | None = None) -> RevalidationTrigger:
        return RevalidationTrigger(
            tenant_id=tenant_id,
            kind=kind,
            detail_type=str(detail_type or ""),
            entity_type_id=entity_type_id,
            schema_id=schema_id,
        )

    if detail_type in RETIRE_DETAIL_TYPES:
        return _trigger(TRIGGER_PARTITION)

    if detail_type not in PUBLISH_DETAIL_TYPES:
        return _trigger(TRIGGER_NONE)

    scope = detail.get("scope")
    if scope == SCOPE_ENTITY:
        # The slug IS the entity type id a view binds — one view, named.
        return _trigger(TRIGGER_ENTITY_TYPE, name) if name else _trigger(TRIGGER_PARTITION)
    if scope in (SCOPE_RELATIONSHIP, SCOPE_ASSET):
        return _trigger(TRIGGER_PARTITION)
    return _trigger(TRIGGER_NONE)


# ---------------------------------------------------------------------------
# Type state — and why the EVENT answers it, not the projection
# ---------------------------------------------------------------------------

TYPE_STATE_PRESENT = "present"
TYPE_STATE_DEPRECATED = "deprecated"
TYPE_STATE_REMOVED = "removed"


def type_state_for_detail_type(detail_type: Any) -> str | None:
    """The type state a detail-type asserts, or ``None`` when it asserts none.

    ## The distinction the AC asks for is only available HERE

    "type-level drift flagged distinctly (dead types → fallback)" needs deprecated and
    removed to be different flags. They are indistinguishable in the ``ENTITYTYPE#``
    projection, because ``project_schema_types`` **withdraws the row for both**
    ``BlockDeprecated`` and ``BlockArchived`` — a deliberate choice there (the events
    carry no scope, so it removes from both projections blind), but it means projection
    absence cannot tell the two apart.

    The event can. So the event-driven path reads the distinction off the detail-type and
    never consults the projection for it, which also removes the ordering race with the
    other worker entirely.

    The SWEEP has no event, and therefore genuinely cannot make this distinction: an
    absent projection row is reported as {@link TYPE_STATE_REMOVED}, which is the weaker
    of the two claims and the safe direction — "the page falls back" is true either way.
    """
    if detail_type == DETAIL_BLOCK_DEPRECATED:
        return TYPE_STATE_DEPRECATED
    if detail_type == DETAIL_BLOCK_ARCHIVED:
        return TYPE_STATE_REMOVED
    return None


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------

SEVERITY_ATTENTION = "attention"
SEVERITY_INFO = "info"

#: The published body no longer validates — the specifics are in ``findings``.
FLAG_STALE_BINDINGS = "stale-bindings"
#: The bound entity type's schema was deprecated. Still resolvable during the grace
#: period; the view is not broken yet, and it is about to be.
FLAG_TYPE_DEPRECATED = "type-deprecated"
#: The bound entity type is gone. The definition is intact and unresolvable, so the
#: runtime falls back to the generic screen — which is a designed state, not an error.
FLAG_TYPE_REMOVED = "type-removed"
#: One or more bound ``actions[].workflowId`` were DELETED — a tombstone says so. Never
#: raised from a mere absence, which on an event-fed projection means only that we have
#: never heard of the id. See `workflow_projection.py` for the three states.
FLAG_WORKFLOW_MISSING = "workflow-missing"
#: The check could not be performed. The honest fourth state: "no flags" would claim a
#: clean bill of health this run did not earn.
FLAG_UNCHECKED = "unchecked"

FLAG_KINDS = (
    FLAG_STALE_BINDINGS,
    FLAG_TYPE_DEPRECATED,
    FLAG_TYPE_REMOVED,
    FLAG_WORKFLOW_MISSING,
    FLAG_UNCHECKED,
)


@dataclass(frozen=True)
class ViewFlag:
    """One conclusion about one view.

    ``count`` is present only where a number is the point (how many stale bindings, how
    many missing workflows) — a flag that carries ``count: 1`` for a singular condition
    would invite a surface to render "1" beside a chip that is already singular.
    """

    kind: str
    severity: str
    message: str
    count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the FLAGS row (and, through it, the management surface)."""
        out: dict[str, Any] = {
            "kind": self.kind,
            "severity": self.severity,
            "message": self.message,
        }
        if self.count is not None:
            out["count"] = self.count
        return out


def referenced_workflow_ids(definition: Any) -> frozenset[str]:
    """Workflow ids this definition's action slots bind.

    Tolerant of any body shape: the drift plane re-reads STORED bodies of any age, and a
    body that predates a contract tightening must produce a check rather than a crash.
    """
    actions = (definition or {}).get("actions") if isinstance(definition, dict) else None
    out: set[str] = set()
    for action in actions if isinstance(actions, list) else []:
        if not isinstance(action, dict):
            continue
        workflow_id = action.get("workflowId")
        if isinstance(workflow_id, str) and workflow_id:
            out.add(workflow_id)
    return frozenset(out)


def deleted_workflow_refs(definition: Any, deleted: frozenset[str]) -> frozenset[str]:
    """Bound workflow ids the projection has POSITIVE evidence were deleted.

    An intersection, not a set difference, and that inversion is the design. The obvious
    formulation — bound ids *absent from* the known set — needs the known set to be
    complete, which an event-fed projection with no backfill never is; it would flag every
    workflow created before this worker deployed. Deletion, by contrast, is something we
    OBSERVED (`PipelineDeleted` arrived and left a tombstone), so intersecting against it
    can only ever accuse a workflow that really is gone.

    The cost of the inversion is a blind spot rather than a false flag: a workflow deleted
    while this plane was not listening is never flagged. That is the correct direction for
    a plane whose output is shown to an admin as "you must fix this".
    """
    return frozenset(w for w in referenced_workflow_ids(definition) if w in deleted)


def flags_for(
    *,
    findings: list[SemanticFinding],
    field_set_resolved: bool,
    type_state: str,
    deleted_workflows: frozenset[str],
    scope: str,
) -> list[ViewFlag]:
    """The flags one revalidation concluded, in severity-then-declaration order.

    ``scope`` decides SEVERITY and nothing else. A ``platform`` view's problems are real
    and are not the tenant admin's: they cannot edit a platform seed, so an attention
    flag there would be an alarm with no action behind it. The AC says this in as many
    words — SYSTEM-partition findings route to the ops plane, "while the tenant surface
    shows an informational state" — so the same conclusions are recorded at
    {@link SEVERITY_INFO} and the ops-plane routing is the worker's job.
    """
    attention = SEVERITY_INFO if scope == SCOPE_PLATFORM else SEVERITY_ATTENTION
    out: list[ViewFlag] = []

    if type_state == TYPE_STATE_REMOVED:
        out.append(
            ViewFlag(
                kind=FLAG_TYPE_REMOVED,
                severity=attention,
                message=(
                    "the entity type this view is written for no longer exists, so pages "
                    "fall back to the generic entity screen"
                ),
            )
        )
    elif type_state == TYPE_STATE_DEPRECATED:
        out.append(
            ViewFlag(
                kind=FLAG_TYPE_DEPRECATED,
                severity=attention,
                message=(
                    "the schema behind this view's entity type is deprecated; the view "
                    "still resolves until the schema is archived"
                ),
            )
        )

    blocking = [f for f in findings if f.severity == SEVERITY_BLOCKING]
    if blocking:
        out.append(
            ViewFlag(
                kind=FLAG_STALE_BINDINGS,
                severity=attention,
                message=(
                    f"{len(blocking)} binding(s) in the published view no longer resolve; "
                    "the affected sections render their designed unbound state"
                ),
                count=len(blocking),
            )
        )

    if deleted_workflows:
        out.append(
            ViewFlag(
                kind=FLAG_WORKFLOW_MISSING,
                severity=attention,
                message=(
                    f"{len(deleted_workflows)} workflow action(s) reference a workflow that "
                    "has been deleted; the action is not offered to readers"
                ),
                count=len(deleted_workflows),
            )
        )

    if not field_set_resolved:
        # ALWAYS informational, even on a tenant view: "we could not check" is not a
        # defect the admin can act on, and ranking it as attention would put every view
        # of an ungoverned type permanently in the needs-attention bucket.
        out.append(
            ViewFlag(
                kind=FLAG_UNCHECKED,
                severity=SEVERITY_INFO,
                message=(
                    "this view's entity type did not resolve a field set, so its bindings "
                    "were not checked"
                ),
            )
        )

    return out


def needs_attention(flags: list[ViewFlag]) -> bool:
    """Whether any flag is the tenant admin's to act on. The list surface's one boolean."""
    return any(flag.severity == SEVERITY_ATTENTION for flag in flags)


# ---------------------------------------------------------------------------
# The FLAGS carrier row
# ---------------------------------------------------------------------------


#: How many findings ride on the row before it starts truncating.
#:
#: A DynamoDB item is capped at 400 KB and a ``SemanticFinding`` serializes to a few
#: hundred bytes, so an uncapped list is a write that fails rather than a row that is
#: large — and it fails for exactly the views that need the row most, the worst-drifted
#: ones. 200 is far under the limit and far past useful: the flag already carries the
#: total count, and nobody triages the two-hundredth stale binding from a list.
MAX_STORED_FINDINGS = 200


def build_flags_row(
    *,
    entity_type_id: str,
    scope: str,
    flags: list[ViewFlag],
    findings: list[SemanticFinding],
    field_set_resolved: bool,
    checked_version: int | None,
    trigger: str,
    checked_by: str,
    now: str,
) -> dict[str, Any]:
    """The FLAGS row's attributes (everything except the tenant PK).

    ## The row is written on EVERY check, including a clean one

    A missing row and a row with ``flags: []`` are different facts — "never checked" and
    "checked at 14:02, nothing wrong" — and the management surface needs both. This is the
    same posture ``ASSETPRED#`` takes (row-absent = unknown, row-present = authoritative
    verbatim), and it is why a clean result does not delete the row.

    ## ``needs_attention`` is stored, derived here

    Derived data in a row is usually a liability. It is written here because the surface's
    only whole-tenant question is "which rows need me", the answer has to be projectable
    without unpacking a list, and there is exactly one writer — this function — so the
    stored value and the list cannot disagree.

    ``checked_version`` is the lifecycle version whose body was validated, so a flag can
    never be read as applying to a version published after the check.

    ## ``findings`` is truncated, and says when it was

    See {@link MAX_STORED_FINDINGS}. Truncation is recorded rather than silent, because a
    surface reading a 200-entry list would otherwise present it as the whole story: the
    flag's ``count`` remains the true total, and ``findings_truncated`` marks the list as
    a sample. Losing the tail is the right trade — the alternative is a write that fails
    for the most-drifted views, which is a row that says nothing at all.
    """
    stored = findings[:MAX_STORED_FINDINGS]
    row = {
        "SK": flags_sk(entity_type_id),
        "row_kind": ROW_KIND_FLAGS,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "flags": [flag.to_dict() for flag in flags],
        "findings": [finding.to_dict() for finding in stored],
        "needs_attention": needs_attention(flags),
        "field_set_resolved": field_set_resolved,
        "checked_version": checked_version,
        "checked_at": now,
        "checked_by": checked_by,
        "trigger": trigger,
    }
    if len(findings) > len(stored):
        row["findings_truncated"] = True
        row["findings_total"] = len(findings)
    return row
