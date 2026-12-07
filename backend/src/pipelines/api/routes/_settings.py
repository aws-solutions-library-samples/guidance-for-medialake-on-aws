"""The pipeline ``settings`` block as the API accepts it (create, update, validate).

One request model for the three routes so the bounds cannot drift between them.
What each setting does at deploy is documented on ``domain.models.PipelineSettings``.
"""

from __future__ import annotations

import os
from typing import Any

from domain.models import IdentitySettings, PipelineSettings
from domain.run_concurrency import MAX_CONCURRENT_EXECUTIONS_LIMIT
from domain.state_settings import DEFAULT_DATA_EXPIRATION_DAYS, parse_state_settings
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest

#: A Standard workflow execution lasts at most one year, so a longer deadline
#: could never fire.
MAX_TIMEOUT_SECONDS = 365 * 24 * 60 * 60

AUTO_START_UNSUPPORTED = (
    "autoStart is not supported: a pipeline starts taking events when it is deployed, "
    "and POST /pipelines/{id}/disable pauses it."
)


class PipelineSettingsRequest(BaseRequest):
    """Pipeline settings in a request body."""

    #: Accepted only as ``false``. Every published template body carries
    #: ``"autoStart": false`` and this model forbids unknown keys, so dropping the
    #: field would refuse those imports. ``true`` never did anything, so it is
    #: refused rather than silently ignored.
    auto_start: bool = False
    #: Unset: every step falls back to its node's own `max_retries`.
    retry_attempts: int | None = Field(default=None, ge=0, le=5)
    timeout: int | None = Field(default=None, ge=1, le=MAX_TIMEOUT_SECONDS)
    max_concurrent_executions: int = Field(default=40, ge=1, le=MAX_CONCURRENT_EXECUTIONS_LIMIT)
    #: Run a branching pipeline's independent steps in ``Parallel`` stages.
    parallel_branches: bool = False
    #: The pipeline state store (``settings.state``), as the author wrote it. Kept
    #: raw on purpose: ``validate_pipeline_configuration`` checks it and reports
    #: every problem as ``PIPE_049`` beside the graph's other codes.
    state: dict[str, Any] | None = None
    #: Read back as GET returns it and IGNORED: identity is server-owned (an update
    #: keeps the stored one, see ``to_pipeline_settings``). Accepting it lets a client
    #: send a pipeline it fetched straight back, which a forbidding model refused
    #: ("settings.identity: Extra inputs are not permitted").
    identity: dict | None = None

    @field_validator("auto_start")
    @classmethod
    def _refuse_auto_start(cls, value: bool) -> bool:
        if value:
            raise ValueError(AUTO_START_UNSUPPORTED)
        return value


def to_pipeline_settings(
    request: PipelineSettingsRequest, *, identity: IdentitySettings | None = None
) -> PipelineSettings:
    """The stored settings for ``request``.

    ``identity`` is never taken from the request (no client can set it; a request
    may only echo what GET returned), so an update passes the stored one through:
    rebuilding settings from the request alone used to drop it on every save.
    """
    state, _problems = parse_state_settings(
        request.state, data_expiration_days=data_expiration_days()
    )
    return PipelineSettings(
        retry_attempts=request.retry_attempts,
        timeout=request.timeout,
        max_concurrent_executions=request.max_concurrent_executions,
        parallel_branches=request.parallel_branches,
        identity=identity,
        # Validation refused an invalid block before this is reached.
        state=state,
    )


def data_expiration_days() -> int:
    """The pipeline data bucket's object expiration, as the stack passed it.

    ``PIPELINE_DATA_EXPIRATION_DAYS`` is set from the same config value the bucket
    is built with, so validation and the bucket lifecycle cannot disagree.
    """
    try:
        return int(os.environ.get("PIPELINE_DATA_EXPIRATION_DAYS") or DEFAULT_DATA_EXPIRATION_DAYS)
    except ValueError:
        return DEFAULT_DATA_EXPIRATION_DAYS
