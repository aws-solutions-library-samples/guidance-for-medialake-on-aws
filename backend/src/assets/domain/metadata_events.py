"""Contract-shaped events for a user (or API-key) metadata write on the asset-whole plane.

Every user metadata write announces itself the way a pipeline write does
(``contracts/events/asset-metadata-updated`` and ``metadata-alias-updated``), so the
consumers that match on ``namespace``/``grain``/``alias`` (pipeline metadata
triggers, the lineage projector, entity read-plane rules, smart collections) see a
human edit exactly as they see a pipeline's. The old shape (``updated_fields``, no
namespace, no scope) was invisible to all of them.
"""

from __future__ import annotations

from domain.events import KEEP_NULL, make_metadata_event


def contract_compliance(status: object) -> str:
    """The contract's compliance vocabulary (``compliant | non_compliant | unknown``).

    The asset record says ``unvalidated`` for metadata no pinned schema checked; the
    event contract calls that ``unknown``.
    """
    return status if status in ("compliant", "non_compliant") else "unknown"


def _principal_type(principal_type: object) -> str:
    return principal_type if isinstance(principal_type, str) and principal_type else "user"


def user_write_events(
    *,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    principal_type: object,
    compliance_status: str,
    results: list[dict],
    at: str,
) -> list:
    """Events for each namespace a user patch wrote.

    ``AssetMetadataUpdated`` for every namespace that reached production (a
    candidate-held version is not announced: search projects production only), and a
    ``MetadataAliasUpdated`` (``promoted``, with ``from_version``) when the write
    moved a versioned namespace's production alias.
    """
    actor_type = _principal_type(principal_type)
    events = []
    for entry in results:
        namespace = entry.get("namespace")
        if entry.get("state") != "production" or entry.get("superseded") or not namespace:
            continue
        versioned = entry.get("versioned", True)
        version = entry.get("version")
        written = {
            "tenant_id": tenant_id,
            "scope": "asset",
            "grain": "whole",
            "resource_id": asset_id,
            "asset_id": asset_id,
            "namespace": namespace,
            "compliance_status": contract_compliance(compliance_status),
            "created_by": user_id,
            "created_by_type": actor_type,
            "at": at,
        }
        if versioned:
            written.update({"meta_version": int(version), "alias": "production"})
        else:
            written["versioned"] = False
        events.append(make_metadata_event("written", written))
        if versioned and version is not None:
            from_version = entry.get("from_version")
            events.append(
                make_metadata_event(
                    "alias_moved",
                    {
                        "tenant_id": tenant_id,
                        "scope": "asset",
                        "grain": "whole",
                        "resource_id": asset_id,
                        "asset_id": asset_id,
                        "namespace": namespace,
                        "alias": "production",
                        "action": "promoted",
                        "from_version": (
                            int(from_version) if from_version is not None else KEEP_NULL
                        ),
                        "to_version": int(version),
                        "actor": {"type": "human", "id": user_id, "principal_type": actor_type},
                        "at": at,
                    },
                )
            )
    return events
