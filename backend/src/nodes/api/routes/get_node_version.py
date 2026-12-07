"""GET /nodes/{nodeId}/versions/{version} — Get a specific node version.

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_repo() factory so Lambda cold
starts complete before any first-use network call is made. This
matches the pattern in backend/src/pipelines/api/routes/*.py and
satisfies correctness property P3.
"""

from app import app, tracer
from infra.repositories import NodeRepository

from models import NodeVersionResponse
from shared_utilities import error_response, json_response

#: Opaque values a case conversion must not touch: schemas, defaults, and translation
#: maps whose keys are manifest text paths holding parameter names.
_PRESERVE_KEYS = frozenset(
    {"configSchema", "valueSchema", "default", "translations", "readmeTranslations"}
)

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


@app.get("/nodes/<node_id>/versions/<version>")
@tracer.capture_method
def get_node_version(node_id: str, version: str):
    """Fetch the full NodeVersion record for a specific version."""
    repo = _get_repo()
    node = repo.get_node(node_id)
    if node is None:
        return error_response(
            status_code=404,
            code="NODE_001_NOT_FOUND",
            message=f"Node '{node_id}' not found",
        )

    node_version = repo.get_version(node_id, version)
    if node_version is None:
        return error_response(
            status_code=404,
            code="NODE_002_VERSION_NOT_FOUND",
            message=f"Version '{version}' not found for node '{node_id}'",
        )

    # `defaultValues` is keyed by manifest field names and `configSchema`
    # property keys mirror them — both are opaque and must round-trip
    # verbatim so the canvas can hydrate saved/default values.
    return json_response(
        data=NodeVersionResponse.from_domain(node_version, definition=node).model_dump(
            mode="json", by_alias=True
        ),
        preserve_keys=_PRESERVE_KEYS,
    )
