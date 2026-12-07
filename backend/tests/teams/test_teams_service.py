"""Unit tests for TeamsService (Teams table only; no Cognito mirror).

Tests cover:
1. TeamsService.create_team: auto-add creator as member, member count
2. TeamsService.delete_team: soft-delete, idempotency for already-deleted
5. TeamsService.restore_team: success, ValidationError for non-deleted
6. Event publishing: verify events for create, update, delete, restore, add_member,
   remove_member, update_permission_sets
7. Event publishing failure: mock publisher to raise, verify operation still succeeds

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from shared_utilities.exceptions import (
    ValidationError,
)
from teams.api.models import CreateTeamRequest, UpdateTeamRequest
from teams.domain.services import TeamsService
from teams.infra.repositories import TeamsRepository

TABLE_NAME = "test-teams-table"
TENANT_ID = "t-test-tenant"
USER_ID = "u-creator"
EVENT_BUS_NAME = "test-event-bus"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_table():
    """Create the mocked DynamoDB auth table with GSI1."""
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


def _make_service(dynamodb_resource, *_unused):
    """Build a TeamsService over a moto-backed repository."""
    repo = TeamsRepository(
        table_name=TABLE_NAME,
        tenant_id=TENANT_ID,
        dynamodb_resource=dynamodb_resource,
    )
    return TeamsService(repository=repo)


# ===========================================================================
# TeamsService tests
# ===========================================================================


# ===========================================================================
# 2. TeamsService.create_team — dual-store flow
# ===========================================================================


class TestServiceCreateTeam:
    @mock_aws
    def test_create_team_dual_store_success(self):
        """A created team is active, versioned, and records its creator."""
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Content Team", description="Manages content")
        team = service.create_team(request, USER_ID)

        assert team.name == "Content Team"
        assert team.status == "active"
        assert team.version == 1
        assert team.created_by == USER_ID

    @mock_aws
    def test_create_team_auto_adds_creator_as_member(self):
        """Creator is automatically added as member (memberCount == 1)."""
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Auto Member Team")
        team = service.create_team(request, USER_ID)

        # Re-fetch team to get updated memberCount
        fetched = service.get_team(team.team_id)
        assert fetched.member_count == 1

    @mock_aws
    def test_create_team_response_member_count_matches_persisted(self):
        """The create RESPONSE reports memberCount == 1 (no create-vs-read drift):
        create_team re-reads after adding the creator, so the returned object's
        member_count matches the stored value rather than the pre-increment 0."""
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        service = _make_service(dynamodb)

        team = service.create_team(CreateTeamRequest(name="Count Team"), USER_ID)

        # The RETURNED object (what the route serializes) already reflects count 1.
        assert team.member_count == 1
        # Happy path → the create response carries creatorMembershipFailed=false.
        assert team.creator_membership_failed is False
        assert team.to_api_response()["creator_membership_failed"] is False
        # A subsequent get_team must NOT carry the transient marker (None → dropped).
        fetched = service.get_team(team.team_id)
        assert fetched.creator_membership_failed is None
        assert "creator_membership_failed" not in fetched.to_api_response()

    @mock_aws
    def test_remove_member_twice_does_not_go_negative(self):
        """Double-remove is idempotent and never drives member_count below 0."""
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        service = _make_service(dynamodb)

        team = service.create_team(CreateTeamRequest(name="Remove Team"), USER_ID)
        assert service.get_team(team.team_id).member_count == 1

        # Remove the creator, then remove again (idempotent).
        service.remove_member(team.team_id, USER_ID, removed_by=USER_ID)
        service.remove_member(team.team_id, USER_ID, removed_by=USER_ID)

        assert service.get_team(team.team_id).member_count == 0


# ===========================================================================
# 4. TeamsService.delete_team — soft-delete and idempotency
# ===========================================================================


class TestServiceDeleteTeam:
    @mock_aws
    def test_delete_team_soft_deletes(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Delete Me")
        team = service.create_team(request, USER_ID)

        deleted = service.delete_team(team.team_id, USER_ID)
        assert deleted.status == "deleted"
        assert deleted.scheduled_purge_at is not None

    @mock_aws
    def test_delete_already_deleted_returns_existing(self):
        """Soft-delete idempotency: already deleted returns existing without modification."""
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Idempotent Delete")
        team = service.create_team(request, USER_ID)

        first_delete = service.delete_team(team.team_id, USER_ID)
        second_delete = service.delete_team(team.team_id, USER_ID)

        # Second delete returns the same deleted team without re-deleting
        assert second_delete.status == "deleted"
        assert second_delete.deleted_at == first_delete.deleted_at


# ===========================================================================
# 5. TeamsService.restore_team — success and ValidationError
# ===========================================================================


class TestServiceRestoreTeam:
    @mock_aws
    def test_restore_deleted_team_succeeds(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Restore Me")
        team = service.create_team(request, USER_ID)
        service.delete_team(team.team_id, USER_ID)

        restored = service.restore_team(team.team_id, USER_ID)
        assert restored.status == "active"
        assert restored.deleted_at is None

    @mock_aws
    def test_restore_non_deleted_team_raises_validation_error(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        request = CreateTeamRequest(name="Active Team")
        team = service.create_team(request, USER_ID)

        with pytest.raises(ValidationError, match="not deleted"):
            service.restore_team(team.team_id, USER_ID)


# ===========================================================================
# 6. Event publishing for all 7 event types
# ===========================================================================


class TestEventPublishing:
    @mock_aws
    def test_create_team_publishes_team_created_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.create_team(CreateTeamRequest(name="Event Team"), USER_ID)

            # Find the TeamCreated event call
            calls = mock_pub.call_args_list
            created_calls = [c for c in calls if type(c.args[0]).__name__ == "TeamCreated"]
            assert len(created_calls) >= 1

    @mock_aws
    def test_update_team_publishes_team_updated_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Update Event"), USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.update_team(team.team_id, UpdateTeamRequest(name="Updated"), USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamUpdated"

    @mock_aws
    def test_delete_team_publishes_team_deleted_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Delete Event"), USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.delete_team(team.team_id, USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamDeleted"

    @mock_aws
    def test_restore_team_publishes_team_restored_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Restore Event"), USER_ID)
        service.delete_team(team.team_id, USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.restore_team(team.team_id, USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamRestored"

    @mock_aws
    def test_add_member_publishes_team_member_added_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        # Create a second user for adding

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Member Event"), USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.add_member(team.team_id, "u-member-new", added_by=USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamMemberAdded"

    @mock_aws
    def test_remove_member_publishes_team_member_removed_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Remove Event"), USER_ID)
        service.add_member(team.team_id, "u-remove-me", added_by=USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.remove_member(team.team_id, "u-remove-me", removed_by=USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamMemberRemoved"

    @mock_aws
    def test_update_permission_sets_publishes_event(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="PS Event"), USER_ID)

        with patch("teams.domain.services.publish_event") as mock_pub:
            service.update_permission_sets(team.team_id, ["ps-editor", "ps-viewer"], USER_ID)

            mock_pub.assert_called_once()
            event = mock_pub.call_args.args[0]
            assert type(event).__name__ == "TeamPermissionsUpdated"


# ===========================================================================
# 7. Event publishing failure does not fail primary operation
# ===========================================================================


class TestEventPublishingFailure:
    @mock_aws
    def test_create_team_succeeds_when_event_publishing_fails(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)

        # publish_event raises but create_team should still succeed
        with patch(
            "teams.domain.services.publish_event", side_effect=RuntimeError("EventBridge down")
        ):
            team = service.create_team(CreateTeamRequest(name="Resilient Team"), USER_ID)
            assert team.name == "Resilient Team"
            assert team.status == "active"

    @mock_aws
    def test_update_team_succeeds_when_event_publishing_fails(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Update Resilient"), USER_ID)

        # Now make publish_event fail
        with patch(
            "teams.domain.services.publish_event", side_effect=RuntimeError("EventBridge down")
        ):
            updated = service.update_team(
                team.team_id, UpdateTeamRequest(name="Still Works"), USER_ID
            )
            assert updated.name == "Still Works"

    @mock_aws
    def test_delete_team_succeeds_when_event_publishing_fails(self):
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

        service = _make_service(dynamodb)
        team = service.create_team(CreateTeamRequest(name="Delete Resilient"), USER_ID)

        with patch(
            "teams.domain.services.publish_event", side_effect=RuntimeError("EventBridge down")
        ):
            deleted = service.delete_team(team.team_id, USER_ID)
            assert deleted.status == "deleted"


class TestMembershipMultiTeam:
    """A user can belong to many teams within the tenant; pre-token reads the
    member's-teams projection row to build custom:teams."""

    @mock_aws
    def test_user_can_belong_to_multiple_teams(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        service = _make_service(dynamodb)

        team_a = service.create_team(CreateTeamRequest(name="Team A"), USER_ID)
        team_b = service.create_team(CreateTeamRequest(name="Team B"), USER_ID)

        # Same user added to BOTH teams — no single-team constraint.
        service.add_member(team_a.team_id, USER_ID, added_by=USER_ID)
        service.add_member(team_b.team_id, USER_ID, added_by=USER_ID)

        # Both memberships persist.
        members_a, _ = service.repository.list_members(team_a.team_id, limit=10)
        members_b, _ = service.repository.list_members(team_b.team_id, limit=10)
        assert any(m.user_id == USER_ID for m in members_a)
        assert any(m.user_id == USER_ID for m in members_b)
