"""Shared serializers for the Permissions Service API responses."""

from domain.models import PermissionSet


def serialize_permission_set(ps: PermissionSet) -> dict:
    """Serialize a PermissionSet to a JSON-safe response dict."""
    data: dict = {
        "permissionSetId": ps.permission_set_id,
        "tenantId": ps.tenant_id,
        "name": ps.name,
        "description": ps.description,
        "permissions": ps.permissions,
        # Per-action pipeline grants. camelCase at the wire
        # boundary like every other response key.
        "pipelineGrants": [
            {
                "actions": g.actions,
                "pipelineIds": g.pipeline_ids,
                "tags": g.tags,
            }
            for g in ps.pipeline_grants
        ],
        # Per-action metadata grants (Schema Service). camelCase at
        # the wire boundary; ``scopes`` is omitted when absent (None = all
        # scopes) so the wire shape round-trips through the request model.
        "metadataGrants": [
            {
                "actions": g.actions,
                "namespaces": g.namespaces,
                **({"scopes": g.scopes} if g.scopes is not None else {}),
            }
            for g in ps.metadata_grants
        ],
        # Machine-readable flag so bootstrap and provisioning
        # can identify the well-known, immutable-by-default system/platform sets
        # by their stable IDs. DERIVED from the ID, never a
        # stored column (avoids drift; retro A-4 — no camelCase business attrs).
        "isSystem": ps.is_system_set,
        "status": ps.status.value,
        "version": ps.version,
        "createdBy": ps.created_by,
        "updatedBy": ps.updated_by,
        "createdAt": ps.created_at,
        "updatedAt": ps.updated_at,
    }
    if ps.archived_at is not None:
        data["archivedAt"] = ps.archived_at
    if ps.scheduled_purge_at is not None:
        data["scheduledPurgeAt"] = ps.scheduled_purge_at
    return data
