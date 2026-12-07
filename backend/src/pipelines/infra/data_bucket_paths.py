"""Pure helpers for pipeline data bucket S3 key construction.

This module defines the canonical S3 key layout for per-execution payloads,
artifacts, and metadata produced during pipeline execution. Keys are
composed from ``(tenant_id, pipeline_id, execution_id, instance_id)`` and
always live under the execution-scoped prefix::

    executions/{tenant_id}/{pipeline_id}/{execution_id}/

The module has no AWS imports — it is a pure functional helper consumed by
the middleware, trigger worker, and Deploy Lambda so the invariant
expressed by a correctness property (every execution-scoped key
starts with the execution-scoped prefix) can be exercised by
property-based tests without any AWS dependency.

"""

from __future__ import annotations

#: Root prefix that every execution-scoped object must start with.
EXECUTIONS_ROOT = "executions"


def execution_prefix(tenant_id: str, pipeline_id: str, execution_id: str) -> str:
    """Return the execution-scoped S3 key prefix (with trailing slash).

    Args:
        tenant_id: Tenant identifier.
        pipeline_id: Pipeline identifier.
        execution_id: Execution identifier.

    Returns:
        A string of the form
        ``"executions/{tenant_id}/{pipeline_id}/{execution_id}/"``.
    """
    return f"{EXECUTIONS_ROOT}/{tenant_id}/{pipeline_id}/{execution_id}/"


def node_input_key(
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
    instance_id: str,
) -> str:
    """S3 key for a node's ``input.json`` payload.

    Args:
        tenant_id: Tenant identifier.
        pipeline_id: Pipeline identifier.
        execution_id: Execution identifier.
        instance_id: Node instance identifier.

    Returns:
        A string of the form
        ``"executions/{tenant_id}/{pipeline_id}/{execution_id}/nodes/{instance_id}/input.json"``.
    """
    return f"{execution_prefix(tenant_id, pipeline_id, execution_id)}nodes/{instance_id}/input.json"


def node_output_key(
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
    instance_id: str,
) -> str:
    """S3 key for a node's ``output.json`` payload.

    Args:
        tenant_id: Tenant identifier.
        pipeline_id: Pipeline identifier.
        execution_id: Execution identifier.
        instance_id: Node instance identifier.

    Returns:
        A string of the form
        ``"executions/{tenant_id}/{pipeline_id}/{execution_id}/nodes/{instance_id}/output.json"``.
    """
    return (
        f"{execution_prefix(tenant_id, pipeline_id, execution_id)}nodes/{instance_id}/output.json"
    )


def trigger_payload_key(
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
) -> str:
    """S3 key for the trigger-level payload captured when SFN is started.

    Args:
        tenant_id: Tenant identifier.
        pipeline_id: Pipeline identifier.
        execution_id: Execution identifier.

    Returns:
        A string of the form
        ``"executions/{tenant_id}/{pipeline_id}/{execution_id}/trigger/payload.json"``.
    """
    return f"{execution_prefix(tenant_id, pipeline_id, execution_id)}trigger/payload.json"


__all__ = [
    "EXECUTIONS_ROOT",
    "execution_prefix",
    "node_input_key",
    "node_output_key",
    "trigger_payload_key",
]
