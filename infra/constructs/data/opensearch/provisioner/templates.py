"""OpenSearch composable index template management."""

import json
import logging

from diffing import is_desired_subset

logger = logging.getLogger(__name__)


def template_body(template: dict) -> dict:
    """A template entry's composable-template body with its declared types intact.

    Bodies arrive as ``body_json`` (a JSON string) for the reason ``indices.index_body``
    gives: CloudFormation stringifies every scalar in ResourceProperties, which a
    ``knn_vector`` mapping's Integer-typed ``dimension`` and HNSW parameters cannot
    survive. The legacy ``body`` key is still honoured, because a CloudFormation
    rollback replays the previous property set to this code.
    """
    raw = template.get("body_json")
    if raw is not None:
        return json.loads(raw)
    return template.get("body") or {}


def create_or_update_index_template(client, template_name: str, template_body: dict) -> str:
    """Create or update a composable index template (idempotent PUT).

    Reads the live template first and skips the PUT when the desired body
    is already present, so re-invocations don't rewrite (and version-bump)
    templates that are already correct. The comparison is best-effort — a
    mismatch (or any read hiccup) simply falls through to the idempotent
    PUT, which is the pre-skip behavior.

    Returns:
        ``"created"``, ``"updated"``, or ``"unchanged"``.
    """
    live_template: dict | None = None
    try:
        existing = client.transport.perform_request("GET", f"/_index_template/{template_name}")
        entries = (existing or {}).get("index_templates", [])
        if entries:
            live_template = entries[0].get("index_template")
    except Exception as exc:  # noqa: BLE001 — 404 = does not exist; else fall through to PUT
        status = getattr(exc, "status_code", None)
        if status != 404:
            logger.warning(
                "Could not read index template %s for comparison (%s) — upserting",
                template_name,
                exc,
            )

    if live_template is not None and is_desired_subset(template_body, live_template):
        logger.info("Index template %s already up to date — skipping write", template_name)
        return "unchanged"

    client.transport.perform_request(
        "PUT",
        f"/_index_template/{template_name}",
        body=json.dumps(template_body),
    )
    result = "updated" if live_template is not None else "created"
    logger.info(
        "Index template %s %s (index_patterns=%s)",
        template_name,
        result,
        template_body.get("index_patterns"),
    )
    return result
