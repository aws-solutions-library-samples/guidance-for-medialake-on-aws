"""Test doubles shared by the users service tests."""

from __future__ import annotations

from typing import Any


class MembershipRepo:
    """In-memory stand-in for the membership reads/writes UsersService makes.

    ``memberships`` maps a user id to the tenants they belong to. Every call is
    recorded so tests can assert which writes happened (and which did not).
    """

    def __init__(self, memberships: dict[str, list[str]] | None = None) -> None:
        self.memberships: dict[str, list[str]] = {
            k: list(v) for k, v in (memberships or {}).items()
        }
        self.enabled_writes: list[tuple[str, str, bool]] = []
        self.mirror_writes: list[tuple[str, str, dict[str, Any]]] = []
        self.read_model_writes: list[dict[str, Any]] = []
        self.cascaded: list[tuple[str, str]] = []
        self.tenant_local_deletes: list[tuple[str, str]] = []

    # -- reads -----------------------------------------------------------
    def get_tenant_membership(self, user_id: str, tenant_id: str) -> dict[str, Any] | None:
        if tenant_id in self.memberships.get(user_id, []):
            return {"user_id": user_id, "tenant_id": tenant_id, "role": "viewer"}
        return None

    def list_membership_tenant_ids(self, user_id: str) -> list[str]:
        return list(self.memberships.get(user_id, []))

    # -- writes ----------------------------------------------------------
    def set_member_enabled(self, user_id: str, tenant_id: str, enabled: bool) -> None:
        self.enabled_writes.append((user_id, tenant_id, enabled))

    def update_member_mirror(self, user_id: str, tenant_id: str, fields: dict[str, Any]) -> bool:
        self.mirror_writes.append((user_id, tenant_id, dict(fields)))
        return True

    def update_user_read_model(self, user_id: str, tenant_id: str, **kwargs: Any) -> bool:
        self.read_model_writes.append({"user_id": user_id, "tenant_id": tenant_id, **kwargs})
        # A write that owns ``enabled`` (not kept) is an enable/disable write.
        if "enabled" not in kwargs.get("keep_existing", frozenset({"enabled"})):
            self.enabled_writes.append((user_id, tenant_id, kwargs["enabled"]))
        return True

    def cascade_delete_user(self, tenant_id: str, user_id: str) -> int:
        self.cascaded.append((tenant_id, user_id))
        self.memberships.pop(user_id, None)
        return 3

    def delete_tenant_member_rows(self, tenant_id: str, user_id: str) -> int:
        self.tenant_local_deletes.append((tenant_id, user_id))
        tenants = self.memberships.get(user_id, [])
        if tenant_id in tenants:
            tenants.remove(tenant_id)
        return 2
