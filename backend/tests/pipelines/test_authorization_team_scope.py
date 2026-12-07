"""Team-scope boundary tests.

The boundary: grants on a team-scoped pipeline take effect
ONLY for members of the owning team. Scope bounds grant reach, confers
nothing — membership alone still confers nothing.

Covers:
- The team-scope matrix: member + grant → allow; member without grant → deny;
  non-member with matching individual grant → deny; non-member with matching
  tag grant → deny; tenant-scoped pipelines unaffected; scope flip
  immediately narrows/widens reach.
- The filter compiler's team-scope conjunct — tenant-scoped OR
  team_id ∈ ctx.teams — composed with the grant filter (visibility mirrors
  reach; zero grants still compile to match_none).
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.real_authz

from shared_utilities.pipeline_grants import PipelineGrant
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

TENANT_ID = "tenant-a"
USER_ID = "user-1"
PIPELINE_ID = "pipe-team-1"
TEAM_ID = "team-alpha"
OTHER_TEAM_ID = "team-beta"


class _FakePipeline:
    def __init__(self, pipeline_id=PIPELINE_ID, tenant_id=TENANT_ID, tags=None, team_id=None):
        self.pipeline_id = pipeline_id
        self.tenant_id = tenant_id
        self.tags = tags or []
        self.team_id = team_id


def _set_ctx(teams: list[str] | None = None) -> None:
    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, teams=teams or []))


@pytest.fixture(autouse=True)
def _env():
    os.environ["PERMISSIONS_TABLE_NAME"] = "test-permissions"
    os.environ.pop("ENABLE_AVP_AUTHORIZATION", None)
    os.environ.pop("AVP_POLICY_STORE_ID", None)
    yield
    clear_request_context()


def _grant(actions, pipeline_ids=None, tags=None) -> PipelineGrant:
    return PipelineGrant(
        actions=list(actions),
        pipeline_ids=list(pipeline_ids or []),
        tags=list(tags or []),
    )


def _patch_grants(grants):
    return patch(
        "infra.authorization.load_pipeline_grants",
        return_value=grants,
    )


# ---------------------------------------------------------------------------
# The authorize() boundary matrix
# ---------------------------------------------------------------------------


class TestTeamScopeBoundary:
    def test_team_member_with_grant_allowed(self):
        from infra.authorization import is_authorized

        _set_ctx(teams=[TEAM_ID])
        pipeline = _FakePipeline(team_id=TEAM_ID)
        with _patch_grants([_grant(["view"], pipeline_ids=[PIPELINE_ID])]):
            assert is_authorized("view", pipeline) is True

    def test_team_member_without_grant_denied(self):
        """Membership alone confers nothing (combination rule)."""
        from infra.authorization import is_authorized

        _set_ctx(teams=[TEAM_ID])
        pipeline = _FakePipeline(team_id=TEAM_ID)
        with _patch_grants([]):
            assert is_authorized("view", pipeline) is False

    def test_non_member_with_individual_grant_denied(self):
        from infra.authorization import is_authorized

        _set_ctx(teams=[])
        pipeline = _FakePipeline(team_id=TEAM_ID)
        with _patch_grants([_grant(["view"], pipeline_ids=[PIPELINE_ID])]):
            assert is_authorized("view", pipeline) is False

    def test_non_member_with_tag_grant_denied(self):
        """A broad tag grant can never reach into a team's pipelines."""
        from infra.authorization import is_authorized

        _set_ctx(teams=[OTHER_TEAM_ID])
        pipeline = _FakePipeline(team_id=TEAM_ID, tags=["prod"])
        with _patch_grants([_grant(["*"], tags=["prod"])]):
            assert is_authorized("view", pipeline) is False
            assert is_authorized("trigger", pipeline) is False

    def test_tenant_scoped_pipeline_unaffected(self):
        """Zero behavior change for tenant-scoped pipelines (original semantics)."""
        from infra.authorization import is_authorized

        _set_ctx(teams=[])
        pipeline = _FakePipeline(team_id=None, tags=["prod"])
        with _patch_grants([_grant(["view"], tags=["prod"])]):
            assert is_authorized("view", pipeline) is True

    def test_scope_flip_immediately_narrows_reach(self):
        """tenant→team narrows an existing grant's reach; flipping back restores it."""
        from infra.authorization import is_authorized

        _set_ctx(teams=[])
        grants = [_grant(["view"], pipeline_ids=[PIPELINE_ID])]

        tenant_scoped = _FakePipeline(team_id=None)
        with _patch_grants(grants):
            assert is_authorized("view", tenant_scoped) is True

        team_scoped = _FakePipeline(team_id=TEAM_ID)
        with _patch_grants(grants):
            assert is_authorized("view", team_scoped) is False

        # Flip back — reach restored.
        with _patch_grants(grants):
            assert is_authorized("view", _FakePipeline(team_id=None)) is True

    def test_cross_tenant_denied_regardless_of_team(self):
        from infra.authorization import is_authorized

        _set_ctx(teams=[TEAM_ID])
        pipeline = _FakePipeline(tenant_id="tenant-b", team_id=TEAM_ID)
        with _patch_grants([_grant(["*"], pipeline_ids=[PIPELINE_ID])]):
            assert is_authorized("view", pipeline) is False


# ---------------------------------------------------------------------------
# Filter compiler team boundary (visibility mirrors reach)
# ---------------------------------------------------------------------------


class TestTeamScopeFilterCompiler:
    def test_zero_grants_still_match_nothing(self):
        from infra.filter_compiler import MATCH_NOTHING, visibility_filter_for_current_user

        with _patch_grants([]):
            compiled = visibility_filter_for_current_user(TENANT_ID, USER_ID, [TEAM_ID], "view")
        assert compiled is MATCH_NOTHING

    def test_grant_filter_composed_with_team_boundary(self):
        from infra.filter_compiler import visibility_filter_for_current_user

        with _patch_grants([_grant(["view"], tags=["prod"])]):
            compiled = visibility_filter_for_current_user(TENANT_ID, USER_ID, [TEAM_ID], "view")

        # Top level: bool.must = [grant clause, team-scope clause]
        must = compiled["bool"]["must"]
        assert len(must) == 2
        team_clause = must[1]
        should = team_clause["bool"]["should"]
        # Tenant-scoped documents (no team_id) always pass the boundary.
        assert {"bool": {"must_not": [{"exists": {"field": "team_id"}}]}} in should
        # Team-scoped documents pass only for the caller's teams.
        assert {"terms": {"team_id": [TEAM_ID]}} in should
        assert team_clause["bool"]["minimum_should_match"] == 1

    def test_no_teams_compiles_tenant_scope_only(self):
        from infra.filter_compiler import visibility_filter_for_current_user

        with _patch_grants([_grant(["view"], tags=["prod"])]):
            compiled = visibility_filter_for_current_user(TENANT_ID, USER_ID, [], "view")

        team_clause = compiled["bool"]["must"][1]
        should = team_clause["bool"]["should"]
        # No terms clause at all — a non-member can never match a
        # team-scoped pipeline, even with a matching tag grant.
        assert should == [{"bool": {"must_not": [{"exists": {"field": "team_id"}}]}}]

    def test_compile_team_scope_filter_dedupes_and_sorts_teams(self):
        from infra.filter_compiler import compile_team_scope_filter

        clause = compile_team_scope_filter(["b-team", "a-team", "b-team"])
        terms = clause["bool"]["should"][1]["terms"]["team_id"]
        assert terms == ["a-team", "b-team"]
