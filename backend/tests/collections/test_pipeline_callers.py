"""A pipeline node as a Collections caller: as its run-as team, or as itself (design:
pipeline-run-as). The authorizer says which through ``actor_kind``; these tests cover what
Collections then builds and what that caller may do, on rows read from a moto table.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from domain.access import (
    CALLER_SERVICE,
    CALLER_TEAM,
    CALLER_USER,
    Caller,
    caller_from_context,
)
from domain.errors import CollectionNotFoundError, CollectionValidationError, NotTeamMemberError
from domain.models import Grant, GranteeKind, GrantLevel, Owner, OwnerKind

from shared_utilities.exceptions import ForbiddenError

from .service_support import OWNER, build_service, make
from .support import TENANT

SERVICE = Caller("service:pipeline-node", TENANT, kind=CALLER_SERVICE)
TEAM = Caller("team:t-news", TENANT, team_roles={"t-news": "member"}, kind=CALLER_TEAM)


def _ctx(**kw):
    base = {
        "tenant_id": TENANT,
        "user_id": "",
        "teams": [],
        "principal_type": "service",
        "principal_id": "pipeline-node",
        "actor_kind": "",
        "has_permission": lambda _p: True,
    }
    return SimpleNamespace(**{**base, **kw})


class TestTheCallerTheAuthorizerNames:
    def test_the_pipeline_itself(self):
        caller = caller_from_context(_ctx(actor_kind="service"))
        assert (caller.kind, caller.user_id) == (CALLER_SERVICE, "service:pipeline-node")
        assert caller.as_dict()["is_service"] is True
        # never an admin, even when the call carries the admin permission
        assert caller.is_tenant_admin is False

    def test_a_run_as_team_is_a_member_of_exactly_that_team(self):
        caller = caller_from_context(_ctx(actor_kind="team", teams=["t-news"]))
        assert (caller.kind, caller.user_id) == (CALLER_TEAM, "team:t-news")
        assert dict(caller.team_roles) == {"t-news": "member"}
        assert caller.acting_team_id == "t-news"
        assert caller.is_tenant_admin is False and caller.as_dict()["is_service"] is False

    @pytest.mark.parametrize("teams", [[], ["a", "b"]])
    def test_a_team_call_that_names_no_single_team_gets_an_empty_id(self, teams):
        assert caller_from_context(_ctx(actor_kind="team", teams=teams)).user_id == ""

    def test_a_person_behind_the_call_is_an_ordinary_user_caller(self):
        caller = caller_from_context(_ctx(actor_kind="user", user_id="u-1", teams=["t-news"]))
        assert (caller.kind, caller.user_id) == (CALLER_USER, "u-1")
        assert caller.as_dict()["is_service"] is False

    def test_a_user_principal_cannot_claim_to_be_the_service(self):
        caller = caller_from_context(
            _ctx(actor_kind="service", principal_type="user", user_id="", principal_id="u-1")
        )
        assert caller.kind == CALLER_USER and caller.as_dict()["is_service"] is False

    def test_a_service_with_no_actor_kind_is_unchanged(self):
        caller = caller_from_context(_ctx())
        assert (caller.kind, caller.user_id) == (CALLER_USER, "")


def _share_with_everyone(repo, collection_id, level=GrantLevel.VIEWER):
    repo.set_grant(
        collection_id,
        Grant(
            grantee_kind=GranteeKind.TENANT, grantee_id=TENANT, level=level, granted_by="u-owner"
        ),
        updated_by="u-owner",
    )


@pytest.fixture
def service(repo, searcher, depth, scheduler):
    return build_service(repo, searcher, depth, scheduler, tenant_wide_allowed=True)


class TestThePipelineItself:
    def test_a_private_collection_does_not_exist_for_it(self, service):
        private = make(service)
        with pytest.raises(CollectionNotFoundError):
            service.get(SERVICE, private.collection_id)

    def test_it_reads_updates_and_deletes_one_shared_with_everyone(self, service, repo):
        shared = make(service)
        _share_with_everyone(repo, shared.collection_id)
        resolved = service.get(SERVICE, shared.collection_id)
        updated = service.update(
            SERVICE, shared.collection_id, expected_version=resolved.collection.version, name="New"
        )
        assert updated.collection.name == "New"
        assert updated.collection.updated_by == "service:pipeline-node"
        assert service.delete(SERVICE, shared.collection_id).collection.status.value == "deleted"

    def test_what_it_creates_is_the_tenants_and_shared_with_everyone(self, service):
        created = service.create(SERVICE, name="From a pipeline")
        c = created.collection
        assert c.owner == Owner(kind=OwnerKind.TENANT, id=TENANT)
        assert c.grants.tenant[TENANT].level is GrantLevel.EDITOR
        assert c.created_by == "service:pipeline-node"
        # and it can find it again, which is the point of the grant
        assert service.get(SERVICE, c.collection_id).collection.collection_id == c.collection_id

    def test_it_cannot_create_for_a_user_or_a_team(self, service):
        with pytest.raises(ForbiddenError):
            service.create(SERVICE, name="x", owner=Owner(kind=OwnerKind.USER, id="u-owner"))
        with pytest.raises(ForbiddenError):
            service.create(
                SERVICE, name="x", owner=Owner(kind=OwnerKind.USER, id="service:pipeline-node")
            )
        with pytest.raises(NotTeamMemberError):
            service.create(SERVICE, name="x", owner=Owner(kind=OwnerKind.TEAM, id="t-news"))

    def test_it_cannot_create_under_a_private_parent(self, service):
        private = make(service)
        with pytest.raises(CollectionNotFoundError):
            service.create(SERVICE, name="child", parent_id=private.collection_id)

    def test_with_tenant_wide_sharing_off_it_reaches_nothing_and_creates_nothing(
        self, repo, searcher, depth, scheduler
    ):
        off = build_service(repo, searcher, depth, scheduler, tenant_wide_allowed=False)
        shared = make(off)
        _share_with_everyone(repo, shared.collection_id, GrantLevel.EDITOR)
        with pytest.raises(CollectionNotFoundError):
            off.get(SERVICE, shared.collection_id)
        with pytest.raises(CollectionValidationError) as refused:
            off.create(SERVICE, name="x")
        assert refused.value.error_code == "TENANT_WIDE_DISABLED"

    def test_a_person_still_gets_only_the_share_level(self, service, repo):
        shared = make(service)
        _share_with_everyone(repo, shared.collection_id)
        other = Caller("u-other", TENANT)
        assert service.get(other, shared.collection_id).access.level.name == "VIEWER"


class TestARunAsTeam:
    def test_what_it_creates_belongs_to_the_team(self, service):
        created = service.create(TEAM, name="Team reel").collection
        assert created.owner == Owner(kind=OwnerKind.TEAM, id="t-news")
        assert not created.grants.tenant

    def test_it_edits_but_cannot_delete_what_the_team_owns(self, service):
        owned = service.create(
            Caller("u-lead", TENANT, team_roles={"t-news": "owner"}),
            name="Owned",
            owner=Owner(kind=OwnerKind.TEAM, id="t-news"),
        ).collection
        resolved = service.get(TEAM, owned.collection_id)
        assert resolved.access.level.name == "EDITOR" and resolved.access.can_delete is False
        with pytest.raises(ForbiddenError):
            service.delete(TEAM, owned.collection_id)

    def test_another_teams_or_a_persons_collection_does_not_exist_for_it(self, service):
        private = make(service, who=OWNER)
        with pytest.raises(CollectionNotFoundError):
            service.get(TEAM, private.collection_id)

    def test_it_cannot_create_for_a_user_by_naming_its_own_id(self, service):
        with pytest.raises(ForbiddenError):
            service.create(TEAM, name="x", owner=Owner(kind=OwnerKind.USER, id="team:t-news"))


class TestTheItemRoutesCaller:
    """``routes._runtime.caller_from_context`` builds the item routes' caller. It follows the
    same rule, so a pipeline is the same caller on ``/collections`` and on ``/items``."""

    @staticmethod
    def _build(monkeypatch, **kw):
        from routes import _runtime

        monkeypatch.setattr(_runtime.container, "team_roles_for", lambda ctx: {"t-x": "owner"})
        return _runtime.caller_from_context(_ctx(**kw))

    def test_the_pipeline_itself(self, monkeypatch):
        caller = self._build(monkeypatch, actor_kind="service")
        assert caller.user_id == "service:pipeline-node" and caller.is_service is True
        assert caller.is_tenant_admin is False and caller.team_roles == {}
        assert caller.as_dict()["is_service"] is True

    def test_a_run_as_team(self, monkeypatch):
        caller = self._build(monkeypatch, actor_kind="team", teams=["t-news"])
        assert caller.user_id == "team:t-news" and caller.team_roles == {"t-news": "member"}
        assert caller.is_service is False and caller.is_tenant_admin is False

    def test_a_person_is_built_as_before(self, monkeypatch):
        caller = self._build(monkeypatch, actor_kind="user", user_id="u-1")
        assert caller.user_id == "u-1" and caller.team_roles == {"t-x": "owner"}
        assert caller.is_service is False
