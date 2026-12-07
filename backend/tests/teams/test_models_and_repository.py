"""Unit tests for Teams Service models and repository.

Tests cover:
1. TeamMetadata defaults
2. TeamMetadata to_dict/from_dict
3. TeamMember to_dict/from_dict (verify no role field)
4. CreateTeamRequest has no id field
5. TeamsRepository.create_team — creates item with TEAM# prefix
6. TeamsRepository.get_team — retrieves by ID
7. TeamsRepository.update_team — updates with version increment
8. TeamsRepository.update_team with expected_version — optimistic locking
9. TeamsRepository.soft_delete_team — sets status, TTL, scheduledPurgeAt
10. TeamsRepository.restore_team — clears deletion metadata
11. TeamsRepository.list_teams — pagination, visibility filter, includeDeleted
12. TeamsRepository.add_member — creates member record, increments memberCount
13. TeamsRepository.remove_member — deletes member record, decrements memberCount
14. TeamsRepository.list_members — pagination with cursor

"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from shared_utilities.exceptions import ConflictError, NotFoundError
from teams.api.models import CreateTeamRequest
from teams.domain.models import TeamMember, TeamMetadata
from teams.infra.repositories import TeamsRepository

TABLE_NAME = "test-teams-table"
TENANT_ID = "t-test-tenant"
USER_ID = "u-creator"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_table():
    """Create the mocked DynamoDB teams table with GSI1."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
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


def _make_repo(dynamodb_resource=None):
    """Create a TeamsRepository instance."""
    return TeamsRepository(
        table_name=TABLE_NAME,
        tenant_id=TENANT_ID,
        dynamodb_resource=dynamodb_resource,
    )


def _make_team(team_id: str = "tm-abc123", name: str = "Test Team", **kwargs) -> TeamMetadata:
    """Create a TeamMetadata instance with sensible defaults."""
    return TeamMetadata(
        tenant_id=TENANT_ID,
        team_id=team_id,
        name=name,
        **kwargs,
    )


# ===========================================================================
# 1. TeamMetadata defaults
# ===========================================================================


class TestTeamMetadataDefaults:
    def test_default_visibility_is_public(self):
        team = TeamMetadata(tenant_id="t-1", team_id="tm-1", name="Team")
        assert team.visibility == "public"

    def test_default_status_is_active(self):
        team = TeamMetadata(tenant_id="t-1", team_id="tm-1", name="Team")
        assert team.status == "active"

    def test_default_member_count_is_zero(self):
        team = TeamMetadata(tenant_id="t-1", team_id="tm-1", name="Team")
        assert team.member_count == 0

    def test_default_version_is_one(self):
        team = TeamMetadata(tenant_id="t-1", team_id="tm-1", name="Team")
        assert team.version == 1

    def test_default_deletion_metadata_is_none(self):
        team = TeamMetadata(tenant_id="t-1", team_id="tm-1", name="Team")
        assert team.deleted_at is None
        assert team.deleted_by is None
        assert team.scheduled_purge_at is None


# ===========================================================================
# 2. TeamMetadata to_dict / from_dict
# ===========================================================================


class TestTeamMetadataSerialization:
    """

    Post-refactor: TeamMetadata inherits from InternalModel (snake_case, no alias
    generator). Storage and domain serialization use snake_case keys. The API
    boundary (json_response) converts to camelCase on the wire, not the model.
    """

    def test_model_dump_contains_expected_snake_case_keys(self):
        team = _make_team()
        d = team.to_api_response()
        assert d["tenant_id"] == TENANT_ID
        assert d["team_id"] == "tm-abc123"
        assert d["name"] == "Test Team"
        assert d["visibility"] == "public"
        assert d["status"] == "active"
        assert "is_system" not in d
        assert d["member_count"] == 0
        assert d["version"] == 1

    def test_model_dump_excludes_none_deletion_metadata(self):
        team = _make_team()
        d = team.to_api_response()
        assert "deleted_at" not in d
        assert "deleted_by" not in d
        assert "scheduled_purge_at" not in d

    def test_model_dump_includes_deletion_metadata_when_set(self):
        team = _make_team(
            deleted_at="2026-01-01T00:00:00Z",
            deleted_by="u-admin",
            scheduled_purge_at="2026-04-01T00:00:00Z",
        )
        d = team.to_api_response()
        assert d["deleted_at"] == "2026-01-01T00:00:00Z"
        assert d["deleted_by"] == "u-admin"
        assert d["scheduled_purge_at"] == "2026-04-01T00:00:00Z"

    def test_model_validate_round_trip(self):
        original = _make_team(
            description="A team",
            department="Engineering",
            visibility="private",
            assigned_permission_sets=["ps-1", "ps-2"],
            member_count=5,
            version=3,
        )
        restored = TeamMetadata.model_validate(original.to_api_response())
        assert restored.team_id == original.team_id
        assert restored.name == original.name
        assert restored.description == original.description
        assert restored.department == original.department
        assert restored.visibility == original.visibility
        assert restored.assigned_permission_sets == original.assigned_permission_sets
        assert restored.member_count == original.member_count
        assert restored.version == original.version


# ===========================================================================
# 3. TeamMember to_dict / from_dict (no role field)
# ===========================================================================


class TestTeamMemberSerialization:
    """

    Post-refactor: TeamMember inherits from InternalModel. Storage keys are
    snake_case; the API boundary converts to camelCase on the wire.
    """

    def test_model_dump_contains_expected_snake_case_keys(self):
        member = TeamMember(
            tenant_id="t-1",
            team_id="tm-1",
            user_id="u-1",
            added_at="2026-01-01T00:00:00Z",
            added_by="u-admin",
        )
        d = member.to_api_response()
        assert d["tenant_id"] == "t-1"
        assert d["team_id"] == "tm-1"
        assert d["user_id"] == "u-1"
        assert d["added_at"] == "2026-01-01T00:00:00Z"
        assert d["added_by"] == "u-admin"

    def test_no_role_field_in_model_dump(self):
        member = TeamMember(tenant_id="t-1", team_id="tm-1", user_id="u-1")
        d = member.to_api_response()
        assert "role" not in d

    def test_no_role_attribute_on_model(self):
        member = TeamMember(tenant_id="t-1", team_id="tm-1", user_id="u-1")
        assert not hasattr(member, "role")

    def test_model_validate_round_trip(self):
        original = TeamMember(
            tenant_id="t-1",
            team_id="tm-1",
            user_id="u-1",
            added_at="2026-01-01T00:00:00Z",
            added_by="u-admin",
        )
        restored = TeamMember.model_validate(original.to_api_response())
        assert restored.tenant_id == original.tenant_id
        assert restored.team_id == original.team_id
        assert restored.user_id == original.user_id
        assert restored.added_at == original.added_at
        assert restored.added_by == original.added_by


# ===========================================================================
# 4. CreateTeamRequest has no id field
# ===========================================================================


class TestCreateTeamRequest:
    def test_no_id_field(self):
        request = CreateTeamRequest(name="My Team")
        assert not hasattr(request, "team_id")

    def test_from_dict_rejects_unknown_fields(self):
        import pydantic
        import pytest

        with pytest.raises(pydantic.ValidationError):
            CreateTeamRequest.model_validate({"name": "My Team", "teamId": "should-be-rejected"})


# ===========================================================================
# 5. TeamsRepository.create_team — creates item with TEAM# prefix
# ===========================================================================


class TestRepositoryCreateTeam:
    @mock_aws
    def test_create_team_stores_with_team_prefix(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-create-1", name="Created Team")
        result = repo.create_team(team, USER_ID)

        assert result.team_id == "tm-create-1"
        assert result.created_by == USER_ID
        assert result.version == 1

        # Verify DynamoDB item has TEAM# prefix
        items = table.scan()["Items"]
        assert len(items) == 1
        item = items[0]
        assert item["PK"] == f"TENANT#{TENANT_ID}#TEAM#tm-create-1"
        assert item["SK"] == "METADATA"
        assert item["GSI1PK"] == f"TENANT#{TENANT_ID}#TEAMS"
        assert item["GSI1SK"] == "TEAM#tm-create-1"

    @mock_aws
    def test_create_team_raises_conflict_on_duplicate(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-dup")
        repo.create_team(team, USER_ID)

        with pytest.raises(ConflictError):
            team2 = _make_team(team_id="tm-dup", name="Duplicate")
            repo.create_team(team2, USER_ID)


# ===========================================================================
# 6. TeamsRepository.get_team — retrieves by ID
# ===========================================================================


class TestRepositoryGetTeam:
    @mock_aws
    def test_get_team_returns_existing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-get-1", name="Get Team")
        repo.create_team(team, USER_ID)

        result = repo.get_team("tm-get-1")
        assert result is not None
        assert result.team_id == "tm-get-1"
        assert result.name == "Get Team"

    @mock_aws
    def test_get_team_returns_none_when_not_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        result = repo.get_team("tm-nonexistent")
        assert result is None


# ===========================================================================
# 7. TeamsRepository.update_team — updates with version increment
# ===========================================================================


class TestRepositoryUpdateTeam:
    @mock_aws
    def test_update_team_increments_version(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-upd-1")
        repo.create_team(team, USER_ID)

        updated = repo.update_team("tm-upd-1", {"name": "Updated Name"}, "u-updater")
        assert updated.version == 2
        assert updated.updated_by == "u-updater"

    @mock_aws
    def test_update_team_raises_not_found_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        with pytest.raises(NotFoundError):
            repo.update_team("tm-missing", {"name": "X"}, "u-1")


# ===========================================================================
# 8. TeamsRepository.update_team with expected_version — optimistic locking
# ===========================================================================


class TestRepositoryOptimisticLocking:
    @mock_aws
    def test_update_with_correct_expected_version_succeeds(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-lock-1")
        repo.create_team(team, USER_ID)

        updated = repo.update_team(
            "tm-lock-1",
            {"name": "V2"},
            "u-1",
            expected_version=1,
        )
        assert updated.version == 2

    @mock_aws
    def test_update_with_wrong_expected_version_raises(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-lock-2")
        repo.create_team(team, USER_ID)

        with pytest.raises(NotFoundError, match="version mismatch"):
            repo.update_team("tm-lock-2", {"name": "V2"}, "u-1", expected_version=99)


# ===========================================================================
# 9. TeamsRepository.soft_delete_team — sets status, TTL, scheduledPurgeAt
# ===========================================================================


class TestRepositorySoftDelete:
    @mock_aws
    def test_soft_delete_sets_deletion_metadata(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-del-1")
        repo.create_team(team, USER_ID)

        deleted = repo.soft_delete_team("tm-del-1", "u-deleter")
        assert deleted.status == "deleted"
        assert deleted.deleted_at is not None
        assert deleted.deleted_by == "u-deleter"
        assert deleted.scheduled_purge_at is not None

    @mock_aws
    def test_soft_delete_sets_ttl(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-del-ttl")
        repo.create_team(team, USER_ID)
        repo.soft_delete_team("tm-del-ttl", "u-deleter")

        # Verify TTL is set in the raw DynamoDB item
        item = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}#TEAM#tm-del-ttl",
                "SK": "METADATA",
            }
        )["Item"]
        assert "ttl" in item
        assert int(item["ttl"]) > 0

    @mock_aws
    def test_soft_delete_increments_version(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-del-ver")
        repo.create_team(team, USER_ID)

        deleted = repo.soft_delete_team("tm-del-ver", "u-deleter")
        assert deleted.version == 2


# ===========================================================================
# 10. TeamsRepository.restore_team — clears deletion metadata
# ===========================================================================


class TestRepositoryRestoreTeam:
    @mock_aws
    def test_restore_clears_deletion_metadata(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-restore-1")
        repo.create_team(team, USER_ID)
        repo.soft_delete_team("tm-restore-1", "u-deleter")

        restored = repo.restore_team("tm-restore-1", "u-restorer")
        assert restored.status == "active"
        assert restored.deleted_at is None
        assert restored.deleted_by is None
        assert restored.scheduled_purge_at is None

    @mock_aws
    def test_restore_removes_ttl_from_dynamodb(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-restore-ttl")
        repo.create_team(team, USER_ID)
        repo.soft_delete_team("tm-restore-ttl", "u-deleter")
        repo.restore_team("tm-restore-ttl", "u-restorer")

        item = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}#TEAM#tm-restore-ttl",
                "SK": "METADATA",
            }
        )["Item"]
        assert "ttl" not in item
        assert "deleted_at" not in item
        assert "deleted_by" not in item
        assert "scheduled_purge_at" not in item

    @mock_aws
    def test_restore_increments_version(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        team = _make_team(team_id="tm-restore-ver")
        repo.create_team(team, USER_ID)
        repo.soft_delete_team("tm-restore-ver", "u-deleter")

        restored = repo.restore_team("tm-restore-ver", "u-restorer")
        # create=v1, soft_delete=v2, restore=v3
        assert restored.version == 3

    @mock_aws
    def test_restore_raises_not_found_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        with pytest.raises(NotFoundError):
            repo.restore_team("tm-nonexistent", "u-1")


# ===========================================================================
# 11. TeamsRepository.list_teams — pagination, visibility filter, includeDeleted
# ===========================================================================


class TestRepositoryListTeams:
    @mock_aws
    def test_list_teams_returns_active_by_default(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-active-1", name="Active 1"), USER_ID)
        repo.create_team(_make_team(team_id="tm-active-2", name="Active 2"), USER_ID)
        repo.create_team(_make_team(team_id="tm-deleted", name="Deleted"), USER_ID)
        repo.soft_delete_team("tm-deleted", USER_ID)

        teams, token = repo.list_teams()
        team_ids = [t.team_id for t in teams]
        assert "tm-active-1" in team_ids
        assert "tm-active-2" in team_ids
        assert "tm-deleted" not in team_ids

    @mock_aws
    def test_list_teams_include_deleted(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-a1"), USER_ID)
        repo.create_team(_make_team(team_id="tm-d1"), USER_ID)
        repo.soft_delete_team("tm-d1", USER_ID)

        teams, _ = repo.list_teams(include_deleted=True)
        team_ids = [t.team_id for t in teams]
        assert "tm-a1" in team_ids
        assert "tm-d1" in team_ids

    @mock_aws
    def test_list_teams_visibility_filter(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-pub", visibility="public"), USER_ID)
        repo.create_team(_make_team(team_id="tm-priv", visibility="private"), USER_ID)

        public_teams, _ = repo.list_teams(visibility="public")
        public_ids = [t.team_id for t in public_teams]
        assert "tm-pub" in public_ids
        assert "tm-priv" not in public_ids

        private_teams, _ = repo.list_teams(visibility="private")
        private_ids = [t.team_id for t in private_teams]
        assert "tm-priv" in private_ids
        assert "tm-pub" not in private_ids

    @mock_aws
    def test_list_teams_pagination(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        for i in range(5):
            repo.create_team(_make_team(team_id=f"tm-page-{i}"), USER_ID)

        # Fetch with limit=2
        page1, token1 = repo.list_teams(limit=2)
        assert len(page1) == 2
        assert token1 is not None

        # Token is base64-encoded JSON
        decoded = json.loads(base64.b64decode(token1).decode())
        assert "GSI1PK" in decoded

        # Fetch next page
        page2, token2 = repo.list_teams(limit=2, next_token=token1)
        assert len(page2) == 2

    @mock_aws
    def test_list_teams_empty_returns_empty_list(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        teams, token = repo.list_teams()
        assert teams == []
        assert token is None


# ===========================================================================
# 12. TeamsRepository.add_member — creates member record, increments memberCount
# ===========================================================================


class TestRepositoryAddMember:
    @mock_aws
    def test_add_member_creates_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-mem-1"), USER_ID)
        member = repo.add_member("tm-mem-1", "u-member-1", "u-admin")

        assert member.team_id == "tm-mem-1"
        assert member.user_id == "u-member-1"
        assert member.added_by == "u-admin"
        assert member.added_at != ""

    @mock_aws
    def test_add_member_increments_member_count(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-mem-cnt"), USER_ID)
        repo.add_member("tm-mem-cnt", "u-m1", "u-admin")
        repo.add_member("tm-mem-cnt", "u-m2", "u-admin")

        team = repo.get_team("tm-mem-cnt")
        assert team is not None
        assert team.member_count == 2

    @mock_aws
    def test_add_member_stores_with_member_prefix(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-mem-pk"), USER_ID)
        repo.add_member("tm-mem-pk", "u-check", "u-admin")

        item = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}#TEAM#tm-mem-pk",
                "SK": "MEMBER#u-check",
            }
        )["Item"]
        assert item["user_id"] == "u-check"


# ===========================================================================
# 13. TeamsRepository.remove_member — deletes member record, decrements memberCount
# ===========================================================================


class TestRepositoryRemoveMember:
    @mock_aws
    def test_remove_member_deletes_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-rm-1"), USER_ID)
        repo.add_member("tm-rm-1", "u-remove-me", "u-admin")
        repo.remove_member("tm-rm-1", "u-remove-me")

        member = repo.get_member("tm-rm-1", "u-remove-me")
        assert member is None

    @mock_aws
    def test_remove_member_decrements_member_count(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-rm-cnt"), USER_ID)
        repo.add_member("tm-rm-cnt", "u-m1", "u-admin")
        repo.add_member("tm-rm-cnt", "u-m2", "u-admin")
        repo.remove_member("tm-rm-cnt", "u-m1")

        team = repo.get_team("tm-rm-cnt")
        assert team is not None
        assert team.member_count == 1


# ===========================================================================
# 14. TeamsRepository.list_members — pagination with cursor
# ===========================================================================


class TestRepositoryListMembers:
    @mock_aws
    def test_list_members_returns_all(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-lm-1"), USER_ID)
        repo.add_member("tm-lm-1", "u-a", "u-admin")
        repo.add_member("tm-lm-1", "u-b", "u-admin")
        repo.add_member("tm-lm-1", "u-c", "u-admin")

        members, token = repo.list_members("tm-lm-1")
        user_ids = [m.user_id for m in members]
        assert len(user_ids) == 3
        assert set(user_ids) == {"u-a", "u-b", "u-c"}
        assert token is None

    @mock_aws
    def test_list_members_pagination(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-lm-pg"), USER_ID)
        for i in range(5):
            repo.add_member("tm-lm-pg", f"u-pg-{i}", "u-admin")

        page1, token1 = repo.list_members("tm-lm-pg", limit=2)
        assert len(page1) == 2
        assert token1 is not None

        page2, token2 = repo.list_members("tm-lm-pg", limit=2, next_token=token1)
        assert len(page2) == 2

        # Collect all members across pages
        all_members = []
        token = None
        while True:
            members, token = repo.list_members("tm-lm-pg", limit=2, next_token=token)
            all_members.extend(members)
            if token is None:
                break
        assert len(all_members) == 5

    @mock_aws
    def test_list_members_empty_team(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        repo = _make_repo(dynamodb_resource=dynamodb)

        repo.create_team(_make_team(team_id="tm-lm-empty"), USER_ID)

        members, token = repo.list_members("tm-lm-empty")
        assert members == []
        assert token is None
