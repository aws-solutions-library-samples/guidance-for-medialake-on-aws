"""Audit trail for service-console command execution.

Every console command (executed, rejected, or errored) emits a
``ServiceConsoleCommandExecuted`` event to ``media-lake.platform``. The
EventBridge envelope metadata (actor, tenant, correlation) is injected by
``publish_event`` from the request context. Command summaries are truncated and
never include full response bodies or secrets.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared_utilities import truncate
from shared_utilities.events import publish_event

_SUMMARY_MAX_CHARS = 500


@dataclass
class ServiceConsoleCommandExecuted:
    """Domain event recording a single service-console command execution."""

    service: str
    command_type: str
    summary: str
    outcome: str
    duration_ms: int
    mutation: bool
    source: str = "media-lake.platform"
    detail_type: str = "ServiceConsoleCommandExecuted"


def record_command(
    *,
    service: str,
    command_type: str,
    summary: str,
    outcome: str,
    duration_ms: int,
    mutation: bool,
) -> None:
    """Publish a ``ServiceConsoleCommandExecuted`` audit event.

    Args:
        service: ``"opensearch"``, ``"neptune"`` or ``"s3vectors"``.
        command_type: ``"query"`` or ``"preset"``.
        summary: Short, redacted description of the command (truncated).
        outcome: ``"executed"``, ``"rejected"``, or ``"error"``.
        duration_ms: Wall-clock duration in milliseconds.
        mutation: Whether the command was classified as a mutation.
    """
    publish_event(
        ServiceConsoleCommandExecuted(
            service=service,
            command_type=command_type,
            summary=truncate(summary, _SUMMARY_MAX_CHARS),
            outcome=outcome,
            duration_ms=duration_ms,
            mutation=mutation,
        )
    )
