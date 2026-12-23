"""Pipeline domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import Any, ClassVar


@dataclass
class PipelineCreated:
    """Published when a new pipeline is created.

    ``creator_principal_type`` carries through the authorizer principal
    type (``user`` or ``api_key``) so the notifications bridge can route
    creation notifications appropriately — direct DM to the creator when
    a human created it, broadcast to subscribers of API-key creations
    when a service did.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    creator_principal_type: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class PipelineCreatedFromTemplate:
    """Published when a pipeline is instantiated from an internal template.

    A specialised :class:`PipelineCreated` carrying the source template
    lineage (``source_template_id`` / ``source_template_version``) so
    downstream consumers (analytics, the templates service usage counter)
    can attribute the new pipeline back to the template it was minted
    from. ``detail_type`` maps to
    ``PipelinesService.EventTypes.PIPELINE_CREATED_FROM_TEMPLATE``.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    creator_principal_type: str = ""
    source_template_id: str = ""
    source_template_version: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineCreatedFromTemplate", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class PipelineUpdated:
    """Published when a pipeline configuration changes."""

    pipeline_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "actor_id": "updated_by",
    }


@dataclass
class PipelinePromptBindingsChanged:
    """Published when a pipeline is saved or deleted: ALL of its prompt bindings now.

    Each binding is ``{node_id, prompt_ref, range, label, version}`` with the
    reference exactly as the node stores it (id or slug). An empty list on delete.
    The Prompts bindings-projection worker replaces its ``BINDING#`` rows for the
    pipeline; the synchronous row write at save is the primary
    path and this is the reconciliation.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    pipeline_name: str = ""
    bindings: list[dict[str, Any]] = field(default_factory=list)
    performed_by: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelinePromptBindingsChanged", init=False)

    # Projection reconciliation fact for the Prompts bindings worker; the save or
    # delete it rides with is already recorded by PipelineUpdated / PipelineDeleted.
    activity: ClassVar[None] = None


@dataclass
class PipelineDeleted:
    """Published when a pipeline is deleted."""

    pipeline_id: str = ""
    tenant_id: str = ""
    deleted_by: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "actor_id": "deleted_by",
    }


@dataclass
class PipelineDeployed:
    """Published when a pipeline finishes a successful deployment or redeploy.

    Emitted by the Deploy Lambda at the end of ``deploy_pipeline`` once the
    ResourceManifest has been persisted and the pipeline row is in
    ``DEPLOYED``.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    deployed_by: str = ""
    creator_principal_type: str = ""
    pipeline_name: str = ""
    state_machine_arn: str = ""
    lambda_count: int = 0
    trigger_count: int = 0
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineDeployed", init=False)
    activity: ClassVar[dict] = {
        "action": "deployed",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "resource_label": "pipeline_name",
        "actor_id": "deployed_by",
    }


@dataclass
class PipelineToggled:
    """Published when a pipeline is enabled or disabled (its triggers resume or pause).

    The webhooks domain pauses and resumes the pipeline's webhook endpoints on it, so a
    sender to a disabled pipeline gets 503 + Retry-After instead of a run queued for
    whenever the pipeline is re-enabled.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    active: bool = True
    toggled_by: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineToggled", init=False)
    # One event covers both directions (``active``); a static verb cannot say
    # enabled vs disabled, so the row reads "toggled" and the detail carries it.
    activity: ClassVar[dict] = {
        "action": "toggled",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "actor_id": "toggled_by",
    }


@dataclass
class PipelineDeploymentFailed:
    """Published when a pipeline deploy / redeploy fails.

    Emitted by the Deploy Lambda's ``_handle_failure`` path right after
    the pipeline row is flipped to ``FAILED`` and ``deployment_error`` is
    persisted. The notifications bridge maps this to a ``JOB_FAILED``
    notification and routes it to the original creator (when human) plus
    any subscribers of the ``pipeline.failed`` topic.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    failed_by: str = ""
    creator_principal_type: str = ""
    pipeline_name: str = ""
    error_code: str = ""
    error_stage: str = ""
    error_message: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="PipelineDeploymentFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "deployment_failed",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "resource_label": "pipeline_name",
        "severity": "warning",
        "actor_id": "failed_by",
    }


@dataclass
class ExecutionStarted:
    """Published when a pipeline execution begins.

    ``run_group_id``: when the run belongs to a bin
    launch, the realtime bridge fans the update out to the
    ``executions:rungroup:{id}`` channel so the Asset Bin's live counts
    accumulate client-side.
    """

    execution_id: str = ""
    pipeline_id: str = ""
    tenant_id: str = ""
    trigger_source: str = ""
    source_region: str = ""
    source_account_id: str = ""
    run_group_id: str = ""
    # Subject + correlation, same reason as on Completed/Failed: a
    # pipeline-event-trigger listening for "Execution Started" needs a subject to
    # synthesise an envelope from, or every match is refused at the gate.
    asset_ids: list[str] = field(default_factory=list)
    correlation_id: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="ExecutionStarted", init=False)
    activity: ClassVar[None] = (
        None  # high-frequency per-run tick; the executions observability hub is its surface, not the activity page
    )


@dataclass
class AgentTriggerRequested:
    """Published when the interface agent launches a workflow on an asset.

    The pipeline's agent-trigger EventBridge rule matches on
    ``(source, detail-type, tenant_id, pipeline_id)`` and routes to the
    pipeline's trigger SQS queue; the trigger worker starts the execution and
    threads ``initiator_user_id`` into the SFN context so completion
    notifications reach whoever launched it (agent-launch-workflows golden
    path).

    ``envelope`` carries the canonical ``trigger-output/3`` envelope and is the
    ONLY place the trigger worker looks for the subject — see
    :mod:`shared_utilities.trigger_envelope`. ``asset_id`` is retained as a flat
    field purely so existing agent-trigger EventBridge rules and log queries
    that filter on ``detail.asset_id`` keep matching; it is not the subject.
    """

    pipeline_id: str = ""
    tenant_id: str = ""
    asset_id: str = ""
    initiator_user_id: str = ""
    envelope: dict[str, Any] = field(default_factory=dict)
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="AgentTriggerRequested", init=False)
    activity: ClassVar[dict] = {
        "action": "triggered",
        "resource_type": "pipeline",
        "resource_id": "pipeline_id",
        "actor_id": "initiator_user_id",
    }


@dataclass
class ExecutionCompleted:
    """Published when a pipeline execution succeeds.

    ``asset_ids`` and ``correlation_id`` were absent until the decomposition work
    found that a ``pipeline-event-trigger`` provisions a valid rule and yet every
    match was refused at the trigger worker's envelope gate: the event named no
    subject, so no downstream run could be synthesised from it. The subject assets
    the run acted on are already in the SFN context (``input_subjects``); carrying
    them here is what makes "run pipeline B when pipeline A finishes on asset X"
    possible. ``correlation_id`` rides along so the downstream run joins the same
    story rather than minting a new root.
    """

    execution_id: str = ""
    pipeline_id: str = ""
    tenant_id: str = ""
    duration_seconds: int = 0
    source_region: str = ""
    source_account_id: str = ""
    run_group_id: str = ""
    # The user who launched this run (empty for event/system-triggered runs).
    # Threaded through the SFN context by the trigger worker so completion
    # notifications can reach the initiator (agent-launched workflows).
    initiator_user_id: str = ""
    # Subject asset(s) the run acted on — the reference a chained pipeline needs.
    asset_ids: list = field(default_factory=list)
    correlation_id: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="ExecutionCompleted", init=False)
    activity: ClassVar[None] = (
        None  # high-frequency per-run tick consumed by triggers/notifications; executions hub owns the surface
    )


@dataclass
class ExecutionFailed:
    """Published when a pipeline execution fails. See ExecutionCompleted for asset_ids."""

    execution_id: str = ""
    pipeline_id: str = ""
    tenant_id: str = ""
    error_type: str = ""
    error_message: str = ""
    failed_state_name: str = ""
    source_region: str = ""
    source_account_id: str = ""
    run_group_id: str = ""
    # The user who launched this run (empty for event/system-triggered runs).
    # See ExecutionCompleted.initiator_user_id.
    initiator_user_id: str = ""
    asset_ids: list = field(default_factory=list)
    correlation_id: str = ""
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="ExecutionFailed", init=False)
    activity: ClassVar[None] = (
        None  # high-frequency per-run tick; failures surface in the executions hub and via notifications, not the activity page
    )


@dataclass
class BatchSettled:
    """Published once when every run of a batch (a run group) has finished.

    The detail is composed by ``domain.batch_settlement.build_batch_settled_detail``
    and carried whole in ``detail``: identity, creator and permissions snapshot,
    per-member outcomes, everything the runs produced, and a canonical trigger
    envelope so a ``batch-settled-trigger`` pipeline starts from it directly.
    """

    tenant_id: str = ""
    batch_id: str = ""
    kind: str = ""
    state: str = ""
    created_by: str = ""
    permissions_snapshot: list = field(default_factory=list)
    #: The pipeline the members ran: ``{pipeline_id, pipeline_name, pipeline_version_id,
    #: environment_id}``. Named ``batch_source`` because ``source`` is the EventBridge
    #: source every event dataclass carries.
    batch_source: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    members: list = field(default_factory=list)
    produced: list = field(default_factory=list)
    settled_at: str = ""
    initiator_user_id: str = ""
    triggered_by: str = ""
    envelope: dict = field(default_factory=dict)
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="BatchSettled", init=False)
    activity: ClassVar[None] = (
        None  # machine-to-machine settlement fact (trigger envelope + realtime fan-out); run outcomes live in the executions hub
    )


@dataclass
class NodeExternalJobCompleted:
    """Bridges a child execution's terminal state to the async-job router.

    Published by the execution event processor when a terminal execution
    carries ``parent_execution_id`` (a SPAWNED child). The
    AsyncJobCompletionRouter correlates it on ``(tenant_id, media-lake.nodes,
    job_id == child execution id)`` and resumes the parent's parked
    invoke-pipeline step — success delivers the child's outputs, failure
    propagates the child's error class (aborted children propagate as a
    distinct aborted-child failure).
    """

    event_source: str = "media-lake.nodes"
    job_id: str = ""  # the child execution id (pre-minted child-… name)
    tenant_id: str = ""
    status: str = ""  # completed | failed | aborted | timed_out
    error_class: str = ""
    error: str = ""
    child_execution_id: str = ""
    child_pipeline_id: str = ""
    output: dict | None = None
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodeExternalJobCompleted", init=False)
    activity: ClassVar[None] = (
        None  # internal relay resuming a parked parent step via the async-job router, not user activity
    )


@dataclass
class PipelineStateTenantErased:
    """Erasure ack of the pipeline state store for the tenant cascade delete.

    Published by the pipeline-state erasure worker after it deleted every trigger
    and state row and every overflow object of a deleted tenant (pipeline state). ``domain`` is ``pipeline-state``, not ``pipelines``: this worker
    erases the state store only, so it never claims the pipelines and executions
    tables erased. When the pipelines domain's own tenant erasure lands, the state
    erasure folds into it and this ack goes away.
    """

    #: EventsV2 group: the tenant — one ack per domain per deleted tenant, verified
    #: per tenant by the audit domain.
    event_group_by: ClassVar[str | None] = "tenant_id"

    tenant_id: str = ""
    domain: str = "pipeline-state"
    action: str = "erased"
    items_deleted: int = 0
    objects_deleted: int = 0
    pipelines_erased: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[None] = (
        None  # machine-to-machine erasure ack consumed by audit's verification; the tenant-level erasure is the user-visible record
    )
