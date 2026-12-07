"""POST /nodes/check-updates — Batch check for outdated nodes.

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_repo() factory so Lambda cold
starts complete before any first-use network call is made. This
matches the pattern in backend/src/pipelines/api/routes/*.py and
satisfies correctness property P3.
"""

from app import app, tracer
from aws_lambda_powertools import Logger
from domain.models import CheckUpdatesRequest, OutdatedNodeInfo
from infra.repositories import NodeRepository

from models import OutdatedNodeResponse
from shared_utilities import json_response, parse_request_body

logger = Logger(child=True)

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


def _parse_major(version: str) -> int | None:
    """Extract major version number from semver string 'MAJOR.MINOR.PATCH'."""
    if not version:
        return None
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return None


@app.post("/nodes/check-updates")
@tracer.capture_method
def check_updates():
    """Batch check which nodes have newer versions available."""
    body = parse_request_body(app, CheckUpdatesRequest)

    outdated: list[OutdatedNodeInfo] = []
    repo = _get_repo()

    for entry in body.nodes:
        node_id = entry.get("node_id", "")
        current_version = entry.get("version", "")

        if not node_id or not current_version:
            continue

        node = repo.get_node(node_id)
        if node is None:
            continue

        # Deprecation is reported even when the pipeline already holds the
        # latest version — existing instances keep working, but the canvas
        # renders a non-blocking notice with the upgrade path.
        is_deprecated = bool(node.deprecated)

        if node.latest_version != current_version or is_deprecated:
            current_major = _parse_major(current_version)
            latest_major = _parse_major(node.latest_version)
            has_breaking = (
                current_major is not None
                and latest_major is not None
                and current_major != latest_major
            )

            suggested_version: str | None = None
            if is_deprecated and node.latest_version != current_version:
                suggested_version = node.latest_version

            outdated.append(
                OutdatedNodeInfo(
                    node_id=node_id,
                    current_version=current_version,
                    latest_version=node.latest_version,
                    has_breaking_changes=has_breaking,
                    deprecated=is_deprecated,
                    deprecation_message=node.deprecation_message,
                    suggested_version=suggested_version,
                )
            )

    items = [
        OutdatedNodeResponse.from_domain(info).model_dump(mode="json", by_alias=True)
        for info in outdated
    ]
    return json_response(data={"items": items})
