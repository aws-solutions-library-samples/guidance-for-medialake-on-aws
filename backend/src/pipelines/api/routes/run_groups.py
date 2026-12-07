"""Run-group routes — create, read, retry failed starts.

POST /pipelines/run-groups                       — create a run group (sole creator)
GET  /pipelines/run-groups                       — the caller's own run groups, newest first
POST /pipelines/run-groups/{runGroupId}/dismiss  — take one off the caller's list
GET  /pipelines/run-groups/{runGroupId}          — manifest + status-bucket counts
POST /pipelines/run-groups/{runGroupId}/retry-failed — retry failed starts

The run group is the ONLY server artifact of an Asset Bin action (no
bin API exists). Creation:

1. validates the pipeline (exists, ``authorize('trigger', …)``, DEPLOYED,
   manually triggerable) and the trigger-form values (secret-free);
2. freezes the run parameters — the alias-resolved ``pipeline_version_id``
   is pinned NOW and never re-resolved (a later alias move does not affect
   retries, proven by the alias-move test);
3. writes the ``RUNGROUP#{id}`` header and one row per subject, every one ``pending``;
4. enqueues one pinned envelope per subject through the trigger worker.

Retry-failed-starts transitions exactly ``failed_start→pending``
(conditional) and re-enqueues from the record's FROZEN parameters.

"""

from __future__ import annotations

import hashlib
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.downstream_permissions import (
    downstream_pipelines_for,
    missing_actor_permissions,
)
from domain.launch_subjects import (
    ASSET_BEARING_KINDS,
    LaunchSubjectInput,
    compatible_subject_keys,
    declarations_as_dicts,
    is_manually_runnable_trigger,
    normalize_launch_subjects,
    trigger_subject_declarations,
)
from domain.models import DeploymentStatus, mask_secrets
from domain.run_group import RunGroup, RunGroupSubject, build_trigger_envelope
from domain.trigger_form import (
    apply_trigger_form_defaults,
)
from domain.trigger_form import (
    validate_trigger_form_values as _validate_trigger_form_values,
)
from infra.assets_gateway import AssetsGateway, get_assets_gateway
from infra.authorization import authorize, is_authorized
from infra.repositories import PipelineRepository
from infra.run_group_repository import InvalidCursor, RunGroupRepository
from infra.trigger_enqueue import enqueue_trigger_event
from pydantic import Field

from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.exceptions import CircuitBreakerOpenError, ForbiddenError, NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso
from shared_utilities.trigger_envelope import OriginKind, build_envelope

#: Subjects are canonical platform refs: their OTIO ``timeRange`` children
#: (``start_time``) are never camel-cased at the API edge.
_REF_PRESERVE = frozenset({"timeRange"})

logger = Logger(child=True)
tracer = Tracer()
metrics = Metrics()

#: Deploy-config setting: ``max_run_group_subjects``.
MAX_RUN_GROUP_SUBJECTS = int(os.environ.get("MAX_RUN_GROUP_SUBJECTS", "500"))

# ---------------------------------------------------------------------------
# Lazy initialization
# ---------------------------------------------------------------------------

_pipe_repository: PipelineRepository | None = None
_run_group_repository: RunGroupRepository | None = None


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


_assets_gateway: AssetsGateway | None = None


def _get_assets_gateway() -> AssetsGateway:
    global _assets_gateway
    if _assets_gateway is None:
        _assets_gateway = get_assets_gateway()
    return _assets_gateway


def _verify_asset_subjects(
    tenant_id: str, subjects: list[LaunchSubjectInput], gateway: AssetsGateway
) -> list[LaunchSubjectInput]:
    """The subjects with every asset-bearing one confirmed by the Assets service.

    Refuses (400) when a reference does not resolve. A ``denied`` answer is reported
    the same way as ``no_match`` — on purpose: the message must not tell a caller
    whether an id they are not entitled to exists. Entity subjects are not the Assets
    service's to answer and pass through unchanged. The resolved ``type`` overrides the
    client's ``assetType``; an answer without one keeps the client's.

    Raises:
        CircuitBreakerOpenError: the Assets service could not answer (503, fail closed).
    """
    indexed = [(i, s) for i, s in enumerate(subjects) if s.kind in ASSET_BEARING_KINDS]
    if not indexed:
        return subjects
    # The bare ref only: a bin item from search carries `provenance` (the transcript
    # row it came from), which is not part of the reference and makes the resolver
    # refuse it as invalid — every search moment launched from the bin failed (400)
    # until this sent `platform_ref()` instead of the envelope form.
    answers = gateway.resolve_refs(tenant_id, [s.platform_ref() for _, s in indexed])
    verified = list(subjects)
    missing: list[LaunchSubjectInput] = []
    for (i, subject), answer in zip(indexed, answers, strict=True):
        if answer.decision == "unsupported":
            continue
        if answer.decision in ("invalid", "error"):
            # Not a statement about the asset: our request (or the resolver) is wrong.
            # Never tell the user a thing they can see does not exist.
            logger.error(
                "Assets resolver could not check a launch subject",
                extra={"decision": answer.decision, "reason": answer.reason},
            )
            raise CircuitBreakerOpenError("assets")
        if not answer.exists:
            missing.append(subject)
            continue
        if answer.asset_type and answer.asset_type != (subject.asset_type or "").lower():
            verified[i] = subject.model_copy(update={"asset_type": answer.asset_type})
    if missing:
        raise BadRequestError(
            f"{len(missing)} of the requested resources do not exist in this tenant: "
            + ", ".join(_describe_subject(s) for s in missing[:5])
        )
    return verified


#: The run list's page size: the Activity side shows 10, then "Show older runs".
DEFAULT_LIST_LIMIT = 10
MAX_LIST_LIMIT = 50


def _list_limit(raw: str | None) -> int:
    if raw in (None, ""):
        return DEFAULT_LIST_LIMIT
    try:
        value = int(raw)
    except ValueError:
        raise BadRequestError("limit must be an integer") from None
    if not 1 <= value <= MAX_LIST_LIMIT:
        raise BadRequestError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
    return value


def _get_run_group_repository() -> RunGroupRepository:
    global _run_group_repository
    if _run_group_repository is None:
        _run_group_repository = RunGroupRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _run_group_repository


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateRunGroupRequest(BaseRequest):
    """Request body for POST /pipelines/run-groups.

    ``subjects`` is the full form (platform refs). ``resources`` is the
    typed Bin form (``{resourceKind, id, resourceType}``: assets and entities) and
    ``assets`` the asset-only form earlier callers use. Any combination.
    """

    pipeline_id: str = Field(..., min_length=1, alias="pipelineId")
    environment_id: str = Field(default="production", alias="environmentId")
    subjects: list[LaunchSubjectInput] = Field(default_factory=list)
    resources: list[dict[str, Any]] = Field(default_factory=list)
    assets: list[dict[str, Any]] = Field(default_factory=list)
    trigger_form_values: dict[str, Any] = Field(default_factory=dict, alias="triggerFormValues")

    model_config = {"populate_by_name": True}


# ---------------------------------------------------------------------------
# Trigger-form validation — validated against the deployed manifest's
# trigger_form[] declaration; values must be secret-free scalars/containers.
# ---------------------------------------------------------------------------


def _trigger_form_declaration(pipeline: Any) -> list[dict[str, Any]]:
    """Read the trigger node's ``trigger_form[]`` from the pipeline config.

    The declaration lives on the trigger node's resolved manifest; the saved
    node configuration carries it under ``configuration.trigger_form`` when
    present. Absent declaration → empty form (no declared inputs).
    """
    configuration = getattr(pipeline, "configuration", None)
    if configuration is None:
        return []
    for node in configuration.nodes:
        if node.category == "trigger":
            declared = (node.configuration or {}).get("trigger_form")
            if isinstance(declared, list):
                return [f for f in declared if isinstance(f, dict)]
    return []


def validate_trigger_form_values(
    declaration: list[dict[str, Any]], values: dict[str, Any]
) -> list[str]:
    """Validate submitted values against the declared trigger form.

    Thin re-export of ``domain.trigger_form.validate_trigger_form_values`` (kept
    under this name because tests and the runnable route import it from here).
    Enforces required fields, the closed key set, option membership for
    ``select``/``multiselect`` and the scalar types.
    """
    return _validate_trigger_form_values(declaration, values)


def _refuse_without_downstream_permissions(
    ctx: Any, repo: PipelineRepository, pipeline: Any
) -> None:
    """403 when a downstream batch-settled pipeline needs a scope the creator lacks."""
    downstream = downstream_pipelines_for(
        pipeline.pipeline_id, repo.list_full(ctx.tenant_id), source_pipeline=pipeline
    )
    if not downstream:
        return
    missing = missing_actor_permissions(ctx.permissions or [], downstream)
    if not missing:
        return
    needs = "; ".join(f"'{name}' needs {perm}" for name, perm in missing)
    raise ForbiddenError(
        "Starting this pipeline from the Bin would also run a downstream pipeline on your "
        f"behalf, and you lack a permission it uses: {needs}."
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_run_group_routes(app: APIGatewayRestResolver) -> None:
    """Register run-group routes on the given resolver."""

    @app.post("/pipelines/run-groups")
    @tracer.capture_method
    def create_run_group():
        """Create a run group and enqueue one start per subject."""
        ctx = get_current_context()
        body = parse_request_body(app, CreateRunGroupRequest)

        try:
            subjects = normalize_launch_subjects(body.subjects, body.resources, body.assets)
        except ValueError as exc:
            raise BadRequestError(str(exc)) from None
        if not subjects:
            raise BadRequestError("A run group requires at least one subject")
        if len(subjects) > MAX_RUN_GROUP_SUBJECTS:
            raise BadRequestError(f"A run group is limited to {MAX_RUN_GROUP_SUBJECTS} subjects")

        pipe_repo = _get_pipe_repository()
        pipeline = pipe_repo.get(ctx.tenant_id, body.pipeline_id)
        if not pipeline:
            raise NotFoundError(f"Pipeline {body.pipeline_id} not found")

        # Authorization gates creation: the same single
        # decision point the trigger route uses — an authoritative re-check at
        # start time, independent of what the runnable query showed earlier.
        authorize("trigger", pipeline)

        if pipeline.status != DeploymentStatus.DEPLOYED:
            raise BadRequestError(
                f"Pipeline {body.pipeline_id} is in {pipeline.status.value} state, "
                "only DEPLOYED pipelines can be executed"
            )
        if not pipeline.state_machine_arn:
            raise BadRequestError(f"Pipeline {body.pipeline_id} has no deployed state machine")

        # Trigger-time check of what the batch's DOWNSTREAM will do as this user
        # (``domain.downstream_permissions``): a batch-settled-trigger pipeline that
        # downloads on the creator's behalf needs the creator to hold assets:download.
        # Refusing here, before anything is created, beats a batch that settles and
        # then fails at the download step minutes later. The step re-checks anyway.
        _refuse_without_downstream_permissions(ctx, pipe_repo, pipeline)

        # The assets must exist, in this tenant: the Bin only ever names existing ones,
        # but a direct call could name anything and the launch was accepted, to fail a
        # minute later at the first node. The service's answer also replaces the type
        # the client sent, so the eligibility check below is on the truth.
        subjects = _verify_asset_subjects(ctx.tenant_id, subjects, _get_assets_gateway())

        # Per-subject eligibility: the same rule the runnable query showed, re-checked
        # here so a stale picker cannot start a kind the trigger never declared.
        trigger_node = _launch_trigger_node(pipeline)
        if trigger_node is not None:
            declarations = trigger_subject_declarations(trigger_node)
            eligible = set(compatible_subject_keys(declarations, subjects))
            refused = [s for s in subjects if s.key() not in eligible]
            if refused:
                # Refused BEFORE anything is recorded or enqueued.
                raise BadRequestError(
                    f"This pipeline does not accept {len(refused)} of the requested "
                    f"resources (accepts {declarations_as_dicts(declarations)}): "
                    + ", ".join(_describe_subject(s) for s in refused[:5])
                )

        # Trigger-form validation against the deployed declaration.
        declaration = _trigger_form_declaration(pipeline)
        form_errors = validate_trigger_form_values(declaration, body.trigger_form_values)
        if form_errors:
            raise BadRequestError("; ".join(form_errors))
        # Declared defaults are applied HERE, not left to each node's ``?? default``:
        # the frozen parameters then say what the run actually used.
        form_values = apply_trigger_form_defaults(declaration, body.trigger_form_values)

        # Freeze the run parameters: the alias-resolved version is
        # pinned NOW. The deployed manifest records the immutable published
        # version ARN; fall back to the alias/state-machine ARN when a
        # pre-versioning pipeline has none.
        manifest = pipeline.resource_manifest or {}
        pipeline_version_id = (
            manifest.get("sfn_version_arn")
            or manifest.get("sfn_alias_arn")
            or pipeline.state_machine_arn
        )

        run_group = RunGroup(
            run_group_id=new_id(),
            tenant_id=ctx.tenant_id,
            pipeline_id=body.pipeline_id,
            pipeline_name=pipeline.name,
            pipeline_version_id=pipeline_version_id,
            environment_id=body.environment_id,
            # Secret-free by construction: secret-looking keys are
            # masked before the immutable parameters are written.
            trigger_form_values=mask_secrets(dict(form_values)),
            subjects=[
                RunGroupSubject(
                    ref=s.ref_dict(),
                    ref_key=s.key(),
                    asset_type=s.asset_type,
                    entity_type=s.entity_type,
                )
                for s in subjects
            ],
            created_by=ctx.user_id,
            created_at=utc_iso(),
            # The creator's scopes at creation (``domain.batch_settlement``): a downstream
            # node acting on the creator's behalf asserts exactly these, and the
            # authorizer intersects them with the service ceiling.
            permissions_snapshot=sorted({str(p) for p in (ctx.permissions or [])}),
        )

        # Sole creator: conditional put — an id collision is an error,
        # never an overwrite.
        rg_repo = _get_run_group_repository()
        rg_repo.create(run_group)

        # Enqueue one pinned envelope per subject through the trigger worker.
        # Enqueue failures leave the subject ``pending`` — the client's
        # retry-failed-starts cannot fix a never-enqueued subject, so surface
        # the enqueue error count in the response.
        enqueue_failures = _enqueue_group(pipeline, run_group)

        metrics.add_metric(name="RunGroupCreated", unit="Count", value=1)
        metrics.add_metric(
            name="RunGroupSubjectsRequested", unit="Count", value=len(run_group.subjects)
        )

        logger.info(
            "Run group created",
            extra={
                "run_group_id": run_group.run_group_id,
                "pipeline_id": run_group.pipeline_id,
                "subject_count": len(run_group.subjects),
                "enqueue_failures": enqueue_failures,
                "created_by": ctx.user_id,
            },
        )

        return json_response(
            data={
                "run_group_id": run_group.run_group_id,
                "pipeline_id": run_group.pipeline_id,
                "pipeline_name": run_group.pipeline_name,
                "pipeline_version_id": run_group.pipeline_version_id,
                "environment_id": run_group.environment_id,
                "subjects": [_subject_view(s) for s in run_group.subjects],
                "total_subjects": len(run_group.subjects),
                **_typed_views(run_group),
                "enqueue_failures": enqueue_failures,
                "created_by": run_group.created_by,
                "created_at": run_group.created_at,
            },
            status_code=201,
            preserve_keys=_REF_PRESERVE,
        )

    @app.get("/pipelines/run-groups")
    @tracer.capture_method
    def list_my_run_groups():
        """The caller's own run groups, newest first (the Bin's Activity side).

        Only the caller's: the list is keyed by their user id, so there is no parameter
        naming someone else. A group whose pipeline the caller can no longer view is
        left out (the same rule ``GET /{id}`` applies); one whose pipeline was deleted
        stays, as ``GET /{id}`` still answers for it.
        """
        ctx = get_current_context()
        params = app.current_event.query_string_parameters or {}
        limit = _list_limit(params.get("limit"))
        try:
            rows, next_cursor = _get_run_group_repository().list_for_user(
                ctx.tenant_id, ctx.user_id, limit=limit, cursor=params.get("cursor") or None
            )
        except InvalidCursor:
            raise BadRequestError("Invalid cursor") from None

        pipe_repo = _get_pipe_repository()
        viewable: dict[str, bool] = {}
        items: list[dict[str, Any]] = []
        for row in rows:
            if row.pipeline_id not in viewable:
                pipeline = pipe_repo.get(ctx.tenant_id, row.pipeline_id)
                viewable[row.pipeline_id] = pipeline is None or is_authorized("view", pipeline)
            if not viewable[row.pipeline_id]:
                continue
            items.append(
                {
                    "run_group_id": row.run_group_id,
                    "pipeline_id": row.pipeline_id,
                    "pipeline_name": row.pipeline_name,
                    "total_subjects": row.total_subjects,
                    "created_at": row.created_at,
                    "batch_state": row.batch_state,
                    "terminal_count": row.terminal_count,
                    "settled_at": row.settled_at or None,
                }
            )
        return json_response(data={"items": items, "next_cursor": next_cursor})

    @app.post("/pipelines/run-groups/<runGroupId>/dismiss")
    @tracer.capture_method
    def dismiss_run_group(runGroupId: str):
        """Take one of the caller's run groups off their list, on every device.

        The group and its runs are untouched and ``GET /{id}`` still reads it. Someone
        else's group, or none, is a 404 either way (no existence leak). Idempotent.
        """
        ctx = get_current_context()
        if not _get_run_group_repository().dismiss(ctx.tenant_id, runGroupId, ctx.user_id):
            raise NotFoundError(f"Run group {runGroupId} not found")
        return json_response(data={"run_group_id": runGroupId, "dismissed": True})

    @app.get("/pipelines/run-groups/<runGroupId>")
    @tracer.capture_method
    def get_run_group(runGroupId: str):
        """Read a run group's manifest + status-bucket counts (views)."""
        ctx = get_current_context()
        run_group = _get_run_group_repository().get(ctx.tenant_id, runGroupId)
        if not run_group:
            raise NotFoundError(f"Run group {runGroupId} not found")

        # Reading group progress requires pipeline view — the same gate the
        # WS ``executions:rungroup:{id}`` subscription carries.
        pipeline = _get_pipe_repository().get(ctx.tenant_id, run_group.pipeline_id)
        if pipeline:
            authorize("view", pipeline)

        counts = run_group.counts()
        return json_response(
            data={
                "run_group_id": run_group.run_group_id,
                "pipeline_id": run_group.pipeline_id,
                "pipeline_name": run_group.pipeline_name,
                "pipeline_version_id": run_group.pipeline_version_id,
                "environment_id": run_group.environment_id,
                "trigger_form_values": run_group.trigger_form_values,
                "subjects": [_subject_view(s) for s in run_group.subjects],
                "total_subjects": len(run_group.subjects),
                **_typed_views(run_group),
                "counts": {
                    "pending": counts["pending"],
                    "started": counts["started"],
                    "failed_start": counts["failed_start"],
                },
                # Reconciliation view: execution status buckets from the
                # executions projection keyed by run_group_id — the on-open /
                # reconnect truth the client reconciles its WS-accumulated
                # counts against. Best-effort (search may lag or be down).
                "execution_counts": _execution_status_buckets(ctx.tenant_id, runGroupId),
                "created_by": run_group.created_by,
                "created_at": run_group.created_at,
                # Settlement (``domain.batch_settlement``): how many members have
                # finished, and the batch's final state once every one has.
                "settlement": {
                    "terminal_count": run_group.terminal_count,
                    "total": len(run_group.subjects),
                    "state": run_group.batch_state,
                    "settled_at": run_group.settled_at or None,
                    "outcomes": {s.ref_key: s.outcome for s in run_group.subjects if s.outcome},
                },
            },
            preserve_keys=_REF_PRESERVE,
        )

    @app.post("/pipelines/run-groups/<runGroupId>/retry-failed")
    @tracer.capture_method
    def retry_failed_starts(runGroupId: str):
        """Retry exactly the ``failed_start`` subjects.

        Transitions each ``failed_start→pending`` conditionally and
        re-enqueues from the record's FROZEN parameters — the alias is never
        re-resolved, so retried subjects run on the original pinned version
        even if the alias moved since the group was created.
        """
        ctx = get_current_context()
        rg_repo = _get_run_group_repository()
        run_group = rg_repo.get(ctx.tenant_id, runGroupId)
        if not run_group:
            raise NotFoundError(f"Run group {runGroupId} not found")

        pipeline = _get_pipe_repository().get(ctx.tenant_id, run_group.pipeline_id)
        if not pipeline:
            raise NotFoundError(f"Pipeline {run_group.pipeline_id} not found")

        # A retry is a start — same gate as creation.
        authorize("trigger", pipeline)

        reset_keys = rg_repo.reset_failed_to_pending(ctx.tenant_id, runGroupId)
        if not reset_keys:
            return json_response(
                data={
                    "run_group_id": runGroupId,
                    "retried_subject_keys": [],
                    "retried_resources": [],
                    "retried_asset_ids": [],
                },
                preserve_keys=_REF_PRESERVE,
            )

        # Re-enqueue ONLY the reset subjects, from the frozen record.
        reset_set = set(reset_keys)
        retry_group = run_group.model_copy(
            update={"subjects": [s for s in run_group.subjects if s.ref_key in reset_set]}
        )
        _enqueue_group(pipeline, retry_group, retry=True)

        metrics.add_metric(name="RunGroupRetriedStarts", unit="Count", value=len(reset_keys))
        logger.info(
            "Run group failed starts retried",
            extra={
                "run_group_id": runGroupId,
                "retried": len(reset_keys),
                "pipeline_version_id": run_group.pipeline_version_id,
            },
        )
        return json_response(
            data={
                "run_group_id": runGroupId,
                "retried_subject_keys": reset_keys,
                **_retried_views(run_group, reset_keys),
            },
            preserve_keys=_REF_PRESERVE,
        )


def _subject_view(subject: RunGroupSubject) -> dict[str, Any]:
    """One manifest entry as the API shows it: the ref whole, the key, the start state."""
    view: dict[str, Any] = {
        "ref": dict(subject.ref),
        "ref_key": subject.ref_key,
        "status": subject.status.value,
    }
    if subject.asset_type:
        view["asset_type"] = subject.asset_type
    if subject.execution_id:
        view["execution_id"] = subject.execution_id
    if subject.error_class:
        view["error_class"] = subject.error_class
    return view


def _launch_trigger_node(pipeline: Any) -> Any | None:
    """The trigger node a launch is checked against.

    The Bin-launchable trigger first (a manual trigger, or any trigger that declares its
    subjects), then the first trigger-category node — so a pipeline whose only trigger is
    event-driven and undeclared is checked against the asset-only default.
    """
    configuration = getattr(pipeline, "configuration", None)
    if configuration is None:
        return None
    for node in configuration.nodes:
        if is_manually_runnable_trigger(node):
            return node
    for node in configuration.nodes:
        if node.category == "trigger":
            return node
    return None


def _describe_subject(subject: LaunchSubjectInput) -> str:
    """A refused subject as a person reads it: ``entity ent-1``, ``asset a-1``."""
    if subject.kind == "entity":
        return f"entity {subject.entity_id}"
    if subject.kind == "asset_segment":
        return f"segment {subject.key()}"
    return f"asset {subject.asset_id}"


def _typed_views(run_group: RunGroup) -> dict[str, Any]:
    """The typed-resource and asset-only readings beside ``subjects``.

    ``resources`` lists assets and entities (a segment has no resource form);
    ``assets`` only whole assets — so an entity-only group's asset reading is honestly
    empty rather than an entity id in an asset field.
    """
    resources = [v for s in run_group.subjects if (v := s.resource_view()) is not None]
    assets = [
        {"asset_id": s.ref["assetId"], "status": s.status.value}
        for s in run_group.subjects
        if s.kind == "asset"
    ]
    return {
        "resources": resources,
        "total_resources": len(resources),
        "assets": assets,
        "total_assets": len(assets),
    }


def _retried_views(run_group: RunGroup, reset_keys: list[str]) -> dict[str, Any]:
    reset = set(reset_keys)
    retried = [s for s in run_group.subjects if s.ref_key in reset]
    return {
        "retried_resources": [
            {"resource_kind": v["resource_kind"], "id": v["id"]}
            for s in retried
            if (v := s.resource_view()) is not None
        ],
        "retried_asset_ids": [s.ref["assetId"] for s in retried if s.kind == "asset"],
    }


# ---------------------------------------------------------------------------
# Reconciliation view (counts are views, never stored)
# ---------------------------------------------------------------------------


def _execution_status_buckets(tenant_id: str, run_group_id: str) -> dict[str, int]:
    """Status-bucket aggregation over the executions projection.

    Queries the OpenSearch executions index by ``run_group_id`` and buckets by
    status. Every canonical execution status is present (zeroed) so the client
    contract is stable. Best-effort: search unavailability returns the zeroed
    buckets — the client keeps its WS-accumulated view and re-queries later.
    """
    from domain.models import ExecutionStatus

    buckets: dict[str, int] = {status.value: 0 for status in ExecutionStatus}
    try:
        from infra.search_client import ExecutionFilters, PipelineSearchClient

        search = PipelineSearchClient(tenant_id=tenant_id)
        cursor: str | None = None
        while True:
            items, cursor = search.search_executions(
                filters=ExecutionFilters(run_group_id=run_group_id),
                cursor=cursor,
                limit=100,
            )
            for item in items:
                buckets[item.status] = buckets.get(item.status, 0) + 1
            if not cursor:
                break
    except Exception:  # noqa: BLE001 — reconciliation is best-effort
        logger.warning(
            "Execution status-bucket aggregation unavailable",
            extra={"run_group_id": run_group_id},
        )
    return buckets


# ---------------------------------------------------------------------------
# Enqueue helpers
# ---------------------------------------------------------------------------


def _enqueue_group(pipeline: Any, run_group: RunGroup, *, retry: bool = False) -> int:
    """Enqueue one pinned trigger envelope per subject. Returns failure count.

    The execution name embeds the run-group id + a hash of the subject key + attempt
    marker so the SFN 90-day name dedup gives at-most-once *starts* per (group,
    subject) attempt. A hash rather than the key itself because a ref key carries
    ``#`` and ``:``, which an execution name may not. The FIRST attempt uses a fixed tag (duplicate SQS deliveries of
    the launch collide into one start); each retry mints a fresh tag (a second
    retry must not collide with the first retry's name — the conditional
    ``failed_start→pending`` transition already guarantees at-most-once per
    retry round).
    """
    failures = 0
    attempt_tag = f"r{new_id()[:8]}" if retry else "0"
    for subject in run_group.subjects:
        subject_tag = hashlib.sha256(subject.ref_key.encode("utf-8")).hexdigest()[:20]
        execution_name = f"rg-{run_group.run_group_id[:12]}-{subject_tag}-{attempt_tag}"
        detail = build_trigger_envelope(run_group, subject, execution_name=execution_name)
        # The frozen version pin travels on every message: the worker
        # starts against this exact ARN, never the current alias resolution.
        detail["state_machine_arn_override"] = run_group.pipeline_version_id
        # The canonical envelope. The asset is the SUBJECT and the form values are
        # PARAMS — this used to put the form on `detail["input"]`, which is the field
        # the manual path used for the subject. One field, two meanings, decided by
        # producer: that is the whole reason two pipelines on one asset diverged.
        detail["envelope"] = build_envelope(
            origin=OriginKind.RUN_GROUP,
            subjects=[dict(subject.ref)],
            params=run_group.trigger_form_values,
            triggered_by=run_group.created_by,
        )
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "PipelineTriggerRequested",
            "detail": detail,
        }
        try:
            enqueue_trigger_event(pipeline, event)
        except Exception:  # noqa: BLE001 — per-subject isolation (incl. TriggerEnqueueError)
            failures += 1
            logger.exception(
                "Failed to enqueue run-group subject",
                extra={
                    "run_group_id": run_group.run_group_id,
                    "subject_key": subject.ref_key,
                },
            )
    return failures
