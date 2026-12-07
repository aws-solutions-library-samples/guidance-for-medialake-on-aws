"""Fleet re-validation worker — verify stored pipelines against the catalog.

Catalog-driven deploy: with the node stub deleted,
every stored pipeline definition must re-validate against the live Nodes
catalog. This worker scans the pipelines table, resolves each pipeline's
node types through the SigV4 catalog client, and re-runs the full domain
validation (graph + PIPE_014 catalog membership + handle-level connection
checks).

Invocation contract (direct Lambda invoke, ops-driven)::

    {"action": "revalidate"}                          # whole fleet
    {"action": "revalidate", "tenant_id": "t_123"}    # one tenant

Response::

    {
        "total": 12,
        "valid": 11,
        "invalid": [
            {"tenant_id": ..., "pipeline_id": ..., "name": ...,
             "errors": [{"code": ..., "message": ...}]}
        ],
        "catalog_unreachable": false
    }

Fail-closed: when the catalog is unreachable the run aborts with
``catalog_unreachable=true`` and reports nothing as valid.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")

#: Pipeline statuses excluded from re-validation (already torn down).
_SKIP_STATUSES = {"deleted"}


def _scan_pipelines(table_name: str, tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Return raw pipeline items (PK begins TENANT#, SK begins PIPELINE#)."""
    import boto3  # noqa: PLC0415
    from boto3.dynamodb.conditions import Attr, Key  # noqa: PLC0415

    table = boto3.resource("dynamodb").Table(table_name)
    items: list[dict[str, Any]] = []

    if tenant_id:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(f"TENANT#{tenant_id}") & Key("SK").begins_with("PIPELINE#")
            )
        }
        while True:
            resp = table.query(**kwargs)
            items.extend(resp.get("Items", []))
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        return items

    kwargs = {
        "FilterExpression": (
            Attr("PK").begins_with("TENANT#") & Attr("SK").begins_with("PIPELINE#")
        )
    }
    while True:
        resp = table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


def revalidate_fleet(
    event: dict[str, Any],
    *,
    table_name: str | None = None,
    catalog_resolver: Any = None,
) -> dict[str, Any]:
    """Re-validate every stored pipeline definition against the catalog.

    Args:
        event: ``{"action": "revalidate", "tenant_id": optional}``.
        table_name: Pipelines table override (test seam).
        catalog_resolver: Optional callable
            ``(node_types, node_versions) -> (definitions, known_types)``
            (test seam). Defaults to
            :func:`infra.catalog_client.resolve_definitions_for_validation`.
    """
    from domain.validation import validate_pipeline_configuration  # noqa: PLC0415
    from infra.catalog_client import CatalogUnavailableError  # noqa: PLC0415
    from infra.repositories import _pipeline_from_item  # noqa: PLC0415

    if catalog_resolver is None:
        from infra.catalog_client import (  # noqa: PLC0415
            resolve_definitions_for_validation,
        )

        catalog_resolver = resolve_definitions_for_validation

    table = table_name or PIPELINES_TABLE
    tenant_id = event.get("tenant_id")

    items = _scan_pipelines(table, tenant_id)

    total = 0
    valid = 0
    invalid: list[dict[str, Any]] = []

    for item in items:
        status = str(item.get("status", "")).lower()
        if status in _SKIP_STATUSES:
            continue

        try:
            pipeline = _pipeline_from_item(item)
        except Exception as exc:  # noqa: BLE001 — malformed rows are findings, not crashes
            total += 1
            invalid.append(
                {
                    "tenant_id": str(item.get("PK", "")).removeprefix("TENANT#"),
                    "pipeline_id": str(item.get("SK", "")).removeprefix("PIPELINE#"),
                    "name": str(item.get("name", "")),
                    "errors": [
                        {"code": "PIPE_HYDRATE", "message": f"Row failed to hydrate: {exc}"}
                    ],
                }
            )
            continue

        total += 1
        nodes = pipeline.configuration.nodes if pipeline.configuration else []
        edges = pipeline.configuration.edges if pipeline.configuration else []
        node_types = {n.node_type for n in nodes}
        node_versions = {n.node_type: n.version for n in nodes if n.version}

        try:
            definitions, known_types = catalog_resolver(node_types, node_versions)
        except CatalogUnavailableError as exc:
            # Fail closed: abort the sweep — never report partial validity.
            logger.error(
                "Nodes catalog unreachable during fleet re-validation; aborting",
                extra={"error": str(exc), "pipelines_checked": total - 1},
            )
            return {
                "total": total,
                "valid": 0,
                "invalid": [],
                "catalog_unreachable": True,
            }

        # Stored definitions: every instance already exists, so deprecation
        # never fails them (deprecation is forward-looking only).
        result = validate_pipeline_configuration(
            nodes,
            edges,
            pipeline.name,
            node_definitions=definitions,
            known_node_types=known_types,
            existing_instance_ids={n.instance_id for n in nodes},
            # The stored block, already accepted at save; the check still refuses
            # a node whose new catalog version declares a scope it does not enable.
            state_settings=pipeline.configuration.settings.state,
            parallel_branches=pipeline.configuration.settings.parallel_branches,
        )
        if result.is_valid:
            valid += 1
        else:
            invalid.append(
                {
                    "tenant_id": pipeline.tenant_id,
                    "pipeline_id": pipeline.pipeline_id,
                    "name": pipeline.name,
                    "errors": [{"code": e.code, "message": e.message} for e in result.errors],
                }
            )

    logger.info(
        "Fleet re-validation complete",
        extra={"total": total, "valid": valid, "invalid_count": len(invalid)},
    )
    return {
        "total": total,
        "valid": valid,
        "invalid": invalid,
        "catalog_unreachable": False,
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> Any:  # noqa: ARG001
    """Dispatch the ``revalidate`` action."""
    action = event.get("action", "revalidate")
    if action != "revalidate":
        raise ValueError(f"Unknown action: {action!r}")
    return revalidate_fleet(event)
