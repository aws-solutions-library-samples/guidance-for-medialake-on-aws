"""Tenant user list — the DynamoDB membership read model (GSI1).

``GET /users`` used to page Cognito's pool-wide ``ListUsers`` and then drop other
tenants' users in Python. That made the contract meaningless: a full page could
arrive nearly empty, ``hasMore`` tracked Cognito's cursor rather than the
tenant's set, and ``q``/``status`` could not be server-side filters at all
because the filtering happened after the page had already been chosen.

These tests pin the replacement: ``GSI1PK=TENANT#{t}`` is queried directly, so
the page size and cursor describe the tenant's own users, and ``q``/``status``
filter attributes mirrored onto the indexed membership row.

The subtle one is :meth:`test_cursor_does_not_skip_when_the_filter_forces_an_overread`
— DynamoDB applies ``FilterExpression`` *after* reading, so filling a page can
require several queries, and the index's own ``LastEvaluatedKey`` then points
past rows that were read but not yet returned. Resuming from it silently loses
users.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _src not in sys.path:
    sys.path.insert(0, _src)

USERS_TABLE = "test-users-tenant-list"


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _member(
    table,
    user_id: str,
    tenant_id: str = "acme",
    *,
    email: str | None = None,
    given_name: str | None = None,
    family_name: str | None = None,
    enabled: bool = True,
    user_status: str = "CONFIRMED",
    hydrated: bool = True,
):
    """Write a membership row, optionally without the identity mirror.

    ``hydrated=False`` models a membership written before this read model existed
    (or by the bootstrap seed, which persists only membership + tenant pointer).
    """
    item: dict[str, Any] = {
        "PK": f"USER#{user_id}",
        "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
        "GSI1PK": f"TENANT#{tenant_id}",
        "GSI1SK": f"MEMBER#{user_id}",
        "entity_type": "TENANT_MEMBERSHIP",
        "user_id": user_id,
        "tenant_id": tenant_id,
        "role": "viewer",
        "joined_at": "2026-01-01T00:00:00Z",
    }
    if hydrated:
        mail = email or f"{user_id}@example.com"
        item |= {
            "email": mail,
            "given_name": given_name,
            "family_name": family_name,
            "enabled": enabled,
            "user_status": user_status,
            "search_text": " ".join(p for p in (given_name, family_name, mail) if p).lower(),
            "created_at": "2026-01-01T00:00:00Z",
            # Stamped, or every "hydrated" row would look like a stale mirror.
            "mirror_version": _mirror_version(),
        }
    table.put_item(Item=item)


def _mirror_version() -> int:
    from infra.repositories import MIRROR_VERSION

    return MIRROR_VERSION


def _max_filter_pages() -> int:
    from infra.repositories import _MAX_FILTER_QUERY_PAGES

    return _MAX_FILTER_QUERY_PAGES


def _repo(tenant_id: str = "acme"):
    from infra.repositories import UserRepository

    return UserRepository(table_name=USERS_TABLE, tenant_id=tenant_id)


def _ids(result: dict[str, Any]) -> list[str]:
    return [u["user_id"] for u in result["users"]]


def _row(table, user_id: str, tenant_id: str = "acme") -> dict[str, Any]:
    key = {"PK": f"USER#{user_id}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}"}
    return table.get_item(Key=key)["Item"]


def _assert_complete(item: dict[str, Any], *, enabled: bool) -> None:
    """The row carries every field the list filters on and returns."""
    for field in ("email", "given_name", "family_name", "user_status", "created_at"):
        assert item.get(field), field
    assert item["enabled"] is enabled
    assert item["mirror_version"] == _mirror_version()
    assert item["search_text"] == (
        f"{item['given_name']} {item['family_name']} {item['email']}".lower()
    )


class _WriteCognito:
    """A Cognito double for the write paths: one identity, every write recorded."""

    def __init__(self, *, enabled: bool = True, user_status: str = "CONFIRMED") -> None:
        self._enabled = enabled
        self._status = user_status
        self.calls: list[tuple[str, str]] = []

    def get_user(self, user_id: str) -> dict[str, Any]:
        return {
            "username": user_id,
            "email": f"{user_id}@example.com",
            "given_name": "Given",
            "family_name": "Family",
            "enabled": self._enabled,
            "user_status": self._status,
            "created_at": "2026-02-02T00:00:00+00:00",
        }

    def create_user(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("create", kwargs["email"]))
        return {
            "user_id": "u-new",
            "email": kwargs["email"],
            "user_status": "FORCE_CHANGE_PASSWORD",
        }

    def update_user_attributes(self, username: str, attrs: list[dict[str, str]]) -> None:
        self.calls.append(("update", username))

    def enable_user(self, username: str) -> None:
        self.calls.append(("enable", username))

    def disable_user(self, username: str) -> None:
        self.calls.append(("disable", username))

    def reset_user_password(self, username: str) -> None:
        self.calls.append(("reset", username))


def _service(monkeypatch, cognito: Any):
    import domain.services as services_module
    from domain.services import UsersService

    monkeypatch.setattr(services_module, "publish_event", lambda _event: None)
    return UsersService(repository=_repo(), cognito_client=cognito)


class TestTenantScope:
    @mock_aws
    def test_returns_only_the_callers_tenant(self):
        table = _create_table()
        _member(table, "u-a1", "acme")
        _member(table, "u-a2", "acme")
        _member(table, "u-other", "globex")

        assert sorted(_ids(_repo().list_tenant_users("acme"))) == ["u-a1", "u-a2"]

    @mock_aws
    def test_tenant_scope_is_a_key_condition_not_a_post_filter(self):
        """The whole point of the rewrite: page size reflects the tenant.

        Under the old Cognito implementation a tenant with 2 users inside a pool
        of 50 returned a 50-row page that had been whittled to 2, so a caller
        asking for 2 could not tell whether more existed.
        """
        table = _create_table()
        for i in range(20):
            _member(table, f"u-other-{i:02d}", "globex")
        _member(table, "u-mine", "acme")

        result = _repo().list_tenant_users("acme", limit=10)
        assert _ids(result) == ["u-mine"]
        # Nothing more in THIS tenant, so no cursor is offered.
        assert result["nextToken"] is None


class TestPageSizeAndCursor:
    @mock_aws
    def test_a_cursor_from_another_tenant_is_rejected(self):
        """A cursor is client input; it must not start the index read in another tenant."""
        table = _create_table()
        for i in range(3):
            _member(table, f"u-g-{i}", "globex")
        globex_cursor = _repo().list_tenant_users("globex", limit=1)["nextToken"]
        assert globex_cursor

        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            _repo().list_tenant_users("acme", limit=1, next_token=globex_cursor)

    @pytest.mark.parametrize(
        "payload",
        [
            ["not", "a", "dict"],
            {},
            {"GSI1PK": "TENANT#acme", "GSI1SK": "MEMBER#u", "PK": {"S": "x"}, "SK": "s"},
            {"GSI1PK": "TENANT#acme", "GSI1SK": "CONFIG", "PK": "p", "SK": "s"},
            {"GSI1PK": "TENANT#acme", "GSI1SK": "MEMBER#u", "Extra": "x"},
        ],
    )
    @mock_aws
    def test_malformed_cursors_are_rejected(self, payload):
        import base64
        import json

        _create_table()
        token = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            _repo().list_tenant_users("acme", limit=1, next_token=token)

    @mock_aws
    def test_fills_the_requested_page_and_offers_a_cursor(self):
        table = _create_table()
        for i in range(5):
            _member(table, f"u-{i:02d}")

        first = _repo().list_tenant_users("acme", limit=2)
        assert len(first["users"]) == 2
        assert first["nextToken"] is not None

    @mock_aws
    def test_cursor_walks_every_user_exactly_once(self):
        table = _create_table()
        for i in range(5):
            _member(table, f"u-{i:02d}")

        repo = _repo()
        seen: list[str] = []
        token: str | None = None
        for _ in range(10):  # generous bound; the walk should finish in 3
            page = repo.list_tenant_users("acme", limit=2, next_token=token)
            seen.extend(_ids(page))
            token = page["nextToken"]
            if not token:
                break

        assert token is None, "pagination did not terminate"
        assert seen == sorted(seen), "GSI1SK ordering not preserved across pages"
        assert len(seen) == len(set(seen)) == 5

    @mock_aws
    def test_cursor_does_not_skip_when_the_filter_forces_an_overread(self):
        """Filling a page can read past it; the cursor must not.

        With unhydrated rows interleaved, the query loop over-reads: it needs a
        second query to fill the page, and that query returns rows beyond the
        page boundary. The index's ``LastEvaluatedKey`` then points *past* those
        extra rows, so resuming from it drops them. The cursor is therefore built
        from the last row actually returned.
        """
        table = _create_table()
        # u-02/u-03 have no identity mirror, so they are filtered out and force
        # the loop to run twice to fill a page of 3.
        for i in range(1, 9):
            _member(table, f"u-{i:02d}", hydrated=i not in (2, 3))

        repo = _repo()
        first = repo.list_tenant_users("acme", limit=3)
        assert _ids(first) == ["u-01", "u-04", "u-05"]

        second = repo.list_tenant_users("acme", limit=3, next_token=first["nextToken"])
        # u-06 was read while filling page 1 but not returned — it must reappear
        # here rather than vanish.
        assert _ids(second) == ["u-06", "u-07", "u-08"]


class TestFiltering:
    @mock_aws
    def test_q_matches_email_case_insensitively(self):
        table = _create_table()
        _member(table, "u-1", email="Alice@Example.com")
        _member(table, "u-2", email="bob@example.com")

        assert _ids(_repo().list_tenant_users("acme", q="ALICE")) == ["u-1"]

    @mock_aws
    def test_q_matches_display_name(self):
        table = _create_table()
        _member(table, "u-1", given_name="Alice", family_name="Anderson")
        _member(table, "u-2", given_name="Bob", family_name="Brown")

        assert _ids(_repo().list_tenant_users("acme", q="anders")) == ["u-1"]

    @mock_aws
    def test_blank_q_is_not_a_filter(self):
        table = _create_table()
        _member(table, "u-1")
        _member(table, "u-2")

        assert len(_repo().list_tenant_users("acme", q="   ")["users"]) == 2

    @mock_aws
    def test_status_enabled_and_disabled(self):
        table = _create_table()
        _member(table, "u-on", enabled=True)
        _member(table, "u-off", enabled=False)

        repo = _repo()
        assert _ids(repo.list_tenant_users("acme", status="enabled")) == ["u-on"]
        assert _ids(repo.list_tenant_users("acme", status="disabled")) == ["u-off"]

    @mock_aws
    def test_status_pending_covers_both_pending_cognito_statuses(self):
        table = _create_table()
        _member(table, "u-invited", user_status="FORCE_CHANGE_PASSWORD")
        _member(table, "u-reset", user_status="RESET_REQUIRED")
        _member(table, "u-active", user_status="CONFIRMED")

        assert sorted(_ids(_repo().list_tenant_users("acme", status="pending"))) == [
            "u-invited",
            "u-reset",
        ]

    @mock_aws
    def test_unknown_status_applies_no_filter(self):
        table = _create_table()
        _member(table, "u-on", enabled=True)
        _member(table, "u-off", enabled=False)

        assert len(_repo().list_tenant_users("acme", status="ALL")["users"]) == 2

    @mock_aws
    def test_q_and_status_combine(self):
        table = _create_table()
        _member(table, "u-1", given_name="Alice", enabled=True)
        _member(table, "u-2", given_name="Alice", enabled=False)
        _member(table, "u-3", given_name="Bob", enabled=True)

        assert _ids(_repo().list_tenant_users("acme", q="alice", status="enabled")) == ["u-1"]

    @mock_aws
    def test_excludes_rows_with_no_identity_mirror(self):
        """Unhydrated/orphaned memberships stay out so page sizes stay honest.

        A membership whose Cognito identity is gone would otherwise render as a
        blank row; under the old implementation it never appeared at all, since
        Cognito was the source of existence.
        """
        table = _create_table()
        _member(table, "u-real")
        _member(table, "u-ghost", hydrated=False)

        assert _ids(_repo().list_tenant_users("acme")) == ["u-real"]


class TestReadModelWrites:
    @mock_aws
    def test_update_user_read_model_populates_search_and_status(self):
        table = _create_table()
        _member(table, "u-1", hydrated=False)

        assert _repo().update_user_read_model(
            user_id="u-1",
            tenant_id="acme",
            email="Alice@Example.com",
            given_name="Alice",
            family_name="Anderson",
            enabled=False,
            user_status="CONFIRMED",
            created_at="2026-02-02T00:00:00Z",
        )

        item = table.get_item(Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"})["Item"]
        assert item["email"] == "Alice@Example.com"
        assert item["enabled"] is False
        assert item["user_status"] == "CONFIRMED"
        # Lowercased so `contains()` (case-sensitive) can serve `q`.
        assert item["search_text"] == "alice anderson alice@example.com"

    @mock_aws
    def test_update_user_read_model_will_not_fabricate_a_membership(self):
        """A mirror write must never create membership where none exists.

        ``update_item`` upserts by default, so without the condition this would
        invent a tenant membership — a tenant-isolation hole reachable from a
        hydration pass over stale data.
        """
        _create_table()

        assert (
            _repo().update_user_read_model(
                user_id="u-nobody",
                tenant_id="acme",
                email="nobody@example.com",
                given_name=None,
                family_name=None,
                enabled=True,
                user_status="CONFIRMED",
            )
            is False
        )
        assert _repo().list_tenant_users("acme")["users"] == []

    @mock_aws
    def test_set_member_enabled_writes_through(self):
        table = _create_table()
        _member(table, "u-1", enabled=True)

        _repo().set_member_enabled("u-1", "acme", enabled=False)

        # The list (and its status filter) must see the new value immediately.
        assert _ids(_repo().list_tenant_users("acme", status="disabled")) == ["u-1"]

    @mock_aws
    def test_name_edit_on_an_unmirrored_membership_writes_the_whole_mirror(self, monkeypatch):
        """A rename leaves a row the list shows without the read-repair.

        The tenants members API adds a membership with no mirror. The rename
        used to write only the names, so the row still had no ``email`` and the
        list hid it until its read-repair ran. That repair writes the base table
        and then queries GSI1 in the same request, and GSI1 is eventually
        consistent, so a list right after the repair can come back empty. Query the index directly, with no repair,
        as a lagging GSI would leave it.
        """
        import domain.services as services_module
        from domain.services import UsersService

        monkeypatch.setattr(services_module, "publish_event", lambda _event: None)
        table = _create_table()
        _member(table, "u-1", hydrated=False)

        class _Cognito:
            def get_user(self, user_id: str) -> dict[str, Any]:
                return {
                    "username": user_id,
                    "email": "edit@example.com",
                    "given_name": "Before",
                    "family_name": "Edit",
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "created_at": "2026-02-02T00:00:00Z",
                }

            def update_user_attributes(self, username: str, attrs: list[dict[str, str]]) -> None:
                pass

        UsersService(repository=_repo(), cognito_client=_Cognito()).update_user(
            "u-1", "acme", given_name="After", family_name="Edited"
        )

        listed = _repo().list_tenant_users("acme", q="edit@example.com")["users"]
        assert [(u["user_id"], u["given_name"], u["family_name"]) for u in listed] == [
            ("u-1", "After", "Edited")
        ]
        item = table.get_item(Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"})["Item"]
        assert item["mirror_version"] == _mirror_version()
        assert item["search_text"] == "after edited edit@example.com"

    # Every write below is followed by a direct index query with no read-repair:
    # that is what a lagging GSI1 leaves the list with, so the row the write
    # stored must already be complete.

    @mock_aws
    def test_disable_on_an_unmirrored_membership_writes_the_whole_mirror(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", hydrated=False)

        _service(monkeypatch, _WriteCognito()).disable_user("u-1", "acme")

        _assert_complete(_row(table, "u-1"), enabled=False)
        assert _ids(_repo().list_tenant_users("acme", status="disabled")) == ["u-1"]

    @mock_aws
    def test_enable_on_an_unmirrored_membership_writes_the_whole_mirror(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", hydrated=False)

        _service(monkeypatch, _WriteCognito(enabled=False)).enable_user("u-1", "acme")

        _assert_complete(_row(table, "u-1"), enabled=True)
        assert _ids(_repo().list_tenant_users("acme", status="enabled")) == ["u-1"]

    @mock_aws
    def test_bulk_disable_on_unmirrored_memberships_writes_whole_mirrors(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", hydrated=False)
        _member(table, "u-2", hydrated=False)

        result = _service(monkeypatch, _WriteCognito()).batch_disable(["u-1", "u-2"], "acme")

        assert result["successful"] == 2
        for uid in ("u-1", "u-2"):
            _assert_complete(_row(table, uid), enabled=False)
        assert sorted(_ids(_repo().list_tenant_users("acme", status="disabled"))) == [
            "u-1",
            "u-2",
        ]

    @mock_aws
    def test_reset_on_an_unmirrored_membership_writes_the_whole_mirror(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", hydrated=False)
        cognito = _WriteCognito()

        _service(monkeypatch, cognito).reset_password("u-1", "acme")

        item = _row(table, "u-1")
        _assert_complete(item, enabled=True)
        assert item["user_status"] == "RESET_REQUIRED"
        listed = _repo().list_tenant_users("acme", status="pending")["users"]
        assert [(u["user_id"], u["user_status"]) for u in listed] == [("u-1", "RESET_REQUIRED")]

    @mock_aws
    def test_create_user_row_is_complete_without_a_repair(self, monkeypatch):
        table = _create_table()

        _service(monkeypatch, _WriteCognito()).create_user(
            email="New@Example.com",
            tenant_id="acme",
            admin_user_id="admin-1",
            given_name="New",
            family_name="User",
        )

        item = _row(table, "u-new")
        _assert_complete(item, enabled=True)
        assert item["user_status"] == "FORCE_CHANGE_PASSWORD"
        # Pending: no stamp, so the first list after sign-in still re-reads it.
        assert "identity_synced_at" not in item
        assert _ids(_repo().list_tenant_users("acme", status="pending")) == ["u-new"]

    @mock_aws
    def test_rename_does_not_resurrect_enabled_after_a_concurrent_disable(self, monkeypatch):
        """The rename read ``enabled=True`` before a disable landed; the row's value wins."""
        table = _create_table()
        _member(table, "u-1", enabled=False)

        _service(monkeypatch, _WriteCognito(enabled=True)).update_user(
            "u-1", "acme", given_name="After", family_name="Edited"
        )

        item = _row(table, "u-1")
        assert item["enabled"] is False
        assert (item["given_name"], item["family_name"]) == ("After", "Edited")
        assert _ids(_repo().list_tenant_users("acme", status="disabled")) == ["u-1"]
        assert _ids(_repo().list_tenant_users("acme", status="enabled")) == []

    @mock_aws
    def test_rename_does_not_overwrite_a_concurrent_reset_status(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", user_status="RESET_REQUIRED")

        _service(monkeypatch, _WriteCognito(user_status="CONFIRMED")).update_user(
            "u-1", "acme", given_name="After"
        )

        assert _row(table, "u-1")["user_status"] == "RESET_REQUIRED"

    @mock_aws
    def test_read_repair_does_not_resurrect_enabled(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", enabled=False)
        table.update_item(
            Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"},
            UpdateExpression="REMOVE mirror_version",
        )

        repaired = _service(monkeypatch, _WriteCognito(enabled=True))._refresh_tenant_read_model(
            "acme"
        )

        assert repaired == 1
        item = _row(table, "u-1")
        assert item["enabled"] is False
        assert item["mirror_version"] == _mirror_version()

    @mock_aws
    def test_read_repair_still_flips_pending_to_confirmed(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", user_status="FORCE_CHANGE_PASSWORD")

        _service(monkeypatch, _WriteCognito(user_status="CONFIRMED"))._refresh_tenant_read_model(
            "acme"
        )

        assert _row(table, "u-1")["user_status"] == "CONFIRMED"

    @mock_aws
    def test_toggle_overwrites_enabled(self, monkeypatch):
        table = _create_table()
        _member(table, "u-1", enabled=True)
        service = _service(monkeypatch, _WriteCognito())

        service.disable_user("u-1", "acme")
        assert _row(table, "u-1")["enabled"] is False
        service.enable_user("u-1", "acme")
        assert _row(table, "u-1")["enabled"] is True

    @mock_aws
    def test_refresh_scan_finds_rows_with_no_mirror(self):
        table = _create_table()
        _member(table, "u-ok")
        _member(table, "u-none", hydrated=False)
        _member(table, "u-other-tenant", "globex", hydrated=False)

        assert _repo().list_members_needing_mirror_refresh("acme", limit=50) == ["u-none"]

    @mock_aws
    def test_refresh_scan_finds_rows_stamped_with_an_older_version(self):
        """A mirror written under a previous MIRROR_VERSION must be rewritten.

        This is how a value already on disk gets corrected — the alternative was a
        normaliser on the read path running for every row of every request.
        """
        table = _create_table()
        _member(table, "u-current")
        _member(table, "u-old")
        # Simulate a row written before the current mirror shape.
        table.update_item(
            Key={"PK": "USER#u-old", "SK": "MEMBERSHIP#TENANT#acme"},
            UpdateExpression="SET mirror_version = :v",
            ExpressionAttributeValues={":v": _mirror_version() - 1},
        )

        assert _repo().list_members_needing_mirror_refresh("acme", limit=50) == ["u-old"]

    @mock_aws
    def test_refresh_scan_finds_rows_with_no_version_attribute_at_all(self):
        """DynamoDB evaluates a comparison against a missing attribute as false.

        So `mirror_version <> :v` alone would silently skip every row written
        before the attribute existed — which is all of them.
        """
        table = _create_table()
        _member(table, "u-legacy")
        table.update_item(
            Key={"PK": "USER#u-legacy", "SK": "MEMBERSHIP#TENANT#acme"},
            UpdateExpression="REMOVE mirror_version",
        )

        assert _repo().list_members_needing_mirror_refresh("acme", limit=50) == ["u-legacy"]

    @mock_aws
    def test_refresh_scan_finds_a_fully_hydrated_but_still_pending_row(self):
        """A pending status can still change in Cognito, so its mirror is never done.

        An invited user's row is fully hydrated (email + current mirror_version) yet
        carries user_status=FORCE_CHANGE_PASSWORD. When they accept the invite and
        first sign in, Cognito flips to CONFIRMED but nothing writes that back — so
        without flagging pending rows the user shows "Pending" forever. Both pending
        statuses qualify.
        """
        table = _create_table()
        _member(table, "u-confirmed", user_status="CONFIRMED")
        _member(table, "u-invited", user_status="FORCE_CHANGE_PASSWORD")
        _member(table, "u-reset", user_status="RESET_REQUIRED")

        assert sorted(_repo().list_members_needing_mirror_refresh("acme", limit=50)) == [
            "u-invited",
            "u-reset",
        ]

    @mock_aws
    def test_a_recently_synced_pending_row_is_not_reread_on_every_list(self):
        """Each pending user cost one AdminGetUser per page view; now at most once per window."""
        from datetime import UTC, datetime, timedelta

        from infra.repositories import PENDING_RESYNC_SECONDS

        table = _create_table()
        _member(table, "u-fresh", user_status="FORCE_CHANGE_PASSWORD")
        _member(table, "u-old", user_status="FORCE_CHANGE_PASSWORD")
        now = datetime.now(UTC)
        for uid, synced in (
            ("u-fresh", now),
            ("u-old", now - timedelta(seconds=PENDING_RESYNC_SECONDS + 60)),
        ):
            table.update_item(
                Key={"PK": f"USER#{uid}", "SK": "MEMBERSHIP#TENANT#acme"},
                UpdateExpression="SET identity_synced_at = :t",
                ExpressionAttributeValues={":t": synced.isoformat()},
            )

        assert _repo().list_members_needing_mirror_refresh("acme", limit=50) == ["u-old"]

    @mock_aws
    def test_refresh_scan_leaves_a_confirmed_hydrated_row_alone(self):
        """A converged, non-pending row must NOT be re-read on every list request."""
        table = _create_table()
        _member(table, "u-confirmed", user_status="CONFIRMED")

        assert _repo().list_members_needing_mirror_refresh("acme", limit=50) == []

    @mock_aws
    def test_refresh_candidates_respect_the_cap(self):
        table = _create_table()
        for i in range(5):
            _member(table, f"u-{i:02d}", hydrated=False)

        assert len(_repo().list_members_needing_mirror_refresh("acme", limit=2)) == 2

    @mock_aws
    def test_refresh_scan_bounds_each_query_in_a_converged_tenant(self):
        """The scan must not walk the whole tenant partition when nothing is stale.

        DynamoDB applies FilterExpression AFTER reading a page, and this filter
        matches nothing in a healthy tenant — so an unbounded loop read every
        member of every tenant on every list request, which is exactly the case
        with no repair work to do. Each Query carries a `Limit` and the loop is
        page-capped, mirroring `list_tenant_users`.
        """
        table = _create_table()
        for i in range(25):
            _member(table, f"u-{i:02d}")  # all hydrated => filter matches none

        calls: list[dict] = []
        real_query = table.query

        def recording_query(**kwargs):
            calls.append(kwargs)
            return real_query(**kwargs)

        repo = _repo()
        repo._table = type("T", (), {"query": staticmethod(recording_query)})()

        assert repo.list_members_needing_mirror_refresh("acme", limit=10) == []
        assert calls, "expected at least one Query"
        # Every Query is bounded rather than reading a full 1MB page.
        assert all(c.get("Limit") == 10 for c in calls), [c.get("Limit") for c in calls]
        # And the loop cannot page forever looking for matches that do not exist.
        assert len(calls) <= _max_filter_pages()
