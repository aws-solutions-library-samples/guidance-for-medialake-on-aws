"""Tests — prompt-reference lookup route.

``GET /pipelines/prompt-references/{promptId}`` answers "which LIVE pipelines in
this tenant bind this prompt?" so the Prompt Service can refuse to archive a
prompt that is still in use. The response is ALWAYS 200 with a (possibly empty)
list — no references is the ordinary answer, not an error.

A public ``pipelines:read`` route. The Prompt Service reaches it as the
``prompts-api`` service principal over SigV4 through the universal authorizer,
whose seeded ceiling carries ``pipelines:read``; the same route serves the UI.
"""

from __future__ import annotations

import json

import pytest

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines-prompt-refs"
TENANT_ID = "tenant-test"
USER_ID = "user-test"
PROMPT_ID = "image-topic-summary"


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
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _put_pipeline(
    pipeline_id: str,
    *,
    prompt_id: str | None,
    status: str = "deployed",
    sk_suffix: str = "",
    config_as_string: bool = False,
    configuration=None,
):
    """Write a pipeline record, optionally binding *prompt_id* in a node config."""
    if configuration is None:
        node = {"nodeId": "n1", "type": "agent-task"}
        if prompt_id is not None:
            node["prompt"] = {"promptId": prompt_id, "alias": "production"}
        configuration = {"nodes": [node], "edges": []}

    table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"PIPELINE#{pipeline_id}{sk_suffix}",
            "type": "PIPELINE",
            "pipeline_id": pipeline_id,
            "name": f"Pipeline {pipeline_id}",
            "status": status,
            "configuration": (json.dumps(configuration) if config_as_string else configuration),
        }
    )


def _set_context():
    from shared_utilities.request_context import RequestContext, set_request_context

    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID))


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _make_event(prompt_id: str) -> dict:
    path = f"/pipelines/prompt-references/{prompt_id}"
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "headers": {},
        "queryStringParameters": None,
        "pathParameters": {"promptId": prompt_id},
        "body": None,
        "requestContext": {"requestId": "req-1", "stage": "v1"},
        "isBase64Encoded": False,
    }


@pytest.fixture
def app(monkeypatch):
    """Resolver with the prompt-reference route registered, backed by moto."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.prompt_references as pr
        from pipelines.api.routes.prompt_references import (
            register_prompt_references_route,
        )
        from shared_utilities import register_exception_handlers

        pr._table = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_prompt_references_route(resolver)

        yield resolver

        pr._table = None
        _clear_context()


def _resolve(app, prompt_id: str = PROMPT_ID):
    _set_context()
    response = app.resolve(_make_event(prompt_id), {})
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str and isinstance(body_str, str) else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


def _ids(result) -> list[str]:
    return [i["pipelineId"] for i in result["body"]["data"]["items"]]


class TestPromptReferences:
    def test_no_pipelines_returns_empty_list(self, app):
        result = _resolve(app)
        assert result["statusCode"] == 200
        assert _ids(result) == []

    def test_binding_pipeline_is_reported(self, app):
        _put_pipeline("pipe-bound", prompt_id=PROMPT_ID)
        assert _ids(_resolve(app)) == ["pipe-bound"]

    def test_pipeline_bound_by_slug_key_is_reported_when_asked_by_that_slug(self, app):
        """A node may spell its binding ``prompt.slug``; asked about the slug,
        the route must find it, or an archive slips past a live binding."""
        _put_pipeline(
            "pipe-slug",
            prompt_id=None,
            configuration={
                "nodes": [
                    {
                        "nodeId": "n1",
                        "type": "analyze-text",
                        "prompt": {"slug": "product-shot-description", "alias": "production"},
                    }
                ],
                "edges": [],
            },
        )
        assert _ids(_resolve(app, "product-shot-description")) == ["pipe-slug"]

    def test_slug_travelling_in_prompt_id_is_matched_as_a_plain_string(self, app):
        """The common form: the slug sits in ``promptId`` and is forwarded verbatim."""
        _put_pipeline("pipe-slug-in-id", prompt_id="product-shot-description")
        assert _ids(_resolve(app, "product-shot-description")) == ["pipe-slug-in-id"]

    def test_pipeline_binding_another_prompt_is_not_reported(self, app):
        _put_pipeline("pipe-other", prompt_id="some-other-prompt")
        assert _ids(_resolve(app)) == []

    def test_pipeline_with_no_prompt_block_is_not_reported(self, app):
        _put_pipeline("pipe-plain", prompt_id=None)
        assert _ids(_resolve(app)) == []

    def test_deleted_pipeline_does_not_block_archive(self, app):
        """A deleted pipeline's binding is stale — it must not block an archive."""
        _put_pipeline("pipe-dead", prompt_id=PROMPT_ID, status="deleted")
        assert _ids(_resolve(app)) == []

    def test_pipeline_being_deleted_does_not_block_archive(self, app):
        """DELETE on a deployed pipeline is asynchronous: it sits in ``deleting`` until
        the undeploy finishes. Found on a live deploy: a template uninstall deleted
        the pipelines first and the prompt archive that followed was refused for them.
        """
        _put_pipeline("pipe-going", prompt_id=PROMPT_ID, status="deleting")
        assert _ids(_resolve(app)) == []

    def test_version_snapshot_is_not_a_live_reference(self, app):
        """Only the PIPELINE#{id} record counts; VERSION/DRAFT siblings do not."""
        _put_pipeline("pipe-v", prompt_id=PROMPT_ID, sk_suffix="#VERSION#1")
        assert _ids(_resolve(app)) == []

    def test_configuration_stored_as_json_string_is_walked(self, app):
        """The configuration is serialized on write, so a string must parse."""
        _put_pipeline("pipe-str", prompt_id=PROMPT_ID, config_as_string=True)
        assert _ids(_resolve(app)) == ["pipe-str"]

    def test_snake_case_prompt_id_is_also_matched(self, app):
        _put_pipeline(
            "pipe-snake",
            prompt_id=None,
            configuration={"nodes": [{"prompt": {"prompt_id": PROMPT_ID}}]},
        )
        assert _ids(_resolve(app)) == ["pipe-snake"]

    def test_deeply_nested_prompt_block_is_found(self, app):
        """Node config nesting differs by node type, so the walk is recursive."""
        _put_pipeline(
            "pipe-deep",
            prompt_id=None,
            configuration={
                "stages": [{"steps": [{"config": {"prompt": {"promptId": PROMPT_ID}}}]}]
            },
        )
        assert _ids(_resolve(app)) == ["pipe-deep"]

    def test_malformed_configuration_does_not_raise(self, app):
        """One bad record must not break the whole reference check."""
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        table.put_item(
            Item={
                "PK": f"TENANT#{TENANT_ID}",
                "SK": "PIPELINE#pipe-bad",
                "pipeline_id": "pipe-bad",
                "name": "Bad",
                "status": "deployed",
                "configuration": "{not json",
            }
        )
        _put_pipeline("pipe-good", prompt_id=PROMPT_ID)
        result = _resolve(app)
        assert result["statusCode"] == 200
        assert _ids(result) == ["pipe-good"]

    def test_multiple_binders_are_all_reported(self, app):
        _put_pipeline("pipe-a", prompt_id=PROMPT_ID)
        _put_pipeline("pipe-b", prompt_id=PROMPT_ID)
        _put_pipeline("pipe-c", prompt_id="unrelated")
        assert sorted(_ids(_resolve(app))) == ["pipe-a", "pipe-b"]

    def test_response_carries_name_and_status_for_the_error_message(self, app):
        """The Prompt Service surfaces these in its 409, so they must be present."""
        _put_pipeline("pipe-named", prompt_id=PROMPT_ID)
        item = _resolve(app)["body"]["data"]["items"][0]
        assert item["name"] == "Pipeline pipe-named"
        assert item["status"] == "deployed"
