"""POST /pipelines/runnable — the one server-side runnable-pipelines query.

"Which pipelines can run on these assets, here, for me" — one answer that
composes ALL THREE gates so the bin never offers a pipeline that would fail
on deployment, type, or permission grounds:

1. **deployed** in the requested environment — the alias resolves to a
   runnable version (DEPLOYED status + a state machine);
2. **manually triggerable** — the graph carries a manual trigger node;
3. **permitted** — the caller's live grants allow the ``trigger`` action
   (the same decision the start re-checks authoritatively; drift
   between query and start is bounded to visibility).

Eligibility resolves **per asset**: each returned pipeline carries its
compatible-subset membership so the UI renders "runs on N of M"; a pipeline
compatible with zero assets is not returned. The response includes the
trigger-form declaration read from the DEPLOYED definition (never a draft).

"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from boto3.dynamodb.conditions import Key
from domain.launch_subjects import (
    MANUAL_TRIGGER_NODE_TYPES,
    LaunchSubjectInput,
    compatible_subject_keys,
    declarations_as_dicts,
    is_manually_runnable_trigger,
    normalize_launch_subjects,
    resource_view,
    trigger_accepts,
    trigger_subject_declarations,
    trigger_subject_kinds,
)
from domain.models import DeploymentStatus, Pipeline
from domain.run_as import changes_collections
from infra.authorization import (
    AGENT_TRIGGER_NODE_TYPE,
    can_launch_via_agent,
    is_authorized,
)
from infra.repositories import PipelineRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

#: Subjects are canonical platform refs: their OTIO ``timeRange`` children
#: (``start_time``) are never camel-cased at the API edge.
_REF_PRESERVE = frozenset({"timeRange"})

logger = Logger(child=True)
tracer = Tracer()

MAX_QUERY_ASSETS = 500

__all__ = ["MANUAL_TRIGGER_NODE_TYPES", "register_runnable_pipelines_route"]

# ---------------------------------------------------------------------------
# Lazy initialization
# ---------------------------------------------------------------------------

_pipe_repository: PipelineRepository | None = None


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class RunnablePipelinesRequest(BaseRequest):
    """Request body for POST /pipelines/runnable.

    ``subjects`` is the full form (platform refs: assets, asset segments, entities).
    ``resources`` is the typed Bin form (``{resourceKind, id,
    resourceType}``: assets and entities) and ``assets`` the asset-only form earlier
    callers use. Any combination; subjects that name the same ref count once.
    """

    subjects: list[LaunchSubjectInput] = Field(default_factory=list)
    resources: list[dict[str, Any]] = Field(default_factory=list)
    assets: list[dict[str, Any]] = Field(default_factory=list)
    environment_id: str | None = Field(default=None, alias="environmentId")

    model_config = {"populate_by_name": True}

    def all_subjects(self) -> list[LaunchSubjectInput]:
        """Every requested subject as a ``LaunchSubjectInput``, deduped by ref key."""
        return normalize_launch_subjects(self.subjects, self.resources, self.assets)


# ---------------------------------------------------------------------------
# Eligibility helpers (pure — unit-testable)
# ---------------------------------------------------------------------------


def find_manual_trigger(pipeline: Pipeline) -> Any | None:
    """Return the pipeline's manual trigger node config, or ``None``."""
    configuration = pipeline.configuration
    if configuration is None:
        return None
    for node in configuration.nodes:
        # Match by node_type alone — the canvas can save a manual trigger with
        # category="flow", so a category=="trigger" co-requirement would hide it.
        if node.node_type in MANUAL_TRIGGER_NODE_TYPES:
            return node
    return None


def find_runnable_trigger(pipeline: Pipeline) -> tuple[Any, str] | None:
    """Return ``(trigger_node, kind)`` for a launch-from-asset trigger, or ``None``.

    ``kind`` is ``"manual"`` (the bin's manual-run node) or ``"agent"`` (the
    interface-agent launch node). A pipeline may carry either; the caller uses
    ``kind`` to pick the right authorization gate.
    """
    configuration = pipeline.configuration
    if configuration is None:
        return None
    for node in configuration.nodes:
        # Match launch-from-asset triggers by node_type alone — the canvas can
        # save a trigger with category="flow", so requiring category=="trigger"
        # here returned no eligible pipelines (empty Asset Bin environment picker).
        # A trigger of any other type is manually runnable when it declares its
        # subjects explicitly (the shipped entity pipelines' service-event triggers
        # do), so the Bin can launch an entity pipeline on demand.
        if is_manually_runnable_trigger(node):
            return node, "manual"
        if node.node_type == AGENT_TRIGGER_NODE_TYPE:
            return node, "agent"
    return None


def trigger_form_declaration(trigger_node: Any) -> list[dict[str, Any]]:
    """The trigger node's ``trigger_form[]`` declaration (closed value set)."""
    config = getattr(trigger_node, "configuration", None) or {}
    declared = config.get("trigger_form")
    if isinstance(declared, list):
        return [f for f in declared if isinstance(f, dict)]
    return []


def runnable_environments(pipeline: Pipeline) -> list[str]:
    """Environments whose alias resolves to a runnable version.

    The deployed manifest records the environment alias the deploy published
    (``sfn_alias_arn`` named after the deploy environment). Environments with
    no resolving alias are not offered; production sorts first (the default).
    """
    manifest = pipeline.resource_manifest or {}
    raw_manifest = manifest
    if isinstance(raw_manifest, str):
        try:
            raw_manifest = json.loads(raw_manifest)
        except (TypeError, ValueError):
            raw_manifest = {}
    alias_arn = (raw_manifest or {}).get("sfn_alias_arn") or ""
    if alias_arn:
        # arn:aws:states:…:stateMachine:{name}:{aliasName}
        alias_name = alias_arn.rsplit(":", 1)[-1]
        if alias_name:
            return [alias_name]
    # Pre-alias pipelines: the bare state machine serves every start —
    # offer production only (the safe default).
    return ["production"] if pipeline.state_machine_arn else []


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_runnable_pipelines_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/runnable on the given resolver."""

    @app.post("/pipelines/runnable")
    @tracer.capture_method
    def runnable_pipelines():
        """One server-side answer: deployed + type-eligible + permitted."""
        ctx = get_current_context()
        body = parse_request_body(app, RunnablePipelinesRequest)

        # The acting user is the request context's: on a gateway call the custom
        # authorizer took it from the run (GatewayClientStrategy), so
        # the context's user, teams and permissions are the user's. No header
        # names a user.

        try:
            subjects = body.all_subjects()
        except ValueError as exc:
            raise BadRequestError(str(exc)) from None
        if not subjects:
            raise BadRequestError("The runnable query needs at least one subject")
        if len(subjects) > MAX_QUERY_ASSETS:
            raise BadRequestError(f"The runnable query is limited to {MAX_QUERY_ASSETS} subjects")
        asset_total = sum(1 for s in subjects if s.kind == "asset")

        repo = _get_pipe_repository()
        pipelines = _list_tenant_pipelines(repo, ctx.tenant_id)

        environments: set[str] = set()
        results: list[dict[str, Any]] = []
        for pipeline in pipelines:
            # Gate 1 — deployed with a runnable target.
            if pipeline.status != DeploymentStatus.DEPLOYED:
                continue
            if not pipeline.state_machine_arn:
                continue

            # Gate 2 — launch-from-asset triggerable (manual bin-run OR agent).
            found = find_runnable_trigger(pipeline)
            if found is None:
                continue
            trigger_node, trigger_kind = found

            # Gate 3 — permitted. Manual runs use the ``trigger`` grant
            # (consistent with the authoritative authorize() re-check at start);
            # agent-launch uses the agent-trigger allowlist + tenant-execute
            # fallback (both re-checked authoritatively at start).
            if trigger_kind == "agent":
                if not can_launch_via_agent(pipeline):
                    continue
            elif not is_authorized("trigger", pipeline):
                continue

            envs = runnable_environments(pipeline)
            if not envs:
                continue
            if body.environment_id and body.environment_id not in envs:
                continue
            environments.update(envs)

            # Per-subject eligibility, from the trigger's explicit subject
            # declaration (the legacy asset-only reading when it has none).
            declarations = trigger_subject_declarations(trigger_node)
            accepts = trigger_accepts(trigger_node)
            subject_kinds = trigger_subject_kinds(trigger_node)
            compatible = compatible_subject_keys(declarations, subjects)
            if not compatible:
                # A pipeline compatible with zero subjects is not returned.
                continue

            manifest = pipeline.resource_manifest or {}
            pipeline_version_id = (
                manifest.get("sfn_version_arn")
                or manifest.get("sfn_alias_arn")
                or pipeline.state_machine_arn
            )

            results.append(
                {
                    "pipeline_id": pipeline.pipeline_id,
                    "name": pipeline.name,
                    "description": pipeline.description,
                    "environment_id": body.environment_id or envs[0],
                    "environments": envs,
                    "pipeline_version_id": pipeline_version_id,
                    "accepts": accepts,
                    "subject_kinds": subject_kinds,
                    "accepts_subjects": declarations_as_dicts(declarations),
                    "compatible_subject_keys": compatible,
                    "total_subjects": len(subjects),
                    # Typed-resource view (assets and entities; a segment has no
                    # resource form) and the asset-only reading, for older callers.
                    "compatible_resources": [
                        view
                        for s in subjects
                        if s.key() in compatible and (view := resource_view(s)) is not None
                    ],
                    "total_resources": sum(1 for s in subjects if resource_view(s) is not None),
                    "compatible_asset_ids": [
                        s.asset_id for s in subjects if s.kind == "asset" and s.key() in compatible
                    ],
                    "total_assets": asset_total,
                    # How the run is launched: "manual" (bin run) or "agent"
                    # (interface-agent). Phase C/D pick the start path from this.
                    "trigger_kind": trigger_kind,
                    # A run a person starts acts as that person on collections routes
                    # (design: pipeline-run-as). True when this pipeline holds a step
                    # that changes collections, so the launch step can say that the run
                    # may change any collection the runner can, before they start it.
                    "changes_collections": changes_collections(
                        node.node_type for node in pipeline.configuration.nodes
                    ),
                    # From the DEPLOYED definition — never latest, never a draft.
                    "trigger_form": trigger_form_declaration(trigger_node),
                }
            )

        # Environment options limited to runnable versions; production first.
        env_options = sorted(environments, key=lambda e: (e != "production", e))

        return json_response(
            data={
                "environments": env_options,
                "pipelines": results,
            },
            preserve_keys=_REF_PRESERVE,
        )


def _list_tenant_pipelines(repo: PipelineRepository, tenant_id: str) -> list[Pipeline]:
    """Query all pipeline rows in the tenant partition (SK begins_with PIPELINE#).

    Version-snapshot rows (``PIPELINE#{id}#VERSION#{n}``) are filtered out by
    their ``type`` attribute. The eligibility gates need the full row (graph
    configuration + resource manifest), which the search projection does not
    carry — hence DynamoDB, not OpenSearch, for this query.
    """
    table = repo._table  # noqa: SLF001 — same-package repository access
    pipelines: list[Pipeline] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
        & Key("SK").begins_with("PIPELINE#"),
    }
    while True:
        resp = table.query(**kwargs)
        for item in resp.get("Items", []):
            if item.get("type") != "PIPELINE":
                continue
            try:
                pipelines.append(Pipeline.from_dynamo_item(item))
            except Exception:  # noqa: BLE001 — skip malformed rows, keep the query alive
                logger.warning(
                    "Skipping malformed pipeline row",
                    extra={"sk": item.get("SK", "")},
                )
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    return pipelines
