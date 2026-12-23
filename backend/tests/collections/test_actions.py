"""Running a type's action: capability denial before any call, item validation, the run input,
link targets, the signed call's headers, the route and its error mapping."""

from __future__ import annotations

import json

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.actions_service import (
    MAX_ITEM_REFS,
    ActionsService,
    PipelineCallError,
    RunStarted,
)
from domain.errors import ActionNotFoundError, CollectionNotFoundError
from domain.item_access import Caller, ItemAccess
from domain.models import (
    ActionTarget,
    CollectionType,
    GrantLevel,
    TypeAction,
    TypeActions,
)
from infra.pipelines_client import SignedPipelineRunner, identity_headers
from routes import actions as actions_route

from shared_utilities import register_exception_handlers
from shared_utilities.exceptions import ForbiddenError, MediaLakeError
from shared_utilities.request_context import RequestContext

from .items_support import (
    CONTRIBUTOR,
    OWNER,
    STRANGER,
    VIEWER,
    World,
    asset,
    asset_key,
    caller,
    entity,
    pages,
    segment_key,
)
from .support import TENANT
from .test_items_routes import call, error_code

C = "c1"
READ = ("collections:read", "collections.items:list", "pipelines:execute")
EVERYTHING = ("*:*",)


def _action(action_id, *, requires="collections:read", target=None, **extra) -> TypeAction:
    return TypeAction(
        id=action_id,
        label=action_id,
        requires=requires,
        target=target or ActionTarget(kind="pipeline", pipeline_id="p-1", input="collection"),
        **extra,
    )


def _type() -> CollectionType:
    return CollectionType(
        tenant_id=TENANT,
        type_id="default",
        name="Default",
        created_by=OWNER,
        updated_by=OWNER,
        actions=TypeActions(
            toolbar=[
                _action("export"),
                _action("publish", requires="collections.items:add"),
                _action("settings", requires="collections:update"),
                _action("sharing", requires="collections.grants:add"),
                _action("admin-only", requires="collections:admin"),
                _action("odd", requires="things:frobnicate"),
                _action("open", target=ActionTarget(kind="link", route="/boards/review")),
                _action(
                    "selected",
                    target=ActionTarget(kind="pipeline", pipeline_id="p-2", input="items"),
                ),
            ],
            item_menu=[
                _action("transcribe", target=ActionTarget(kind="pipeline", pipeline_id="p-3")),
                _action("open-item", target=ActionTarget(kind="link", route="/items")),
            ],
            bulk_bar=[
                _action("bulk", target=ActionTarget(kind="pipeline", pipeline_id="p-4")),
            ],
        ),
    )


class FakeTypes:
    def __init__(self, collection_type: CollectionType | None) -> None:
        self.collection_type = collection_type

    def get(self, tenant_id: str, type_id: str):
        return self.collection_type


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, str]] = []
        self.fail: PipelineCallError | None = None
        self.started = RunStarted(execution_id="exec-1")

    def run(self, pipeline_id, run_input, *, caller):
        self.calls.append((pipeline_id, run_input, caller.user_id))
        if self.fail:
            raise self.fail
        return self.started


@pytest.fixture
def world(dynamodb, clock):
    w = World(dynamodb, clock)
    w.create(C, grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR, VIEWER: GrantLevel.VIEWER})
    w.service.add_items(caller(OWNER), C, [asset("a1"), asset("a2"), pages("a1"), entity("e1")])
    return w


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def service(world, runner):
    return ActionsService(
        ItemAccess(world.reader),
        FakeTypes(_type()),
        world.items,
        runner,
        tenant_id=TENANT,
    )


def perms(*names):
    return RequestContext(tenant_id=TENANT, user_id="x", permissions=list(names)).has_permission


def run(service, who, permissions, action_id, refs=None, collection_id=C):
    return service.run(caller(who), perms(*permissions), collection_id, action_id, refs)


class TestCapability:
    def test_a_viewer_is_refused_a_write_action_before_any_call(self, service, runner):
        with pytest.raises(ForbiddenError):
            run(service, VIEWER, EVERYTHING, "publish")
        assert runner.calls == []

    def test_a_contributor_may_write_contents_but_not_edit_or_share(self, service, runner):
        assert run(service, CONTRIBUTOR, EVERYTHING, "publish").execution_id == "exec-1"
        for action in ("settings", "sharing"):
            with pytest.raises(ForbiddenError):
                run(service, CONTRIBUTOR, EVERYTHING, action)
        assert len(runner.calls) == 1

    def test_the_owner_may_edit_and_share(self, service, runner):
        run(service, OWNER, EVERYTHING, "settings")
        run(service, OWNER, EVERYTHING, "sharing")
        assert len(runner.calls) == 2

    def test_holding_the_access_without_the_permission_is_not_enough(self, service, runner):
        with pytest.raises(ForbiddenError):
            run(service, OWNER, ("collections:read", "pipelines:execute"), "settings")
        assert runner.calls == []

    def test_a_caller_without_pipelines_execute_is_refused_before_the_call(self, service, runner):
        with pytest.raises(ForbiddenError):
            run(service, OWNER, ("collections:read",), "export")
        assert runner.calls == []

    def test_the_admin_requirement_needs_the_admin_flag(self, world, runner):
        service = ActionsService(
            ItemAccess(world.reader), FakeTypes(_type()), world.items, runner, tenant_id=TENANT
        )
        with pytest.raises(ForbiddenError):
            run(service, OWNER, EVERYTHING, "admin-only")
        admin = caller("someone-else", admin=True)
        service.run(admin, perms(*EVERYTHING), C, "admin-only", None)
        assert len(runner.calls) == 1

    def test_an_unknown_requirement_fails_closed(self, service, runner):
        with pytest.raises(ForbiddenError):
            run(service, OWNER, EVERYTHING, "odd")
        assert runner.calls == []

    def test_a_stranger_gets_404_not_403(self, service, runner):
        with pytest.raises(CollectionNotFoundError):
            run(service, STRANGER, EVERYTHING, "export")
        with pytest.raises(CollectionNotFoundError):
            run(service, OWNER, EVERYTHING, "export", collection_id="nope")
        assert runner.calls == []

    def test_an_unknown_action_is_404(self, service):
        with pytest.raises(ActionNotFoundError) as caught:
            run(service, OWNER, EVERYTHING, "missing")
        assert caught.value.error_code == "ACTION_NOT_FOUND" and caught.value.status_code == 404

    def test_an_item_action_needs_items_list(self, service, runner):
        without = ("collections:read", "pipelines:execute")
        with pytest.raises(ForbiddenError):
            run(service, OWNER, without, "transcribe", [asset_key("a1")])
        assert runner.calls == []


class TestRunInput:
    def test_a_collection_action_sends_the_collection_id(self, service, runner):
        started = run(service, VIEWER, READ, "export")
        assert started.execution_id == "exec-1"
        assert runner.calls == [("p-1", {"collectionId": C}, VIEWER)]

    def test_an_item_action_sends_refs_and_the_owning_assets(self, service, runner):
        refs = [asset_key("a1"), segment_key("a1", 1, 3), asset_key("a2"), "ENTITY#e1"]
        run(service, VIEWER, READ, "bulk", refs)
        pipeline_id, run_input, _ = runner.calls[0]
        assert pipeline_id == "p-4"
        assert run_input == {
            "collectionId": C,
            "itemRefs": refs,
            "assetIds": ["a1", "a2"],
        }

    def test_an_entity_only_selection_has_no_asset_ids(self, service, runner):
        run(service, VIEWER, READ, "transcribe", ["ENTITY#e1"])
        assert "assetIds" not in runner.calls[0][1]

    def test_a_toolbar_action_on_items_takes_a_selection(self, service, runner):
        run(service, VIEWER, READ, "selected", [asset_key("a2")])
        assert runner.calls[0][1]["itemRefs"] == [asset_key("a2")]

    def test_duplicate_refs_are_sent_once(self, service, runner):
        run(service, VIEWER, READ, "bulk", [asset_key("a1"), asset_key("a1")])
        assert runner.calls[0][1]["itemRefs"] == [asset_key("a1")]

    def test_the_run_group_id_is_returned_for_a_bulk_run(self, service, runner):
        runner.started = RunStarted(run_group_id="rg-1")
        assert run(service, VIEWER, READ, "bulk", [asset_key("a1")]).run_group_id == "rg-1"


class TestItemValidation:
    def test_a_ref_that_is_not_an_item_is_refused_and_nothing_runs(self, service, runner):
        with pytest.raises(MediaLakeError) as caught:
            run(service, VIEWER, READ, "bulk", [asset_key("a1"), asset_key("zzz")])
        assert caught.value.error_code == "INVALID_ITEM_REFS" and caught.value.status_code == 400
        assert caught.value.details == {"refKeys": [asset_key("zzz")]}
        assert runner.calls == []

    def test_a_removed_item_is_not_present(self, world, service, runner):
        world.service.remove_items(caller(OWNER), C, [asset_key("a2")])
        with pytest.raises(MediaLakeError) as caught:
            run(service, VIEWER, READ, "bulk", [asset_key("a2")])
        assert caught.value.error_code == "INVALID_ITEM_REFS"
        assert runner.calls == []

    def test_an_item_action_needs_a_selection(self, service, runner):
        for refs in (None, []):
            with pytest.raises(MediaLakeError) as caught:
                run(service, VIEWER, READ, "bulk", refs)
            assert caught.value.error_code == "INVALID_ITEM_REFS"
        assert runner.calls == []

    def test_a_collection_action_takes_no_refs(self, service, runner):
        with pytest.raises(MediaLakeError) as caught:
            run(service, VIEWER, READ, "export", [asset_key("a1")])
        assert caught.value.error_code == "INVALID_ITEM_REFS"
        assert runner.calls == []

    def test_more_than_the_limit_is_refused_before_any_read(self, service, runner):
        refs = [asset_key(f"x{n}") for n in range(MAX_ITEM_REFS + 1)]
        with pytest.raises(MediaLakeError) as caught:
            run(service, VIEWER, READ, "bulk", refs)
        assert caught.value.error_code == "BATCH_TOO_LARGE"
        assert runner.calls == []


class TestLinkTargets:
    def test_a_link_returns_its_route_and_calls_nothing(self, service, runner):
        result = run(service, VIEWER, ("collections:read",), "open")
        assert result.route == "/boards/review" and result.execution_id is None
        assert runner.calls == []

    def test_a_link_still_checks_the_capability(self, world, runner):
        collection_type = _type()
        collection_type.actions.toolbar.append(
            _action(
                "edit-link",
                requires="collections:update",
                target=ActionTarget(kind="link", route="/edit"),
            )
        )
        service = ActionsService(
            ItemAccess(world.reader),
            FakeTypes(collection_type),
            world.items,
            runner,
            tenant_id=TENANT,
        )
        with pytest.raises(ForbiddenError):
            run(service, VIEWER, EVERYTHING, "edit-link")

    def test_an_item_link_still_needs_items_list(self, service):
        with pytest.raises(ForbiddenError):
            run(service, VIEWER, ("collections:read",), "open-item")
        assert run(service, VIEWER, READ, "open-item").route == "/items"


class TestPipelineErrors:
    @pytest.mark.parametrize(
        ("status", "expected_status", "code"),
        [
            (403, 403, "FORBIDDEN"),
            (404, 404, "ACTION_PIPELINE_NOT_FOUND"),
            (400, 400, "ACTION_PIPELINE_REJECTED"),
            (500, 502, "PIPELINES_UNAVAILABLE"),
            (0, 502, "PIPELINES_UNAVAILABLE"),
        ],
    )
    def test_each_failure_keeps_its_meaning(self, service, runner, status, expected_status, code):
        runner.fail = PipelineCallError(status, "X", "nope")
        with pytest.raises(MediaLakeError) as caught:
            run(service, VIEWER, READ, "export")
        assert caught.value.status_code == expected_status
        assert caught.value.error_code == code


class TestSignedCall:
    @pytest.fixture(autouse=True)
    def _base_url(self, monkeypatch):
        # Every test here builds a URL. Three of them used to rely on an earlier test in
        # this class having resolved (and cached) the base URL, so they failed when run
        # alone or when a parallel run handed them to a worker that had not run it.
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")

    def test_the_identity_headers_name_the_caller_and_only_pipelines_execute(self):
        headers = identity_headers(TENANT, "u-1")
        assert headers["X-Source-Service"] == "CollectionsService"
        assert headers["X-Tenant-ID"] == TENANT
        assert headers["X-On-Behalf-Of-User"] == "u-1"
        assert headers["X-On-Behalf-Of-Permissions"] == "pipelines:execute"

    def test_the_callers_teams_are_forwarded_and_the_admin_flag_is_not(self):
        headers = identity_headers(TENANT, "u-1", teams=["team-a", "team-b"])
        assert headers["X-On-Behalf-Of-Teams"] == "team-a,team-b"
        assert "X-On-Behalf-Of-Admin" not in headers
        assert "X-On-Behalf-Of-Teams" not in identity_headers(TENANT, "u-1")

    def test_the_run_sends_the_callers_team_ids(self, monkeypatch):
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
        sent = {}

        def send(method, url, headers, body):
            sent.update(headers=headers)
            return 202, b"{}"

        member = Caller(user_id="u-1", tenant_id=TENANT, team_roles={"team-a": "member"})
        SignedPipelineRunner(TENANT, send=send).run("p", {}, caller=member)
        assert sent["headers"]["X-On-Behalf-Of-Teams"] == "team-a"

    def test_the_run_is_a_post_to_the_pipeline_with_the_input_wrapped(self, monkeypatch):
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
        sent = {}

        def send(method, url, headers, body):
            sent.update(method=method, url=url, headers=headers, body=json.loads(body))
            return 202, json.dumps({"data": {"executionId": "e-9"}}).encode()

        started = SignedPipelineRunner(TENANT, send=send).run(
            "p/1", {"collectionId": C}, caller=caller("u-1")
        )
        assert started == RunStarted(execution_id="e-9")
        assert sent["method"] == "POST"
        assert sent["url"].endswith("/pipelines/p%2F1/executions")
        assert sent["body"] == {"input": {"collectionId": C}}
        assert sent["headers"]["X-On-Behalf-Of-User"] == "u-1"

    def test_snake_case_answers_and_run_groups_are_read(self):
        def send(*_):
            return 202, json.dumps({"data": {"execution_id": "e-1", "run_group_id": "g"}}).encode()

        started = SignedPipelineRunner(TENANT, send=send).run("p", {}, caller=caller("u"))
        assert started == RunStarted(execution_id="e-1", run_group_id="g")

    def test_an_error_answer_becomes_a_pipeline_call_error(self):
        body = json.dumps({"error": {"code": "FORBIDDEN", "message": "no"}}).encode()
        with pytest.raises(PipelineCallError) as caught:
            SignedPipelineRunner(TENANT, send=lambda *_: (403, body)).run(
                "p", {}, caller=caller("u")
            )
        assert (caught.value.status, caught.value.code) == (403, "FORBIDDEN")

    def test_no_answer_is_status_zero(self):
        def send(*_):
            raise OSError("down")

        with pytest.raises(PipelineCallError) as caught:
            SignedPipelineRunner(TENANT, send=send).run("p", {}, caller=caller("u"))
        assert caught.value.status == 0

    def test_a_real_signature_covers_the_identity_headers(self, monkeypatch):
        """The headers are on the request before it is signed, so they are in SignedHeaders."""
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        from shared_utilities import service_signing

        monkeypatch.setattr(
            service_signing, "mint_identity_proof", lambda **_: "proof", raising=True
        )
        monkeypatch.setattr(service_signing, "add_caller_proof", lambda *_: None, raising=True)
        request = AWSRequest(
            method="POST",
            url="https://abc123.execute-api.us-east-1.amazonaws.com/v1/pipelines/p/executions",
            headers=identity_headers(TENANT, "u-1"),
            data=b"{}",
        )
        service_signing.sign_platform_request(
            request, credentials=Credentials("AKIDEXAMPLE", "secret"), region="us-east-1"
        )
        signed = request.headers["Authorization"].lower()
        for name in ("x-on-behalf-of-user", "x-on-behalf-of-permissions", "x-source-service"):
            assert name in signed


class TestRoute:
    @pytest.fixture
    def app(self):
        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        resolver.include_router(actions_route.router)
        return resolver

    @pytest.fixture(autouse=True)
    def wired(self, monkeypatch, service, world):
        monkeypatch.setattr(actions_route, "service_for", lambda ctx: service)
        self.world = world

    @pytest.fixture
    def as_user(self, monkeypatch):
        def pick(user_id, *permissions):
            ctx = RequestContext(tenant_id=TENANT, user_id=user_id, permissions=list(permissions))
            monkeypatch.setattr(actions_route, "get_current_context", lambda: ctx)
            monkeypatch.setattr(actions_route._runtime.container, "team_roles_for", lambda c: {})

        return pick

    def test_a_run_answers_202_with_the_execution_id(self, app, as_user, runner):
        as_user(VIEWER, *READ)
        status, body = call(app, "POST", f"/collections/{C}/actions/export/run", {})
        assert status == 202 and body["data"] == {"executionId": "exec-1"}

    def test_a_bulk_run_answers_the_run_group(self, app, as_user, runner):
        as_user(VIEWER, *READ)
        runner.started = RunStarted(run_group_id="rg-7")
        status, body = call(
            app,
            "POST",
            f"/collections/{C}/actions/bulk/run",
            {"itemRefs": [asset_key("a1")]},
        )
        assert status == 202 and body["data"] == {"runGroupId": "rg-7"}

    def test_a_link_answers_200_with_the_route(self, app, as_user, runner):
        as_user(VIEWER, "collections:read")
        status, body = call(app, "POST", f"/collections/{C}/actions/open/run", {})
        assert status == 200 and body["data"] == {"route": "/boards/review"}
        assert runner.calls == []

    def test_a_missing_capability_is_403_and_nothing_runs(self, app, as_user, runner):
        as_user(VIEWER, *READ, "collections.items:add")
        status, body = call(app, "POST", f"/collections/{C}/actions/publish/run", {})
        assert status == 403 and error_code(body) == "FORBIDDEN"
        assert runner.calls == []

    def test_an_unknown_action_is_404(self, app, as_user):
        as_user(OWNER, *EVERYTHING)
        status, body = call(app, "POST", f"/collections/{C}/actions/nope/run", {})
        assert status == 404 and error_code(body) == "ACTION_NOT_FOUND"

    def test_the_route_is_declared_for_the_authorizer(self):
        import importlib.util
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[2] / "src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_actions", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.ROUTE_PERMISSIONS[("POST", "collections/*/actions/*/run")] == (
            "collections:read"
        )
