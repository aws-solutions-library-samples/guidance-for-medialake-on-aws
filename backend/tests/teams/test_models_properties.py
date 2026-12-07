"""Property-based tests for TeamMetadata and TeamMember round-trip serialization.

Round-Trip Consistency — TeamMetadata.model_validate(team.to_api_response)
round-trips without data loss for arbitrary valid inputs including optional
deletion metadata.

TeamMember Round-Trip — TeamMember.model_validate(member.to_api_response)
round-trips without data loss.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from teams.domain.models import TeamMember, TeamMetadata

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_safe_text = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd")),
)

_uuid_like = st.from_regex(
    r"tm-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

_tenant_id = st.from_regex(r"t-[a-z0-9]{4,12}", fullmatch=True)

_user_id = st.from_regex(r"u-[a-z0-9]{4,12}", fullmatch=True)

_iso_timestamp = st.from_regex(
    r"2026-0[1-9]-[012][0-9]T[01][0-9]:[0-5][0-9]:[0-5][0-9]Z",
    fullmatch=True,
)

_visibility = st.sampled_from(["public", "private"])

_status = st.sampled_from(["active", "deleted"])

_permission_set_ids = st.lists(
    st.from_regex(r"ps-[a-z0-9]{4,8}", fullmatch=True),
    min_size=0,
    max_size=5,
)

# Optional deletion metadata: either all None or all populated
_deletion_metadata = st.one_of(
    st.just((None, None, None)),
    st.tuples(_iso_timestamp, _user_id, _iso_timestamp),
)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTeamMetadataRoundTrip:
    """Round-Trip Consistency.

    TeamMetadata.from_dict(team.to_dict()) round-trips without data loss
    for arbitrary valid inputs including optional deletion metadata.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=_tenant_id,
        team_id=_uuid_like,
        name=_safe_text,
        description=_safe_text,
        department=_safe_text,
        visibility=_visibility,
        assigned_permission_sets=_permission_set_ids,
        member_count=st.integers(min_value=0, max_value=10000),
        status=_status,
        created_at=_iso_timestamp,
        created_by=_user_id,
        updated_at=_iso_timestamp,
        updated_by=_user_id,
        version=st.integers(min_value=1, max_value=9999),
        deletion_meta=_deletion_metadata,
    )
    def test_round_trip_preserves_all_fields(
        self,
        tenant_id: str,
        team_id: str,
        name: str,
        description: str,
        department: str,
        visibility: str,
        assigned_permission_sets: list[str],
        member_count: int,
        status: str,
        created_at: str,
        created_by: str,
        updated_at: str,
        updated_by: str,
        version: int,
        deletion_meta: tuple,
    ):
        """

        model_validate(team.to_api_response()) produces an equivalent
        TeamMetadata object.
        """
        deleted_at, deleted_by, scheduled_purge_at = deletion_meta

        original = TeamMetadata(
            tenant_id=tenant_id,
            team_id=team_id,
            name=name,
            description=description,
            department=department,
            visibility=visibility,
            assigned_permission_sets=assigned_permission_sets,
            member_count=member_count,
            status=status,
            created_at=created_at,
            created_by=created_by,
            updated_at=updated_at,
            updated_by=updated_by,
            version=version,
            deleted_at=deleted_at,
            deleted_by=deleted_by,
            scheduled_purge_at=scheduled_purge_at,
        )

        serialized = original.to_api_response()
        restored = TeamMetadata.model_validate(serialized)

        assert restored.tenant_id == original.tenant_id
        assert restored.team_id == original.team_id
        assert restored.name == original.name
        assert restored.description == original.description
        assert restored.department == original.department
        assert restored.visibility == original.visibility
        assert restored.assigned_permission_sets == original.assigned_permission_sets
        assert restored.member_count == original.member_count
        assert restored.status == original.status
        assert restored.created_at == original.created_at
        assert restored.created_by == original.created_by
        assert restored.updated_at == original.updated_at
        assert restored.updated_by == original.updated_by
        assert restored.version == original.version
        assert restored.deleted_at == original.deleted_at
        assert restored.deleted_by == original.deleted_by
        assert restored.scheduled_purge_at == original.scheduled_purge_at

    @settings(max_examples=100, deadline=None)
    @given(
        visibility=_visibility,
    )
    def test_visibility_is_public_or_private(self, visibility: str):
        """

        Visibility is always "public" or "private".
        """
        team = TeamMetadata(
            tenant_id="t-test",
            team_id="tm-00000000-0000-0000-0000-000000000000",
            name="test",
            visibility=visibility,
        )
        assert team.visibility in ("public", "private")

        serialized = team.to_api_response()
        assert serialized["visibility"] in ("public", "private")

        restored = TeamMetadata.model_validate(serialized)
        assert restored.visibility in ("public", "private")

    @settings(max_examples=100, deadline=None)
    @given(
        status=_status,
    )
    def test_status_is_active_or_deleted(self, status: str):
        """

        Status is always "active" or "deleted".
        """
        team = TeamMetadata(
            tenant_id="t-test",
            team_id="tm-00000000-0000-0000-0000-000000000000",
            name="test",
            status=status,
        )
        assert team.status in ("active", "deleted")

        serialized = team.to_api_response()
        assert serialized["status"] in ("active", "deleted")

        restored = TeamMetadata.model_validate(serialized)
        assert restored.status in ("active", "deleted")


class TestTeamMemberRoundTrip:
    """TeamMember Round-Trip.

    TeamMember.model_validate(member.to_api_response()) round-trips without data loss.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=_tenant_id,
        team_id=_uuid_like,
        user_id=_user_id,
        added_at=_iso_timestamp,
        added_by=_user_id,
    )
    def test_round_trip_preserves_all_fields(
        self,
        tenant_id: str,
        team_id: str,
        user_id: str,
        added_at: str,
        added_by: str,
    ):
        """

        model_validate(member.to_api_response()) produces an equivalent
        TeamMember object.
        """
        original = TeamMember(
            tenant_id=tenant_id,
            team_id=team_id,
            user_id=user_id,
            added_at=added_at,
            added_by=added_by,
        )

        serialized = original.to_api_response()
        restored = TeamMember.model_validate(serialized)

        assert restored.tenant_id == original.tenant_id
        assert restored.team_id == original.team_id
        assert restored.user_id == original.user_id
        assert restored.added_at == original.added_at
        assert restored.added_by == original.added_by

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=_tenant_id,
        team_id=_uuid_like,
        user_id=_user_id,
        added_at=_iso_timestamp,
        added_by=_user_id,
    )
    def test_no_role_field_in_serialized_dict(
        self,
        tenant_id: str,
        team_id: str,
        user_id: str,
        added_at: str,
        added_by: str,
    ):
        """

        The serialized dict must not contain a 'role' field.
        """
        member = TeamMember(
            tenant_id=tenant_id,
            team_id=team_id,
            user_id=user_id,
            added_at=added_at,
            added_by=added_by,
        )

        serialized = member.to_api_response()
        assert "role" not in serialized, (
            f"TeamMember.to_api_response() should not contain 'role' field, but got: {serialized}"
        )
