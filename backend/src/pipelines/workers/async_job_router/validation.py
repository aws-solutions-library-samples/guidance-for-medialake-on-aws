"""Correlation validation for the AsyncJobCompletionRouter.

Validates that a completion event legitimately matches a pending job record
before allowing it to resume the pipeline execution.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any


@dataclass
class ValidationResult:
    """Result of correlation validation."""

    is_valid: bool
    reason: str = ""


def validate_callback_correlation(
    event_tenant_id: str | None,
    pending_job: dict[str, Any],
    current_time: int | None = None,
) -> ValidationResult:
    """Validate that a completion event correlates with a pending job record.

    Checks:
    1. Tenant ID match (if available from event)
    2. Status is "pending" (prevent duplicate processing)
    3. timeout_at > now (not already expired)

    Args:
        event_tenant_id: Tenant ID extracted from the completion event (may be None).
        pending_job: The DynamoDB pending_jobs record.
        current_time: Current epoch time (defaults to time.time()).

    Returns:
        ValidationResult with is_valid=True if all checks pass.
    """
    if current_time is None:
        current_time = int(time.time())

    # Check 1: Tenant ID match (if event provides tenant_id)
    if event_tenant_id is not None and event_tenant_id != pending_job.get("tenant_id"):
        return ValidationResult(
            is_valid=False,
            reason="tenant_id mismatch",
        )

    # Check 2: Status must be "pending" (prevent duplicate processing)
    status = pending_job.get("status")
    if status != "pending":
        return ValidationResult(
            is_valid=False,
            reason=f"job already processed (status: {status})",
        )

    # Check 3: Job must not be expired
    timeout_at = pending_job.get("timeout_at")
    if timeout_at is not None and timeout_at <= current_time:
        return ValidationResult(
            is_valid=False,
            reason="job already expired",
        )

    return ValidationResult(is_valid=True)
