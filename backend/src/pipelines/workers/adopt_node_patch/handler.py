"""Adopt node patch releases into deployed pipelines automatically.

Patches flow; minors are released. When the node catalog publishes a new
version (``NodeCreated`` / ``NodeUpdated`` on the bus), this worker finds every
**deployed** pipeline that uses that node type, and for each one:

- if the new version is a **patch** of the pipeline's current pin and inside the
  pin's recorded ``version_range`` → advance the pin on every instance of that
  type (uniformity by construction), record a version-history entry with
  ``trigger: node_patch``, and redeploy through the same lock + Deploy Lambda the
  redeploy route uses;
- if it is a minor/major → do nothing here. The existing update-availability
  read (``node_version_bump``) surfaces it; a person or a template release
  moves it.

Per-pipeline opt-out: ``auto_adopt_patches: false``. There is no global switch.

Delivery: EventBridge rule → SQS (bounded concurrency; ``report_batch_item_failures``)
→ this handler. A pipeline mid-deploy (lock conflict, or a deploy already in
progress, such as the redeploy of an earlier patch released with this one) is
returned as a batch item failure so SQS retries it later; a pipeline whose deploy
invocation fails has its pins reverted and is not retried for this version (the
record says why).

Invocation is idempotent: a pipeline already at the new version is skipped.

"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.models import DeploymentStatus, Pipeline
from domain.node_ranges import is_patch_within
from infra.repositories import PipelineRepository

from shared_utilities.time_utils import utc_iso

logger = Logger(service="adopt-node-patch")
metrics = Metrics(namespace="MediaLake/Pipelines", service="adopt-node-patch")

ADOPTION_TRIGGER = "node_patch"

#: A deploy in progress: the pipeline returns to DEPLOYED (or FAILED) shortly.
_DEPLOYING = frozenset(
    {
        DeploymentStatus.INITIALIZING,
        DeploymentStatus.VALIDATING,
        DeploymentStatus.PROVISIONING,
        DeploymentStatus.CREATING_RESOURCES,
        DeploymentStatus.PROCESSING_NODES,
        DeploymentStatus.BUILDING_ASL,
        DeploymentStatus.CREATING_STATE_MACHINE,
        DeploymentStatus.CREATING_EVENT_RULES,
        DeploymentStatus.FINALIZING,
    }
)


@dataclass
class AdoptionOutcome:
    tenant_id: str
    pipeline_id: str
    node_type: str
    from_version: str
    to_version: str
    outcome: str  # adopted | skipped_opt_out | skipped_not_patch | skipped_same | retry_locked | retry_deploying | reverted_invoke_failed
    detail: str = ""
    instances: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Event parsing
# ---------------------------------------------------------------------------


def _node_events(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``[(record_id, node_id, version)]`` from an SQS batch of EventBridge envelopes."""
    out: list[tuple[str, str, str]] = []
    for record in event.get("Records", []):
        try:
            envelope = json.loads(record.get("body") or "{}")
        except ValueError:
            logger.warning("Unparseable SQS body", extra={"message_id": record.get("messageId")})
            continue
        detail_type = envelope.get("detail-type") or envelope.get("detailType") or ""
        if detail_type not in ("NodeCreated", "NodeUpdated"):
            continue
        detail = envelope.get("detail") or {}
        # The seeder re-announces every shipped version on every deploy; only a
        # version it actually wrote is a release worth a fleet pass.
        if detail.get("version_written") is False:
            continue
        node_id = detail.get("node_id") or detail.get("nodeId")
        version = detail.get("version")
        if node_id and version:
            out.append((record.get("messageId", ""), str(node_id), str(version)))
    return out


# ---------------------------------------------------------------------------
# Fleet enumeration
# ---------------------------------------------------------------------------


def _scan_adoptable_pipelines(table_name: str) -> list[dict[str, Any]]:
    """Every pipeline item across tenants that is deployed or being deployed.

    A pipeline mid-deploy is included so ``process`` can retry it: when two patches
    used by one pipeline are released together, the first adoption redeploys it and
    the second release must not miss it for good (catalog-scale table; see
    fleet_revalidation).
    """
    from boto3.dynamodb.conditions import Attr  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(table_name)
    statuses = [DeploymentStatus.DEPLOYED.value, *sorted(s.value for s in _DEPLOYING)]
    kwargs: dict[str, Any] = {
        "FilterExpression": Attr("SK").begins_with("PIPELINE#")
        & ~Attr("SK").contains("#VERSION#")
        & ~Attr("SK").contains("#DRAFT#")
        & ~Attr("SK").contains("#ALIAS#")
        & Attr("status").is_in(statuses),
    }
    items: list[dict[str, Any]] = []
    while True:
        resp = table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


# ---------------------------------------------------------------------------
# Adoption
# ---------------------------------------------------------------------------


def _deploy_lambda_invoke(
    pipeline: Pipeline, version_token: str, *, node_type: str, from_version: str, to_version: str
) -> None:
    function_arn = os.environ["DEPLOY_PIPELINE_FN_ARN"]
    payload = {
        "action": "deploy",
        "pipeline_id": pipeline.pipeline_id,
        "tenant_id": pipeline.tenant_id,
        "version_token": version_token,
        "user_id": "",
        # Why this deploy happened — the deploy worker records it and, on failure,
        # the operator can see which node patch it was.
        "trigger": ADOPTION_TRIGGER,
        "adoption": {"node_type": node_type, "from": from_version, "to": to_version},
    }
    boto3.client("lambda").invoke(
        FunctionName=function_arn,
        InvocationType="Event",
        Payload=json.dumps(payload).encode("utf-8"),
    )


def adopt_into_pipeline(
    repo: PipelineRepository, pipeline: Pipeline, node_type: str, new_version: str
) -> AdoptionOutcome:
    """Decide and, if a patch, adopt ``new_version`` of ``node_type`` into ``pipeline``."""
    base = {
        "tenant_id": pipeline.tenant_id,
        "pipeline_id": pipeline.pipeline_id,
        "node_type": node_type,
        "to_version": new_version,
    }
    if pipeline.configuration is None:
        return AdoptionOutcome(
            **base, from_version="", outcome="skipped_same", detail="no configuration"
        )
    instances = [n for n in pipeline.configuration.nodes if n.node_type == node_type]
    if not instances:
        return AdoptionOutcome(
            **base, from_version="", outcome="skipped_same", detail="node type not used"
        )
    current = instances[0].version or ""
    if not getattr(pipeline, "auto_adopt_patches", True):
        return AdoptionOutcome(**base, from_version=current, outcome="skipped_opt_out")
    if current == new_version:
        return AdoptionOutcome(**base, from_version=current, outcome="skipped_same")
    version_range = instances[0].version_range or (f"~{current}" if current else "")
    try:
        is_patch = bool(current and version_range) and is_patch_within(
            version_range, current, new_version
        )
    except ValueError as exc:
        # A pin or range this module cannot read (hand-edited row, unknown grammar):
        # leave the pipeline where it is rather than fail the whole fleet pass.
        return AdoptionOutcome(
            **base, from_version=current, outcome="skipped_not_patch", detail=str(exc)
        )
    if not is_patch:
        # Minor/major or out of range: update-availability surfaces it; nothing moves.
        return AdoptionOutcome(
            **base,
            from_version=current,
            outcome="skipped_not_patch",
            detail=f"range {version_range!r}",
        )

    # 1. Advance every instance of the type together (uniformity by construction).
    previous = {n.instance_id: n.version for n in instances}
    for n in instances:
        n.version = new_version
        n.version_range = n.version_range or version_range

    # 2. Take the deploy lock exactly as the redeploy route does.
    new_token = uuid.uuid4().hex
    try:
        repo.conditional_update_status(
            tenant_id=pipeline.tenant_id,
            pipeline_id=pipeline.pipeline_id,
            expected_token=pipeline.version_token or "",
            expected_status=pipeline.status.value,
            new_status=DeploymentStatus.INITIALIZING.value,
            new_version_token=new_token,
        )
    except repo.ConditionalCheckFailed:
        for n in instances:
            n.version = previous[n.instance_id]
        return AdoptionOutcome(
            **base, from_version=current, outcome="retry_locked", instances=list(previous)
        )

    # 3. Persist the advanced definition and the history entry.
    pipeline.version_token = new_token
    pipeline.status = DeploymentStatus.INITIALIZING
    pipeline.current_version += 1
    repo.update(pipeline.tenant_id, pipeline)
    repo.create_version(
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.pipeline_id,
        version=pipeline.current_version,
        snapshot={
            "trigger": ADOPTION_TRIGGER,
            "outcome": "adopted",
            "node_type": node_type,
            "from": current,
            "to": new_version,
            "instances": sorted(previous),
            "adopted_at": utc_iso(),
            "nodes": [
                {
                    "instance_id": n.instance_id,
                    "node_type": n.node_type,
                    "alias": n.alias,
                    "version": n.version,
                }
                for n in pipeline.configuration.nodes
            ],
            # The whole graph as it now stands, the shape every version row carries
            # so compare and replay read this version directly.
            "configuration": pipeline.configuration.model_dump(mode="json"),
        },
    )

    # 4. Redeploy. If the invoke itself fails, revert — the live state machine was
    #    never replaced, so the previous pin is still what runs.
    try:
        _deploy_lambda_invoke(
            pipeline, new_token, node_type=node_type, from_version=current, to_version=new_version
        )
    except Exception as exc:  # noqa: BLE001 — any invoke failure reverts
        for n in instances:
            n.version = previous[n.instance_id]
        pipeline.status = DeploymentStatus.DEPLOYED
        pipeline.current_version += 1
        repo.update(pipeline.tenant_id, pipeline)
        repo.update_status(
            pipeline.tenant_id, pipeline.pipeline_id, DeploymentStatus.DEPLOYED.value
        )
        # The history must not end on "adopted" when nothing was: a second
        # entry says the pin went back and why.
        repo.create_version(
            tenant_id=pipeline.tenant_id,
            pipeline_id=pipeline.pipeline_id,
            version=pipeline.current_version,
            snapshot={
                "trigger": ADOPTION_TRIGGER,
                "outcome": "reverted_invoke_failed",
                "node_type": node_type,
                "from": new_version,
                "to": current,
                "reason": str(exc)[:500],
                "reverted_at": utc_iso(),
                "nodes": [
                    {
                        "instance_id": n.instance_id,
                        "node_type": n.node_type,
                        "alias": n.alias,
                        "version": n.version,
                    }
                    for n in pipeline.configuration.nodes
                ],
                "configuration": pipeline.configuration.model_dump(mode="json"),
            },
        )
        return AdoptionOutcome(
            **base,
            from_version=current,
            outcome="reverted_invoke_failed",
            detail=str(exc),
            instances=list(previous),
        )

    return AdoptionOutcome(
        **base, from_version=current, outcome="adopted", instances=list(previous)
    )


def _deploying_outcome(
    pipeline: Pipeline, node_type: str, new_version: str
) -> AdoptionOutcome | None:
    """``retry_deploying`` for a pipeline mid-deploy that this release could change.

    ``None`` when the release cannot touch it (type not used, opted out, already at
    the version), so an unrelated deploy never delays the message.
    """
    if pipeline.configuration is None or not getattr(pipeline, "auto_adopt_patches", True):
        return None
    instances = [n for n in pipeline.configuration.nodes if n.node_type == node_type]
    if not instances:
        return None
    current = instances[0].version or ""
    if current == new_version:
        return None
    return AdoptionOutcome(
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.pipeline_id,
        node_type=node_type,
        from_version=current,
        to_version=new_version,
        outcome="retry_deploying",
        detail=f"deploy in progress ({pipeline.status.value})",
        instances=[n.instance_id for n in instances],
    )


def process(
    event: dict[str, Any], *, repo: PipelineRepository | None = None, table_name: str | None = None
) -> dict[str, Any]:
    """Process one SQS batch. Returns the Lambda batch response (partial failures for retries)."""
    table = table_name or os.environ["PIPELINES_TABLE"]
    repo = repo or PipelineRepository(table)
    failures: list[dict[str, str]] = []
    outcomes: list[AdoptionOutcome] = []

    events = _node_events(event)
    # One fleet enumeration per batch, not per message: the scan is the expensive
    # part and the fleet does not change between two messages of one invocation.
    fleet = _scan_adoptable_pipelines(table) if events else []
    for message_id, node_id, version in events:
        retry_this_message = False
        for item in fleet:
            pipeline = repo.get(item["tenant_id"], item["pipeline_id"])
            if pipeline is None:
                continue
            if pipeline.status in _DEPLOYING:
                # Read again per message, so this also covers an earlier message of
                # this batch that just started the redeploy. Retried after the
                # visibility timeout, when the deploy has finished.
                outcome = _deploying_outcome(pipeline, node_id, version)
                if outcome is None:
                    continue
            elif pipeline.status is not DeploymentStatus.DEPLOYED:
                continue
            else:
                outcome = adopt_into_pipeline(repo, pipeline, node_id, version)
            outcomes.append(outcome)
            metrics.add_metric(
                name=f"NodePatchAdoption_{outcome.outcome}", unit=MetricUnit.Count, value=1
            )
            logger.info("node patch adoption", extra=outcome.__dict__)
            if outcome.outcome in ("retry_locked", "retry_deploying"):
                retry_this_message = True
        if retry_this_message and message_id:
            failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures, "outcomes": [o.__dict__ for o in outcomes]}


@logger.inject_lambda_context
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    result = process(event)
    return {"batchItemFailures": result["batchItemFailures"]}
