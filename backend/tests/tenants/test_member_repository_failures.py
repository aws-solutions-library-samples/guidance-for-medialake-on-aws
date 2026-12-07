"""MemberRepository fails loudly instead of reporting an empty tenant.

Each method here used to catch every exception and return an "empty" value:
``list_members`` returned ``[]``, ``get_member`` returned ``None``, and both
counts returned ``0``. Callers treat those values as facts. ``None`` allows an
add or answers 404, ``0`` admins blocks role edits, and an empty list is what
the member-management page renders. A throttle or a malformed row is not a fact
about the tenant, so these tests pin that it propagates.

The counts also paginate. With a ``FilterExpression``, DynamoDB counts only the
items read in each 1 MB page, so one call undercounts a large tenant.
"""

from __future__ import annotations

import base64
import json
import os
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from tests.tenants.test_api_routes import _create_users_table, _member_repo


def _throttle(*_args, **_kwargs):
    raise ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow down"}},
        "Query",
    )


def _cursor(key: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode()


@pytest.fixture
def repo():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        _create_users_table()
        yield _member_repo()


class TestReadsPropagate:
    def test_list_members_raises_on_throttle(self, repo):
        with patch.object(repo._table, "query", side_effect=_throttle), pytest.raises(ClientError):
            repo.list_members("t-acme")

    def test_get_member_raises_on_throttle(self, repo):
        with (
            patch.object(repo._table, "get_item", side_effect=_throttle),
            pytest.raises(ClientError),
        ):
            repo.get_member("t-acme", "user-001")

    def test_get_member_is_none_only_when_absent(self, repo):
        repo.add_member("t-acme", "user-001", role="viewer")
        assert repo.get_member("t-acme", "user-001") is not None
        assert repo.get_member("t-acme", "user-404") is None

    @pytest.mark.parametrize("method", ["count_admins", "count_members"])
    def test_counts_raise_on_throttle(self, repo, method):
        with patch.object(repo._table, "query", side_effect=_throttle), pytest.raises(ClientError):
            getattr(repo, method)("t-acme")


class TestCountsPaginate:
    @pytest.mark.parametrize(
        ("method", "expected"),
        [("count_admins", 2), ("count_members", 5)],
    )
    def test_counts_sum_every_page(self, repo, method, expected):
        pages = [
            {"Count": 1 if method == "count_admins" else 3, "LastEvaluatedKey": {"k": "1"}},
            {"Count": 1 if method == "count_admins" else 2},
        ]
        calls = []

        def paged(**kwargs):
            calls.append(kwargs.get("ExclusiveStartKey"))
            return pages[len(calls) - 1]

        with patch.object(repo._table, "query", side_effect=paged):
            assert getattr(repo, method)("t-acme") == expected
        assert calls == [None, {"k": "1"}]

    def test_count_admins_counts_only_admins(self, repo):
        repo.add_member("t-acme", "a-1", role="admin")
        repo.add_member("t-acme", "a-2", role="admin")
        repo.add_member("t-acme", "v-1", role="viewer")
        repo.add_member("t-other", "a-3", role="admin")
        assert repo.count_admins("t-acme") == 2
        assert repo.count_members("t-acme") == 3


class TestMemberCursor:
    def test_round_trips_its_own_cursor(self, repo):
        for i in range(3):
            repo.add_member("t-acme", f"user-{i}", role="viewer")
        first, cursor = repo.list_members("t-acme", limit=2)
        assert cursor is not None
        rest, _ = repo.list_members("t-acme", limit=2, cursor=cursor)
        assert {m.user_id for m in first} | {m.user_id for m in rest} == {
            "user-0",
            "user-1",
            "user-2",
        }

    @pytest.mark.parametrize(
        "cursor",
        [
            "not-base64-json!!",
            _cursor(["a", "list"]),
            _cursor({"GSI1PK": "TENANT#t-other", "GSI1SK": "MEMBER#x", "PK": "p", "SK": "s"}),
            _cursor({"GSI1PK": "TENANT#t-acme", "GSI1SK": "CONFIG", "PK": "p", "SK": "s"}),
            _cursor({"GSI1PK": "TENANT#t-acme", "GSI1SK": "MEMBER#x", "PK": {"S": "nested"}}),
        ],
    )
    def test_rejects_foreign_or_malformed_cursors(self, repo, cursor):
        """An undecodable cursor used to be dropped, which silently restarted at page one."""
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            repo.list_members("t-acme", cursor=cursor)
