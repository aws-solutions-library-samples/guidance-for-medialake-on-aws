"""Unit tests for pipeline CRUD API routes.

Tests create_pipeline, get_pipeline, update_pipeline, and delete_pipeline
using moto for DynamoDB mocking.


The current HTTP contract:

* ``POST /pipelines`` with ``deploy=false`` (default) → **201 Created**
  and ``status="draft"``. No Deploy Lambda invocation.
* ``POST /pipelines`` with ``deploy=true`` → **202 Accepted** with
  ``status="initializing"``. Requires ``DEPLOY_PIPELINE_FN_ARN`` env
  var and a patched Lambda client (``_lambda_client``) on the route
  module — see ``test_pipeline_lifecycle_routes.py`` and
  ``test_lifecycle_integration.py`` for the deploy-path coverage.
* ``DELETE /pipelines/{id}`` with no deployed resources → **204 No
  Content** + synchronous delete.
* ``DELETE /pipelines/{id}`` with deployed resources → **202 Accepted**
  + async undeploy via the Deploy Lambda.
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

PIPELINES_TABLE = "test-pipelines"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_pipelines_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Mock context — bound on every route module to survive the
# ``from shared_utilities import get_current_context`` binding pattern.
# ---------------------------------------------------------------------------


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID
    # ``_resolve_principal_type`` reads ``ctx.raw_claims`` to derive the
    # authorizer principal type; an empty dict falls back to ``"user"``.
    raw_claims: dict = {}


def _route_context_patches():
    """Return the stack of context-patches covering every route module
    exercised by this test suite.

    Each pipeline route does ``from shared_utilities import get_current_context``
    which binds the function into the route's own module namespace — so
    patching only ``shared_utilities.get_current_context`` is NOT enough.
    We must patch the binding on every route module whose routes we call.
    """
    return [
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch(
            "pipelines.api.routes.create_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.get_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.update_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.delete_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
    query_params: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": query_params,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _extract_path_params(path: str) -> dict | None:
    parts = path.strip("/").split("/")
    params = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        params["pipelineId"] = parts[1]
    return params if params else None


def _sample_create_body(**overrides) -> dict:
    """Build a minimal create pipeline request body."""
    body = {
        "name": "test-pipeline",
        "description": "A test pipeline",
        "configuration": {
            "nodes": [
                {
                    "instance_id": "n_abc12345",
                    "node_type": "s3-trigger",
                    "alias": "s3_trigger",
                    "category": "trigger",
                    "execution_pattern": "lambda",
                    "position": {"x": 0, "y": 0},
                    "configuration": {},
                },
                {
                    "instance_id": "n_def67890",
                    "node_type": "transcode-video",
                    "alias": "transcode",
                    "category": "media_processing",
                    "execution_pattern": "lambda",
                    "position": {"x": 200, "y": 0},
                    "configuration": {},
                },
            ],
            "edges": [
                {
                    "id": "e_001",
                    "source": "n_abc12345",
                    "source_handle": "out",
                    "target": "n_def67890",
                    "target_handle": "in",
                    "data_type": "any",
                },
            ],
            "settings": {
                "auto_start": False,
                "retry_attempts": 3,
                "timeout": 3600,
                "max_concurrent_executions": 40,
            },
        },
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch):
    """Create a resolver with all pipeline CRUD routes registered,
    backed by moto-mocked DynamoDB."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        # Reset lazy repository + lambda-client singletons
        import pipelines.api.routes.create_pipeline as cp
        import pipelines.api.routes.delete_pipeline as dp
        import pipelines.api.routes.get_pipeline as gp
        import pipelines.api.routes.update_pipeline as up
        from pipelines.api.routes.create_pipeline import register_create_pipeline_route
        from pipelines.api.routes.delete_pipeline import register_delete_pipeline_route
        from pipelines.api.routes.get_pipeline import register_get_pipeline_route
        from pipelines.api.routes.update_pipeline import register_update_pipeline_route
        from shared_utilities import register_exception_handlers

        cp._repository = None
        cp._lambda_client = None
        gp._repository = None
        up._repository = None
        dp._repository = None
        dp._lambda_client = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_create_pipeline_route(resolver)
        register_get_pipeline_route(resolver)
        register_update_pipeline_route(resolver)
        register_delete_pipeline_route(resolver)

        yield resolver

        # Cleanup singletons
        cp._repository = None
        cp._lambda_client = None
        gp._repository = None
        up._repository = None
        dp._repository = None
        dp._lambda_client = None


def _patch_prompt_gateway(monkeypatch, gateway_cls) -> None:
    """Swap the prompts gateway under ``routes._prompt_bindings``.

    The route imports that helper lazily, so it is imported here first (under
    both module spellings) so the patch lands on the object the route will use.
    """
    import importlib
    import sys

    for mod_path in ("pipelines.api.routes._prompt_bindings", "routes._prompt_bindings"):
        try:
            importlib.import_module(mod_path)
        except ImportError:
            continue
    for name, mod in list(sys.modules.items()):
        if mod is not None and name.endswith("_prompt_bindings"):
            monkeypatch.setattr(mod, "get_prompts_gateway", lambda: gateway_cls(), raising=False)


def _resolve(app, event: dict) -> dict:
    """Resolve an event and return parsed response.

    Patches the context lookup on every route module we register so the
    route sees ``TENANT_ID`` / ``USER_ID`` regardless of which
    ``from shared_utilities import get_current_context`` binding it holds.
    Also suppresses EventBridge publishing which would otherwise try to
    reach a real bus.
    """
    context_patches = _route_context_patches()
    with (
        context_patches[0],
        context_patches[1],
        context_patches[2],
        context_patches[3],
        context_patches[4],
        patch("shared_utilities.events.publish_event"),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# POST /pipelines (no deploy flag — default, 201 Created draft)
# ==================================================================


class TestCreatePipeline:
    """Cover the default ``deploy=false`` path only.

    The ``deploy=true`` path (HTTP 202 + async Deploy Lambda invocation)
    is covered by ``test_pipeline_lifecycle_routes.py`` and
    ``test_lifecycle_integration.py`` which correctly mock the
    ``_lambda_client`` singleton on the route module.
    """

    def test_create_valid_pipeline(self, app):
        event = _make_event("POST", "/pipelines", body=_sample_create_body())
        result = _resolve(app, event)

        assert result["statusCode"] == 201
        assert "pipelineId" in result["body"]["data"]
        assert result["body"]["data"]["status"] == "draft"
        # The save returns the version the canvas now holds.
        assert result["body"]["data"]["currentVersion"] == 1
        assert result["body"]["data"]["deployedVersion"] is None
        # Draft path MUST NOT expose a versionToken or executionArn.
        assert "executionArn" not in result["body"]["data"]

    def test_create_pipeline_with_invalid_name(self, app):
        body = _sample_create_body(name="!!!")
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 400

    def test_create_pipeline_accepts_spaces_and_symbols_and_normalizes(self, app):
        body = _sample_create_body(name="  Sports   Review: Q3 (v2)  ")
        result = _resolve(app, _make_event("POST", "/pipelines", body=body))

        assert result["statusCode"] == 201, result
        pipeline_id = result["body"]["data"]["pipelineId"]
        stored = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert stored["body"]["data"]["name"] == "Sports Review: Q3 (v2)"

    def test_create_pipeline_rejects_name_differing_only_in_case(self, app):
        first = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="My Pipeline"))
        )
        assert first["statusCode"] == 201, first

        dup = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="MY pipeline"))
        )
        assert dup["statusCode"] == 409
        assert "PIPE_003" in str(dup["body"])

    def test_create_pipeline_rejects_name_differing_only_in_whitespace(self, app):
        first = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="My Pipeline"))
        )
        assert first["statusCode"] == 201, first

        dup = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name=" My   Pipeline "))
        )
        # Main returns duplicate names as a 409 carrying PIPE_003.
        assert dup["statusCode"] == 409
        assert "PIPE_003" in str(dup["body"])

    def test_create_pipeline_with_cycle_rejected(self, app):
        """A graph with a cycle should be rejected with PIPE_006."""
        body = _sample_create_body()
        body["configuration"]["nodes"] = [
            {
                "instance_id": "n_a",
                "node_type": "action-a",
                "alias": "node_a",
                "category": "media_processing",
                "execution_pattern": "lambda",
            },
            {
                "instance_id": "n_b",
                "node_type": "action-b",
                "alias": "node_b",
                "category": "media_processing",
                "execution_pattern": "lambda",
            },
        ]
        body["configuration"]["edges"] = [
            {"id": "e1", "source": "n_a", "target": "n_b", "data_type": "any"},
            {"id": "e2", "source": "n_b", "target": "n_a", "data_type": "any"},
        ]
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 400
        assert "PIPE_006" in str(result["body"])

    def test_a_validation_failure_uses_the_standard_error_envelope(self, app):
        """The reason a save failed must reach the client READABLE.

        It used to be a Python list stringified into Powertools' own
        ``{"statusCode", "message"}`` body, which the client's normaliser does not
        recognise — so the canvas could only ever say "Couldn't save the pipeline".
        """
        import json as _json

        body = _sample_create_body()
        body["configuration"]["nodes"] = [
            {
                "instance_id": "n_a",
                "node_type": "action-a",
                "alias": "node_a",
                "category": "media_processing",
                "execution_pattern": "lambda",
            },
            {
                "instance_id": "n_b",
                "node_type": "action-b",
                "alias": "node_b",
                "category": "media_processing",
                "execution_pattern": "lambda",
            },
        ]
        body["configuration"]["edges"] = [
            {"id": "e1", "source": "n_a", "target": "n_b", "data_type": "any"},
            {"id": "e2", "source": "n_b", "target": "n_a", "data_type": "any"},
        ]
        result = _resolve(app, _make_event("POST", "/pipelines", body=body))

        assert result["statusCode"] == 400
        payload = (
            result["body"] if isinstance(result["body"], dict) else _json.loads(result["body"])
        )
        error = payload["error"]
        assert error["code"] == "PIPE_VALIDATION_FAILED"
        # Readable on its own — not a repr of a list.
        assert error["message"].startswith("Cyclic dependency")
        assert "[{" not in error["message"]
        assert [d["code"] for d in error["details"]] == ["PIPE_006"]

    def _binding_body(self):
        body = _sample_create_body()
        body["configuration"]["nodes"] = [
            {
                "instance_id": "n_a",
                "node_type": "analyze-text",
                "alias": "describe",
                "category": "content_analysis",
                "execution_pattern": "lambda",
                "configuration": {
                    "prompt": {"promptId": "product-shot-description", "range": "^1"},
                    "variables": {"asset_name": "{{x}}", "typo": "{{y}}"},
                },
            }
        ]
        body["configuration"]["edges"] = []
        return body

    @pytest.mark.real_prompts
    def test_create_pipeline_with_mismatched_prompt_binding_rejected(self, app, monkeypatch):
        """A node mapping a slot the prompt does not declare is refused at SAVE
        with PIPE_019 — not left to degrade to an empty render at execution."""
        from domain.prompt_bindings import BindingVerdict

        class _Gateway:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                assert binding.prompt_ref == "product-shot-description"
                return BindingVerdict(
                    found=True, unknown_variables=("typo",), declared_variables=("asset_name",)
                )

        _patch_prompt_gateway(monkeypatch, _Gateway)

        result = _resolve(app, _make_event("POST", "/pipelines", body=self._binding_body()))
        assert result["statusCode"] == 400
        assert "PIPE_019" in str(result["body"])
        assert "typo" in str(result["body"])

    @pytest.mark.real_prompts
    def test_create_pipeline_fails_closed_when_prompt_service_is_down(self, app, monkeypatch):
        from shared_utilities.exceptions import CircuitBreakerOpenError

        class _Gateway:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                raise CircuitBreakerOpenError("prompts")

        _patch_prompt_gateway(monkeypatch, _Gateway)

        result = _resolve(app, _make_event("POST", "/pipelines", body=self._binding_body()))
        assert result["statusCode"] == 503

    def test_create_pipeline_duplicate_name_rejected(self, app):
        """Duplicate name within tenant should be rejected with PIPE_003."""
        _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="unique-name"))
        )

        event2 = _make_event("POST", "/pipelines", body=_sample_create_body(name="unique-name"))
        result = _resolve(app, event2)

        assert result["statusCode"] == 409
        assert "PIPE_003" in str(result["body"])

    def test_create_pipeline_empty_graph(self, app):
        """A pipeline with no nodes is valid — persists as draft."""
        body = _sample_create_body()
        body["configuration"]["nodes"] = []
        body["configuration"]["edges"] = []
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 201
        assert result["body"]["data"]["status"] == "draft"


# ==================================================================
# POST /pipelines — template lineage (source_template_id / version)
# ==================================================================


def _resolve_capturing_event(app, event: dict):
    """Resolve and return ``(parsed_response, captured_event)``.

    Like :func:`_resolve` but captures the single domain event passed to
    ``publish_event`` so tests can assert its ``detail_type`` (the
    create route emits ``PipelineCreatedFromTemplate`` when a template
    lineage is supplied, ``PipelineCreated`` otherwise).
    """
    captured: dict = {}

    def _capture(evt, *args, **kwargs):
        captured["event"] = evt
        return "event-id"

    context_patches = _route_context_patches()
    with (
        context_patches[0],
        context_patches[1],
        context_patches[2],
        context_patches[3],
        context_patches[4],
        patch("shared_utilities.events.publish_event", side_effect=_capture),
        patch(
            "pipelines.api.routes.create_pipeline.publish_event",
            side_effect=_capture,
        ),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}, captured.get("event")


class TestCreatePipelineFromTemplate:
    """Cover the template-lineage threading on ``POST /pipelines``.

    When ``templateId`` / ``templateVersion`` are supplied they must be
    persisted onto the pipeline row as ``source_template_id`` /
    ``source_template_version`` and the create event must be emitted as
    ``PipelineCreatedFromTemplate`` (constant
    ``PIPELINE_CREATED_FROM_TEMPLATE``).
    """

    def test_template_lineage_persisted_on_row(self, app):
        body = _sample_create_body(
            name="from-template",
            templateId="tmpl-abc123",
            templateVersion="1.0.0",
        )
        event = _make_event("POST", "/pipelines", body=body)
        result, _ = _resolve_capturing_event(app, event)

        assert result["statusCode"] == 201, result["body"]
        pipeline_id = result["body"]["data"]["pipelineId"]

        # Read the row straight from the table to confirm the snake_case
        # lineage attributes were persisted by the repository serializer.
        import boto3

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        item = table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
            "Item"
        ]
        assert item["source_template_id"] == "tmpl-abc123"
        assert item["source_template_version"] == "1.0.0"

    def test_template_lineage_emits_created_from_template_event(self, app):
        body = _sample_create_body(
            name="from-template-event",
            templateId="tmpl-abc123",
            templateVersion="1.0.0",
        )
        event = _make_event("POST", "/pipelines", body=body)
        result, published = _resolve_capturing_event(app, event)

        assert result["statusCode"] == 201, result["body"]
        assert published is not None
        assert published.detail_type == "PipelineCreatedFromTemplate"
        assert published.source_template_id == "tmpl-abc123"
        assert published.source_template_version == "1.0.0"

    def test_no_template_emits_plain_created_event(self, app):
        event = _make_event("POST", "/pipelines", body=_sample_create_body(name="plain"))
        result, published = _resolve_capturing_event(app, event)

        assert result["statusCode"] == 201, result["body"]
        assert published is not None
        assert published.detail_type == "PipelineCreated"


# ==================================================================
# GET /pipelines/{pipelineId}
# ==================================================================


class TestGetPipeline:
    def test_get_existing_pipeline(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        get_event = _make_event("GET", f"/pipelines/{pipeline_id}")
        result = _resolve(app, get_event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["pipelineId"] == pipeline_id
        assert result["body"]["data"]["name"] == "test-pipeline"

    def test_get_nonexistent_returns_404(self, app):
        event = _make_event("GET", "/pipelines/nonexistent-id")
        result = _resolve(app, event)

        assert result["statusCode"] == 404


# ==================================================================
# PUT /pipelines/{pipelineId}
# ==================================================================


class TestUpdatePipeline:
    @staticmethod
    def _row(pipeline_id):
        import boto3

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        return table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
            "Item"
        ]

    def test_template_version_follows_an_in_place_upgrade(self, app):
        # The templates service sends it on upgrade; without it the row named the
        # first-imported version forever.
        body = _sample_create_body(
            name="upgraded-from-template", templateId="tmpl-abc123", templateVersion="1.0.0"
        )
        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=body))["body"]["data"][
            "pipelineId"
        ]
        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"templateVersion": "1.1.0"}),
        )
        assert result["statusCode"] == 200, result["body"]
        assert "template_version" in result["body"]["data"]["updatedFields"]
        row = self._row(pipeline_id)
        assert row["source_template_version"] == "1.1.0"
        assert row["source_template_id"] == "tmpl-abc123"
        # Lineage is not an edit: it must not mint a pipeline version, or the templates
        # service's revision baseline would read it as a tenant change.
        assert int(row["current_version"]) == 1

    def test_template_version_is_refused_without_template_lineage(self, app):
        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"templateVersion": "1.1.0"}),
        )
        assert result["statusCode"] == 400
        assert "PIPE_TEMPLATE_001" in json.dumps(result["body"])
        assert "source_template_version" not in self._row(pipeline_id)

    def test_template_id_stays_create_only(self, app):
        body = _sample_create_body(
            name="id-stays", templateId="tmpl-abc123", templateVersion="1.0.0"
        )
        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=body))["body"]["data"][
            "pipelineId"
        ]
        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"templateId": "other"})
        )
        assert result["statusCode"] in (400, 422)
        assert self._row(pipeline_id)["source_template_id"] == "tmpl-abc123"

    def test_update_name(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        update_event = _make_event(
            "PATCH",
            f"/pipelines/{pipeline_id}",
            body={"name": "updated-name"},
        )
        result = _resolve(app, update_event)

        assert result["statusCode"] == 200
        assert "name" in result["body"]["data"]["updatedFields"]

    def test_name_only_update_is_validated(self, app):
        """A name-only PATCH skips configuration validation, so the name must be
        checked on its own — it was not, before."""
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"name": "bad\u200bname"})
        )

        assert result["statusCode"] == 400
        assert "PIPE_004" in str(result["body"])

    def test_update_conflicting_with_a_deploy_is_409_and_writes_no_snapshot(self, app):
        import pipelines.api.routes.update_pipeline as up

        created = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]
        repo = up._get_repository()
        real_get = repo.get

        def _get_then_deploy_lands(tenant_id, pid):
            pipeline = real_get(tenant_id, pid)
            # A deploy finalizes (rotating the token) right after this read.
            repo.conditional_update_status(
                tenant_id=tenant_id,
                pipeline_id=pid,
                expected_token=pipeline.version_token or "",
                expected_status=pipeline.status.value,
                new_status=pipeline.status.value,
                new_version_token="rotated-by-deploy",
            )
            return pipeline

        body = {
            "description": "stale edit",
            "configuration": _sample_create_body()["configuration"],
        }
        with patch.object(repo, "get", side_effect=_get_then_deploy_lands):
            result = _resolve(app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body=body))

        assert result["statusCode"] == 409, result
        assert "PIPE_022" in str(result["body"])
        stored = real_get(TENANT_ID, pipeline_id)
        assert stored.description != "stale edit"
        assert stored.current_version == 1
        versions, _ = repo.list_versions(TENANT_ID, pipeline_id, limit=10)
        assert all(v.get("version") != 2 for v in versions)

    def test_update_can_change_only_the_case_of_its_own_name(self, app):
        created = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="My Pipeline"))
        )
        pipeline_id = created["body"]["data"]["pipelineId"]

        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"name": "MY PIPELINE"})
        )

        assert result["statusCode"] == 200, result
        stored = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert stored["body"]["data"]["name"] == "MY PIPELINE"

    def test_update_rejects_a_case_variant_of_another_pipelines_name(self, app):
        _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body(name="First")))
        second = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="Second"))
        )
        pipeline_id = second["body"]["data"]["pipelineId"]

        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"name": "first"})
        )

        assert result["statusCode"] == 409
        assert "PIPE_003" in str(result["body"])

    def test_update_name_with_spaces(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"name": "Renamed  Pipeline!"}),
        )

        assert result["statusCode"] == 200
        assert "name" in result["body"]["data"]["updatedFields"]

    def test_update_nonexistent_returns_404(self, app):
        event = _make_event(
            "PATCH",
            "/pipelines/nonexistent-id",
            body={"name": "new-name"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 404

    def test_update_with_duplicate_name_rejected(self, app):
        _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body(name="first")))
        create2 = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="second"))
        )
        pipeline_id_2 = create2["body"]["data"]["pipelineId"]

        event = _make_event(
            "PATCH",
            f"/pipelines/{pipeline_id_2}",
            body={"name": "first"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 409
        assert "PIPE_003" in str(result["body"])

    @staticmethod
    def _moved(config: dict, dx: int) -> dict:
        moved = json.loads(json.dumps(config))
        for node in moved["nodes"]:
            node["position"] = {"x": node["position"]["x"] + dx, "y": node["position"]["y"] + 40}
        return moved

    def test_position_only_save_persists_layout_without_a_new_version(self, app):
        """Dragging nodes and saving is a layout change, not a new definition: it is
        written, but mints no version and no snapshot."""
        import pipelines.api.routes.update_pipeline as up

        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        moved = self._moved(_sample_create_body()["configuration"], dx=500)

        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": moved}),
        )

        assert result["statusCode"] == 200, result["body"]
        fields = result["body"]["data"]["updatedFields"]
        assert "layout" in fields
        assert "configuration" not in fields
        stored = up._get_repository().get(TENANT_ID, pipeline_id)
        assert stored.current_version == 1
        assert {n.instance_id: n.position for n in stored.configuration.nodes} == {
            "n_abc12345": {"x": 500, "y": 40},
            "n_def67890": {"x": 700, "y": 40},
        }
        versions, _ = up._get_repository().list_versions(TENANT_ID, pipeline_id, limit=10)
        assert all(v.get("version") != 2 for v in versions)

    def test_a_real_change_alongside_a_move_still_mints_a_version(self, app):
        import pipelines.api.routes.update_pipeline as up

        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        changed = self._moved(_sample_create_body()["configuration"], dx=500)
        changed["nodes"][1]["alias"] = "transcode_renamed"

        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": changed}),
        )

        assert result["statusCode"] == 200, result["body"]
        assert "configuration" in result["body"]["data"]["updatedFields"]
        assert up._get_repository().get(TENANT_ID, pipeline_id).current_version == 2

    def test_saving_an_unchanged_definition_mints_no_version(self, app):
        """Deploy saves the canvas before deploying; right after a Save that save is
        identical and must not create an empty new version."""
        import pipelines.api.routes.update_pipeline as up

        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        same = _sample_create_body()["configuration"]

        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": same}),
        )

        assert result["statusCode"] == 200, result["body"]
        assert "configuration" not in result["body"]["data"]["updatedFields"]
        assert result["body"]["data"]["currentVersion"] == 1
        stored = up._get_repository().get(TENANT_ID, pipeline_id)
        assert (stored.current_version, stored.edit_revision) == (1, 1)
        assert up._get_repository().get_version(TENANT_ID, pipeline_id, 2) is None

    def test_update_configuration_with_validation(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        new_config = {
            "nodes": [
                {
                    "instance_id": "n_new1",
                    "node_type": "action-new",
                    "alias": "new_action",
                    "category": "media_processing",
                    "execution_pattern": "lambda",
                },
            ],
            "edges": [],
            "settings": {"auto_start": False, "retry_attempts": 2, "timeout": 1800},
        }
        event = _make_event(
            "PATCH",
            f"/pipelines/{pipeline_id}",
            body={"configuration": new_config},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert "configuration" in data["updatedFields"]
        # A configuration save is a new version, not deployed.
        assert data["currentVersion"] == 2
        assert data["deployedVersion"] is None
        assert data["status"] == "draft"

    def test_a_rename_returns_the_unchanged_version(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]
        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"name": "renamed-x"})
        )
        assert result["body"]["data"]["currentVersion"] == 1


# ==================================================================
# DELETE /pipelines/{pipelineId}
# ==================================================================


class TestPipelineSettingsRoutes:
    """The ``settings`` block on create/update, now that every setting takes effect."""

    @staticmethod
    def _settings_body(**settings) -> dict:
        body = _sample_create_body()
        body["configuration"]["settings"] = settings
        return body

    @staticmethod
    def _stored(pipeline_id: str):
        import pipelines.api.routes.update_pipeline as up

        return up._get_repository().get(TENANT_ID, pipeline_id).configuration.settings

    def test_auto_start_true_is_refused(self, app):
        result = _resolve(
            app, _make_event("POST", "/pipelines", body=self._settings_body(auto_start=True))
        )

        assert result["statusCode"] == 400
        assert "autoStart is not supported" in json.dumps(result["body"])

    def test_auto_start_false_is_accepted_and_not_stored(self, app):
        # Every published template body carries "autoStart": false.
        result = _resolve(
            app,
            _make_event("POST", "/pipelines", body=self._settings_body(autoStart=False)),
        )

        assert result["statusCode"] == 201, result["body"]
        stored = self._stored(result["body"]["data"]["pipelineId"])
        assert "auto_start" not in stored.model_dump()

    def test_no_timeout_means_no_deadline(self, app):
        result = _resolve(app, _make_event("POST", "/pipelines", body=self._settings_body()))

        stored = self._stored(result["body"]["data"]["pipelineId"])
        assert stored.timeout is None
        assert stored.retry_attempts is None
        assert stored.max_concurrent_executions == 40

    @pytest.mark.parametrize(
        "settings",
        [
            {"max_concurrent_executions": 1001},
            {"max_concurrent_executions": 0},
            {"timeout": 0},
            {"timeout": 366 * 24 * 3600},
            {"retry_attempts": 6},
        ],
    )
    def test_out_of_range_values_are_refused(self, app, settings):
        result = _resolve(
            app, _make_event("POST", "/pipelines", body=self._settings_body(**settings))
        )

        assert result["statusCode"] == 400

    def test_values_are_stored_as_sent(self, app):
        body = self._settings_body(retry_attempts=1, timeout=25200, max_concurrent_executions=10)
        result = _resolve(app, _make_event("POST", "/pipelines", body=body))

        stored = self._stored(result["body"]["data"]["pipelineId"])
        assert (stored.retry_attempts, stored.timeout, stored.max_concurrent_executions) == (
            1,
            25200,
            10,
        )

    def test_update_keeps_the_stored_identity_policy(self, app):
        """``identity`` is not in the request, so rebuilding settings used to drop it."""
        from domain.models import IdentitySettings

        import pipelines.api.routes.update_pipeline as up

        created = _resolve(app, _make_event("POST", "/pipelines", body=self._settings_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]
        repo = up._get_repository()
        pipeline = repo.get(TENANT_ID, pipeline_id)
        pipeline.configuration.settings.identity = IdentitySettings(review_mode="required")
        repo.update(TENANT_ID, pipeline)

        config = self._settings_body(max_concurrent_executions=7)["configuration"]
        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config}),
        )

        assert result["statusCode"] == 200, result["body"]
        stored = self._stored(pipeline_id)
        assert stored.max_concurrent_executions == 7
        assert stored.identity is not None
        assert stored.identity.review_mode == "required"

    def test_a_fetched_identity_sent_back_is_accepted_and_ignored(self, app):
        """GET returns settings.identity; a PATCH of that body must not be refused,
        and a client cannot change the stored policy through it."""
        from domain.models import IdentitySettings

        import pipelines.api.routes.update_pipeline as up

        created = _resolve(app, _make_event("POST", "/pipelines", body=self._settings_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]
        repo = up._get_repository()
        pipeline = repo.get(TENANT_ID, pipeline_id)
        pipeline.configuration.settings.identity = IdentitySettings(review_mode="required")
        repo.update(TENANT_ID, pipeline)

        config = self._settings_body()["configuration"]
        config["settings"]["identity"] = {"review_mode": "auto"}
        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config}),
        )
        assert result["statusCode"] == 200, result["body"]
        assert self._stored(pipeline_id).identity.review_mode == "required"

    def test_patch_accepts_the_configuration_exactly_as_get_returns_it(self, app):
        """GET returns ``configuration.variables`` and ``settings.identity``; sending the
        whole configuration back must not be refused, and the stored values are kept."""
        created = _resolve(app, _make_event("POST", "/pipelines", body=self._settings_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]

        got = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert got["statusCode"] == 200, got["body"]
        config = got["body"]["data"]["configuration"]
        assert "variables" in config

        result = _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config}),
        )

        assert result["statusCode"] == 200, result["body"]

    def test_the_version_snapshot_records_the_concurrency_limit(self, app):
        import pipelines.api.routes.update_pipeline as up

        created = _resolve(app, _make_event("POST", "/pipelines", body=self._settings_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]
        config = self._settings_body(max_concurrent_executions=7, timeout=600)["configuration"]
        _resolve(
            app,
            _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config}),
        )

        version = up._get_repository().get_version(TENANT_ID, pipeline_id, 2)
        snapshot = json.loads(version["snapshot"])
        # The whole configuration as saved.
        settings = snapshot["configuration"]["settings"]
        assert {
            k: settings[k] for k in ("retry_attempts", "timeout", "max_concurrent_executions")
        } == {
            "retry_attempts": None,
            "timeout": 600,
            "max_concurrent_executions": 7,
        }


class TestDeletePipeline:
    """Cover the **synchronous** delete path (no deployed resources →
    HTTP 204 No Content).

    The **async** delete path (deployed resources → HTTP 202 + async
    Deploy Lambda undeploy) is covered by
    ``test_pipeline_lifecycle_routes.py`` and
    ``test_lifecycle_integration.py``.  A draft pipeline created in
    this suite never has deployed resources, so every delete here
    follows the synchronous branch.
    """

    def test_delete_existing_pipeline(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        event = _make_event("DELETE", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 204

    def test_delete_nonexistent_returns_404(self, app):
        event = _make_event("DELETE", "/pipelines/nonexistent-id")
        result = _resolve(app, event)

        assert result["statusCode"] == 404

    def test_delete_draft_removes_record_synchronously(self, app):
        """A draft pipeline (no deployed SFN / Lambdas) is deleted
        synchronously: subsequent GET returns 404 because the row is gone,
        NOT because ``status=deleting`` (which would apply only to the
        async undeploy path covered elsewhere)."""
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        delete_result = _resolve(app, _make_event("DELETE", f"/pipelines/{pipeline_id}"))
        assert delete_result["statusCode"] == 204

        get_result = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert get_result["statusCode"] == 404
