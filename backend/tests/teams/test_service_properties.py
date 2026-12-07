"""Property-based tests for TeamsService member count integrity.

Member Count Integrity
- After a sequence of add/remove member operations, team.memberCount equals the actual
  count of member records in DynamoDB.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from teams.api.models import CreateTeamRequest
from teams.domain.services import TeamsService
from teams.infra.repositories import TeamsRepository

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TABLE_NAME = "test-teams-table"
TENANT_ID = "t-prop-test"
EVENT_BUS_NAME = "test-events"

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_team_name = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd")),
)

_description = st.text(
    min_size=0,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd", "Zs")),
)

_department = st.text(
    min_size=0,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N")),
)

_visibility = st.sampled_from(["public", "private"])

_user_id = st.from_regex(r"u-[a-z0-9]{4,8}", fullmatch=True)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_table(dynamodb_resource):
    """Create the mocked DynamoDB auth table with GSI1."""
    return dynamodb_resource.create_table(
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


def _build_service(dynamodb_resource):
    """Build a TeamsService over a moto-backed repository."""
    repo = TeamsRepository(
        table_name=TABLE_NAME,
        tenant_id=TENANT_ID,
        dynamodb_resource=dynamodb_resource,
    )
    return TeamsService(repository=repo)


def _member_ops_strategy():
    """Generate a sequence of add/remove member operations.

    Generates a list of distinct user IDs, then creates a sequence of
    add/remove operations that is valid (never removes a user not yet added).
    """
    return st.lists(
        st.from_regex(r"u-m[a-z0-9]{3,6}", fullmatch=True),
        min_size=1,
        max_size=8,
        unique=True,
    ).flatmap(
        lambda users: st.lists(
            st.tuples(
                st.sampled_from(["add", "remove"]),
                st.sampled_from(users),
            ),
            min_size=1,
            max_size=15,
        )
    )


class TestMemberCountIntegrity:
    """Member Count Integrity.

    After a sequence of add/remove member operations, team.memberCount
    equals the actual count of member records in DynamoDB.

    """

    @settings(max_examples=20, deadline=None)
    @given(
        ops=_member_ops_strategy(),
    )
    @mock_aws
    def test_member_count_matches_actual_records(
        self,
        ops: list[tuple[str, str]],
    ):
        """

        After applying a sequence of add/remove operations, the team's
        memberCount field must equal the actual count of MEMBER# records
        in DynamoDB.
        """
        os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
        os.environ["EVENT_BUS_NAME"] = EVENT_BUS_NAME

        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = _create_table(dynamodb)

        events_client = boto3.client("events", region_name="us-east-1")
        events_client.create_event_bus(Name=EVENT_BUS_NAME)

        service = _build_service(dynamodb)

        # Create a team first
        request = CreateTeamRequest(name="CountTeam", visibility="public")
        team = service.create_team(request, "u-creator")
        team_id = team.team_id

        # Track which users are currently members (creator is auto-added)
        current_members: set[str] = {"u-creator"}

        # Apply operations
        for action, user_id in ops:
            if action == "add" and user_id not in current_members:
                try:
                    service.add_member(team_id, user_id, added_by="u-creator")
                    current_members.add(user_id)
                except Exception:
                    pass  # Skip if add fails for any reason

            elif action == "remove" and user_id in current_members:
                try:
                    service.remove_member(team_id, user_id, removed_by="u-creator")
                    current_members.discard(user_id)
                except Exception:
                    pass  # Skip if remove fails for any reason

        # Verify: team.memberCount == actual member records
        updated_team = service.repository.get_team(team_id)
        assert updated_team is not None

        # Count actual MEMBER# records in DynamoDB
        from shared_utilities.tenant_keys import team_pk

        pk = team_pk(TENANT_ID, team_id)

        response = table.query(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :prefix)",
            ExpressionAttributeValues={
                ":pk": pk,
                ":prefix": "MEMBER#",
            },
        )
        actual_member_count = len(response.get("Items", []))

        assert updated_team.member_count == actual_member_count, (
            f"team.memberCount ({updated_team.member_count}) must equal "
            f"actual member records ({actual_member_count}). "
            f"Current tracked members: {current_members}"
        )

        # Also verify it matches our tracked set
        assert actual_member_count == len(current_members), (
            f"Actual member records ({actual_member_count}) must equal "
            f"tracked members ({len(current_members)}): {current_members}"
        )
