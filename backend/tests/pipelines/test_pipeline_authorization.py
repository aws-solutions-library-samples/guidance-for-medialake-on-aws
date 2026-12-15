"""Authorize(action, pipeline) decision-point tests.

Pre-push coverage for the single decision point:

* no grant → deny (including view — deny-by-default absolute);
* individual pipeline-id grant → allow;
* tag grant → allow;
* cross-tenant → deny (even with a wildcard grant);
* unknown action → deny (fail-closed);
* AVP batch chunking at 30 entries per call.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.real_authz

from shared_utilities.pipeline_grants import (
    PIPELINE_ACTIONS,
    PipelineGrant,
    compile_grant_targets,
    grants_allow,
    validate_pipeline_grants,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

TENANT_ID = "tenant-a"
OTHER_TENANT_ID = "tenant-b"
USER_ID = "user-1"
PIPELINE_ID = "pipe-123"


class _FakePipeline:
    def __init__(self, pipeline_id=PIPELINE_ID, tenant_id=TENANT_ID, tags=None):
        self.pipeline_id = pipeline_id
        self.tenant_id = tenant_id
        self.tags = tags or []


@pytest.fixture(autouse=True)
def _ctx():
    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, teams=[]))
    os.environ["PERMISSIONS_TABLE_NAME"] = "test-permissions"
    os.environ.pop("ENABLE_AVP_AUTHORIZATION", None)
    os.environ.pop("AVP_POLICY_STORE_ID", None)
    yield
    clear_request_context()


def _grant(actions, pipeline_ids=None, tags=None):
    return PipelineGrant(
        actions=list(actions),
        pipeline_ids=list(pipeline_ids or []),
        tags=list(tags or []),
    )


# ---------------------------------------------------------------------------
# Pure matcher (shared_utilities.pipeline_grants)
# ---------------------------------------------------------------------------


class TestGrantsAllow:
    def test_no_grant_denies_every_action_including_view(self):
        for action in PIPELINE_ACTIONS:
            assert grants_allow([], action, PIPELINE_ID, []) is False

    def test_individual_pipeline_grant_allows(self):
        grants = [_grant(["view", "trigger"], pipeline_ids=[PIPELINE_ID])]
        assert grants_allow(grants, "view", PIPELINE_ID, []) is True
        assert grants_allow(grants, "trigger", PIPELINE_ID, []) is True

    def test_individual_grant_does_not_allow_other_actions(self):
        grants = [_grant(["view"], pipeline_ids=[PIPELINE_ID])]
        assert grants_allow(grants, "delete", PIPELINE_ID, []) is False
        assert grants_allow(grants, "edit", PIPELINE_ID, []) is False

    def test_individual_grant_does_not_allow_other_pipelines(self):
        grants = [_grant(["view"], pipeline_ids=[PIPELINE_ID])]
        assert grants_allow(grants, "view", "other-pipe", []) is False

    def test_tag_grant_allows_matching_pipeline(self):
        grants = [_grant(["deploy"], tags=["prod"])]
        assert grants_allow(grants, "deploy", PIPELINE_ID, ["prod", "video"]) is True

    def test_tag_grant_denies_non_matching_pipeline(self):
        grants = [_grant(["deploy"], tags=["prod"])]
        assert grants_allow(grants, "deploy", PIPELINE_ID, ["staging"]) is False
        assert grants_allow(grants, "deploy", PIPELINE_ID, []) is False

    def test_wildcard_action_grant_confers_all_actions(self):
        grants = [_grant(["*"], pipeline_ids=[PIPELINE_ID])]
        for action in PIPELINE_ACTIONS:
            assert grants_allow(grants, action, PIPELINE_ID, []) is True

    def test_wildcard_target_grant_covers_every_pipeline(self):
        grants = [_grant(["view"], pipeline_ids=["*"])]
        assert grants_allow(grants, "view", "any-pipe", []) is True

    def test_unknown_action_is_denied_fail_closed(self):
        grants = [_grant(["*"], pipeline_ids=["*"])]
        assert grants_allow(grants, "root", PIPELINE_ID, []) is False
        assert grants_allow(grants, "", PIPELINE_ID, []) is False

    def test_view_is_not_implicit_from_other_actions(self):
        grants = [_grant(["delete"], pipeline_ids=[PIPELINE_ID])]
        assert grants_allow(grants, "view", PIPELINE_ID, []) is False


class TestValidatePipelineGrants:
    def test_valid_grants_pass(self):
        validate_pipeline_grants(
            [
                _grant(["view"], pipeline_ids=["*"]),
                _grant(["deploy", "promote"], tags=["prod"]),
            ]
        )

    def test_unknown_action_rejected(self):
        with pytest.raises(ValueError, match="unknown action"):
            validate_pipeline_grants([_grant(["launch"], pipeline_ids=["*"])])

    def test_empty_actions_rejected(self):
        with pytest.raises(ValueError, match="at least one action"):
            validate_pipeline_grants([_grant([], pipeline_ids=["*"])])

    def test_targetless_grant_rejected(self):
        with pytest.raises(ValueError, match="must target"):
            validate_pipeline_grants([_grant(["view"])])

    def test_unnormalized_tag_rejected(self):
        with pytest.raises(ValueError, match="normalized-lowercase"):
            validate_pipeline_grants([_grant(["view"], tags=["Prod"])])


# ---------------------------------------------------------------------------
# The decision point (infra.authorization)
# ---------------------------------------------------------------------------


class TestAuthorize:
    def _patch_grants(self, grants):
        return patch(
            "infra.authorization.load_pipeline_grants",
            return_value=grants,
        )

    def test_no_grant_denies_view(self):
        from infra.authorization import authorize

        from shared_utilities.exceptions import ForbiddenError

        with self._patch_grants([]), pytest.raises(ForbiddenError):
            authorize("view", _FakePipeline())

    def test_individual_grant_allows(self):
        from infra.authorization import authorize

        with self._patch_grants([_grant(["edit"], pipeline_ids=[PIPELINE_ID])]):
            authorize("edit", _FakePipeline())  # no raise

    def test_tag_grant_allows(self):
        from infra.authorization import authorize

        with self._patch_grants([_grant(["trigger"], tags=["prod"])]):
            authorize("trigger", _FakePipeline(tags=["prod"]))  # no raise

    def test_cross_tenant_denied_even_with_wildcard_grant(self):
        from infra.authorization import authorize

        from shared_utilities.exceptions import ForbiddenError

        cross = _FakePipeline(tenant_id=OTHER_TENANT_ID)
        with self._patch_grants([_grant(["*"], pipeline_ids=["*"])]), pytest.raises(ForbiddenError):
            authorize("view", cross)

    def test_unknown_action_denied(self):
        from infra.authorization import authorize

        from shared_utilities.exceptions import ForbiddenError

        with self._patch_grants([_grant(["*"], pipeline_ids=["*"])]), pytest.raises(ForbiddenError):
            authorize("own", _FakePipeline())

    def test_is_authorized_boolean_form(self):
        from infra.authorization import is_authorized

        with self._patch_grants([_grant(["view"], pipeline_ids=[PIPELINE_ID])]):
            assert is_authorized("view", _FakePipeline()) is True
            assert is_authorized("delete", _FakePipeline()) is False


class TestServicePrincipalPath:
    """A service caller (the templates import engine) has no grant subject.

    ``user_id``/``teams`` arrive empty on the service path, so the grants read
    fails closed on EVERY service call — found live: every imported pipeline
    landed ``created_inactive`` because the activate (deploy) call was refused.
    The service's authority is the context's effective permission set, which the
    authorizer computed as ceiling ∩ on-behalf-of actor.
    """

    def _service_ctx(self, permissions):
        set_request_context(
            RequestContext(
                tenant_id=TENANT_ID,
                user_id="",
                teams=[],
                permissions=list(permissions),
                principal_type="service",
                principal_id="templates-service",
            )
        )

    def test_deploy_allowed_when_effective_set_grants_execute(self):
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:create", "pipelines:execute"])
        assert is_authorized("deploy", _FakePipeline()) is True

    def test_deploy_denied_without_execute(self):
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:create", "pipelines:read"])
        assert is_authorized("deploy", _FakePipeline()) is False

    def test_view_and_delete_map_to_their_route_permissions(self):
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:read", "pipelines:delete"])
        assert is_authorized("view", _FakePipeline()) is True
        assert is_authorized("delete", _FakePipeline()) is True

    def test_edit_is_allowed_for_the_templates_update_path(self):
        """A service flow *does* edit now — the templates update planner patches an
        imported pipeline (`PATCH /pipelines/{id}`).

        Unmapped, that call was refused here with ``no grant for pipelines action 'edit'``
        **after** the edge authorizer had already checked `pipelines:update` for the same
        request. Found live on the first release pair whose diff landed on a pipeline.
        """
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:read", "pipelines:update"])
        assert is_authorized("edit", _FakePipeline()) is True

    def test_edit_denied_without_update(self):
        """The mapped capability is the one the route table requires, so this branch
        cannot exceed what the edge already verified."""
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:read", "pipelines:execute"])
        assert is_authorized("edit", _FakePipeline()) is False

    def test_unmapped_actions_stay_denied_for_services(self):
        """No service flow tests or promotes — fail closed."""
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:create", "pipelines:execute", "pipelines:update"])
        for action in ("test", "promote", "abort_redrive"):
            assert is_authorized(action, _FakePipeline()) is False, action

    def test_trigger_follows_the_actors_execute_permission(self):
        """Collections runs a type action as the caller: the effective set is the service
        ceiling ∩ the caller's, so a caller without ``pipelines:execute`` is refused."""
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:read"])
        assert is_authorized("trigger", _FakePipeline()) is False
        self._service_ctx(["pipelines:execute"])
        assert is_authorized("trigger", _FakePipeline()) is True

    def test_trigger_on_a_team_scoped_pipeline_stays_refused(self):
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:execute"])
        pipeline = _FakePipeline()
        pipeline.team_id = "team-1"
        assert is_authorized("trigger", pipeline) is False

    def test_tenant_isolation_still_absolute(self):
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:execute"])
        assert is_authorized("deploy", _FakePipeline(tenant_id=OTHER_TENANT_ID)) is False

    def test_team_scoped_pipelines_stay_refused(self):
        """A service call carries no membership, and membership is the boundary."""
        from infra.authorization import is_authorized

        self._service_ctx(["pipelines:execute"])
        pipeline = _FakePipeline()
        pipeline.team_id = "team-1"
        assert is_authorized("deploy", pipeline) is False

    def test_users_never_take_the_service_branch(self):
        """A user holding pipelines:execute but no grant is still denied —
        the coarse-permission branch must not widen the user path."""
        from infra.authorization import is_authorized

        set_request_context(
            RequestContext(
                tenant_id=TENANT_ID,
                user_id=USER_ID,
                teams=[],
                permissions=["pipelines:execute"],
                principal_type="user",
            )
        )
        with patch("infra.authorization.load_pipeline_grants", return_value=[]):
            assert is_authorized("deploy", _FakePipeline()) is False


# ---------------------------------------------------------------------------
# AVP batch chunking (30/call)
# ---------------------------------------------------------------------------


class TestAvpBatchChunking:
    def test_chunks_at_30_per_call(self):
        import infra.authorization as authz

        os.environ["AVP_POLICY_STORE_ID"] = "ps-test"
        client = MagicMock()
        client.batch_is_authorized.return_value = {"results": []}

        pipelines = [(f"pipe-{i}", ["prod"]) for i in range(65)]
        with patch.object(authz, "_get_avp_client", return_value=client):
            decisions = authz._avp_batch_decisions(
                tenant_id=TENANT_ID,
                user_id=USER_ID,
                action="view",
                pipelines=pipelines,
            )

        # 65 entries → ceil(65/30) == 3 calls, none exceeding 30 requests.
        assert client.batch_is_authorized.call_count == 3
        for call in client.batch_is_authorized.call_args_list:
            assert len(call.kwargs["requests"]) <= authz.AVP_BATCH_LIMIT
        # Missing results are fail-closed denies.
        assert decisions and all(v is False for v in decisions.values())

    def test_avp_error_fails_closed(self):
        import infra.authorization as authz

        os.environ["AVP_POLICY_STORE_ID"] = "ps-test"
        client = MagicMock()
        client.batch_is_authorized.side_effect = RuntimeError("boom")

        with patch.object(authz, "_get_avp_client", return_value=client):
            decisions = authz._avp_batch_decisions(
                tenant_id=TENANT_ID,
                user_id=USER_ID,
                action="view",
                pipelines=[(PIPELINE_ID, [])],
            )
        assert decisions == {PIPELINE_ID: False}

    def test_avp_entities_carry_tags_and_tenant(self):
        import infra.authorization as authz

        entity = authz._cedar_pipeline_entity(TENANT_ID, PIPELINE_ID, ["prod", "video"])
        assert entity["identifier"] == {
            "entityType": "MediaLake::Pipeline",
            "entityId": PIPELINE_ID,
        }
        assert entity["attributes"]["tenant_id"] == {"string": TENANT_ID}
        assert entity["attributes"]["tags"] == {"set": [{"string": "prod"}, {"string": "video"}]}


# ---------------------------------------------------------------------------
# Compiled targets sanity (shared by the property test)
# ---------------------------------------------------------------------------


class TestCompileGrantTargets:
    def test_zero_grants_compile_empty(self):
        targets = compile_grant_targets([], "view")
        assert targets.is_empty
        assert targets.matches(PIPELINE_ID, ["prod"]) is False

    def test_unknown_action_compiles_empty(self):
        targets = compile_grant_targets([_grant(["*"], pipeline_ids=["*"])], "bogus")
        assert targets.is_empty

    def test_wildcard_target_compiles_all(self):
        targets = compile_grant_targets([_grant(["view"], pipeline_ids=["*"])], "view")
        assert targets.all_pipelines
        assert targets.matches("anything", []) is True

    def test_actions_compile_independently(self):
        grants = [
            _grant(["view"], pipeline_ids=["p1"]),
            _grant(["trigger"], tags=["ingest"]),
        ]
        view = compile_grant_targets(grants, "view")
        trigger = compile_grant_targets(grants, "trigger")
        assert view.pipeline_ids == {"p1"} and not view.tags
        assert trigger.tags == {"ingest"} and not trigger.pipeline_ids
