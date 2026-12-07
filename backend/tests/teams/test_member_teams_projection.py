"""The member's-teams projection, and who may join a tenant's teams.

Pre-token builds ``custom:teams`` and the team permissions from one row per
member, ``PK=TENANT#{t}#USER#{u}, SK=TEAMS`` (``team_ids``), instead of Cognito
groups, which are shared by every tenant (ML-001). The row must always hold
exactly the user's ACTIVE teams in that tenant.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from shared_utilities.exceptions import NotFoundError, ValidationError  # noqa: E402
from teams.domain.models import TeamMetadata  # noqa: E402
from teams.domain.services import TeamsService  # noqa: E402
from teams.infra.repositories import TeamsRepository, user_teams_key  # noqa: E402

TABLE = "test-teams-projection"
TENANT = "t-proj"


def _table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName=TABLE,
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


def _repo(tenant: str = TENANT) -> TeamsRepository:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return TeamsRepository(table_name=TABLE, tenant_id=tenant, dynamodb_resource=ddb)


def _team(repo: TeamsRepository, team_id: str) -> None:
    repo.create_team(TeamMetadata(tenant_id=repo.tenant_id, team_id=team_id, name=team_id), "u0")


@pytest.fixture
def repo():
    with mock_aws():
        _table()
        r = _repo()
        _team(r, "team_a")
        _team(r, "team_b")
        yield r


class TestProjection:
    def test_add_and_remove_keep_it_exact(self, repo):
        repo.add_member("team_a", "u1", added_by="u0")
        repo.add_member("team_b", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == ["team_a", "team_b"]

        repo.remove_member("team_a", "u1")
        assert repo.list_user_team_ids("u1") == ["team_b"]
        repo.remove_member("team_b", "u1")
        assert repo.list_user_team_ids("u1") == []

    def test_a_duplicate_add_or_remove_is_harmless(self, repo):
        repo.add_member("team_a", "u1", added_by="u0")
        repo.add_member("team_a", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == ["team_a"]
        repo.remove_member("team_a", "u1")
        repo.remove_member("team_a", "u1")
        assert repo.list_user_team_ids("u1") == []

    def test_it_is_per_tenant(self, repo):
        other = _repo("t-other")
        _team(other, "team_x")
        other.add_member("team_x", "u1", added_by="u0")
        repo.add_member("team_a", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == ["team_a"]
        assert other.list_user_team_ids("u1") == ["team_x"]

    def test_soft_delete_drops_the_team_and_restore_puts_it_back(self, repo):
        repo.add_member("team_a", "u1", added_by="u0")
        repo.add_member("team_a", "u2", added_by="u0")
        repo.add_member("team_b", "u1", added_by="u0")

        repo.soft_delete_team("team_a", "u0")
        assert repo.list_user_team_ids("u1") == ["team_b"]
        assert repo.list_user_team_ids("u2") == []
        # Membership rows survive the soft delete.
        assert {m.user_id for m in repo.list_members("team_a")[0]} == {"u1", "u2"}

        repo.restore_team("team_a", "u0")
        assert repo.list_user_team_ids("u1") == ["team_a", "team_b"]
        assert repo.list_user_team_ids("u2") == ["team_a"]

    def test_permanent_delete_removes_the_team(self, repo):
        repo.add_member("team_a", "u1", added_by="u0")
        repo.delete_team_permanently("team_a")
        assert repo.list_user_team_ids("u1") == []

    def test_tenant_erasure_leaves_no_projection_rows(self, repo):
        repo.add_member("team_a", "u1", added_by="u0")
        repo.add_member("team_b", "u2", added_by="u0")
        repo.erase_tenant_teams()
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        for user in ("u1", "u2"):
            assert "Item" not in table.get_item(Key=user_teams_key(TENANT, user))


class _Members:
    def __init__(self, *members: tuple[str, str]) -> None:
        self._members = set(members)

    def is_member(self, user_id: str, tenant_id: str) -> bool:
        return (user_id, tenant_id) in self._members


class TestWhoMayJoin:
    def _service(self, repo, members=None) -> TeamsService:
        service = TeamsService(repo, members)
        service._publish_event = MagicMock()  # type: ignore[method-assign]
        return service

    def test_a_tenant_member_can_be_added(self, repo):
        self._service(repo, _Members(("u1", TENANT))).add_member("team_a", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == ["team_a"]

    def test_someone_outside_the_tenant_cannot(self, repo):
        service = self._service(repo, _Members(("u1", "t-other")))
        with pytest.raises(ValidationError):
            service.add_member("team_a", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == []

    def test_a_deleted_team_takes_no_members(self, repo):
        repo.soft_delete_team("team_a", "u0")
        service = self._service(repo, _Members(("u1", TENANT)))
        with pytest.raises(NotFoundError):
            service.add_member("team_a", "u1", added_by="u0")
        assert repo.list_user_team_ids("u1") == []


class _Admins:
    """Records each change it is asked about; refuses the ones listed."""

    def __init__(self, *refused) -> None:
        self.refused = set(refused)
        self.asked: list = []

    def guard(self, tenant_id, change):
        from shared_utilities.tenant_admins import LastAdminError

        self.asked.append((tenant_id, change))
        if change in self.refused:
            raise LastAdminError(tenant_id)


class TestLastAdmin:
    """Leaving or deleting a team that is someone's admin route is guarded."""

    def _service(self, repo, admins) -> TeamsService:
        service = TeamsService(repo, admins=admins)
        service._publish_event = MagicMock()  # type: ignore[method-assign]
        return service

    def test_removing_the_last_admin_from_their_team_is_refused(self, repo):
        from shared_utilities.tenant_admins import Change, LastAdminError

        repo.add_member("team_a", "u1", added_by="u0")
        admins = _Admins(Change(team_member=("team_a", "u1")))
        with pytest.raises(LastAdminError):
            self._service(repo, admins).remove_member("team_a", "u1", removed_by="u0")
        assert repo.list_user_team_ids("u1") == ["team_a"]

    def test_deleting_the_last_admin_team_is_refused(self, repo):
        from shared_utilities.tenant_admins import Change, LastAdminError

        admins = _Admins(Change(team="team_a"))
        with pytest.raises(LastAdminError):
            self._service(repo, admins).delete_team("team_a", "u0")
        assert repo.get_team("team_a").status != "deleted"

    def test_other_changes_go_through_after_asking(self, repo):
        from shared_utilities.tenant_admins import Change

        repo.add_member("team_a", "u1", added_by="u0")
        admins = _Admins()
        self._service(repo, admins).remove_member("team_a", "u1", removed_by="u0")
        assert admins.asked == [(TENANT, Change(team_member=("team_a", "u1")))]
