"""A caller who reaches a collection through an on-behalf-of call keeps their team and admin reach.

Search checks that the searching user may read a collection with a signed call that names the
user (``search/infra/collection_access_gateway.py``). The custom authorizer turns the relayed
``X-On-Behalf-Of-Teams`` and ``X-On-Behalf-Of-Admin`` headers into the ``teams`` and
``permissions`` fields of the request context (``test_authorizer_service_enforcement.py``).
These tests start from that context as API Gateway hands it to Collections and follow it
through the shared request context and the Collections caller builder to the access decision.
"""

from __future__ import annotations

import pytest
from domain.access import caller_from_context
from domain.errors import CollectionNotFoundError
from domain.models import Grant, GranteeKind, GrantLevel, Owner, OwnerKind

from shared_utilities.middleware import _build_request_context
from shared_utilities.service_signing import (
    ON_BEHALF_OF_ADMIN_HEADER,
    ON_BEHALF_OF_TEAMS_HEADER,
    on_behalf_of_context_headers,
)

from .service_support import OWNER, caller, grant_to
from .support import TENANT


def _context_after_the_authorizer(headers: dict[str, str], *, user: str = "u-reader"):
    """The request context of an on-behalf-of ``GET /collections/{id}`` from Search.

    Mirrors what the IAM strategy and the policy generator emit for it: the service's ceiling
    intersected with ``collections:read``, plus ``collections:admin`` for a relayed admin, and
    the relayed teams as the comma-separated ``teams`` field.
    """
    permissions = ["collections:read"]
    if headers.get(ON_BEHALF_OF_ADMIN_HEADER) == "true":
        permissions.append("collections:admin")
    authorizer = {
        "userId": user,
        "principalId": "search-service",
        "principalType": "service",
        "tenantId": TENANT,
        "teams": headers.get(ON_BEHALF_OF_TEAMS_HEADER, ""),
        "permissions": ",".join(permissions),
    }
    return _build_request_context({"requestContext": {"authorizer": authorizer}, "headers": {}})


def _reads(service, headers, collection_id, **kwargs) -> bool:
    caller = caller_from_context(_context_after_the_authorizer(headers, **kwargs))
    try:
        service.get(caller, collection_id)
    except CollectionNotFoundError:
        return False
    return True


@pytest.fixture
def private(service):
    return service.create(OWNER, name="Private").collection.collection_id


class TestTeamGranted:
    def test_a_team_grant_is_readable_when_the_teams_are_relayed(self, service, repo, private):
        repo.set_grant(
            private,
            _team_grant("team-a"),
            updated_by="u-owner",
        )
        relayed = on_behalf_of_context_headers(["team-a"])
        assert _reads(service, relayed, private) is True

    def test_it_is_hidden_without_the_relay(self, service, repo, private):
        repo.set_grant(private, _team_grant("team-a"), updated_by="u-owner")
        assert _reads(service, {}, private) is False

    def test_another_team_does_not_reach_it(self, service, repo, private):
        repo.set_grant(private, _team_grant("team-a"), updated_by="u-owner")
        assert _reads(service, on_behalf_of_context_headers(["team-b"]), private) is False


class TestTeamOwned:
    def test_a_member_of_the_owning_team_reads_it(self, service):
        made = service.create(
            _member("u-owner", "team-a"), name="Team", owner=Owner(kind=OwnerKind.TEAM, id="team-a")
        ).collection.collection_id
        assert _reads(service, on_behalf_of_context_headers(["team-a"]), made) is True
        assert _reads(service, {}, made) is False


class TestTenantAdmin:
    def test_a_relayed_tenant_admin_reads_any_collection(self, service, private):
        headers = on_behalf_of_context_headers([], is_tenant_admin=True)
        assert _reads(service, headers, private) is True

    def test_without_the_flag_the_same_user_does_not(self, service, private):
        assert _reads(service, on_behalf_of_context_headers([]), private) is False


class TestNoAccess:
    def test_teams_and_grants_of_others_open_nothing(self, service, repo, private):
        grant_to(repo, private, "someone-else")
        headers = on_behalf_of_context_headers(["team-x"])
        assert _reads(service, headers, private) is False

    def test_a_directly_granted_user_still_reads_it_with_no_relay(self, service, repo, private):
        grant_to(repo, private, "u-reader")
        assert _reads(service, {}, private) is True


def _team_grant(team_id: str):
    return Grant(
        grantee_kind=GranteeKind.TEAM,
        grantee_id=team_id,
        level=GrantLevel.VIEWER,
        granted_by="u-owner",
    )


def _member(user_id: str, team_id: str):
    return caller(user_id, teams=(team_id,))
