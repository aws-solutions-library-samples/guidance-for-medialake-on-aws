"""POST /nodes — Create a new node definition (admin-only).

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_repo() and _get_gateway() factories
so Lambda cold starts complete before any first-use network call is
made. This matches the pattern in backend/src/pipelines/api/routes/*.py
and satisfies correctness property P3.
"""

from app import app, tracer
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.events import NodeCreated
from domain.models import CreateNodeRequest
from infra.repositories import NodeRepository
from infra.search_gateway import NodeSearchGateway

from models import NodeSummaryResponse
from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event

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


@app.post("/nodes")
@tracer.capture_method
def create_node():
    """Create a new node with its first version."""
    ctx = get_current_context()
    # Catalog writes are PLATFORM-plane (node definitions are cross-tenant), so
    # gate on the explicit platform capability. ``ctx.is_admin`` is a TENANT
    # ``*:*`` summary and never grants ``platform.*`` (carve-out in
    # ``permission_granted``); the presets routes use the same scope (AR-P2-7).
    if not ctx.has_permission(_PLATFORM_NODES_MANAGE):
        return error_response(
            status_code=403,
            code="NODE_009_ADMIN_REQUIRED",
            message="Platform node management permission required to create nodes",
        )

    body = parse_request_body(app, CreateNodeRequest)

    repo = _get_repo()
    try:
        definition = repo.create_node(body)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return error_response(
                status_code=409,
                code="NODE_007_ALREADY_EXISTS",
                message=f"Node '{body.node_id}' already exists",
            )
        raise

    gateway = _get_gateway()
    gateway.index_node(definition)

    publish_event(
        NodeCreated(
            node_id=body.node_id,
            version=body.version,
            category=body.category.value,
            # Explicit: the dataclass default "" would stop publish_event from
            # filling it in from the request context.
            tenant_id=ctx.tenant_id,
        )
    )

    return json_response(
        data=NodeSummaryResponse.from_domain(definition).model_dump(mode="json", by_alias=True),
        status_code=201,
    )
