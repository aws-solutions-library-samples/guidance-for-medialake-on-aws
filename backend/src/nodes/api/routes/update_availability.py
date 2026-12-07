"""POST /nodes/update-availability — bulk node update-availability, shared shape.

The node-plane producer of the standard :class:`UpdateAvailability` answer.
Given a page of ``{nodeId, version}`` references, returns one
answer per reference in the same shape templates/schemas/prompts use, so a
single shared chip renders all of them.

Distinct from the older ``/nodes/check-updates`` (which returns the node-centric
``OutdatedNodeInfo`` list some callers still use): this route speaks the
cross-resource contract and is what the pipelines list and the canvas consume.
Both derive from the same catalog facts and the same domain function
(``compute_node_update_availability``), so they cannot disagree.

Every reference gets a row, keyed ``{nodeId}@{version}`` so the client zips
without positional bookkeeping. A reference whose node is unknown answers
``no_lineage`` — the calm "nothing to say" — rather than dropping the row, so a
page renders fully.

Module-level imports stay side-effect-free; the repository is built lazily in
``_get_repo`` (matches the check_updates pattern, correctness property P3).
"""

from app import app, tracer
from aws_lambda_powertools import Logger
from domain.models import CheckUpdatesRequest
from domain.update_availability import compute_node_update_availability
from infra.repositories import NodeRepository

from shared_utilities import json_response, parse_request_body
from shared_utilities.update_availability import UpdateAvailability

logger = Logger(child=True)

_repo: NodeRepository | None = None


def _get_repo() -> NodeRepository:
    """Per-container NodeRepository singleton (built on first use)."""
    global _repo
    if _repo is None:
        _repo = NodeRepository()
    return _repo


def _ref_key(node_id: str, version: str) -> str:
    """The client's lookup key for one node reference."""
    return f"{node_id}@{version}"


@app.post("/nodes/update-availability")
@tracer.capture_method
def node_update_availability():
    """Answer update-availability for up to a page of node references."""
    body = parse_request_body(app, CheckUpdatesRequest)
    repo = _get_repo()

    seen: dict[str, dict] = {}
    for entry in body.nodes:
        # Tolerant of both wire casings: the app's convention is camelCase
        # request bodies, but the shared CheckUpdatesRequest is an untyped dict
        # so nothing normalises the keys — read either rather than silently
        # skipping every node (the bug the older check-updates route still has).
        node_id = entry.get("nodeId") or entry.get("node_id") or ""
        current_version = entry.get("version", "")
        if not node_id or not current_version:
            continue
        key = _ref_key(node_id, current_version)
        if key in seen:
            continue

        node = repo.get_node(node_id)
        if node is None:
            # Unknown node: nothing to say. no_lineage keeps the page whole
            # instead of dropping a row the client is rendering.
            answer = UpdateAvailability.no_lineage()
        else:
            # Fetch the target version's migration transform (Story: assisted
            # migration) only when there is actually a newer version to move to —
            # a lookup per current node otherwise, for a field nothing would use.
            migration: dict | None = None
            if node.latest_version and node.latest_version != current_version:
                target = repo.get_version(node_id, node.latest_version)
                migration = target.migration_from if target else None
            answer = compute_node_update_availability(
                current_version=current_version,
                latest_version=node.latest_version,
                deprecated=bool(node.deprecated),
                deprecation_message=node.deprecation_message,
                migration=migration,
            )

        row = answer.model_dump(mode="json", by_alias=True, exclude_none=True)
        row["nodeId"] = node_id
        row["ref"] = key
        seen[key] = row

    return json_response(data={"items": list(seen.values())})
