"""The three event shapes ``deploy_model`` accepts.

* :class:`DeployCommand` — the internal command the install, upgrade, removal, uninstall,
  delete-version and retry paths send (``{"action", "installationId", ...}``);
* :class:`EndpointStateChangeEvent` — ``aws.sagemaker`` ``SageMaker Endpoint State
  Change`` from the ``modelctl-endpoint-state`` rule, mapped to a Deployment through
  ``endpoint-index``;
* :class:`ReconcileEvent` — ``{"action": "reconcile"}`` from the 15-minute schedule
  (the rule's constant input), optionally with ``now`` for an operator's dry clock.

Anything else is refused loudly (:class:`ValueError`): a malformed event is a wiring
fault, never work to skip.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

__all__ = [
    "Action",
    "DeployCommand",
    "EndpointStateChangeDetail",
    "EndpointStateChangeEvent",
    "ParsedEvent",
    "ReconcileEvent",
    "parse_event",
]

_ID = {"min_length": 1, "max_length": 128}


class Action(StrEnum):
    INSTALL = "install"
    UPGRADE = "upgrade"
    REMOVE = "remove"
    UNINSTALL = "uninstall"
    DELETE_VERSION = "delete_version"
    RETRY = "retry"
    #: An administrator's abort of a running or baking Rollout.
    ABORT_ROLLOUT = "abort_rollout"
    #: Retry the rollback of a ``rollback_failed`` Rollout.
    RETRY_ROLLBACK = "retry_rollback"
    #: Re-run every existence probe of a ``cleanup_abandoned`` Deployment.
    RECONCILE_ABANDONED = "reconcile_abandoned"
    #: Observe one provisioning Deployment now. The worker sends it to itself for a Lambda
    #: Deployment, which has no state-change event like SageMaker's (see ``handler``).
    OBSERVE = "observe"


class EndpointStateChangeDetail(BaseModel):
    """The ``detail`` fields the worker reads; SageMaker sends more, which are kept."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    endpoint_name: str = Field(alias="EndpointName", min_length=1)
    endpoint_status: str | None = Field(default=None, alias="EndpointStatus")


class EndpointStateChangeEvent(BaseModel):
    """An EventBridge ``SageMaker Endpoint State Change`` event."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    source: Literal["aws.sagemaker"]
    detail_type: Literal["SageMaker Endpoint State Change"] = Field(alias="detail-type")
    detail: EndpointStateChangeDetail


class ReconcileEvent(BaseModel):
    """The scheduled reconcile run. The schedule's input is exactly this object."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    action: Literal["reconcile"]


class DeployCommand(BaseModel):
    """An internal command naming one installation (and optionally one Deployment).

    ``toVersion`` is required for ``upgrade`` and is the version to delete for
    ``delete_version``; ``deploymentId`` is required for ``remove``. Without a
    ``deploymentId`` an ``install``/``upgrade``/``retry`` applies to every eligible
    Deployment of the installation (currently one).
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    action: Action
    installation_id: str = Field(alias="installationId", **_ID)
    deployment_id: str | None = Field(default=None, alias="deploymentId", **_ID)
    idempotency_key: str | None = Field(default=None, alias="idempotencyKey", **_ID)
    to_version: str | None = Field(default=None, alias="toVersion", **_ID)
    #: The preview the API consumed (1.5); recorded on a Rollout the worker creates.
    preview_id: str | None = Field(default=None, alias="previewId", **_ID)
    #: ``abort_rollout`` and ``retry_rollback``: the Rollout they act on.
    rollout_id: str | None = Field(default=None, alias="rolloutId", **_ID)
    #: Who asked, for the audit event of an administrator's action.
    actor: str | None = Field(default=None, max_length=256)
    #: ``observe``: how many self-sent follow-ups came before this one (bounds the chain).
    attempt: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _required_fields(self) -> DeployCommand:
        if self.action in (Action.UPGRADE, Action.DELETE_VERSION) and not self.to_version:
            raise ValueError(f"{self.action} needs toVersion")
        if (
            self.action in (Action.REMOVE, Action.RECONCILE_ABANDONED, Action.OBSERVE)
            and not self.deployment_id
        ):
            raise ValueError(f"{self.action} needs deploymentId")
        if self.action in (Action.ABORT_ROLLOUT, Action.RETRY_ROLLBACK) and not self.rollout_id:
            raise ValueError(f"{self.action} needs rolloutId")
        return self


ParsedEvent = DeployCommand | EndpointStateChangeEvent | ReconcileEvent


def parse_event(event: Any) -> ParsedEvent:
    """Validate ``event`` as one of the three shapes; raise ``ValueError`` otherwise."""
    if not isinstance(event, dict):
        raise ValueError(f"deploy_model expects a JSON object, got {type(event).__name__}")
    model: type[BaseModel]
    if "detail-type" in event or "source" in event:
        model = EndpointStateChangeEvent
    elif event.get("action") == "reconcile":
        model = ReconcileEvent
    else:
        model = DeployCommand
    try:
        return model.model_validate(event)  # type: ignore[return-value]
    except ValidationError as exc:
        raise ValueError(f"invalid deploy_model event: {exc.errors(include_url=False)}") from exc
