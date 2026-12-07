"""POST /pipelines/{pipelineId}/executions — Manually trigger a pipeline execution.

Start-path convergence: this route VALIDATES (pipeline
exists, ``trigger`` grant, DEPLOYED, has a state machine) and then
**enqueues** a ``PipelineTriggerRequested`` message through the pipeline's
trigger worker — it never calls ``sfn:StartExecution`` itself. The trigger
worker is the single place executions are born, so subject-asset stamping,
run-group identity, and variable resolution can never diverge between manual
and event paths.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.execution_ids import manual_execution_id
from domain.models import DeploymentStatus
from infra.authorization import authorize
from infra.repositories import PipelineRepository
from infra.trigger_enqueue import (
    TriggerEnqueueError,
    build_trigger_event,
    enqueue_trigger_event,
)
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.trigger_envelope import OriginKind, build_envelope

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy initialization
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


# ---------------------------------------------------------------------------
# Pydantic request model
# ---------------------------------------------------------------------------


class TriggerPipelineRequest(BaseRequest):
    """Request body for POST /pipelines/{pipelineId}/executions.

    ``assetId`` / ``assetIds`` name the SUBJECT — the asset(s) the run acts on.
    Everything else in ``input`` is parameters. Those are two different things and used
    to share one free-form field, which is how the manual and run-group paths came to
    disagree about what they were sending while both looking correct.

    A location is deliberately not accepted. Point at an asset; the platform resolves
    where its bytes are at the moment of use, by the identity using them.
    """

    input: dict = Field(default_factory=dict)

    @field_validator("input")
    @classmethod
    def _no_location_on_the_subject(cls, value: dict) -> dict:
        """Refuse a caller-supplied location.

        Accepting one is what made two pipelines behave differently: whichever producer
        happened to include a ``uri`` got real bytes, and the one that did not fell
        through to a fabricated path. A 400 naming the field is the whole point — the
        failure it replaces was a 202 followed by an async read of an object that did
        not exist.
        """
        banned = sorted(
            {"uri", "s3_uri", "s3Uri", "storage_location", "storageLocation"} & set(value)
        )
        if banned:
            raise ValueError(
                f"input must not carry a location ({', '.join(banned)}). Name the asset "
                "with 'assetId' and let the platform resolve its bytes; a URI in a "
                "payload is a cached authorization and storage decision that goes stale."
            )
        return value


def _subject_asset_ids(payload: dict) -> list[str]:
    """The subject asset ids from a manual trigger body.

    Accepts ``assetId`` (one) or ``assetIds`` (several). Nothing else — in particular
    there is no nested ``detail`` tier any more. That tier existed because the shape was
    never specified, so both spellings had to be tolerated and one silently won.
    """
    single = payload.get("assetId")
    if isinstance(single, str) and single:
        return [single]
    many = payload.get("assetIds")
    if isinstance(many, list):
        return [item for item in many if isinstance(item, str) and item]
    return []


def _params(payload: dict) -> dict:
    """Everything on the body that is NOT the subject."""
    return {key: value for key, value in payload.items() if key not in {"assetId", "assetIds"}}


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_trigger_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/{pipelineId}/executions route."""

    @app.post("/pipelines/<pipelineId>/executions")
    @tracer.capture_method
    def trigger_pipeline(pipelineId: str):
        """Manually start a pipeline execution (via the trigger worker).

        Fetches the pipeline, verifies the ``trigger`` grant and DEPLOYED
        status, then enqueues the start through the pipeline's trigger SQS
        queue. The pre-minted ``execution_name`` returned here is the
        execution id the worker starts under (deterministic dedup pin).

        ``input`` is free-form apart from the SUBJECT, which is named at the top
        level and nowhere else::

            {"input": {"assetId": "01a0..."}}                  # one subject
            {"input": {"assetIds": ["01a0...", "01b1..."]}}     # several

        The nested ``{"input": {"detail": {...}}}`` tier is GONE. It existed only
        because the shape was never specified, so both spellings had to be tolerated
        and one silently won — which is how two pipelines of the same shape came to
        receive different input. Everything on ``input`` that is not ``assetId`` /
        ``assetIds`` is carried through as params; a location (``uri``, ``s3_uri``,
        ``storage_location``) is rejected with a 400, because a location is not a
        subject.
        """
        ctx = get_current_context()
        body = parse_request_body(app, TriggerPipelineRequest)

        repo = _get_repository()
        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: manual runs require a ``trigger`` grant.
        authorize("trigger", pipeline)

        if pipeline.status != DeploymentStatus.DEPLOYED:
            raise BadRequestError(
                f"Pipeline {pipelineId} is in {pipeline.status.value} state, "
                "only DEPLOYED pipelines can be executed"
            )

        if not pipeline.state_machine_arn:
            raise BadRequestError(f"Pipeline {pipelineId} has no deployed state machine")

        execution_id = manual_execution_id(pipelineId)
        # The canonical envelope. `input` used to be free-form and meant the SUBJECT
        # here while meaning the trigger FORM on the run-group path — the same field
        # with two meanings, which is why reading it needed a twelve-tier probe and why
        # two pipelines on one asset behaved differently. `subject` and `params` cannot
        # be confused for each other.
        subject_ids = _subject_asset_ids(body.input)
        event = build_trigger_event(
            tenant_id=ctx.tenant_id,
            pipeline_id=pipelineId,
            detail_extra={
                "execution_name": execution_id,
                "triggered_by": ctx.user_id,
                "envelope": build_envelope(
                    origin=OriginKind.MANUAL,
                    subject_asset_ids=subject_ids,
                    params=_params(body.input),
                    triggered_by=ctx.user_id,
                    raw={"input": body.input},
                ),
            },
        )
        try:
            enqueue_trigger_event(pipeline, event)
        except TriggerEnqueueError as exc:
            raise BadRequestError(str(exc)) from exc

        logger.info(
            "Pipeline execution enqueued through trigger worker",
            extra={
                "pipeline_id": pipelineId,
                "execution_id": execution_id,
            },
        )

        return json_response(
            data={
                "execution_id": execution_id,
                "pipeline_id": pipelineId,
                "queued": True,
            },
            status_code=202,
        )
