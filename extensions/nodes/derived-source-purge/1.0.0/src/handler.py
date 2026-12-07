"""derived-source-purge 1.0.0: a purged derived asset's own store Source goes too
(live-source).

The Default TAMS Pipeline's ``purge`` branch, on ``AssetPermanentlyDeleted`` for a TAMS
derived asset (the trigger filters ``connector_type: tams`` and a non-empty
``source_asset_id``). With the connector's write integration it recomputes the derived
Source's id (UUIDv5), and deletes only the Flows whose ``medialake.deployment`` and
``medialake.asset_id`` tags name this deployment and this asset, collector first; media
objects are never deleted. While a store delete request is pending the step raises a
retryable error, so the pipeline follows it. A Source that does not exist is success.

A connector that no longer exists (``GET /connectors/{id}`` 404) cannot give a
credential: the step ends ``skipped: connector_deleted`` and the Source stays in the
store, tagged ``medialake.*``. A connector without a write integration ends
``skipped: no_write_integration``: it could never have written one.
"""

from __future__ import annotations

import os
from typing import Any, NoReturn

from medialake_node_core import redaction
from medialake_node_core.service_urls import get_base_url
from shared_utilities.tams.derived_source import (
    DerivedSourceContext,
    DerivedSourceFailedError,
    delete_source,
    derived_source_id,
    pending_deletes,
)
from shared_utilities.tams.nodes import (
    NodeMetrics,
    Platform,
    PlatformCallError,
    StoreAccessError,
    deployment_name,
    open_store,
    store_failure,
)

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda, without the layer on the path
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _register_secret(value: str) -> None:
    red = redaction.current()
    if red is not None:
        red.register(value, label="tams-integration")


def _required(params: dict[str, Any], name: str) -> str:
    value = str(params.get(name) or "").strip()
    if not value:
        raise NodePermanentError(f"the trigger declares no {name} in its event_params")
    return value


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    connector_id = _required(params, "connector_id")
    asset_id = _required(params, "asset_id")
    metrics = NodeMetrics(connector_id)
    out: dict[str, Any] = {"asset_id": asset_id, "connector_id": connector_id}
    deployment = deployment_name(
        os.environ.get("RESOURCE_PREFIX", ""), os.environ.get("ENVIRONMENT", "")
    )
    if not deployment:
        raise NodePermanentError("RESOURCE_PREFIX and ENVIRONMENT are not set on this node")
    try:
        platform = Platform(ctx.http, get_base_url(), connector_id=connector_id)
    except (RuntimeError, PlatformCallError) as exc:
        raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None
    try:
        connector = platform.get_connector()
    except PlatformCallError as exc:
        if exc.status == 404:
            ctx.logger.warning(
                "derived-source-purge: the connector is deleted; its derived Source stays",
                extra={"asset_id": asset_id, "connector_id": connector_id},
            )
            return NodeOutput(data={**out, "skipped": "connector_deleted"})
        _raise(exc, "the connector could not be read")
    try:
        store = open_store(platform, connector, write=True, register=_register_secret)
    except StoreAccessError as exc:
        if exc.code == "WRITE_INTEGRATION_MISSING":
            return NodeOutput(data={**out, "skipped": "no_write_integration"})
        metrics.write_failure("credentials")
        raise NodePermanentError(f"{exc.code}: {exc.message}") from None
    except PlatformCallError as exc:
        metrics.write_failure("credentials")
        _raise(exc, "the connector's write integration could not be used")

    dctx = DerivedSourceContext(
        deployment=deployment, tenant_id=ctx.tenant_id, connector_id=connector_id
    )
    try:
        result = delete_source(store.client, dctx, asset_id)
        pending = pending_deletes(store.client, result.requests or [])
    except DerivedSourceFailedError as exc:
        metrics.write_failure("purge")
        raise NodePermanentError(f"{exc.code}: {exc.message}") from None
    except Exception as exc:  # noqa: BLE001 — classified, never swallowed
        failure = store_failure(exc)
        if failure is None:
            raise
        metrics.write_failure("purge")
        error = NodeTransientError if failure.retryable else NodePermanentError
        raise error(f"{failure.code}: {failure.message}") from None
    if pending:
        raise NodeTransientError(
            f"DELETE_PENDING: the store is still deleting {len(pending)} Flow(s); retried"
        )
    ctx.logger.info(
        "derived-source-purge: done",
        extra={
            "asset_id": asset_id,
            "connector_id": connector_id,
            "deleted": result.deleted,
            "refused": result.refused,
            "missing": result.missing,
        },
    )
    return NodeOutput(
        data={
            **out,
            "derived_source_id": None if result.missing else derived_source_id(dctx, asset_id),
            "deleted": result.deleted,
            "refused": result.refused,
            "missing": result.missing,
        }
    )


__all__ = ["handler"]
