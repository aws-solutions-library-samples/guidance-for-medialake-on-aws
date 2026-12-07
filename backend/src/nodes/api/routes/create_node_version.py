"""POST /nodes/{nodeId}/versions — Create a new node version (admin-only).

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_repo() and _get_gateway() factories
so Lambda cold starts complete before any first-use network call is
made. This matches the pattern in backend/src/pipelines/api/routes/*.py
and satisfies correctness property P3.
"""

from app import app, tracer
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.events import NodeUpdated
from domain.models import CreateNodeVersionRequest
from infra.repositories import NodeRepository
from infra.search_gateway import NodeSearchGateway

from models import NodeVersionResponse
from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event

#: Opaque values a case conversion must not touch: schemas, defaults, and translation
#: maps whose keys are manifest text paths holding parameter names.
_PRESERVE_KEYS = frozenset(
    {"configSchema", "valueSchema", "default", "translations", "readmeTranslations"}
)

logger = Logger(child=True)

# Explicit platform capability for catalog mutations. Wildcards
# ``platform.nodes:*`` and ``platform.*:*`` satisfy it via ``permission_granted``;
# a tenant ``*:*`` does not.
_PLATFORM_NODES_MANAGE = "platform.nodes:manage"

_repo: NodeRepository | None = None
_gateway: NodeSearchGateway | None = None


def _get_repo() -> NodeRepository:
    """Return the per-container NodeRepository singleton.

    Precondition: the Lambda execution environment has the required
        IAM permissions (DynamoDB access) and the
        NODES_TABLE_NAME env var is set.
    Postcondition: returns a non-None NodeRepository. On the first
        call, the repository is constructed and cached; subsequent
        calls return the cached reference.
    """
    global _repo
    if _repo is None:
        _repo = NodeRepository()
    return _repo


def _get_gateway() -> NodeSearchGateway:
    """Return the per-container NodeSearchGateway singleton.

    Precondition: the Lambda execution environment has the required
        IAM permissions (opensearch access) and the
        OPENSEARCH_ENDPOINT env var is set.
    Postcondition: returns a non-None NodeSearchGateway. On the first
        call, the gateway is constructed and cached; subsequent calls
        return the cached reference.
    """
    global _gateway
    if _gateway is None:
        _gateway = NodeSearchGateway()
    return _gateway


@app.post("/nodes/<node_id>/versions")
@tracer.capture_method
def create_node_version(node_id: str):
    """Create a new version for an existing node."""
    ctx = get_current_context()
    # Catalog writes are PLATFORM-plane (node definitions are cross-tenant), so
    # gate on the explicit platform capability. ``ctx.is_admin`` is a TENANT
    # ``*:*`` summary and never grants ``platform.*`` (carve-out in
    # ``permission_granted``); the presets routes use the same scope (AR-P2-7).
    if not ctx.has_permission(_PLATFORM_NODES_MANAGE):
        return error_response(
            status_code=403,
            code="NODE_009_ADMIN_REQUIRED",
            message="Platform node management permission required to create node versions",
        )

    body = parse_request_body(app, CreateNodeVersionRequest)

    repo = _get_repo()
    # Verify the node exists
    node = repo.get_node(node_id)
    if node is None:
        return error_response(
            status_code=404,
            code="NODE_001_NOT_FOUND",
            message=f"Node '{node_id}' not found",
        )

    try:
        version = repo.create_version(node_id, body)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return error_response(
                status_code=409,
                code="NODE_008_VERSION_EXISTS",
                message=f"Version '{body.version}' already exists for node '{node_id}'",
            )
        raise

    # If promote flag is set, update the latest pointer and re-index
    if body.promote:
        repo.update_latest_pointer(node_id, body.version)
        updated_node = repo.get_node(node_id)
        if updated_node is not None:
            gateway = _get_gateway()
            gateway.index_node(updated_node)

    publish_event(
        NodeUpdated(
            node_id=node_id,
            version=body.version,
            category=node.category,
            # Explicit: the dataclass default "" would stop publish_event from
            # filling it in from the request context.
            tenant_id=ctx.tenant_id,
        )
    )

    # `defaultValues` / `configSchema` are keyed by manifest field names —
    # opaque payloads that must round-trip verbatim (see get_node_version).
    return json_response(
        data=NodeVersionResponse.from_domain(version).model_dump(mode="json", by_alias=True),
        status_code=201,
        preserve_keys=_PRESERVE_KEYS,
    )
