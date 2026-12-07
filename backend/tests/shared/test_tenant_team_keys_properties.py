"""Property-based tests for TenantKeyBuilder team key generation.

**Tenant Key Builder Team Keys** — for any non-empty tenant_id
and team_id, the team key methods always produce keys containing the correct
prefixes and tenant isolation markers.

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.tenant_keys import team_gsi1_keys, team_keys, team_member_keys, team_pk

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)

team_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)

user_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTenantKeyBuilderTeamKeys:
    """Tenant Key Builder Team Keys."""

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, team_id=team_id_strategy)
    def test_team_keys_contain_tenant_and_team_prefixes(self, tenant_id: str, team_id: str) -> None:
        """team_keys() returns a (PK, SK) tuple where PK contains both
        ``TENANT#`` and ``TEAM#`` prefixes and the tenant_id.

        """
        pk, sk = team_keys(tenant_id, team_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert "TEAM#" in pk
        assert team_id in pk
        assert sk == "METADATA"

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, team_id=team_id_strategy)
    def test_team_pk_contains_tenant_and_team_prefixes(self, tenant_id: str, team_id: str) -> None:
        """team_pk() returns a string containing both ``TENANT#`` and
        ``TEAM#`` prefixes.

        """
        pk = team_pk(tenant_id, team_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert "TEAM#" in pk
        assert pk == f"TENANT#{tenant_id}#TEAM#{team_id}"

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        team_id=team_id_strategy,
        user_id=user_id_strategy,
    )
    def test_team_member_keys_contain_team_and_member_prefixes(
        self, tenant_id: str, team_id: str, user_id: str
    ) -> None:
        """team_member_keys() returns PK with ``TEAM#`` and SK with
        ``MEMBER#`` prefix.

        """
        pk, sk = team_member_keys(tenant_id, team_id, user_id)

        assert pk.startswith(f"TENANT#{tenant_id}#")
        assert "TEAM#" in pk
        assert sk.startswith("MEMBER#")
        assert user_id in sk

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, team_id=team_id_strategy)
    def test_team_gsi1_keys_contain_teams_and_team_prefixes(
        self, tenant_id: str, team_id: str
    ) -> None:
        """team_gsi1_keys() returns GSI1PK with ``TEAMS`` and GSI1SK with
        ``TEAM#`` prefix.

        """
        gsi1pk, gsi1sk = team_gsi1_keys(tenant_id, team_id)

        assert "TEAMS" in gsi1pk
        assert gsi1pk.startswith(f"TENANT#{tenant_id}#")
        assert gsi1sk.startswith("TEAM#")
        assert team_id in gsi1sk
