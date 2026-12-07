"""A node's step settings as the API accepts them (create, update, validate).

One request model for the three routes so the shape cannot drift between them, as
``_settings.py`` does for the pipeline settings. The models check types only: every
bound is PIPE_037 in ``domain.step_settings``, so a save reports all of its problems
together with ``field`` and ``fieldScope``.

They are ``BaseRequest`` models, so they read camelCase keys and refuse unknown ones:
``retryPolicy.retryableErrors`` and ``retryPolicy.timeoutSeconds`` are a 400 naming the
key, not a value stored as "inherit".
"""

from __future__ import annotations

from typing import Any

from domain.models import RetryPolicy, StepCompute
from pydantic import Field

from shared_utilities.models import BaseRequest


class RetryPolicyRequest(BaseRequest):
    """A step's retry policy. A field left out inherits."""

    max_attempts: int | None = None
    interval_seconds: int | None = None
    backoff_rate: float | None = None


class StepGpuRequest(BaseRequest):
    count: int


class StepComputeRequest(BaseRequest):
    """A step's compute override, in the node's compute type."""

    type: str = Field(..., min_length=1)
    profile: str | None = None
    timeout_seconds: int | None = None
    vcpu: float | None = None
    memory_mb: int | None = None
    gpu: StepGpuRequest | None = None


def to_retry_policy(request: RetryPolicyRequest | None) -> RetryPolicy | None:
    """The stored policy, unset fields kept unset; ``None`` when nothing is set."""
    if request is None:
        return None
    policy = RetryPolicy(
        max_attempts=request.max_attempts,
        interval_seconds=request.interval_seconds,
        backoff_rate=request.backoff_rate,
    )
    if (
        policy.max_attempts is None
        and policy.interval_seconds is None
        and policy.backoff_rate is None
    ):
        return None
    return policy


def to_step_compute(request: StepComputeRequest | None) -> StepCompute | None:
    if request is None:
        return None
    return StepCompute(
        type=request.type,
        profile=request.profile,
        timeout_seconds=request.timeout_seconds,
        vcpu=request.vcpu,
        memory_mb=request.memory_mb,
        gpu={"count": request.gpu.count} if request.gpu is not None else None,
    )


def step_settings_kwargs(node: Any) -> dict[str, Any]:
    """The ``NodeConfig`` keyword arguments for a request node's step settings."""
    return {
        "label": node.label,
        "retry_policy": to_retry_policy(node.retry_policy),
        "compute": to_step_compute(node.compute),
        "site": node.site,
        "note": node.note,
        "face_overrides": node.face_overrides,
    }
