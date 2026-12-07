"""POST /nodes/{nodeId}/validate — Validate a node configuration.

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_repo() factory so Lambda cold
starts complete before any first-use network call is made. This
matches the pattern in backend/src/pipelines/api/routes/*.py and
satisfies correctness property P3.
"""

from app import app, tracer
from domain.models import ValidateNodeConfigRequest
from domain.validation import validate_config_against_schema, validate_config_partial
from infra.repositories import NodeRepository

from models import ValidationResultResponse
from shared_utilities import error_response, json_response, parse_request_body

_repo: NodeRepository | None = None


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


@app.post("/nodes/<node_id>/validate")
@tracer.capture_method
def validate_node_config(node_id: str):
    """Validate a node configuration against its version's JSON Schema."""
    body = parse_request_body(app, ValidateNodeConfigRequest)

    repo = _get_repo()
    node = repo.get_node(node_id)
    if node is None:
        return error_response(
            status_code=404,
            code="NODE_001_NOT_FOUND",
            message=f"Node '{node_id}' not found",
        )

    version = repo.get_version(node_id, body.version)
    if version is None:
        return error_response(
            status_code=404,
            code="NODE_002_VERSION_NOT_FOUND",
            message=f"Version '{body.version}' not found for node '{node_id}'",
        )

    if body.partial:
        result = validate_config_partial(body.configuration, version.config_schema)
    else:
        result = validate_config_against_schema(body.configuration, version.config_schema)

    return json_response(
        data=ValidationResultResponse.from_domain(result).model_dump(mode="json", by_alias=True),
    )
