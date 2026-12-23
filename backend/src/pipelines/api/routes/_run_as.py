"""The run-as rule at the API: who may set it, and what it guards (``domain.run_as``).

Every route that changes what a pipeline does, or deploys it for a person, calls
:func:`require_run_as_authority` so the rule exists once. Machine redeploys (patch
adoption, fleet redeploy) deploy what is already saved, and every save by a person went
through here, so they need no check of their own.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.run_as import RunAs, RunAsDenied, RunAsInvalid, authorize_run_as, run_as_of
from pydantic import Field

from shared_utilities.exceptions import MediaLakeError
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

__all__ = [
    "RunAsDeniedError",
    "RunAsInvalidError",
    "RunAsRequest",
    "apply_run_as_change",
    "require_run_as_authority",
    "run_as_view",
]

#: Error codes, so the canvas can say what to do rather than show a bare 403.
RUN_AS_DENIED = "PIPE_RUN_AS_DENIED"
RUN_AS_INVALID = "PIPE_RUN_AS_INVALID"


class RunAsDeniedError(MediaLakeError):
    """403: the caller may not lend the run-as actor's access to this pipeline."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code=RUN_AS_DENIED, status_code=403)


class RunAsInvalidError(MediaLakeError):
    """400: the value is not a run-as."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code=RUN_AS_INVALID, status_code=400, field="runAs")


class RunAsRequest(BaseRequest):
    """``runAs`` in a request body: the user or team the pipeline acts as."""

    kind: str = Field(min_length=1, max_length=16)
    id: str = Field(min_length=1, max_length=256)


def run_as_view(pipeline: Any) -> dict[str, str] | None:
    """``{kind, id}`` for a response, or ``None``. An invalid stored pair reads as ``None``."""
    try:
        run_as = run_as_of(pipeline)
    except RunAsInvalid:
        return None
    return run_as.as_dict() if run_as else None


def _team_admin(ctx: Any):
    def check(team_id: str) -> bool | None:
        from infra.teams_gateway import team_admin_check  # noqa: PLC0415 - test seam

        return team_admin_check(ctx.tenant_id, ctx.user_id, team_id)

    return check


def _authorize(ctx: Any, run_as: RunAs | None, action: str) -> None:
    # Only a person lends access. A service or key with nobody behind it has no user id.
    person = ctx.user_id if getattr(ctx, "principal_type", "user") != "api_key" else ""
    try:
        authorize_run_as(
            run_as,
            user_id=person or "",
            is_tenant_admin=bool(getattr(ctx, "is_admin", False)),
            is_team_admin=_team_admin(ctx),
        )
    except RunAsDenied as exc:
        logger.info(
            "Run-as authority refused",
            extra={"action": action, "run_as_kind": run_as.kind if run_as else ""},
        )
        raise RunAsDeniedError(f"{exc} (to {action}).") from None


def require_run_as_authority(ctx: Any, pipeline: Any, action: str) -> None:
    """Refuse ``action`` unless the caller could set the pipeline's run-as.

    Does nothing for a pipeline with no run-as. ``action`` finishes the sentence "to ...",
    for example ``"change this pipeline's steps"``.

    Raises:
        RunAsDeniedError: the pipeline runs as someone whose access the caller may not
            lend. Clearing the run-as first lifts this.
        RunAsInvalidError: the stored run-as is not valid; it must be set again or cleared.
    """
    try:
        run_as = run_as_of(pipeline)
    except RunAsInvalid as exc:
        raise RunAsInvalidError(
            f"This pipeline's run-as is not valid ({exc}); clear it or set it again."
        ) from None
    if run_as is None:
        return
    _authorize(
        ctx,
        run_as,
        f"{action} while this pipeline runs as that {run_as.kind}; clear its run-as first",
    )


def apply_run_as_change(ctx: Any, pipeline: Any, requested: RunAsRequest | None) -> bool:
    """Set or clear the pipeline's run-as from a request. Returns whether it changed.

    Setting needs the authority to lend that actor's access. Clearing needs only the edit
    right the route already checked: it can only remove access.
    """
    from domain.run_as import parse_run_as  # noqa: PLC0415

    try:
        wanted = parse_run_as(requested.kind, requested.id) if requested is not None else None
    except RunAsInvalid as exc:
        raise RunAsInvalidError(str(exc)) from None
    try:
        current = run_as_of(pipeline)
    except RunAsInvalid:
        current = None
        if wanted is None:
            # Clearing an invalid stored pair is how it is repaired.
            pipeline.run_as_kind = pipeline.run_as_id = pipeline.run_as_set_by = None
            return True
    if wanted == current:
        return False
    if wanted is not None:
        _authorize(ctx, wanted, "run this pipeline as that " + wanted.kind)
    pipeline.run_as_kind = wanted.kind if wanted else None
    pipeline.run_as_id = wanted.id if wanted else None
    pipeline.run_as_set_by = (ctx.user_id or None) if wanted else None
    logger.info(
        "Pipeline run-as changed",
        extra={
            "pipeline_id": getattr(pipeline, "pipeline_id", ""),
            "run_as_kind_before": current.kind if current else "",
            "run_as_kind_after": wanted.kind if wanted else "",
            "changed_by": ctx.user_id,
        },
    )
    return True
