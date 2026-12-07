"""OpenSearch FGAC role and role-mapping management.

Both upserts are convergent AND re-invocation-friendly: the live object is
read first and the PUT is skipped when the desired state is already present,
so re-running the custom resource never touches security configuration that
is already correct. When a write does happen the log line says whether it
was a create or an update, and for mappings which backend roles changed —
that log is the audit trail for "how was this role created".
"""

import json
import logging

from diffing import is_desired_subset

logger = logging.getLogger(__name__)


def _get_existing(client, path: str) -> dict | None:
    """GET a security-plugin object, returning None when it does not exist."""
    try:
        return client.transport.perform_request("GET", path)
    except Exception as exc:  # noqa: BLE001 — 404 surfaces as TransportError
        status = getattr(exc, "status_code", None)
        if status == 404:
            return None
        raise


def upsert_fgac_role(
    client,
    role_name: str,
    index_patterns: list[str],
    allowed_actions: list[str],
    cluster_permissions: list[str] | None = None,
    read_only_index_patterns: list[str] | None = None,
    content_index_patterns: list[str] | None = None,
    content_index_actions: list[str] | None = None,
) -> str:
    """Create or update an OpenSearch FGAC role (PUT is idempotent).

    Skips the write when the live role already carries the desired
    cluster/index permissions.

    Args:
        client: OpenSearch client.
        role_name: FGAC role name (the category name).
        index_patterns: Index patterns the role may act on.
        allowed_actions: Index-level action groups (e.g. ``read``, ``write``).
        cluster_permissions: Cluster-level action groups. Defaults to
            ``["cluster_composite_ops"]`` (the historical behavior). The
            platform console category passes ``cluster_monitor`` as well so
            health/stats endpoints (``_cluster/health``, ``_cat/indices``,
            ``_nodes/stats``) are permitted.
        read_only_index_patterns: Extra patterns granted READ-ONLY via a
            second ``index_permissions`` entry (``allowed_actions=["read"]``)
            — a sanctioned cross-domain projection read (e.g. entities →
            ``assets-*``) that never widens write access.
        content_index_patterns: Per-tenant content-index patterns the category
            writes, granted ``content_index_actions`` (read and write, never
            ``create_index``) in a third ``index_permissions`` entry.
        content_index_actions: The actions of that entry.

    Returns:
        ``"created"``, ``"updated"``, or ``"unchanged"``.
    """
    index_permissions = [
        {
            "index_patterns": index_patterns,
            "allowed_actions": allowed_actions,
        }
    ]
    if read_only_index_patterns:
        index_permissions.append(
            {
                "index_patterns": read_only_index_patterns,
                "allowed_actions": ["read"],
            }
        )
    if content_index_patterns:
        index_permissions.append(
            {
                "index_patterns": content_index_patterns,
                "allowed_actions": content_index_actions or ["read", "write"],
            }
        )
    body = {
        "cluster_permissions": cluster_permissions or ["cluster_composite_ops"],
        "index_permissions": index_permissions,
    }

    existing = _get_existing(client, f"/_plugins/_security/api/roles/{role_name}")
    live_role = (existing or {}).get(role_name)
    if live_role is not None and is_desired_subset(body, live_role):
        logger.info("FGAC role %s already configured — skipping write", role_name)
        return "unchanged"

    client.transport.perform_request(
        "PUT",
        f"/_plugins/_security/api/roles/{role_name}",
        body=json.dumps(body),
    )
    result = "updated" if live_role is not None else "created"
    logger.info(
        "FGAC role %s %s (index_patterns=%s, allowed_actions=%s, cluster_permissions=%s)",
        role_name,
        result,
        index_patterns,
        allowed_actions,
        body["cluster_permissions"],
    )
    return result


def upsert_role_mapping(client, role_name: str, backend_role_arns: list[str]) -> str:
    """Create or update an OpenSearch role mapping (PUT is idempotent).

    The PUT replaces ``backend_roles`` wholesale (that is the convergence
    guarantee), so the write is only skipped when the live set matches the
    desired set exactly — stale extras still trigger a rewrite.

    Returns:
        ``"created"``, ``"updated"``, or ``"unchanged"``.
    """
    existing = _get_existing(client, f"/_plugins/_security/api/rolesmapping/{role_name}")
    live_mapping = (existing or {}).get(role_name)
    live_backend_roles = (live_mapping or {}).get("backend_roles", [])
    if live_mapping is not None and sorted(live_backend_roles) == sorted(backend_role_arns):
        logger.info(
            "FGAC role mapping %s already maps %d backend role(s) — skipping write",
            role_name,
            len(backend_role_arns),
        )
        return "unchanged"

    body = {"backend_roles": backend_role_arns}
    client.transport.perform_request(
        "PUT",
        f"/_plugins/_security/api/rolesmapping/{role_name}",
        body=json.dumps(body),
    )
    result = "updated" if live_mapping is not None else "created"
    added = sorted(set(backend_role_arns) - set(live_backend_roles))
    removed = sorted(set(live_backend_roles) - set(backend_role_arns))
    logger.info(
        "FGAC role mapping %s %s: backend_roles=%s (added=%s, removed=%s)",
        role_name,
        result,
        backend_role_arns,
        added or "none",
        removed or "none",
    )
    return result
