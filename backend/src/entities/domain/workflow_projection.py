"""The local workflow projection: what we KNOW about a workflow, and what we do not.

Pure Python, no AWS imports.

## What this projection is for, and why the Entity Service cannot just ask

Three consumers need facts about workflows, and none of them may reach into another domain's
table or make a synchronous cross-service call on a hot path:

* the **semantic validator's** ``ENTITYVIEW-027`` rule (``known_workflow_ids``);
* the **context summary's** ``runWorkflow`` action, whose key has never been emitted — the
  frontend gate has been fail-closed on every deployment since it was added;
* the **drift plane**, which flags a published view whose action points at a workflow that
  has since been deleted ("missing workflows flag the view via lifecycle events,
  never render broken affordances").

So the facts are projected locally from `media-lake.pipelines` lifecycle events, the way the
type catalog is projected from Schema events.

## ``workflowId`` is a pipelines-domain id, and the contract says so

The view editor once declined to build a workflow picker because "nothing in this repo establishes that
a `workflowId` is a `pipelineId`". The contract does:
`contracts/entity-view-definition/view-definition.schema.json` describes `workflowId` as a
**"Pipelines-domain workflow id"**. So ``workflowId == pipeline_id``, and these events are the
right feed.

## TOMBSTONES, not a completeness marker — and this is the whole design

An event-fed projection starts EMPTY, and there is no backfill: a full sync would need an
internal IAM-authorized "list this tenant's workflow ids" route on the pipelines domain,
and the public routes are JWT-capability gated (``pipelines:list``) so a SigV4 service
principal carries no claims and is denied. That route does not exist; it is filed.

The first design of this module tried to work around that with a completeness marker a
reconciliation would stamp. **That marker was a lie.** It could only ever mean "events have
been flowing since the first sweep", while every consumer read it as "this is the whole
set" — so a tenant with fifty pre-existing pipelines and no pipeline activity since deploy
would have been recorded as having *none*: every bound workflow flagged missing, and
``runWorkflow`` closed for a tenant that can run workflows.

The way out is to stop needing completeness. Deletion is **positive evidence**, and
``PipelineDeleted`` is exactly that evidence arriving. So the projection records three
states rather than two, in two SK families:

| what we hold | what it means | what may be concluded |
|---|---|---|
| a ``WORKFLOW#{id}`` row | the workflow was created and not since deleted | it EXISTS |
| a ``WORKFLOWGONE#{id}`` row | ``PipelineDeleted`` arrived for it | it does NOT exist |
| neither | we have never seen an event for it | **nothing** |

Every consumer then asks a question the projection can actually answer:

* the drift plane asks *"is this bound id known-DELETED"* — refutable from a tombstone, with
  no completeness required. This is the missing-workflow case and the one with a real consequence.
* ``runWorkflow`` asks *"is there at least ONE live workflow"* — a bounded existence query,
  positive-only, fail-closed when the answer is no rows.
* ``ENTITYVIEW-027`` asks *"is this id absent from the whole set"*, which is the one question
  that genuinely needs completeness — so it stays silent until the backfill route exists.
  ``known_workflow_ids`` returns ``None`` and says why.

Two SK families rather than a ``deleted`` flag on one row, because the shapes of the reads
differ: "any live workflow at all" has to be a ``Limit``-bounded query (a filter applies
*after* the limit in DynamoDB, so a flag on a shared prefix could not be answered cheaply),
while "is this one dead" is a point read.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "DETAIL_PIPELINE_CREATED",
    "DETAIL_PIPELINE_CREATED_FROM_TEMPLATE",
    "DETAIL_PIPELINE_DELETED",
    "DETAIL_PIPELINE_DEPLOYED",
    "DETAIL_PIPELINE_UPDATED",
    "PIPELINE_DETAIL_TYPES",
    "WORKFLOW_DELETE",
    "WORKFLOW_NOOP",
    "WORKFLOW_UPSERT",
    "WorkflowDelta",
    "build_workflow_row",
    "known_workflow_ids",
    "plan_workflow_delta",
]

# ---------------------------------------------------------------------------
# The wire vocabulary we consume (the pipelines domain's, not ours)
# ---------------------------------------------------------------------------

DETAIL_PIPELINE_CREATED = "PipelineCreated"
DETAIL_PIPELINE_CREATED_FROM_TEMPLATE = "PipelineCreatedFromTemplate"
DETAIL_PIPELINE_UPDATED = "PipelineUpdated"
DETAIL_PIPELINE_DEPLOYED = "PipelineDeployed"
DETAIL_PIPELINE_DELETED = "PipelineDeleted"

#: The lifecycle detail-types this projection subscribes to.
#:
#: ``PipelineDeploymentFailed`` is deliberately ABSENT. A failed deploy does not unmake a
#: pipeline — the row stays, the pipeline still exists, and a view binding it is not
#: drifted. Subscribing would have produced a flag that appears and disappears with
#: somebody else's build failures.
#:
#: ``ExecutionStarted`` / ``ExecutionCompleted`` / ``ExecutionFailed`` are absent for the
#: same class of reason: a RUN is not the workflow's existence. They are also the busiest
#: events in the platform, so subscribing would be the most expensive no-op available.
PIPELINE_DETAIL_TYPES = (
    DETAIL_PIPELINE_CREATED,
    DETAIL_PIPELINE_CREATED_FROM_TEMPLATE,
    DETAIL_PIPELINE_UPDATED,
    DETAIL_PIPELINE_DEPLOYED,
    DETAIL_PIPELINE_DELETED,
)

# ---------------------------------------------------------------------------
# Deltas
# ---------------------------------------------------------------------------

WORKFLOW_UPSERT = "upsert"
WORKFLOW_DELETE = "delete"
WORKFLOW_NOOP = "noop"


@dataclass(frozen=True)
class WorkflowDelta:
    """What one pipeline event does to the projection.

    ``deployed`` is tri-state on purpose. ``True`` from ``PipelineDeployed``, ``None`` from
    every other upsert — meaning "this event says nothing about deployment", which must not
    be written as ``False`` over a row that already knows better. Events arrive out of order
    (``PipelineUpdated`` after ``PipelineDeployed`` is ordinary), and a coerced ``False``
    would silently un-deploy a live workflow in the projection.
    """

    action: str
    tenant_id: str
    workflow_id: str | None = None
    name: str | None = None
    deployed: bool | None = None


def plan_workflow_delta(detail_type: Any, detail: Any) -> WorkflowDelta:
    """Route one `media-lake.pipelines` event to a projection write.

    Returns {@link WORKFLOW_NOOP} rather than raising for an unrecognised detail-type or a
    detail missing its ids: an event we do not model is not a failure, and putting it into a
    retry loop would fill a DLQ with records that will never become interesting.
    """
    detail = detail if isinstance(detail, dict) else {}
    tenant_id = str(detail.get("tenant_id") or "")
    workflow_id = str(detail.get("pipeline_id") or "")

    if not tenant_id or not workflow_id or detail_type not in PIPELINE_DETAIL_TYPES:
        return WorkflowDelta(action=WORKFLOW_NOOP, tenant_id=tenant_id)

    if detail_type == DETAIL_PIPELINE_DELETED:
        return WorkflowDelta(action=WORKFLOW_DELETE, tenant_id=tenant_id, workflow_id=workflow_id)

    # `PipelineDeployed` names the pipeline in `pipeline_name`; the create events use `name`;
    # `PipelineUpdated` carries neither. A name is display sugar for the management surface —
    # its absence never blocks the existence fact.
    name = detail.get("pipeline_name") or detail.get("name")
    return WorkflowDelta(
        action=WORKFLOW_UPSERT,
        tenant_id=tenant_id,
        workflow_id=workflow_id,
        name=str(name) if isinstance(name, str) and name else None,
        deployed=True if detail_type == DETAIL_PIPELINE_DEPLOYED else None,
    )


# ---------------------------------------------------------------------------
# Row shape
# ---------------------------------------------------------------------------


def build_workflow_row(
    *,
    workflow_id: str,
    name: str | None,
    deployed: bool | None,
    now: str,
) -> dict[str, Any]:
    """The live row's attributes for one workflow (no PK/SK — the repo owns those).

    Keys are OMITTED rather than nulled when the event said nothing about them, which is
    what lets the repository's merge leave a prior value in place. A row that always carried
    every key would make every upsert a full overwrite and lose the tri-state ``deployed``.
    """
    row: dict[str, Any] = {"workflow_id": workflow_id, "updated_at": now}
    if name is not None:
        row["name"] = name
    if deployed is not None:
        row["deployed"] = deployed
    return row


# ---------------------------------------------------------------------------
# What each consumer may conclude
# ---------------------------------------------------------------------------


def known_workflow_ids(rows: Any) -> frozenset[str] | None:
    """The set ``ENTITYVIEW-027`` may refute a reference against — always ``None`` today.

    That rule asks "is this id absent from the whole set", which is the one question this
    projection cannot answer: it is fed by events with no backfill, so an id it has never
    seen may exist perfectly well. Returning the accumulated ids would flag every workflow
    created before this worker deployed.

    It is a function rather than a bare ``None`` at the call site so the seam is visible and
    typed: when the internal pipelines list route exists (filed), a real sync makes this
    return a set, and ``WORKFLOW_RULE_IS_ADVISORY`` can flip in the same change.

    The two questions that CAN be answered soundly are elsewhere:
    {@link deleted_workflow_ids} (positive evidence of non-existence) and the repository's
    bounded "is there any live workflow" query.
    """
    del rows  # accepted so the signature is stable across the change that fills it in
    return None


def deleted_workflow_ids(tombstones: Any) -> frozenset[str]:
    """Ids the projection has POSITIVE evidence do not exist — ``PipelineDeleted`` arrived.

    This needs no completeness, which is the whole point: a tombstone is a fact we observed,
    not an inference from an absence. It is what makes "missing workflows flag the
    view" sound on a projection that has never been backfilled.
    """
    out: set[str] = set()
    for row in tombstones if isinstance(tombstones, list) else []:
        if not isinstance(row, dict):
            continue
        workflow_id = row.get("workflow_id")
        if isinstance(workflow_id, str) and workflow_id:
            out.add(workflow_id)
    return frozenset(out)


__all__.append("deleted_workflow_ids")
