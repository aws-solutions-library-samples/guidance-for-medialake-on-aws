"""Me domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class SettingsUpdated:
    """Published when user settings are changed."""

    user_id: str = ""
    tenant_id: str = ""
    namespaces: list[str] = field(default_factory=list)
    source: str = field(default="media-lake.me", init=False)
    detail_type: str = field(default="SettingsUpdated", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "user_settings",
        "resource_id": "user_id",
        "actor_id": "user_id",
    }


@dataclass
class FavoriteAdded:
    """Published when a user adds a favorite."""

    user_id: str = ""
    tenant_id: str = ""
    item_id: str = ""
    item_type: str = ""
    source: str = field(default="media-lake.me", init=False)
    detail_type: str = field(default="FavoriteAdded", init=False)

    activity: ClassVar[dict] = {
        "action": "added",
        "resource_type": "favorite",
        "resource_id": "item_id",
        "actor_id": "user_id",
    }


@dataclass
class FavoriteRemoved:
    """Published when a user removes a favorite."""

    user_id: str = ""
    tenant_id: str = ""
    item_id: str = ""
    item_type: str = ""
    source: str = field(default="media-lake.me", init=False)
    detail_type: str = field(default="FavoriteRemoved", init=False)

    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "favorite",
        "resource_id": "item_id",
        "actor_id": "user_id",
    }


@dataclass
class RecentAssetsCleared:
    """Published when a user clears their recent-assets view history."""

    user_id: str = ""
    tenant_id: str = ""
    removed_count: int = 0
    source: str = field(default="media-lake.me", init=False)
    detail_type: str = field(default="RecentAssetsCleared", init=False)

    activity: ClassVar[dict] = {
        "action": "cleared",
        "resource_type": "recent_assets",
        "resource_id": "user_id",
        "actor_id": "user_id",
    }


@dataclass
class TenantDataErased:
    """Erasure ack for the tenant cascade delete: the Me service erased a deleted
    tenant's per-user preferences (favorites, recents, searches, settings)."""

    tenant_id: str = ""
    domain: str = "me"
    records_deleted: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.me", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
