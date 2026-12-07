"""Unit tests for the authorizer's metadata-grants resolution.

Covers:
- Direct DynamoDB read of a principal's effective permission sets' grants
  (USER-direct + TEAM assignments), merged + deduplicated.
- Serialization determinism + the ``metadataGrants`` context field injection.
- The 4 KB field budget + total-context budget → truncate-to-empty escape hatch.
- The in-container memo (≤ 60 s, keyed on tenant, principal, teams, role; no external store).
- Fail-closed: read failure / no table configured → empty grants.
- Vocabulary parity with the shared ``shared_utilities.metadata_grants`` module.
"""

from __future__ import annotations

import json

import boto3
import grants_resolver as gr
import pytest
from moto import mock_aws

_PERMISSIONS_TABLE = "test-permissions"


@pytest.fixture
def permissions_table(monkeypatch):
    """Create a moto-backed permissions table + reset the resolver singleton."""
    monkeypatch.setenv("PERMISSIONS_TABLE_NAME", _PERMISSIONS_TABLE)
    # Reset the module-level lazy boto3 resource so it binds to the moto mock.
    gr._dynamodb = None
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=_PERMISSIONS_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ddb.Table(_PERMISSIONS_TABLE)
    gr._dynamodb = None


def _put_permission_set(table, tenant_id, ps_id, metadata_grants, *, status="active"):
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#PS#{ps_id}",
            "SK": "METADATA",
            "type": "PERMISSION_SET",
            "permission_set_id": ps_id,
            "tenant_id": tenant_id,
            "status": status,
            "metadata_grants": metadata_grants,
        }
    )


def _assign(table, tenant_id, principal_type, principal_id, ps_id):
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#{principal_type}#{principal_id}",
            "SK": f"PS_ASSIGNMENT#{ps_id}",
            "type": f"{principal_type}_PS_ASSIGNMENT",
            "tenant_id": tenant_id,
            "principal_type": principal_type,
            "principal_id": principal_id,
            "permission_set_id": ps_id,
        }
    )


# ---------------------------------------------------------------------------
# Vocabulary parity
# ---------------------------------------------------------------------------


class TestVocabularyParity:
    def test_actions_and_scopes_match_shared_module(self):
        """The self-contained vocab mirrors shared_utilities.metadata_grants."""
        from shared_utilities.metadata_grants import METADATA_ACTIONS, METADATA_SCOPES

        assert gr.METADATA_ACTIONS == METADATA_ACTIONS
        assert gr.METADATA_SCOPES == METADATA_SCOPES


# ---------------------------------------------------------------------------
# Resolution: read + merge + dedupe
# ---------------------------------------------------------------------------


class TestResolveEffectiveGrants:
    def test_user_direct_grants_are_read(self, permissions_table):
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-editor",
            [{"actions": ["write"], "namespaces": ["*"]}],
        )
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-editor")

        grants = gr.resolve_effective_grants("t-1", "u-1", [])
        assert grants == [{"actions": ["write"], "namespaces": ["*"]}]

    def test_team_grants_are_read(self, permissions_table):
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-team",
            [{"actions": ["promote"], "namespaces": ["ns-a"], "scopes": ["asset"]}],
        )
        _assign(permissions_table, "t-1", "TEAM", "Editors", "ps-team")

        grants = gr.resolve_effective_grants("t-1", "u-1", ["Editors"])
        assert grants == [{"actions": ["promote"], "namespaces": ["ns-a"], "scopes": ["asset"]}]

    def test_user_and_team_grants_merged_and_deduped(self, permissions_table):
        # Same grant assigned to both the user and a team → one merged entry.
        shared = [{"actions": ["write"], "namespaces": ["*"]}]
        _put_permission_set(permissions_table, "t-1", "ps-a", shared)
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-b",
            [
                {"actions": ["write"], "namespaces": ["*"]},  # dup of ps-a
                {"actions": ["rollback"], "namespaces": ["ns-x"]},  # unique
            ],
        )
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-a")
        _assign(permissions_table, "t-1", "TEAM", "Editors", "ps-b")

        grants = gr.resolve_effective_grants("t-1", "u-1", ["Editors"])
        # Deduped: {write,*} once + {rollback,ns-x}. Sorted deterministically.
        assert grants == [
            {"actions": ["rollback"], "namespaces": ["ns-x"]},
            {"actions": ["write"], "namespaces": ["*"]},
        ]

    def test_archived_permission_set_contributes_no_grants(self, permissions_table):
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-old",
            [{"actions": ["write"], "namespaces": ["*"]}],
            status="archived",
        )
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-old")

        assert gr.resolve_effective_grants("t-1", "u-1", []) == []

    def test_no_assignments_yields_empty(self, permissions_table):
        assert gr.resolve_effective_grants("t-1", "u-1", []) == []

    def test_malformed_grant_dropped(self, permissions_table):
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-bad",
            [
                {"actions": [], "namespaces": ["*"]},  # no actions → dropped
                {"actions": ["write"], "namespaces": []},  # no namespaces → dropped
                {"actions": ["write"], "namespaces": ["ns-ok"]},  # kept
            ],
        )
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-bad")

        grants = gr.resolve_effective_grants("t-1", "u-1", [])
        assert grants == [{"actions": ["write"], "namespaces": ["ns-ok"]}]

    def test_no_table_configured_returns_empty(self, monkeypatch):
        monkeypatch.delenv("PERMISSIONS_TABLE_NAME", raising=False)
        gr._dynamodb = None
        assert gr.resolve_effective_grants("t-1", "u-1", ["Editors"]) == []


# ---------------------------------------------------------------------------
# In-container memo, at most 60 s (Errata B, revised by user ruling)
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(gr, "_clock", c)
    return c


def _grant(permissions_table, grants):
    _put_permission_set(permissions_table, "t-1", "ps-1", grants)


_WRITE = [{"actions": ["write"], "namespaces": ["*"]}]


class TestGrantsMemo:
    def test_the_ttl_defaults_to_60_and_never_exceeds_it(self, monkeypatch):
        monkeypatch.delenv("GRANTS_MEMO_TTL_SECONDS", raising=False)
        assert gr.grants_memo_ttl_seconds() == 60
        for raw, expected in (("30", 30), ("600", 60), ("-5", 0), ("junk", 60), ("0", 0)):
            monkeypatch.setenv("GRANTS_MEMO_TTL_SECONDS", raw)
            assert gr.grants_memo_ttl_seconds() == expected
        assert gr.GRANTS_MEMO_MAX_TTL_SECONDS == 60

    def test_a_revocation_is_seen_once_the_memo_expires(self, permissions_table, clock):
        _grant(permissions_table, _WRITE)
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        assert gr.resolve_effective_grants("t-1", "u-1", []) == _WRITE

        _grant(permissions_table, [])  # revoked
        clock.now += 59
        assert gr.resolve_effective_grants("t-1", "u-1", []) == _WRITE  # memo hit
        clock.now += 1  # 60 s after the read: expired
        assert gr.resolve_effective_grants("t-1", "u-1", []) == []

    def test_a_memo_hit_reads_nothing(self, permissions_table, clock, monkeypatch):
        _grant(permissions_table, _WRITE)
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        gr.resolve_effective_grants("t-1", "u-1", [])

        monkeypatch.setattr(gr, "_resource", lambda: pytest.fail("memo hit read DynamoDB"))
        assert gr.resolve_effective_grants("t-1", "u-1", []) == _WRITE

    @pytest.mark.parametrize(
        ("teams", "role"),
        [(["Editors"], None), ([], "editor"), (["Editors"], "editor")],
    )
    def test_a_changed_team_list_or_role_misses_the_memo(
        self, permissions_table, clock, teams, role
    ):
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        _grant(permissions_table, _WRITE)
        gr.resolve_effective_grants("t-1", "u-1", [])

        _put_permission_set(
            permissions_table, "t-1", "ps-2", [{"actions": ["promote"], "namespaces": ["ns"]}]
        )
        _assign(permissions_table, "t-1", "TEAM", "Editors", "ps-2")
        _assign(permissions_table, "t-1", "ROLE", "editor", "ps-2")
        assert gr.resolve_effective_grants("t-1", "u-1", teams, role) == [
            {"actions": ["promote"], "namespaces": ["ns"]},
            {"actions": ["write"], "namespaces": ["*"]},
        ]

    def test_another_principal_or_tenant_misses_the_memo(self, permissions_table, clock):
        _grant(permissions_table, _WRITE)
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        gr.resolve_effective_grants("t-1", "u-1", [])
        assert gr.resolve_effective_grants("t-1", "u-2", []) == []
        assert gr.resolve_effective_grants("t-2", "u-1", []) == []

    def test_a_failed_read_is_not_memoised(self, permissions_table, clock, monkeypatch):
        _grant(permissions_table, _WRITE)
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        real = gr._resource

        class _Broken:
            def Table(self, _name):  # noqa: N802 — boto3 resource shape
                raise RuntimeError("DynamoDB unavailable")

        monkeypatch.setattr(gr, "_resource", lambda: _Broken())
        assert gr.resolve_effective_grants("t-1", "u-1", []) == []
        monkeypatch.setattr(gr, "_resource", real)
        assert gr.resolve_effective_grants("t-1", "u-1", []) == _WRITE

    def test_a_ttl_of_zero_reads_fresh_every_time(self, permissions_table, monkeypatch):
        monkeypatch.setenv("GRANTS_MEMO_TTL_SECONDS", "0")
        _grant(permissions_table, _WRITE)
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")
        assert gr.resolve_effective_grants("t-1", "u-1", []) == _WRITE
        _grant(permissions_table, [])
        assert gr.resolve_effective_grants("t-1", "u-1", []) == []

    def test_the_memo_is_bounded_and_evicts_the_least_recently_used(self, clock):
        memo = gr._GrantsMemo(ttl=60, max_entries=2)
        memo.put(("a",), "1")
        memo.put(("b",), "2")
        assert memo.get(("a",)) == "1"  # "a" is now the most recent
        memo.put(("c",), "3")
        assert len(memo) == 2
        assert memo.get(("b",)) is None
        assert memo.get(("a",)) == "1"
        assert gr._GRANTS_MEMO_MAX_ENTRIES == 1000

    def test_no_external_store_is_used(self):
        """The memo is process memory only: no write, no cache service, no cache table."""
        import inspect

        source = inspect.getsource(gr)
        for forbidden in ("put_item", "update_item", "elasticache", "redis", "memcache"):
            assert forbidden not in source.lower(), forbidden
        assert isinstance(gr._memo(), gr._GrantsMemo)
        # The only AWS client is the DynamoDB resource the permission reads use.
        assert source.count("boto3.resource(") == 1
        assert "boto3.client(" not in source


# ---------------------------------------------------------------------------
# Serialization + budget
# ---------------------------------------------------------------------------


class TestSerialization:
    def test_empty_grants_serialize_to_empty_array(self):
        assert gr.serialize_grants([]) == "[]"

    def test_serialization_is_deterministic(self):
        grants = [{"actions": ["write"], "namespaces": ["*"]}]
        assert gr.serialize_grants(grants) == gr.serialize_grants(list(grants))
        # Compact, sorted-key JSON.
        assert gr.serialize_grants(grants) == '[{"actions":["write"],"namespaces":["*"]}]'


class TestBudget:
    def test_within_budget_passes_through(self):
        serialized = '[{"actions":["write"],"namespaces":["*"]}]'
        assert gr.enforce_budget(serialized) == serialized

    def test_field_over_budget_truncates_to_empty(self):
        # Build a grants field that exceeds the 4 KB field cap.
        big = json.dumps([{"actions": ["write"], "namespaces": [f"ns-{i}" for i in range(2000)]}])
        assert len(big.encode("utf-8")) > gr.MAX_GRANTS_FIELD_BYTES
        assert gr.enforce_budget(big) == ""

    def test_total_context_over_budget_truncates_to_empty(self):
        # A field that fits the field cap but blows the total-context ceiling
        # once the rest of the context is counted.
        serialized = "x" * (gr.MAX_GRANTS_FIELD_BYTES - 10)
        other = gr.MAX_TOTAL_CONTEXT_BYTES  # already at the total ceiling
        assert gr.enforce_budget(serialized, other_context_bytes=other) == ""

    def test_seeded_editor_grant_is_well_within_budget(self):
        """The seeded system-editor grant set is comfortably under 4 KB."""
        editor = [{"actions": ["write", "promote", "rollback"], "namespaces": ["*"]}]
        serialized = gr.serialize_grants(editor)
        assert len(serialized.encode("utf-8")) <= gr.MAX_GRANTS_FIELD_BYTES
        assert gr.enforce_budget(serialized) == serialized


class TestContextFieldHelper:
    def test_end_to_end_field_resolution(self, permissions_table):
        _put_permission_set(
            permissions_table,
            "t-1",
            "ps-1",
            [{"actions": ["write", "promote", "rollback"], "namespaces": ["*"]}],
        )
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-1")

        field = gr.resolve_grants_context_field("t-1", "u-1", [])
        parsed = json.loads(field)
        assert parsed == [{"actions": ["promote", "rollback", "write"], "namespaces": ["*"]}]

    def test_no_grants_yields_empty_array_field(self, permissions_table):
        assert gr.resolve_grants_context_field("t-1", "u-1", []) == "[]"


# ---------------------------------------------------------------------------
# Role baseline: the member's role is a ROLE assignment
# ---------------------------------------------------------------------------

_USERS_TABLE = "test-users"


@pytest.fixture
def users_table(permissions_table, monkeypatch):
    """A moto Users table (inside the permissions fixture's mock)."""
    monkeypatch.setenv("USERS_TABLE_NAME", _USERS_TABLE)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=_USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return ddb.Table(_USERS_TABLE)


def _membership(table, tenant_id, user_id, **attrs):
    table.put_item(Item={"PK": f"USER#{user_id}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}", **attrs})


class TestRoleGrants:
    def test_role_assignment_grants_are_read(self, permissions_table):
        _put_permission_set(
            permissions_table, "t-1", "ps-admin", [{"actions": ["write"], "namespaces": ["*"]}]
        )
        _assign(permissions_table, "t-1", "ROLE", "admin", "ps-admin")

        assert gr.resolve_effective_grants("t-1", "u-1", [], role="admin") == [
            {"actions": ["write"], "namespaces": ["*"]}
        ]
        # Without the role the same member holds nothing (the regression from when roles replaced Cognito groups).
        assert gr.resolve_effective_grants("t-1", "u-1", []) == []

    def test_role_grants_merge_with_user_and_team(self, permissions_table):
        _put_permission_set(
            permissions_table, "t-1", "ps-role", [{"actions": ["write"], "namespaces": ["*"]}]
        )
        _put_permission_set(
            permissions_table, "t-1", "ps-team", [{"actions": ["promote"], "namespaces": ["a"]}]
        )
        _assign(permissions_table, "t-1", "ROLE", "editor", "ps-role")
        _assign(permissions_table, "t-1", "TEAM", "T1", "ps-team")
        # The same set reached twice is read once.
        _assign(permissions_table, "t-1", "USER", "u-1", "ps-role")

        grants = gr.resolve_effective_grants("t-1", "u-1", ["T1"], role="editor")
        assert {"actions": ["write"], "namespaces": ["*"]} in grants
        assert {"actions": ["promote"], "namespaces": ["a"]} in grants
        assert len(grants) == 2

    def test_context_field_carries_role_grants(self, permissions_table):
        _put_permission_set(
            permissions_table, "t-1", "ps-v", [{"actions": ["write"], "namespaces": ["*"]}]
        )
        _assign(permissions_table, "t-1", "ROLE", "viewer", "ps-v")
        field = gr.resolve_grants_context_field("t-1", "u-1", [], role="viewer")
        assert json.loads(field) == [{"actions": ["write"], "namespaces": ["*"]}]


class TestResolveMemberRole:
    def test_active_membership_role(self, users_table):
        _membership(users_table, "t-1", "u-1", role="admin", status="active")
        assert gr.resolve_member_role("t-1", "u-1") == "admin"

    def test_missing_status_counts_as_active(self, users_table):
        _membership(users_table, "t-1", "u-1", role="editor")
        assert gr.resolve_member_role("t-1", "u-1") == "editor"

    @pytest.mark.parametrize("status", ["suspended", "removed", "inactive"])
    def test_inactive_membership_has_no_role(self, users_table, status):
        _membership(users_table, "t-1", "u-1", role="admin", status=status)
        assert gr.resolve_member_role("t-1", "u-1") is None

    def test_other_tenant_membership_is_not_read(self, users_table):
        _membership(users_table, "t-2", "u-1", role="admin", status="active")
        assert gr.resolve_member_role("t-1", "u-1") is None

    @pytest.mark.parametrize("role", ["none", "owner", ""])
    def test_roles_without_a_set_yield_none(self, users_table, role):
        _membership(users_table, "t-1", "u-1", role=role, status="active")
        assert gr.resolve_member_role("t-1", "u-1") is None

    def test_no_table_configured(self, monkeypatch):
        monkeypatch.delenv("USERS_TABLE_NAME", raising=False)
        assert gr.resolve_member_role("t-1", "u-1") is None

    def test_read_failure_fails_closed(self, permissions_table, monkeypatch):
        # Table name set, table absent: the read raises and yields None.
        monkeypatch.setenv("USERS_TABLE_NAME", "no-such-table")
        assert gr.resolve_member_role("t-1", "u-1") is None

    def test_missing_ids(self, users_table):
        assert gr.resolve_member_role("", "u-1") is None
        assert gr.resolve_member_role("t-1", "") is None
