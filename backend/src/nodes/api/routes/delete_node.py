"""DELETE /nodes/{nodeId} — Delete a node from the catalog (admin-only).

Node deletion is allowed ONLY when the node is not used by any deployed
pipeline. A ``force`` query parameter bypasses the usage check (explicit
confirmation — audit trail). Deletion removes all versions and the
definition; the search index is updated.

"""

from app import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.events import NodeDeleted
from infra.repositories import NodeRepository, PipelineUsageUnknownError
from infra.search_gateway import NodeSearchGateway

from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.events import publish_event

logger = Logger(child=True)

# Explicit platform capability for catalog mutations. Wildcards
# ``platform.nodes:*`` and ``platform.*:*`` satisfy it via ``permission_granted``;
# a tenant ``*:*`` does not.
_PLATFORM_NODES_MANAGE = "platform.nodes:manage"

_repo: NodeRepository | None = None
_gateway: NodeSearchGateway | None = None


def _get_repo() -> NodeRepository:
    global _repo
    if _repo is None:
        _repo = NodeRepository()
    return _repo


def _get_gateway() -> NodeSearchGateway:
    global _gateway
    if _gateway is None:
        _gateway = NodeSearchGateway()
    return _gateway


@app.delete("/nodes/<node_id>")
@tracer.capture_method
def delete_node(
    node_id: str,
    force: str | None = Query(default=None),
):
    """Delete a node and all its versions from the catalog.

    Requires admin access. Denied when the node is used by deployed
    pipelines unless ``?force=true`` is passed (explicit confirmation
    with audit).
    """
    ctx = get_current_context()
    # Catalog writes are PLATFORM-plane (node definitions are cross-tenant), so
    # gate on the explicit platform capability. ``ctx.is_admin`` is a TENANT
    # ``*:*`` summary and never grants ``platform.*`` (carve-out in
    # ``permission_granted``); the presets routes use the same scope (AR-P2-7).
    if not ctx.has_permission(_PLATFORM_NODES_MANAGE):
        return error_response(
            status_code=403,
            code="NODE_009_ADMIN_REQUIRED",
            message="Platform node management permission required to delete nodes",
        )

    repo = _get_repo()
    definition = repo.get_node(node_id)
    if definition is None:
        return error_response(
            status_code=404,
            code="NODE_001_NOT_FOUND",
            message=f"Node '{node_id}' not found",
        )

    force_delete = (force or "").lower() in ("true", "1", "yes")

    if not force_delete:
        try:
            usage_count = repo.count_pipeline_usage(node_id)
        except PipelineUsageUnknownError as exc:
            # Fail CLOSED: when the usage check itself cannot run we do
            # not know whether the node is in use, so we refuse rather than
            # delete. The force path is the only explicit bypass.
            logger.warning(
                "Node deletion refused: pipeline usage could not be determined",
                extra={"node_id": node_id, "error": str(exc)},
            )
            return error_response(
                status_code=503,
                code="NODE_011_USAGE_CHECK_UNAVAILABLE",
                message=(
                    f"Could not verify whether node '{node_id}' is used by deployed "
                    "pipelines; deletion refused. Retry, or pass ?force=true to delete "
                    "anyway (audit recorded)."
                ),
            )
        if usage_count > 0:
            # Blocked deletion is loud and structured: the using-pipeline
            # count rides in ``details`` so admin surfaces can render the
            # blast radius without parsing the message.
            return error_response(
                status_code=409,
                code="NODE_010_IN_USE",
                message=(
                    f"Node '{node_id}' is used by {usage_count} deployed pipeline(s). "
                    "Pass ?force=true to delete anyway (audit recorded)."
                ),
                details=[{"field": "usage_count", "message": str(usage_count)}],
            )

    versions = repo.list_versions(node_id)
    deleted_versions = [v.version for v in versions]

    repo.delete_node(node_id)

    gateway = _get_gateway()
    gateway.delete_node(node_id)

    publish_event(
        NodeDeleted(
            node_id=node_id,
            category=definition.category,
            force=force_delete,
            deleted_versions=deleted_versions,
            deleted_by=ctx.user_id,
            # Explicit: the dataclass default "" would stop publish_event from
            # filling it in from the request context.
            tenant_id=ctx.tenant_id,
        )
    )

    logger.info(
        "Node deleted",
        extra={
            "node_id": node_id,
            "force": force_delete,
            "versions_deleted": len(deleted_versions),
            "deleted_by": ctx.user_id,
        },
    )

    return json_response(
        data={
            "node_id": node_id,
            "deleted": True,
            "force": force_delete,
            "versions_deleted": deleted_versions,
        },
    )
