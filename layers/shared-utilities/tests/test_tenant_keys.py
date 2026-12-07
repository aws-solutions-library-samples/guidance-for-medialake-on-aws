"""Tests for tenant_keys module — DynamoDB key generation pure functions.

Correctness Properties 4, 5, 6.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import ValidationError
from shared_utilities.tenant_keys import (
    METADATA_SK,
    TENANT_PREFIX,
    api_key_keys,
    api_key_pk,
    audit_log_keys,
    extract_tenant_from_pk,
    permission_set_gsi1_keys,
    permission_set_keys,
    permission_set_pk,
    team_gsi1_keys,
    team_keys,
    team_member_keys,
    team_pk,
    user_favorite_keys,
    user_pk,
    user_profile_keys,
    user_setting_keys,
)

# Strategy for non-empty tenant IDs (no '#' to avoid ambiguity in extraction)
tenant_id_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd"), whitelist_characters="-_"),
    min_size=1,
    max_size=50,
).filter(lambda s: "#" not in s)

entity_id_st = st.text(min_size=1, max_size=50)


# ---------------------------------------------------------------------------
# Unit Tests — individual key functions
# ---------------------------------------------------------------------------


class TestTeamKeys:
    """Test team key generation functions."""

    def test_team_pk_format(self):
        pk = team_pk("t-1", "team-a")
        assert pk == "TENANT#t-1#TEAM#team-a"

    def test_team_keys_returns_pk_and_metadata_sk(self):
        pk, sk = team_keys("t-1", "team-a")
        assert pk == "TENANT#t-1#TEAM#team-a"
        assert sk == METADATA_SK

    def test_team_member_keys_format(self):
        pk, sk = team_member_keys("t-1", "team-a", "user-1")
        assert pk == "TENANT#t-1#TEAM#team-a"
        assert sk == "MEMBER#user-1"

    def test_team_gsi1_keys_format(self):
        gsi1pk, gsi1sk = team_gsi1_keys("t-1", "team-a")
        assert gsi1pk == "TENANT#t-1#TEAMS"
        assert gsi1sk == "TEAM#team-a"


class TestUserKeys:
    """Test user key generation functions."""

    def test_user_pk_format(self):
        pk = user_pk("t-1", "user-1")
        assert pk == "TENANT#t-1#USER#user-1"

    def test_user_profile_keys_format(self):
        pk, sk = user_profile_keys("t-1", "user-1")
        assert pk == "TENANT#t-1#USER#user-1"
        assert sk == "PROFILE"

    def test_user_setting_keys_format(self):
        pk, sk = user_setting_keys("t-1", "user-1", "ui", "theme")
        assert pk == "TENANT#t-1#USER#user-1"
        assert sk == "SETTING#ui#theme"

    def test_user_favorite_keys_format(self):
        pk, sk = user_favorite_keys("t-1", "user-1", "asset", "9999999999")
        assert pk == "TENANT#t-1#USER#user-1"
        assert sk == "FAV#asset#9999999999"


class TestPermissionSetKeys:
    """Test permission set key generation functions."""

    def test_permission_set_pk_format(self):
        pk = permission_set_pk("t-1", "ps-1")
        assert pk == "TENANT#t-1#PS#ps-1"

    def test_permission_set_keys_format(self):
        pk, sk = permission_set_keys("t-1", "ps-1")
        assert pk == "TENANT#t-1#PS#ps-1"
        assert sk == METADATA_SK

    def test_permission_set_gsi1_keys_format(self):
        gsi1pk, gsi1sk = permission_set_gsi1_keys("t-1", "ps-1")
        assert gsi1pk == "TENANT#t-1#PERMISSION_SETS"
        assert gsi1sk == "PS#ps-1"


class TestApiKeyKeys:
    """Test API key generation functions."""

    def test_api_key_pk_format(self):
        pk = api_key_pk("t-1", "key-1")
        assert pk == "TENANT#t-1#APIKEY#key-1"

    def test_api_key_keys_format(self):
        pk, sk = api_key_keys("t-1", "key-1")
        assert pk == "TENANT#t-1#APIKEY#key-1"
        assert sk == METADATA_SK


class TestAuditLogKeys:
    """Test audit log key generation."""

    def test_audit_log_keys_format(self):
        pk, sk = audit_log_keys("t-1", "2024-01-15", "1705312000#evt-1")
        assert pk == "TENANT#t-1#AUDIT#2024-01-15"
        assert sk == "1705312000#evt-1"


class TestExtractTenantFromPk:
    """Test extract_tenant_from_pk function."""

    def test_extracts_tenant_from_valid_pk(self):
        assert extract_tenant_from_pk("TENANT#t-123#TEAM#team-a") == "t-123"

    def test_extracts_tenant_from_pk_with_no_suffix(self):
        assert extract_tenant_from_pk("TENANT#t-123") == "t-123"

    def test_returns_none_for_empty_string(self):
        assert extract_tenant_from_pk("") is None

    def test_returns_none_for_non_tenant_pk(self):
        assert extract_tenant_from_pk("USER#user-1") is None

    def test_returns_none_for_tenant_prefix_only(self):
        assert extract_tenant_from_pk("TENANT#") is None


class TestEmptyTenantIdValidation:
    """Test that empty tenant_id raises ValidationError."""

    @pytest.mark.parametrize(
        "func,args",
        [
            (team_pk, ("", "team-1")),
            (team_keys, ("", "team-1")),
            (team_member_keys, ("", "team-1", "user-1")),
            (team_gsi1_keys, ("", "team-1")),
            (user_pk, ("", "user-1")),
            (user_profile_keys, ("", "user-1")),
            (user_setting_keys, ("", "user-1", "ns", "key")),
            (user_favorite_keys, ("", "user-1", "asset", "ts")),
            (permission_set_pk, ("", "ps-1")),
            (permission_set_keys, ("", "ps-1")),
            (permission_set_gsi1_keys, ("", "ps-1")),
            (api_key_pk, ("", "key-1")),
            (api_key_keys, ("", "key-1")),
            (audit_log_keys, ("", "2024-01-15", "ts#evt")),
        ],
    )
    def test_empty_tenant_id_raises_validation_error(self, func, args):
        with pytest.raises(ValidationError, match="Tenant ID"):
            func(*args)


# ---------------------------------------------------------------------------
# Property-Based Tests (Hypothesis)
# ---------------------------------------------------------------------------


class TestTenantKeyProperties:
    """Property-based tests for tenant key generation."""

    @settings(max_examples=200)
    @given(tenant_id=tenant_id_st, entity_id=entity_id_st)
    def test_all_pks_start_with_tenant_prefix(self, tenant_id: str, entity_id: str):
        """All key functions produce PKs starting with TENANT#."""
        pk_funcs = [
            lambda: team_pk(tenant_id, entity_id),
            lambda: team_keys(tenant_id, entity_id)[0],
            lambda: user_pk(tenant_id, entity_id),
            lambda: permission_set_pk(tenant_id, entity_id),
            lambda: api_key_pk(tenant_id, entity_id),
        ]
        for fn in pk_funcs:
            pk = fn()
            assert pk.startswith(TENANT_PREFIX), f"PK {pk!r} doesn't start with {TENANT_PREFIX!r}"

    @settings(max_examples=200)
    @given(tenant_id=tenant_id_st, entity_id=entity_id_st)
    def test_pk_contains_tenant_id(self, tenant_id: str, entity_id: str):
        """All PKs contain the tenant_id after the TENANT# prefix."""
        pk = team_pk(tenant_id, entity_id)
        assert f"TENANT#{tenant_id}#" in pk

    @settings(max_examples=200)
    @given(tenant_id=tenant_id_st, entity_id=entity_id_st)
    def test_extract_tenant_round_trip(self, tenant_id: str, entity_id: str):
        """extract_tenant_from_pk(team_pk(tid, eid)) == tid."""
        pk = team_pk(tenant_id, entity_id)
        extracted = extract_tenant_from_pk(pk)
        assert extracted == tenant_id

    @settings(max_examples=100)
    @given(s=st.text(min_size=0, max_size=100).filter(lambda x: not x.startswith("TENANT#")))
    def test_extract_returns_none_for_non_tenant_strings(self, s: str):
        """strings not starting with TENANT# return None."""
        assert extract_tenant_from_pk(s) is None


# ===========================================================================
# Agent Fabric tenant keys
# ===========================================================================

from shared_utilities.tenant_keys import (  # noqa: E402
    action_keys,
    erased_marker_keys,
    idempotency_keys,
    interrupt_keys,
    message_keys,
    outbox_keys,
    registry_keys,
    run_pk,
    run_tombstone_keys,
    session_keys,
    validate_tenant_pk,
)


class TestRunPk:
    """The run row's key is fixed by the contract (base_key)."""

    def test_run_pk_builds_canonical_key_R37(self):  # noqa: N802 - name fixed by plan
        assert run_pk("t-1", "run-9") == "TENANT#t-1#RUN#run-9"

    def test_run_pk_refuses_missing_tenant(self):
        with pytest.raises(ValidationError, match="Tenant"):
            run_pk("", "run-9")


class TestValidateTenantPk:
    """validate_tenant_pk accepts a well-formed tenant PK and rejects others."""

    def test_validate_tenant_pk_accepts_run_pk(self):
        # Returns the tenant id for a valid PK and does not raise.
        assert validate_tenant_pk(run_pk("t-1", "run-9")) == "t-1"

    def test_validate_tenant_pk_accepts_team_pk(self):
        assert validate_tenant_pk(team_pk("t-1", "team-a")) == "t-1"

    def test_validate_tenant_pk_rejects_non_tenant_pk(self):
        with pytest.raises(ValidationError):
            validate_tenant_pk("USER#u-1")

    def test_validate_tenant_pk_rejects_empty(self):
        with pytest.raises(ValidationError):
            validate_tenant_pk("")


class TestRunScopedKeys:
    """Sessions, messages, interrupts and actions group under their tenant.

    Run-scoped records share the run's partition (entities.md partition rule);
    session/message rows carry their own tenant partition.
    """

    def test_session_message_interrupt_action_keys(self):
        s_pk, _ = session_keys("t-1", "sess-1")
        assert s_pk.startswith("TENANT#t-1#")

        m_pk, m_sk = message_keys("t-1", "sess-1", "msg-1")
        assert m_pk.startswith("TENANT#t-1#")
        assert "msg-1" in m_sk

        i_pk, i_sk = interrupt_keys("t-1", "run-1", "int-1")
        assert i_pk == "TENANT#t-1#RUN#run-1"
        assert "int-1" in i_sk

        a_pk, a_sk = action_keys("t-1", "run-1", "act-1")
        assert a_pk == "TENANT#t-1#RUN#run-1"
        assert "act-1" in a_sk


class TestLedgerAndTombstoneKeys:
    """Idempotency, outbox, the run tombstone and registries."""

    def test_idempotency_outbox_tombstone_keys(self):
        idem_pk, _ = idempotency_keys("t-1", "idem-1")
        assert idem_pk.startswith("TENANT#t-1#")

        ob_pk, ob_sk = outbox_keys("t-1", "evt-1")
        assert ob_pk == "TENANT#t-1"
        assert "evt-1" in ob_sk

        # The run tombstone is grouped under the run's partition
        # and holds the retention value in force, never content.
        tb_pk, tb_sk = run_tombstone_keys("t-1", "run-1")
        assert tb_pk == "TENANT#t-1#RUN#run-1"
        assert tb_sk  # a non-empty structural SK distinct from META

        reg_pk, reg_sk = registry_keys("t-1", "agents", "agent-1")
        assert reg_pk.startswith("TENANT#t-1#")
        assert "agent-1" in reg_sk

    def test_erased_marker_key(self):
        # The ERASED# marker records that a tenant's run data was erased.
        pk, sk = erased_marker_keys("t-1")
        assert pk.startswith("TENANT#t-1")
        assert sk.startswith("ERASED#")


class TestNewHelpersRefuseMissingTenant:
    """Every key helper refuses a missing/empty tenant with a clear error."""

    @pytest.mark.parametrize(
        "func,args",
        [
            (run_pk, ("", "run-1")),
            (session_keys, ("", "sess-1")),
            (message_keys, ("", "sess-1", "msg-1")),
            (interrupt_keys, ("", "run-1", "int-1")),
            (action_keys, ("", "run-1", "act-1")),
            (idempotency_keys, ("", "idem-1")),
            (outbox_keys, ("", "evt-1")),
            (run_tombstone_keys, ("", "run-1")),
            (erased_marker_keys, ("",)),
            (registry_keys, ("", "agents", "agent-1")),
        ],
    )
    def test_each_helper_refuses_missing_tenant(self, func, args):
        with pytest.raises(ValidationError, match="Tenant"):
            func(*args)


class TestTenantPk:
    """Bare tenant partition for SK-distinguished records (uploads aliases)."""

    def test_format(self):
        from shared_utilities.tenant_keys import tenant_pk

        assert tenant_pk("t-1") == "TENANT#t-1"

    def test_rejects_empty_tenant(self):
        from shared_utilities.exceptions import ValidationError
        from shared_utilities.tenant_keys import tenant_pk

        with pytest.raises(ValidationError):
            tenant_pk("")
