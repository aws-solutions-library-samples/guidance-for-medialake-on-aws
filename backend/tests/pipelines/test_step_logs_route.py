"""Tests for failure legibility surfaces.

Covers:
* the error-class taxonomy mapping (``domain.error_classes``),
* error-class enrichment on the step/timeline serialization,
* the scoped step-logs route (``GET /pipelines/{id}/executions/{id}/steps/{id}/logs``):
  log-group resolution from the resource manifest, node_run_id-correlated
  CloudWatch query, empty-result state, permission-denied state, and 404s.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

import boto3
from domain.error_classes import classify_error_type
from domain.models import NodeStatus, StepExecution

from pipelines.api.routes.execution_steps import _step_to_dict
from pipelines.api.routes.get_step_logs import (
    build_filter_pattern,
    logs_expired,
    resolve_log_group,
    resolve_step_log_location,
    retention_days,
    select_attempt,
    step_time_window,
)

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


# ===========================================================================
# Error-class taxonomy (pure)
# ===========================================================================


class TestClassifyErrorType:
    @pytest.mark.parametrize(
        ("error_type", "expected_class"),
        [
            ("NodeThrottledError", "throttled"),
            ("NodeTransientError", "transient"),
            ("NodePermanentError", "permanent"),
            ("NodeTimeoutError", "timeout"),
            ("NodeContractError", "contract"),
            ("NodeCredentialError", "credential"),
            ("States.Timeout", "timeout"),
            ("Lambda.TooManyRequestsException", "throttled"),
            ("SecretResolutionError", "credential"),
        ],
    )
    def test_recognized_types(self, error_type, expected_class):
        assert classify_error_type(error_type) == (expected_class, True)

    def test_unrecognized_type(self):
        assert classify_error_type("SomeRandomError") == (None, False)

    def test_no_error(self):
        assert classify_error_type(None) == (None, False)
        assert classify_error_type("") == (None, False)


class TestStepSerializationErrorClass:
    def _step(self, **over) -> StepExecution:
        base = {
            "execution_id": "e1",
            "tenant_id": TENANT_ID,
            "step_name": "s1",
            "attempt": 0,
            "status": NodeStatus.FAILED,
        }
        base.update(over)
        return StepExecution(**base)

    def test_classified_failure_surfaces_error_class(self):
        data = _step_to_dict(self._step(error_type="NodeThrottledError", error_message="429"))
        assert data["error_class"] == "throttled"
        assert data["classified"] is True

    def test_unrecognized_failure_surfaces_classified_false(self):
        data = _step_to_dict(self._step(error_type="WeirdCustomError"))
        assert data["error_class"] is None
        assert data["classified"] is False

    def test_non_failed_step_has_no_error_class_keys(self):
        data = _step_to_dict(self._step(status=NodeStatus.SUCCEEDED, error_type=None))
        assert "error_class" not in data
        assert "classified" not in data


# ===========================================================================
# Log-group resolution + window (pure helpers)
# ===========================================================================


MANIFEST = {
    "lambdas": {
        "n_abc12345": {
            "arn": "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-fn-p1-n1",
            "node_instance_id": "n_abc12345",
            "node_type": "analyze-text",
            "version": "1.0.0",
            "code_sha256": "x",
            "config_hash": "y",
        }
    }
}


class TestResolveLogGroup:
    def test_resolves_by_instance_key(self):
        assert resolve_log_group(MANIFEST, "n_abc12345") == "/aws/lambda/mlake-dev-fn-p1-n1"

    def test_resolves_by_entry_field_fallback(self):
        manifest = {"lambdas": {"other-key": MANIFEST["lambdas"]["n_abc12345"]}}
        assert resolve_log_group(manifest, "n_abc12345") == "/aws/lambda/mlake-dev-fn-p1-n1"

    def test_unknown_instance_returns_none(self):
        assert resolve_log_group(MANIFEST, "n_missing") is None

    def test_no_manifest_returns_none(self):
        assert resolve_log_group(None, "n_abc12345") is None
        assert resolve_log_group({}, "n_abc12345") is None
        assert resolve_log_group(MANIFEST, None) is None

    def test_versioned_arn_strips_qualifier(self):
        manifest = {
            "lambdas": {
                "n_1": {
                    "arn": "arn:aws:lambda:us-east-1:1:function:my-fn:12",
                    "node_instance_id": "n_1",
                }
            }
        }
        assert resolve_log_group(manifest, "n_1") == "/aws/lambda/my-fn"


class TestResolveStepLogLocation:
    """The step row is authoritative; the manifest is only a fallback.

    The manifest maps Lambda node instances only, so container, agentcore and
    external-SFN steps could never resolve a group through it — and neither
    could any step whose I/O event never landed a node_instance_id.
    """

    def _step(self, **over) -> StepExecution:
        base = {
            "execution_id": "e1",
            "tenant_id": TENANT_ID,
            "step_name": "s1",
            "attempt": 0,
            "status": NodeStatus.SUCCEEDED,
        }
        base.update(over)
        return StepExecution(**base)

    def test_step_row_wins_over_manifest(self):
        step = self._step(
            log_group="/aws/lambda/from-step-row",
            log_stream="2026/07/28/[$LATEST]abc",
            node_instance_id="n_abc12345",
        )
        assert resolve_step_log_location(step, MANIFEST) == (
            "/aws/lambda/from-step-row",
            "2026/07/28/[$LATEST]abc",
        )

    def test_falls_back_to_manifest_when_row_has_no_group(self):
        step = self._step(node_instance_id="n_abc12345")
        assert resolve_step_log_location(step, MANIFEST) == (
            "/aws/lambda/mlake-dev-fn-p1-n1",
            None,
        )

    def test_no_location_anywhere_is_none(self):
        assert resolve_step_log_location(self._step(), None) == (None, None)

    def test_non_lambda_step_resolves_without_a_manifest_entry(self):
        """A container/external step has no manifest entry but does have a row."""
        step = self._step(log_group="/ecs/pipe-node", node_instance_id="n_not_in_manifest")
        assert resolve_step_log_location(step, MANIFEST) == ("/ecs/pipe-node", None)


class TestSelectAttempt:
    def _step(self, attempt: int) -> StepExecution:
        return StepExecution(
            execution_id="e1",
            tenant_id=TENANT_ID,
            step_name="s1",
            attempt=attempt,
            status=NodeStatus.SUCCEEDED,
        )

    def test_default_is_the_latest_attempt(self):
        steps = [self._step(0), self._step(2), self._step(1)]
        assert select_attempt(steps, "s1", None).attempt == 2

    def test_explicit_attempt_is_honoured(self):
        steps = [self._step(0), self._step(1)]
        assert select_attempt(steps, "s1", 0).attempt == 0

    def test_missing_explicit_attempt_is_not_silently_substituted(self):
        """Returning another attempt's logs would be a lie about which run failed."""
        assert select_attempt([self._step(0)], "s1", 3) is None

    def test_unknown_step_is_none(self):
        assert select_attempt([self._step(0)], "other", None) is None


class TestRetentionHonesty:
    def _step(self, end_time: str | None) -> StepExecution:
        return StepExecution(
            execution_id="e1",
            tenant_id=TENANT_ID,
            step_name="s1",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            end_time=end_time,
        )

    def test_recent_step_is_not_expired(self):
        now = datetime(2026, 7, 28, tzinfo=UTC)
        step = self._step("2026-07-27T00:00:00Z")
        assert logs_expired(step, 30, now=now) is False

    def test_step_older_than_retention_is_expired(self):
        now = datetime(2026, 7, 28, tzinfo=UTC)
        step = self._step("2026-01-01T00:00:00Z")
        assert logs_expired(step, 30, now=now) is True

    def test_no_timestamps_is_not_claimed_expired(self):
        assert logs_expired(self._step(None), 30) is False

    def test_retention_days_reads_config_env(self, monkeypatch):
        monkeypatch.setenv("STEP_LOG_RETENTION_DAYS", "90")
        assert retention_days() == 90

    def test_retention_days_falls_back_on_garbage(self, monkeypatch):
        monkeypatch.setenv("STEP_LOG_RETENTION_DAYS", "not-a-number")
        assert retention_days() == 30
        monkeypatch.setenv("STEP_LOG_RETENTION_DAYS", "-5")
        assert retention_days() == 30

    def test_zero_retention_is_reported_verbatim(self, monkeypatch):
        """0 means "never expire" — a real configured value, not a missing one.

        Reporting 30 for a deployment that set 0 would make the API claim logs
        aged out while they are all still there.
        """
        monkeypatch.setenv("STEP_LOG_RETENTION_DAYS", "0")
        assert retention_days() == 0

    def test_unbounded_retention_never_reports_expiry(self):
        """With retention 0 the log groups never expire, so no step can have."""
        now = datetime(2026, 7, 28, tzinfo=UTC)
        ancient = self._step("2019-01-01T00:00:00Z")
        assert logs_expired(ancient, 0, now=now) is False


class TestBuildFilterPattern:
    """A caller search is pushed down to CloudWatch, not post-filtered.

    Dropping lines locally after the service returned a page would make the
    line count and the pagination cursor disagree.
    """

    def test_correlation_only(self):
        assert build_filter_pattern("nr-1", None) == '"nr-1"'

    def test_correlation_and_query_are_anded(self):
        assert build_filter_pattern("nr-1", "boom") == '"nr-1" "boom"'

    def test_query_only(self):
        assert build_filter_pattern(None, "boom") == '"boom"'

    def test_neither_yields_no_pattern(self):
        assert build_filter_pattern(None, None) is None


class TestStepTimeWindow:
    def _step(self, start, end) -> StepExecution:
        return StepExecution(
            execution_id="e1",
            tenant_id=TENANT_ID,
            step_name="s1",
            attempt=0,
            status=NodeStatus.FAILED,
            start_time=start,
            end_time=end,
        )

    def test_window_pads_both_sides(self):
        start_ms, end_ms = step_time_window(
            self._step("2026-07-01T00:10:00Z", "2026-07-01T00:11:00Z")
        )
        # 60s pad each side → 3 minutes total.
        assert end_ms - start_ms == 3 * 60 * 1000

    def test_missing_times_yield_bounded_window(self):
        start_ms, end_ms = step_time_window(self._step(None, None))
        assert start_ms < end_ms  # still a valid bounded window


# ===========================================================================
# Route (moto DynamoDB + mocked logs client)
# ===========================================================================

pytestmark_route = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


def _create_tables():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    for table in (PIPELINES_TABLE, EXECUTIONS_TABLE):
        kwargs = {
            "TableName": table,
            "KeySchema": [
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        }
        if table == PIPELINES_TABLE:
            kwargs["AttributeDefinitions"] += [
                {"AttributeName": "GSI2PK", "AttributeType": "S"},
                {"AttributeName": "GSI2SK", "AttributeType": "S"},
            ]
            kwargs["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "GSI2",
                    "KeySchema": [
                        {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ]
        dynamodb.create_table(**kwargs)


def _scopes_for(role: str) -> list[str]:
    """Capability scopes the authorizer would put on the request for a role.

    Production shape: ``RequestContext`` carries ``permissions`` populated from
    the ``custom:permissions`` JWT claim. It has **no** ``role`` field. Tests
    that only set an ad-hoc ``ctx.role`` attribute exercised a path no real
    caller takes, which is how a deployed regression (every caller resolving to
    the least-privileged entry) got past a green suite.
    """
    from domain.permissions import ROLE_PERMISSIONS, PipelineRole

    try:
        key = PipelineRole(role)
    except ValueError:
        # An unrecognised role grants nothing — the same fail-closed outcome the
        # static table gives, expressed as an empty scope list.
        return []
    return sorted(p.value for p in ROLE_PERMISSIONS.get(key, frozenset()))


def _set_context(role: str = "viewer"):
    from shared_utilities.request_context import RequestContext, set_request_context

    ctx = RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, permissions=_scopes_for(role))
    set_request_context(ctx)


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _seed_pipeline(pipeline_id: str, resource_manifest: dict | None = MANIFEST):
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(PIPELINES_TABLE)
    pipeline = Pipeline(
        pipeline_id=pipeline_id,
        tenant_id=TENANT_ID,
        name=f"pipeline-{pipeline_id}",
        description="Test pipeline",
        active=True,
        status=DeploymentStatus.DEPLOYED,
        configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        state_machine_arn=f"arn:aws:states:us-east-1:123456789012:stateMachine:{pipeline_id}",
        created_by=USER_ID,
        resource_manifest=resource_manifest,
    )
    repo.create(TENANT_ID, pipeline)


def _seed_step(
    execution_id: str,
    step_name: str,
    *,
    node_instance_id: str | None = "n_abc12345",
    node_run_id: str | None = "nr_deadbeef",
    attempt: int = 0,
    log_group: str | None = None,
    log_stream: str | None = None,
):
    from infra.repositories import ExecutionRepository

    repo = ExecutionRepository(EXECUTIONS_TABLE)
    step = StepExecution(
        execution_id=execution_id,
        tenant_id=TENANT_ID,
        step_name=step_name,
        attempt=attempt,
        status=NodeStatus.FAILED,
        node_instance_id=node_instance_id,
        node_run_id=node_run_id,
        log_group=log_group,
        log_stream=log_stream,
        start_time="2026-07-01T00:10:00Z",
        end_time="2026-07-01T00:11:00Z",
        error_type="NodeThrottledError",
        error_message="429 from upstream",
    )
    repo.put_step_execution(TENANT_ID, step)


def _make_event(path: str, path_params: dict) -> dict:
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "GET",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture
def logs_app(monkeypatch):
    """Resolver with the step-logs route registered against moto DynamoDB."""
    if not HAS_MOTO:
        pytest.skip("moto not installed")
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", EXECUTIONS_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_tables()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.get_step_logs as gsl
        from pipelines.api.routes.get_step_logs import register_get_step_logs_route
        from shared_utilities import register_exception_handlers

        gsl._exec_repository = None
        gsl._pipe_repository = None
        gsl._logs_client = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_get_step_logs_route(resolver)

        yield resolver, gsl

        gsl._exec_repository = None
        gsl._pipe_repository = None
        gsl._logs_client = None
        _clear_context()


def _resolve(resolver, event, role: str = "editor"):
    """Resolve as an Editor by default — log CONTENT needs pipelines:read_logs,
    which a Viewer deliberately does not hold."""
    _set_context(role)
    response = resolver.resolve(event, {})
    body = response.get("body") or "{}"
    return {
        "statusCode": response.get("statusCode", 200),
        "body": json.loads(body) if isinstance(body, str) else body,
    }


def _logs_event(pipeline_id="pipe-1", execution_id="exec-1", step_id="StepA"):
    path = f"/pipelines/{pipeline_id}/executions/{execution_id}/steps/{step_id}/logs"
    return _make_event(
        path,
        {"pipelineId": pipeline_id, "executionId": execution_id, "stepId": step_id},
    )


class TestGetStepLogsRoute:
    def test_returns_scoped_log_lines(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {
            "events": [
                {
                    "timestamp": 1751328600000,
                    "message": '{"node_run_id": "nr_deadbeef", "msg": "boom"}',
                    "logStreamName": "2026/07/01/[$LATEST]abc",
                }
            ]
        }
        gsl._logs_client = fake_logs

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["logGroup"] == "/aws/lambda/mlake-dev-fn-p1-n1"
        assert data["truncated"] is False
        assert len(data["logLines"]) == 1
        assert "boom" in data["logLines"][0]["message"]

        # Query was scoped: log group + node_run_id filter + bounded window.
        kwargs = fake_logs.filter_log_events.call_args.kwargs
        assert kwargs["logGroupName"] == "/aws/lambda/mlake-dev-fn-p1-n1"
        assert kwargs["filterPattern"] == '"nr_deadbeef"'
        assert kwargs["startTime"] < kwargs["endTime"]

    def test_empty_result_state(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 200
        assert result["body"]["data"]["logLines"] == []
        assert result["body"]["data"]["truncated"] is False

    def test_missing_log_group_is_empty_state_not_error(self, logs_app):
        """Node not in the manifest (e.g. Choice state) → empty state."""
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1", resource_manifest=None)
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 200
        assert result["body"]["data"]["logLines"] == []
        assert result["body"]["data"]["logGroup"] is None
        gsl._logs_client.filter_log_events.assert_not_called()

    def test_reaped_log_group_is_empty_state(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
            "FilterLogEvents",
        )
        gsl._logs_client = fake_logs

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 200
        assert result["body"]["data"]["logLines"] == []

    def test_iam_denied_maps_to_403(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no"}},
            "FilterLogEvents",
        )
        gsl._logs_client = fake_logs

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 403

    def test_unknown_role_permission_denied(self, logs_app):
        """The log-read gate is fail-closed for unknown roles."""
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()

        result = _resolve(resolver, _logs_event(), role="not-a-role")
        assert result["statusCode"] in (401, 403)
        gsl._logs_client.filter_log_events.assert_not_called()

    def test_viewer_cannot_read_log_content(self, logs_app):
        """``pipelines:read`` does NOT imply ``pipelines:read_logs``.

        A Viewer can see a step's status, timing and error class but not its raw
        log lines, which may disclose payload detail. Action matching is exact,
        so the coarse read capability cannot stand in for the log one — and the
        query must not even be issued.
        """
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()

        result = _resolve(resolver, _logs_event(), role="viewer")
        assert result["statusCode"] in (401, 403)
        gsl._logs_client.filter_log_events.assert_not_called()

    def test_admin_can_read_log_content(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")
        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        assert _resolve(resolver, _logs_event(), role="admin")["statusCode"] == 200

    def test_unknown_pipeline_404(self, logs_app):
        resolver, gsl = logs_app
        gsl._logs_client = MagicMock()
        result = _resolve(resolver, _logs_event(pipeline_id="nope"))
        assert result["statusCode"] == 404

    def test_unknown_step_404(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()
        result = _resolve(resolver, _logs_event(step_id="NoSuchStep"))
        assert result["statusCode"] == 404

    def test_truncation_flag_on_limit(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {
            "events": [
                {"timestamp": i, "message": f"line-{i}", "logStreamName": "s"} for i in range(150)
            ],
            "nextToken": "more",
        }
        gsl._logs_client = fake_logs

        event = _logs_event()
        event["queryStringParameters"] = {"limit": "100"}
        result = _resolve(resolver, event)
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert len(data["logLines"]) == 100
        assert data["truncated"] is True
        # A truncated page hands back the cursor so the caller can keep reading
        # instead of being silently capped.
        assert data["nextToken"] == "more"

    def test_step_row_log_stream_scopes_the_query(self, logs_app):
        """A recorded stream avoids scanning every stream in a shared group."""
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step(
            "exec-1",
            "StepA",
            log_group="/aws/lambda/from-step-row",
            log_stream="2026/07/28/[$LATEST]abc",
        )

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        result = _resolve(resolver, _logs_event())
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["logGroup"] == "/aws/lambda/from-step-row"
        assert data["logStream"] == "2026/07/28/[$LATEST]abc"

        kwargs = fake_logs.filter_log_events.call_args.kwargs
        assert kwargs["logGroupName"] == "/aws/lambda/from-step-row"
        assert kwargs["logStreamNames"] == ["2026/07/28/[$LATEST]abc"]

    def test_search_term_is_pushed_down_to_cloudwatch(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        event = _logs_event()
        event["queryStringParameters"] = {"q": "boom"}
        result = _resolve(resolver, event)
        assert result["statusCode"] == 200
        kwargs = fake_logs.filter_log_events.call_args.kwargs
        assert kwargs["filterPattern"] == '"nr_deadbeef" "boom"'

    def test_next_token_continues_a_page(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        event = _logs_event()
        event["queryStringParameters"] = {"nextToken": "cursor-1"}
        assert _resolve(resolver, event)["statusCode"] == 200
        assert fake_logs.filter_log_events.call_args.kwargs["nextToken"] == "cursor-1"

    def test_desc_order_reverses_the_page(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {
            "events": [
                {"timestamp": 1, "message": "first", "logStreamName": "s"},
                {"timestamp": 2, "message": "second", "logStreamName": "s"},
            ]
        }
        gsl._logs_client = fake_logs

        event = _logs_event()
        event["queryStringParameters"] = {"order": "desc"}
        data = _resolve(resolver, event)["body"]["data"]
        assert [line["message"] for line in data["logLines"]] == ["second", "first"]
        assert data["order"] == "desc"

    def test_specific_attempt_is_served(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA", attempt=0, node_run_id="nr_first")
        _seed_step("exec-1", "StepA", attempt=1, node_run_id="nr_second")

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        # Default → latest attempt.
        data = _resolve(resolver, _logs_event())["body"]["data"]
        assert data["attempt"] == 1
        assert data["nodeRunId"] == "nr_second"

        # Explicit → that attempt's own correlation id, not the latest one's.
        event = _logs_event()
        event["queryStringParameters"] = {"attempt": "0"}
        data = _resolve(resolver, event)["body"]["data"]
        assert data["attempt"] == 0
        assert data["nodeRunId"] == "nr_first"

    def test_unknown_attempt_404s(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()

        event = _logs_event()
        event["queryStringParameters"] = {"attempt": "7"}
        assert _resolve(resolver, event)["statusCode"] == 404

    def test_expired_retention_is_reported_distinctly(self, logs_app, monkeypatch):
        """ "No entries" and "the logs aged out" must not look identical."""
        resolver, gsl = logs_app
        monkeypatch.setenv("STEP_LOG_RETENTION_DAYS", "1")
        _seed_pipeline("pipe-1")
        _seed_step("exec-1", "StepA")  # seeded times are in the past

        fake_logs = MagicMock()
        fake_logs.filter_log_events.return_value = {"events": []}
        gsl._logs_client = fake_logs

        data = _resolve(resolver, _logs_event())["body"]["data"]
        assert data["logLines"] == []
        assert data["logsExpired"] is True
        assert data["retentionDays"] == 1

    def test_missing_log_location_still_reports_retention_state(self, logs_app):
        resolver, gsl = logs_app
        _seed_pipeline("pipe-1", resource_manifest=None)
        _seed_step("exec-1", "StepA")
        gsl._logs_client = MagicMock()

        data = _resolve(resolver, _logs_event())["body"]["data"]
        assert data["logGroup"] is None
        assert data["logStream"] is None
        assert "logsExpired" in data
        assert data["windowStart"] is None
