"""Runnable-pipelines query tests.

One server-side answer — deployed + manually triggerable + permitted — with
per-asset type resolution ("runs on N of M"), trigger-form from the deployed
definition, environment options limited to runnable versions, and the
revoke-between-query-and-start drift test (visibility-only drift; the start
re-checks authoritatively and denies).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

REGION = "us-east-1"
PIPELINES_TABLE = "test-pipelines-runnable"
TENANT_ID = "tenant-rp"
USER_ID = "user-rp"
QUEUE_NAME = "mlake-dev-pipe-runnable-trigger"


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID


def _create_table() -> None:
    boto3.resource("dynamodb", region_name=REGION).create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_pipeline(
    pipeline_id: str,
    *,
    status: str = "deployed",
    trigger_type: str = "manual-trigger",
    accepts: list[str] | None = None,
    subject_kinds: list[str] | None = None,
    accepts_subjects: list[dict] | None = None,
    trigger_form: list[dict] | None = None,
    state_machine_arn: str | None = "arn:aws:states:us-east-1:123456789012:stateMachine:sm-x",
    alias_arn: str | None = "arn:aws:states:us-east-1:123456789012:stateMachine:sm-x:production",
    step_types: tuple[str, ...] = (),
) -> None:
    trigger_config: dict = {}
    if accepts is not None:
        trigger_config["accepts"] = accepts
    if subject_kinds is not None:
        trigger_config["subjectKinds"] = subject_kinds
    if accepts_subjects is not None:
        trigger_config["accepts_subjects"] = accepts_subjects
    if trigger_form is not None:
        trigger_config["trigger_form"] = trigger_form
    manifest = {"sfn_alias_arn": alias_arn or "", "sfn_version_arn": ""}
    boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE).put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"PIPELINE#{pipeline_id}",
            "type": "PIPELINE",
            "pipeline_id": pipeline_id,
            "tenant_id": TENANT_ID,
            "name": f"pipeline-{pipeline_id}",
            "description": "runnable test",
            "active": True,
            "status": status,
            "current_version": 1,
            "state_machine_arn": state_machine_arn or "",
            "resource_manifest": json.dumps(manifest),
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instance_id": "n_trig0001",
                            "node_type": trigger_type,
                            "alias": "trigger",
                            "category": "trigger",
                            "execution_pattern": "lambda",
                            "position": {"x": 0, "y": 0},
                            "configuration": trigger_config,
                        },
                        *(
                            {
                                "instance_id": f"n_step{index:04d}",
                                "node_type": step_type,
                                "alias": f"step_{index}",
                                "category": "collections",
                                "execution_pattern": "lambda",
                                "position": {"x": 200 * (index + 1), "y": 0},
                                "configuration": {},
                            }
                            for index, step_type in enumerate(step_types)
                        ),
                    ],
                    "edges": [],
                    "settings": {},
                }
            ),
        }
    )


def _make_event(body: dict) -> dict:
    path = "/pipelines/runnable"
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "POST",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TestNS")

    with mock_aws():
        _create_table()

        import infra.repositories as repos
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.runnable_pipelines as rp_mod
        from pipelines.api.routes.runnable_pipelines import (
            register_runnable_pipelines_route,
        )
        from shared_utilities import register_exception_handlers

        rp_mod._pipe_repository = None
        repos._dynamodb = boto3.resource("dynamodb", region_name=REGION)

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_runnable_pipelines_route(resolver)

        yield {"resolver": resolver}

        rp_mod._pipe_repository = None


def _resolve(resolver, event: dict) -> dict:
    with (
        patch("shared_utilities.get_current_context", return_value=_MockCtx()),
        patch(
            "pipelines.api.routes.runnable_pipelines.get_current_context",
            return_value=_MockCtx(),
        ),
    ):
        response = resolver.resolve(event, {})
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


IMAGES = [
    {"kind": "asset", "asset_id": "img-1", "asset_type": "image"},
    {"kind": "asset", "asset_id": "img-2", "asset_type": "image"},
]
MIXED = IMAGES + [{"kind": "asset", "asset_id": "vid-1", "asset_type": "video"}]
SEGMENT = {
    "kind": "asset_segment",
    "asset_id": "vid-1",
    "asset_type": "video",
    "extent": {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": 2, "rate": 1},
            "duration": {"value": 3, "rate": 1},
        },
    },
}
SEGMENT_KEY = "ASEG#vid-1#T#0000000002000000#0000000005000000"
ENTITY = {"kind": "entity", "entity_id": "ent-1"}


class TestRunnablePipelinesQuery:
    def test_returns_deployed_manual_pipelines_only(self, env):
        _seed_pipeline("p-deployed")
        _seed_pipeline("p-draft", status="draft", state_machine_arn="")
        _seed_pipeline("p-schedule", trigger_type="schedule-trigger")

        result = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        assert result["statusCode"] == 200
        ids = [p["pipelineId"] for p in result["body"]["data"]["pipelines"]]
        assert ids == ["p-deployed"]

    def test_per_asset_type_resolution_runs_on_n_of_m(self, env):
        """A mixed bin resolves per asset: image-only pipeline runs on 2 of 3."""
        _seed_pipeline("p-images", accepts=["image"])
        _seed_pipeline("p-any")  # accepts defaults to ["any"]

        result = _resolve(env["resolver"], _make_event({"subjects": MIXED}))
        pipelines = {p["pipelineId"]: p for p in result["body"]["data"]["pipelines"]}

        assert set(pipelines["p-images"]["compatibleSubjectKeys"]) == {"ASSET#img-1", "ASSET#img-2"}
        assert pipelines["p-images"]["totalSubjects"] == 3
        assert set(pipelines["p-any"]["compatibleSubjectKeys"]) == {
            "ASSET#img-1",
            "ASSET#img-2",
            "ASSET#vid-1",
        }
        # Undeclared triggers run on whole assets only (never entities by accident).
        assert pipelines["p-any"]["subjectKinds"] == ["asset"]

    def test_an_asset_segment_needs_an_opted_in_trigger(self, env):
        """`asset_segment` is opt-in, and so are entities: an undeclared pipeline runs
        on whole assets only."""
        _seed_pipeline("p-default")
        _seed_pipeline("p-segments", subject_kinds=["asset", "asset_segment"])
        _seed_pipeline("p-video-segments", accepts=["video"], subject_kinds=["asset_segment"])
        _seed_pipeline("p-audio-segments", accepts=["audio"], subject_kinds=["asset_segment"])
        result = _resolve(env["resolver"], _make_event({"subjects": [SEGMENT, ENTITY, *IMAGES]}))
        pipelines = {p["pipelineId"]: p for p in result["body"]["data"]["pipelines"]}
        assert set(pipelines["p-default"]["compatibleSubjectKeys"]) == {
            "ASSET#img-1",
            "ASSET#img-2",
        }
        assert set(pipelines["p-segments"]["compatibleSubjectKeys"]) == {
            SEGMENT_KEY,
            "ASSET#img-1",
            "ASSET#img-2",
        }
        # A segment is type-checked against its OWNING asset's type.
        assert pipelines["p-video-segments"]["compatibleSubjectKeys"] == [SEGMENT_KEY]
        assert "p-audio-segments" not in pipelines
        assert pipelines["p-segments"]["totalSubjects"] == 4

    def test_a_location_shaped_subject_is_refused(self, env):
        _seed_pipeline("p-any")
        result = _resolve(
            env["resolver"],
            _make_event({"subjects": [{"kind": "asset", "asset_id": "a", "uri": "s3://b/k"}]}),
        )
        assert result["statusCode"] == 400

    def test_zero_compatible_pipeline_is_not_returned(self, env):
        _seed_pipeline("p-audio-only", accepts=["audio"])
        result = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        assert result["body"]["data"]["pipelines"] == []

    def test_trigger_form_declaration_from_deployed_definition(self, env):
        form = [
            {"name": "quality", "type": "select", "label": "Quality", "required": True},
        ]
        _seed_pipeline("p-form", trigger_form=form)
        result = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        pipeline = result["body"]["data"]["pipelines"][0]
        assert pipeline["triggerForm"] == [
            {"name": "quality", "type": "select", "label": "Quality", "required": True}
        ]

    def test_environment_options_limited_to_runnable_versions(self, env):
        _seed_pipeline(
            "p-prod",
            alias_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm-x:production",
        )
        result = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        assert result["body"]["data"]["environments"] == ["production"]

    def test_environment_filter_excludes_nonmatching(self, env):
        _seed_pipeline(
            "p-staging-only",
            alias_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm-x:staging",
        )
        result = _resolve(
            env["resolver"],
            _make_event({"subjects": IMAGES, "environment_id": "production"}),
        )
        assert result["body"]["data"]["pipelines"] == []

    def test_unpermitted_pipeline_is_filtered(self, env, monkeypatch):
        """Gate 3: a pipeline without a ``trigger`` grant never appears."""
        import pipelines.api.routes.runnable_pipelines as rp_mod

        _seed_pipeline("p-allowed")
        _seed_pipeline("p-denied")

        def _grants(action, pipeline):
            return pipeline.pipeline_id != "p-denied"

        monkeypatch.setattr(rp_mod, "is_authorized", _grants)
        result = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        ids = [p["pipelineId"] for p in result["body"]["data"]["pipelines"]]
        assert ids == ["p-allowed"]

    def test_revoked_grant_between_query_and_start_denies_start(self, env, monkeypatch):
        """Drift is bounded to visibility: the query showed
        the pipeline, the grant is revoked, and the authoritative
        ``authorize('trigger', …)`` re-check at start denies the run-group
        creation."""
        import pipelines.api.routes.run_groups as rg_mod
        import pipelines.api.routes.runnable_pipelines as rp_mod
        from shared_utilities.exceptions import ForbiddenError

        _seed_pipeline("p-revoked")

        # Query while permitted: the pipeline is offered.
        monkeypatch.setattr(rp_mod, "is_authorized", lambda *_a: True)
        query = _resolve(env["resolver"], _make_event({"subjects": IMAGES}))
        assert [p["pipelineId"] for p in query["body"]["data"]["pipelines"]] == ["p-revoked"]

        # Revoke, then start via run-group creation → denied.
        def _deny(action, pipeline):
            raise ForbiddenError("grant revoked")

        monkeypatch.setattr(rg_mod, "authorize", _deny)

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        from pipelines.api.routes.run_groups import register_run_group_routes
        from shared_utilities import register_exception_handlers

        rg_mod._pipe_repository = None
        rg_mod._run_group_repository = None
        start_resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(start_resolver)
        register_run_group_routes(start_resolver)

        start_event = {
            "httpMethod": "POST",
            "path": "/pipelines/run-groups",
            "resource": "/pipelines/run-groups",
            "pathParameters": None,
            "queryStringParameters": None,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(
                {
                    "pipeline_id": "p-revoked",
                    "subjects": [{"kind": "asset", "asset_id": "img-1", "asset_type": "image"}],
                    "trigger_form_values": {},
                }
            ),
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "test",
                "requestId": "req",
                "identity": {},
                "resourcePath": "/pipelines/run-groups",
                "httpMethod": "POST",
                "accountId": "123456789012",
                "apiId": "test-api",
            },
            "stageVariables": None,
        }
        with (
            patch("shared_utilities.get_current_context", return_value=_MockCtx()),
            patch(
                "pipelines.api.routes.run_groups.get_current_context",
                return_value=_MockCtx(),
            ),
        ):
            response = start_resolver.resolve(start_event, {})
        assert response["statusCode"] == 403
        rg_mod._pipe_repository = None
        rg_mod._run_group_repository = None


# ---------------------------------------------------------------------------
# Typed subjects — the Bin sends assets AND entities; compatibility is decided
# from the trigger's explicit ``accepts_subjects`` declaration.
# ---------------------------------------------------------------------------

ENTITIES = [
    {"resourceKind": "entity", "id": "ent-loc-1", "resourceType": "location"},
    {"resourceKind": "entity", "id": "ent-per-1", "resourceType": "person"},
]
TYPED_IMAGES = [
    {"resourceKind": "asset", "id": "img-1", "resourceType": "image"},
    {"resourceKind": "asset", "id": "img-2", "resourceType": "image"},
]


def _by_id(result: dict) -> dict:
    return {p["pipelineId"]: p for p in result["body"]["data"]["pipelines"]}


class TestRunsThatChangeCollections:
    """A run a person starts acts as that person on collections routes, so the launch
    step is told which pipelines can change collections (design: pipeline-run-as)."""

    def test_a_pipeline_with_a_writing_collections_step_says_so(self, env):
        _seed_pipeline("p-writes", step_types=("list-collection-items", "add-collection-items"))
        _seed_pipeline("p-reads", step_types=("list-collection-items", "get-collection"))
        _seed_pipeline("p-plain")

        found = _by_id(_resolve(env["resolver"], _make_event({"subjects": IMAGES})))
        assert found["p-writes"]["changesCollections"] is True
        assert found["p-reads"]["changesCollections"] is False
        assert found["p-plain"]["changesCollections"] is False


class TestTypedSubjects:
    def test_entity_declaration_on_a_service_event_trigger_is_runnable_for_that_type(self, env):
        """The shipped entity pipelines: a service-event trigger that declares
        ``accepts_subjects`` is launchable from the Bin for exactly that entity type."""
        _seed_pipeline(
            "p-location",
            trigger_type="service-event-trigger",
            accepts_subjects=[{"kind": "entity", "types": ["location"]}],
        )
        result = _resolve(env["resolver"], _make_event({"resources": ENTITIES + TYPED_IMAGES}))
        assert result["statusCode"] == 200
        pipelines = _by_id(result)
        assert list(pipelines) == ["p-location"]
        p = pipelines["p-location"]
        assert p["compatibleResources"] == [{"resourceKind": "entity", "id": "ent-loc-1"}]
        assert p["totalResources"] == 4
        assert p["acceptsSubjects"] == [{"kind": "entity", "types": ["location"]}]
        # The asset-only readings say "nothing", never an entity id.
        assert p["compatibleAssetIds"] == []
        assert p["accepts"] == []
        assert p["totalAssets"] == 2

    def test_undeclared_service_event_trigger_is_not_runnable(self, env):
        _seed_pipeline("p-event", trigger_type="service-event-trigger")
        result = _resolve(env["resolver"], _make_event({"resources": ENTITIES + TYPED_IMAGES}))
        assert result["body"]["data"]["pipelines"] == []

    def test_undeclared_manual_trigger_stays_asset_only(self, env):
        """No declaration → the legacy ``accepts`` reading; an entity never matches."""
        _seed_pipeline("p-images", accepts=["image"])
        result = _resolve(env["resolver"], _make_event({"resources": ENTITIES + TYPED_IMAGES}))
        p = _by_id(result)["p-images"]
        assert p["compatibleResources"] == [
            {"resourceKind": "asset", "id": "img-1"},
            {"resourceKind": "asset", "id": "img-2"},
        ]
        assert p["acceptsSubjects"] == [{"kind": "asset", "types": ["image"]}]
        assert p["compatibleAssetIds"] == ["img-1", "img-2"]

    def test_mixed_declaration_keeps_same_id_asset_and_entity_apart(self, env):
        _seed_pipeline(
            "p-both",
            accepts_subjects=[{"kind": "asset", "types": ["image"]}, {"kind": "entity"}],
        )
        twins = [
            {"resourceKind": "asset", "id": "shared-id", "resourceType": "image"},
            {"resourceKind": "entity", "id": "shared-id", "resourceType": "person"},
            {"resourceKind": "asset", "id": "vid-1", "resourceType": "video"},
        ]
        result = _resolve(env["resolver"], _make_event({"resources": twins}))
        p = _by_id(result)["p-both"]
        assert p["compatibleResources"] == [
            {"resourceKind": "asset", "id": "shared-id"},
            {"resourceKind": "entity", "id": "shared-id"},
        ]
        assert p["compatibleAssetIds"] == ["shared-id"]

    def test_legacy_assets_field_still_resolves(self, env):
        _seed_pipeline("p-any")
        result = _resolve(env["resolver"], _make_event({"assets": IMAGES}))
        p = _by_id(result)["p-any"]
        assert p["compatibleResources"] == [
            {"resourceKind": "asset", "id": "img-1"},
            {"resourceKind": "asset", "id": "img-2"},
        ]
        assert p["totalResources"] == 2

    def test_malformed_declaration_entries_do_not_widen_acceptance(self, env):
        _seed_pipeline(
            "p-typo",
            accepts_subjects=[
                {"kind": "entities"},
                "entity",
                {"kind": "entity", "types": ["person"]},
            ],
        )
        result = _resolve(env["resolver"], _make_event({"resources": ENTITIES + TYPED_IMAGES}))
        p = _by_id(result)["p-typo"]
        assert p["compatibleResources"] == [{"resourceKind": "entity", "id": "ent-per-1"}]

    def test_empty_request_is_rejected(self, env):
        _seed_pipeline("p-any")
        result = _resolve(env["resolver"], _make_event({"resources": []}))
        assert result["statusCode"] == 400
