"""Unit tests for the global (cross-tenant) user listing.

``UsersService.list_all_users`` returns the global identity view (every tenant's
users, with each user's home tenant surfaced), whereas ``list_users`` is
tenant-scoped. The route/handler gate (``platform.users:*`` +
``_require_platform_users`` + the platform carve-out) is covered by the
route-matcher tests; this exercises the domain behaviour: the global list does
NOT filter by tenant and surfaces ``tenantId`` for each user.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# The users domain uses bare imports (bundled Lambda); add its src root.
_USERS_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

from domain.services import UsersService  # noqa: E402


class _FakeCognito:
    """A minimal cognito client stub returning a fixed multi-tenant user set."""

    def __init__(self, users: list[dict[str, Any]]) -> None:
        self._users = users

    def list_users(
        self, limit: int = 60, pagination_token: str | None = None, email_prefix: str | None = None
    ):
        users = self._users
        if email_prefix:
            users = [u for u in users if u["email"].startswith(email_prefix)]
        return users, None

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        return next((u for u in self._users if u["user_id"] == user_id), None)


class _FakeRepo:
    """Membership read model stub for the tenant-scoped list.

    ``list_users`` reads DynamoDB (``GSI1PK=TENANT#{t}``) rather than filtering a
    pool-wide Cognito page, so the tenant-scoped half of the global/scoped
    contrast needs a repository, not just a Cognito stub. Serves the same fixture
    set, keyed by tenant, in the row shape the real GSI1 query returns.
    """

    def __init__(self, users: list[dict[str, Any]]) -> None:
        self._users = users

    def list_members_needing_mirror_refresh(self, tenant_id: str, limit: int) -> list[str]:
        return []

    def list_tenant_users(
        self,
        tenant_id: str,
        limit: int = 50,
        next_token: str | None = None,
        q: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        rows = [
            {
                "user_id": u["user_id"],
                "email": u["email"],
                "given_name": u.get("given_name"),
                "family_name": u.get("family_name"),
                "enabled": u["enabled"],
                "user_status": u["user_status"],
                "created_at": u["created_at"],
            }
            for u in self._users
            if u.get("tenant_id", "default") == tenant_id
        ]
        return {"users": rows[:limit], "nextToken": None}


def _user(uid: str, tenant: str) -> dict[str, Any]:
    return {
        "user_id": uid,
        "email": f"{uid}@example.com",
        "given_name": "Given",
        "family_name": "Family",
        "user_status": "CONFIRMED",
        "enabled": True,
        "created_at": "2026-07-10T00:00:00Z",
        "tenant_id": tenant,
    }


_MULTI_TENANT_USERS = [
    _user("u-a", "tenant-a"),
    _user("u-b", "tenant-b"),
    _user("u-default", "default"),
]


def _service(users: list[dict[str, Any]]) -> UsersService:
    # list_all_users reads Cognito; list_users reads the DynamoDB read model.
    return UsersService(repository=_FakeRepo(users), cognito_client=_FakeCognito(users))


class TestListAllUsersGlobal:
    def test_returns_users_from_every_tenant(self):
        result = _service(_MULTI_TENANT_USERS).list_all_users()
        tenants = {u["tenantId"] for u in result["users"]}
        assert tenants == {"tenant-a", "tenant-b", "default"}
        assert len(result["users"]) == 3

    def test_surfaces_home_tenant_per_user(self):
        result = _service(_MULTI_TENANT_USERS).list_all_users()
        by_id = {u["userId"]: u for u in result["users"]}
        assert by_id["u-a"]["tenantId"] == "tenant-a"
        assert by_id["u-b"]["tenantId"] == "tenant-b"

    def test_does_not_tenant_filter_unlike_scoped_list(self):
        # list_users (tenant-scoped, DynamoDB membership index) returns only the
        # caller's tenant; the global Cognito variant must return strictly more
        # (or equal) — never fewer.
        svc = _service(_MULTI_TENANT_USERS)
        scoped = svc.list_users("tenant-a")["users"]
        glob = svc.list_all_users()["users"]
        assert len(scoped) == 1
        assert len(glob) == 3
        assert len(glob) >= len(scoped)

    def test_missing_home_tenant_is_not_fabricated_as_default(self):
        users = [
            {
                "user_id": "u-x",
                "email": "x@example.com",
                "user_status": "CONFIRMED",
                "enabled": True,
                "created_at": "2026-07-10T00:00:00Z",
                # no tenant_id → reported as unknown, never as "default"
            }
        ]
        result = _service(users).list_all_users()
        assert result["users"][0]["tenantId"] is None


class TestGlobalSearch:
    def test_email_prefix_narrows_the_global_list(self):
        result = _service(_MULTI_TENANT_USERS).list_all_users(email_prefix="u-a@")
        assert [u["userId"] for u in result["users"]] == ["u-a"]
