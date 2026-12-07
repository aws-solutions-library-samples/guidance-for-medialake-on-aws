"""GET /nodes/{nodeId}/versions — List all versions of a node.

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


@app.get("/nodes/<node_id>/versions")
@tracer.capture_method
def list_node_versions(node_id: str):
    """List all versions for a node, sorted newest first."""
    repo = _get_repo()
    node = repo.get_node(node_id)
    if node is None:
        return error_response(
            status_code=404,
            code="NODE_001_NOT_FOUND",
            message=f"Node '{node_id}' not found",
        )

    versions = repo.list_versions(node_id)

    # The definition is passed so a node-level deprecation (admin PATCH) shows on
    # every version here exactly as it does on GET /nodes/{id}/versions/{v} —
    # range resolution reads this list and must see the same truthful bit.
    serialized = [
        NodeVersionResponse.from_domain(v, node).model_dump(mode="json", by_alias=True)
        for v in versions
    ]

    # `defaultValues` / `configSchema` are keyed by manifest field names —
    # opaque payloads that must round-trip verbatim (see get_node_version).
    return json_response(
        data={"items": serialized},
        preserve_keys=_PRESERVE_KEYS,
    )
