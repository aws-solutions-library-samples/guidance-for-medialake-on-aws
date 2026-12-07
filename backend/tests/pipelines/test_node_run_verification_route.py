"""Tests — internal node-run verification route.

``GET /pipelines/node-runs/{nodeRunId}/verification`` resolves a
scope-owner metadata write's TRUE execution mode server-side: NODERUN pointer
row (strongly consistent) → owning execution record → ``is_test``/``draft_id``.
The response is ALWAYS 200 with the fail-closed shape — an unresolvable run
is ``verified: false``, never an error.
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

from domain.models import Execution, ExecutionStatus

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

EXECUTIONS_TABLE = "test-executions-verification"
TENANT_ID = "tenant-test"
USER_ID = "user-test"
EXEC_ID = "exec-1"
NODE_RUN_ID = "nr-42"


def _create_executions_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=EXECUTIONS_TABLE,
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


def _set_context():
    from shared_utilities.request_context import RequestContext, set_request_context

    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID))


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _make_event(node_run_id: str) -> dict:
    path = f"/pipelines/node-runs/{node_run_id}/verification"
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "headers": {},
        "queryStringParameters": None,
        "pathParameters": {"nodeRunId": node_run_id},
        "body": None,
        "requestContext": {"requestId": "req-1", "stage": "v1"},
        "isBase64Encoded": False,
    }


def _execution(**overrides) -> Execution:
    base = {
        "execution_id": EXEC_ID,
        "tenant_id": TENANT_ID,
        "pipeline_id": "pipe-1",
        "pipeline_name": "Pipe",
        "status": ExecutionStatus.RUNNING,
        "start_time": "2026-07-14T00:00:00Z",
    }
    base.update(overrides)
    return Execution(**base)


@pytest.fixture
def app(monkeypatch):
    """Resolver with the verification route registered, backed by moto DynamoDB."""
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", EXECUTIONS_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_executions_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.node_run_verification as nrv
        from pipelines.api.routes.node_run_verification import (
            register_node_run_verification_route,
        )
        from shared_utilities import register_exception_handlers

        nrv._repository = None
        # Collapse the bounded pointer-lookup wait — no ingest lag under moto.
        monkeypatch.setattr(nrv, "_RETRY_WAITS", (0.0,))

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_node_run_verification_route(resolver)

        yield resolver

        nrv._repository = None
        _clear_context()


def _resolve(app, event):
    _set_context()
    response = app.resolve(event, {})
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str and isinstance(body_str, str) else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


def _repo():
    from infra.repositories import ExecutionRepository

    return ExecutionRepository(EXECUTIONS_TABLE)


class TestNodeRunVerificationRoute:
    def test_verified_production_run(self, app):
        repo = _repo()
        repo.create_execution(TENANT_ID, _execution())
        repo.write_node_run_pointer(TENANT_ID, NODE_RUN_ID, EXEC_ID)

        result = _resolve(app, _make_event(NODE_RUN_ID))

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert {k: v for k, v in data.items() if k != "writerRun"} == {
            "verified": True,
            "isTest": False,
            "isDraft": False,
            "executionId": EXEC_ID,
        }
        # A bare pointer still yields a writerRun with the run and pipeline identity.
        writer = data["writerRun"]
        assert writer["executionId"] == EXEC_ID and writer["nodeRunId"] == NODE_RUN_ID
        assert writer["pipeline"]["kind"] == "pipeline"
        assert writer["node"] == {"kind": "node", "id": "", "nameAtWrite": ""}

    def test_writer_run_carries_the_node_identity_from_the_pointer(self, app):
        """The scope owner stamps provenance from THIS: the pipeline as named when
        the run started, and the node (type@version, instance) that wrote."""
        repo = _repo()
        execution = _execution()
        repo.create_execution(TENANT_ID, execution)
        repo.write_node_run_pointer(
            TENANT_ID,
            NODE_RUN_ID,
            EXEC_ID,
            node_id="update-asset-metadata",
            node_version="3.0.0",
            node_instance_id="n_write",
            step_name="write",
            manifest_digest="sha256:" + "a" * 64,
            pipeline_version=7,
        )

        data = _resolve(app, _make_event(NODE_RUN_ID))["body"]["data"]
        writer = data["writerRun"]
        assert writer["pipeline"]["id"] == execution.pipeline_id
        assert writer["pipeline"]["nameAtWrite"] == execution.pipeline_name
        assert writer["pipeline"]["version"] == 7
        assert writer["node"] == {
            "kind": "node",
            "id": "update-asset-metadata",
            "version": "3.0.0",
            "coordinate": "update-asset-metadata@3.0.0",
            "nameAtWrite": "update-asset-metadata",
        }
        assert writer["nodeInstanceId"] == "n_write"
        assert writer["manifestDigest"].startswith("sha256:")
        assert writer["isTest"] is False and writer["isDraft"] is False

    def test_writer_run_falls_back_to_the_execution_for_an_unknown_pointer_version(self, app):
        """A pointer carrying the SDK's literal ``"unknown"`` must not fail the
        verification (it did: ``int("unknown")`` → 400 → the scope owner failed
        closed and refused the write). The execution record's version is used."""
        repo = _repo()
        execution = _execution()
        repo.create_execution(TENANT_ID, execution)
        repo.write_node_run_pointer(
            TENANT_ID,
            NODE_RUN_ID,
            EXEC_ID,
            node_id="update-asset-metadata",
            node_version="3.0.0",
            pipeline_version="unknown",
        )

        result = _resolve(app, _make_event(NODE_RUN_ID))
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["verified"] is True
        pipeline = data["writerRun"]["pipeline"]
        expected = execution.pipeline_version
        if expected is None:
            assert "version" not in pipeline
        else:
            assert pipeline["version"] == int(expected)

    def test_verified_test_run(self, app):
        repo = _repo()
        repo.create_execution(TENANT_ID, _execution(is_test=True))
        repo.write_node_run_pointer(TENANT_ID, NODE_RUN_ID, EXEC_ID)

        result = _resolve(app, _make_event(NODE_RUN_ID))

        data = result["body"]["data"]
        assert data["verified"] is True
        assert data["isTest"] is True

    def test_verified_draft_run(self, app):
        repo = _repo()
        repo.create_execution(TENANT_ID, _execution(draft_id="draft-7"))
        repo.write_node_run_pointer(TENANT_ID, NODE_RUN_ID, EXEC_ID)

        result = _resolve(app, _make_event(NODE_RUN_ID))

        data = result["body"]["data"]
        assert data["verified"] is True
        assert data["isDraft"] is True

    def test_unknown_node_run_returns_200_unverified(self, app):
        result = _resolve(app, _make_event("nr-unknown"))

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["verified"] is False
        assert data["executionId"] is None

    def test_pointer_without_execution_record_is_unverified(self, app):
        repo = _repo()
        repo.write_node_run_pointer(TENANT_ID, NODE_RUN_ID, "exec-missing")

        result = _resolve(app, _make_event(NODE_RUN_ID))

        assert result["statusCode"] == 200
        assert result["body"]["data"]["verified"] is False

    def test_tenant_isolation_other_tenants_pointer_is_invisible(self, app):
        repo = _repo()
        repo.create_execution("tenant-other", _execution(tenant_id="tenant-other"))
        repo.write_node_run_pointer("tenant-other", NODE_RUN_ID, EXEC_ID)

        # Context tenant is TENANT_ID — the other tenant's pointer must not resolve.
        result = _resolve(app, _make_event(NODE_RUN_ID))

        assert result["body"]["data"]["verified"] is False
