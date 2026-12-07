"""Pipeline tag builder — canonical ``mlake:*`` resource tag set.

Every AWS resource provisioned for a pipeline is tagged with the
:func:`build_pipeline_tags` output. The tags drive several downstream
concerns:

* Tenant attribution for cost allocation and IAM conditions
    (``mlake:tenant``).
* Pipeline and node-instance identification for operational queries
    (``mlake:pipeline``, ``mlake:instance``).
* Ephemeral-test bookkeeping for the test-cleanup Lambda
    (``mlake:test``, ``mlake:ttl``).

The function is pure (no I/O, no clocks) and returns a fresh ``dict`` on
every call so callers can safely mutate the result.

Covers:
    * Ephemeral resources carry ``mlake:test=true`` and ``mlake:ttl``
    * Tenant/pipeline/instance tags always present
    * Consistent ``mlake:`` namespace prefix
"""

from __future__ import annotations

from typing import Final

__all__ = ["MLAKE_TAG_PREFIX", "build_pipeline_tags"]

#: Prefix used for every tag key emitted by :func:`build_pipeline_tags`.
#: Downstream filters can use this to isolate the pipeline system's tags
#: from user-defined tags on the same resource.
MLAKE_TAG_PREFIX: Final[str] = "mlake:"


def build_pipeline_tags(
    tenant_id: str,
    pipeline_id: str,
    instance_id: str | None = None,
    is_test: bool = False,
    ttl_epoch: int | None = None,
) -> dict[str, str]:
    """Build the canonical resource tag set for a pipeline AWS resource.

    Args:
        tenant_id: Tenant identifier (always tagged as ``mlake:tenant``).
        pipeline_id: Pipeline identifier (always tagged as
            ``mlake:pipeline``).
        instance_id: Optional node instance identifier. When provided, the
            result includes ``mlake:instance=<instance_id>``. Omit for
            pipeline-scoped resources (e.g. an SQS queue shared across
            node instances).
        is_test: When ``True``, the result includes ``mlake:test=true``
            so the test-cleanup Lambda can pick the resource up for TTL
            sweeping. When ``False`` the key is omitted.
        ttl_epoch: Optional POSIX epoch-seconds value. When provided, the
            result includes ``mlake:ttl=<ttl_epoch>``. Only used for
            ephemeral test resources.

    Returns:
        A new dictionary suitable for passing to AWS SDK ``Tags`` / ``tags``
        parameters. Tag values are always strings (``ttl_epoch`` is
        stringified for the tag value).
    """
    tags: dict[str, str] = {
        f"{MLAKE_TAG_PREFIX}tenant": tenant_id,
        f"{MLAKE_TAG_PREFIX}pipeline": pipeline_id,
    }

    if instance_id is not None:
        tags[f"{MLAKE_TAG_PREFIX}instance"] = instance_id

    if is_test:
        tags[f"{MLAKE_TAG_PREFIX}test"] = "true"

    if ttl_epoch is not None:
        tags[f"{MLAKE_TAG_PREFIX}ttl"] = str(ttl_epoch)

    return tags
