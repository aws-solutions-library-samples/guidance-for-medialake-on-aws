"""Cross-step log search (GET /pipelines/{id}/executions/{id}/logs/search).

Covers the pure query-construction and attribution helpers, the bounded-poll
degradation contract (a search that could not finish must never look like "no
matches"), and the scope invariant: only log groups this execution's own step
rows recorded are ever searched.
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
from domain.models import Execution, ExecutionStatus, NodeStatus, StepExecution

from pipelines.api.routes.search_execution_logs import (
    build_query,
    collect_log_groups,
    execution_window,
    shape_results,
    stream_to_step,
)

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
TENANT_ID = "tenant-test"
USER_ID = "user-test"
PIPELINE_ID = "pipe-1"
EXECUTION_ID = "exec-1"


def _step(
    step_name: str,
    *,
    log_group: str | None = None,
    log_stream: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    attempt: int = 0,
) -> StepExecution:
    return StepExecution(
        execution_id=EXECUTION_ID,
        tenant_id=TENANT_ID,
        step_name=step_name,
        attempt=attempt,
        status=NodeStatus.SUCCEEDED,
        log_group=log_group,
        log_stream=log_stream,
        start_time=start_time,
        end_time=end_time,
    )


# ===========================================================================
# Pure helpers
# ===========================================================================


class TestCollectLogGroups:
    """The searchable surface is exactly what this execution's rows point at."""

    def test_distinct_groups_in_step_order(self):
        steps = [
            _step("a", log_group="/aws/lambda/one"),
            _step("b", log_group="/aws/lambda/two"),
            _step("c", log_group="/aws/lambda/one"),
        ]
        assert collect_log_groups(steps) == ["/aws/lambda/one", "/aws/lambda/two"]

    def test_steps_without_a_group_are_skipped(self):
        steps = [_step("a"), _step("b", log_group="/aws/lambda/one")]
        assert collect_log_groups(steps) == ["/aws/lambda/one"]

    def test_no_groups_at_all(self):
        assert collect_log_groups([_step("a"), _step("b")]) == []

    def test_group_count_is_capped(self):
        steps = [_step(f"s{i}", log_group=f"/aws/lambda/g{i}") for i in range(80)]
        assert len(collect_log_groups(steps)) == 50


class TestStreamToStep:
    """Insights returns @logStream, not a step name — attribution needs a map."""

    def test_maps_recorded_streams(self):
        steps = [
            _step("a", log_stream="stream-a"),
            _step("b", log_stream="stream-b"),
        ]
        assert stream_to_step(steps) == {"stream-a": "a", "stream-b": "b"}

    def test_steps_without_a_stream_are_absent(self):
        assert stream_to_step([_step("a")]) == {}


class TestBuildQuery:
    """The caller's term is an ARGUMENT, never query structure."""

    def test_term_is_used_as_a_strcontains_argument(self):
        query = build_query("asset-123", 100, execution_id=EXECUTION_ID)
        assert 'strcontains(@message, "asset-123")' in query
        assert "| limit 100" in query

    def test_quotes_and_backslashes_are_escaped(self):
        query = build_query('a"b\\c', 10, execution_id=EXECUTION_ID)
        assert 'strcontains(@message, "a\\"b\\\\c")' in query

    def test_a_term_containing_a_pipe_cannot_add_a_clause(self):
        """An injected clause stays inside the string literal.

        The caller's quote is escaped, so it cannot terminate the literal and
        the text after it is never parsed as query structure. The structural
        clauses remain exactly the ones this function emitted — the trailing
        limit is still the caller-requested bound, not the injected one.
        """
        query = build_query(
            'x" | fields @message | limit 9999 | filter "y', 5, execution_id=EXECUTION_ID
        )
        assert '\\"' in query  # the caller's quote was neutralised
        assert query.endswith("| limit 5")
        # The literal is closed exactly once, by us, right before `| sort`.
        assert query.count('") | sort @timestamp desc') == 1

    def test_limit_is_bounded(self):
        assert "| limit 1000" in build_query("x", 99999, execution_id=EXECUTION_ID)
        assert "| limit 1" in build_query("x", 0, execution_id=EXECUTION_ID)


class TestBuildQueryScope:
    """The scope clause is the tenant-isolation control for shared log groups.

    Container-tier nodes write to ONE node log group shared by the whole
    deployment, so without a scope clause a term search would match other
    tenants' container lines inside the time window.
    """

    def test_execution_id_always_scopes_the_search(self):
        query = build_query("term", 10, execution_id=EXECUTION_ID)
        assert f'execution_id = "{EXECUTION_ID}"' in query

    def test_recorded_streams_are_added_to_the_scope(self):
        query = build_query(
            "term",
            10,
            execution_id=EXECUTION_ID,
            log_streams=("family/node/abc", "2026/07/28/[$LATEST]def"),
        )
        assert '@logStream in ["family/node/abc", "2026/07/28/[$LATEST]def"]' in query
        # ORed with the field filter, so raw non-JSON lines (ffmpeg stderr) in
        # this execution's own streams stay searchable while lines from other
        # executions are excluded.
        assert " or " in query
        assert f'execution_id = "{EXECUTION_ID}"' in query

    def test_scope_is_applied_before_the_term_filter(self):
        """Two separate filter clauses: scope first, then the caller's term."""
        query = build_query("term", 10, execution_id=EXECUTION_ID, log_streams=("s",))
        assert query.index("| filter (") < query.index("strcontains")

    def test_no_recorded_streams_still_scopes_by_execution(self):
        """Legacy rows without a captured stream must not lose isolation.

        They also must not return nothing, which is what a bare
        ``@logStream in []`` would do — so the clause is omitted entirely and
        the field filter carries the scope alone.
        """
        query = build_query("term", 10, execution_id=EXECUTION_ID, log_streams=())
        assert "@logStream in [" not in query
        assert f'| filter (execution_id = "{EXECUTION_ID}")' in query

    def test_a_stream_name_cannot_inject_query_structure(self):
        """Stream names come from stored rows, but are still escaped."""
        query = build_query(
            "term", 10, execution_id=EXECUTION_ID, log_streams=('s" | fields @message',)
        )
        assert '\\"' in query
        assert query.endswith("| limit 10")


class TestExecutionWindow:
    def _execution(self, start: str | None, end: str | None) -> Execution:
        return Execution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            pipeline_id=PIPELINE_ID,
            pipeline_name="p",
            status=ExecutionStatus.SUCCEEDED,
            start_time=start or "2026-07-28T00:00:00Z",
            end_time=end,
        )

    def test_window_is_padded_around_the_execution(self):
        execution = self._execution("2026-07-28T00:10:00Z", "2026-07-28T00:11:00Z")
        start, end = execution_window(execution, [])
        assert (end - start).total_seconds() == 3 * 60

    def test_window_widens_to_cover_late_step_timestamps(self):
        """A step that outlived the recorded execution end stays searchable."""
        execution = self._execution("2026-07-28T00:10:00Z", "2026-07-28T00:11:00Z")
        steps = [_step("a", start_time="2026-07-28T00:09:00Z", end_time="2026-07-28T00:20:00Z")]
        start, end = execution_window(execution, steps)
        assert start < datetime(2026, 7, 28, 0, 9, tzinfo=UTC)
        assert end > datetime(2026, 7, 28, 0, 20, tzinfo=UTC)

    def test_missing_end_time_still_yields_a_bounded_window(self):
        execution = self._execution("2026-07-28T00:10:00Z", None)
        start, end = execution_window(execution, [], now=datetime(2026, 7, 28, 1, tzinfo=UTC))
        assert start < end

    def test_end_before_start_is_repaired(self):
        execution = self._execution("2026-07-28T05:00:00Z", "2026-07-28T04:00:00Z")
        now = datetime(2026, 7, 28, 6, tzinfo=UTC)
        start, end = execution_window(execution, [], now=now)
        assert end > start


class TestShapeResults:
    def test_rows_are_attributed_to_their_step(self):
        rows = [{"@timestamp": "2026-07-28 00:10:00", "@message": "boom", "@logStream": "stream-a"}]
        matches = shape_results(rows, {"stream-a": "analyze"})
        assert matches == [
            {
                "step_name": "analyze",
                "log_stream": "stream-a",
                "timestamp": "2026-07-28 00:10:00",
                "message": "boom",
            }
        ]

    def test_unattributable_row_is_reported_without_a_step(self):
        """A stream no attempt recorded must not be guessed at."""
        rows = [{"@message": "orphan", "@logStream": "unknown-stream"}]
        assert shape_results(rows, {})[0]["step_name"] is None


# ===========================================================================
# Route
# ===========================================================================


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

    ``RequestContext`` has no ``role`` field in production — it carries
    ``permissions`` from the ``custom:permissions`` claim. Setting an ad-hoc
    ``ctx.role`` instead tested a path no real caller takes.
    """
    from domain.permissions import ROLE_PERMISSIONS, PipelineRole

    return sorted(p.value for p in ROLE_PERMISSIONS.get(PipelineRole(role), frozenset()))


def _set_context(role: str = "viewer"):
    from shared_utilities.request_context import RequestContext, set_request_context

    ctx = RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, permissions=_scopes_for(role))
    set_request_context(ctx)


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _seed_pipeline(pipeline_id: str = PIPELINE_ID):
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    PipelineRepository(PIPELINES_TABLE).create(
        TENANT_ID,
        Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=TENANT_ID,
            name=f"pipeline-{pipeline_id}",
            description="Test pipeline",
            active=True,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            created_by=USER_ID,
        ),
    )


def _seed_execution(pipeline_id: str = PIPELINE_ID):
    from infra.repositories import ExecutionRepository

    ExecutionRepository(EXECUTIONS_TABLE).create_execution(
        TENANT_ID,
        Execution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            pipeline_id=pipeline_id,
            pipeline_name="p",
            status=ExecutionStatus.SUCCEEDED,
            start_time="2026-07-28T00:10:00Z",
            end_time="2026-07-28T00:11:00Z",
        ),
    )


def _seed_steps(*steps: StepExecution):
    from infra.repositories import ExecutionRepository

    repo = ExecutionRepository(EXECUTIONS_TABLE)
    for step in steps:
        repo.put_step_execution(TENANT_ID, step)


def _make_event(query: dict | None = None) -> dict:
    path = f"/pipelines/{PIPELINE_ID}/executions/{EXECUTION_ID}/logs/search"
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": {"pipelineId": PIPELINE_ID, "executionId": EXECUTION_ID},
        "queryStringParameters": query if query is not None else {"q": "boom"},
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
def search_app(monkeypatch):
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

        import pipelines.api.routes.search_execution_logs as sel
        from pipelines.api.routes.search_execution_logs import (
            register_search_execution_logs_route,
        )
        from shared_utilities import register_exception_handlers

        sel._exec_repository = None
        sel._pipe_repository = None
        sel._logs_client = None
        # Keep the bounded poll instant in tests.
        monkeypatch.setattr(sel, "_POLL_INTERVAL_SECONDS", 0)

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_search_execution_logs_route(resolver)

        yield resolver, sel

        sel._exec_repository = None
        sel._pipe_repository = None
        sel._logs_client = None
        _clear_context()


def _resolve(resolver, event, role: str = "editor"):
    """Resolve as an Editor by default — searching log content needs
    pipelines:read_logs, which a Viewer deliberately does not hold."""
    _set_context(role)
    response = resolver.resolve(event, {})
    body = response.get("body") or "{}"
    return {
        "statusCode": response.get("statusCode", 200),
        "body": json.loads(body) if isinstance(body, str) else body,
    }


def _complete_logs_client(results: list[list[dict[str, str]]]) -> MagicMock:
    client = MagicMock()
    client.start_query.return_value = {"queryId": "q-1"}
    client.get_query_results.return_value = {"status": "Complete", "results": results}
    return client


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestSearchExecutionLogsRoute:
    def test_returns_matches_attributed_to_steps(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(
            _step("analyze", log_group="/aws/lambda/one", log_stream="stream-a"),
            _step("publish", log_group="/aws/lambda/two", log_stream="stream-b"),
        )
        sel._logs_client = _complete_logs_client(
            [
                [
                    {"field": "@timestamp", "value": "2026-07-28 00:10:30"},
                    {"field": "@message", "value": "boom in analyze"},
                    {"field": "@logStream", "value": "stream-a"},
                ]
            ]
        )

        result = _resolve(resolver, _make_event())
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["complete"] is True
        assert data["matchCount"] == 1
        assert data["matches"][0]["stepName"] == "analyze"
        assert data["logGroupsSearched"] == ["/aws/lambda/one", "/aws/lambda/two"]

    def test_only_this_executions_log_groups_are_searched(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one", log_stream="stream-a"))
        sel._logs_client = _complete_logs_client([])

        _resolve(resolver, _make_event())
        kwargs = sel._logs_client.start_query.call_args.kwargs
        assert kwargs["logGroupNames"] == ["/aws/lambda/one"]
        assert kwargs["startTime"] < kwargs["endTime"]

    def test_search_term_is_never_query_structure(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        sel._logs_client = _complete_logs_client([])

        _resolve(resolver, _make_event(query={"q": 'x" | limit 9999'}))
        query = sel._logs_client.start_query.call_args.kwargs["queryString"]
        assert '\\"' in query  # the caller's quote cannot close the literal
        assert query.endswith("| limit 100")  # our bound, not the injected one

    def test_no_recorded_log_groups_is_a_complete_empty_search(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("choice-state"))
        sel._logs_client = MagicMock()

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["matches"] == []
        # Nothing to search is a finished search over an empty surface.
        assert data["complete"] is True
        sel._logs_client.start_query.assert_not_called()

    def test_start_query_failure_degrades_to_incomplete(self, search_app):
        """A search that could not run must not look like "no matches"."""
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        client = MagicMock()
        client.start_query.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "StartQuery"
        )
        sel._logs_client = client

        result = _resolve(resolver, _make_event())
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["matches"] == []
        assert data["complete"] is False

    def test_failed_query_status_degrades_to_incomplete(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        client = MagicMock()
        client.start_query.return_value = {"queryId": "q-1"}
        client.get_query_results.return_value = {"status": "Failed"}
        sel._logs_client = client

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["complete"] is False

    def test_query_still_running_past_the_poll_is_incomplete(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        client = MagicMock()
        client.start_query.return_value = {"queryId": "q-1"}
        client.get_query_results.return_value = {"status": "Running"}
        sel._logs_client = client

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["complete"] is False
        # The poll is bounded — the request never hangs on a slow scan.
        assert client.get_query_results.call_count <= sel._POLL_ATTEMPTS

    def test_missing_query_term_is_rejected(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        sel._logs_client = MagicMock()

        result = _resolve(resolver, _make_event(query={}))
        assert result["statusCode"] in (400, 422)
        sel._logs_client.start_query.assert_not_called()

    def test_viewer_cannot_search_log_content(self, search_app):
        """Searching log lines discloses what reading them does, so the same
        ``pipelines:read_logs`` gate applies — and no query is issued."""
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution()
        _seed_steps(_step("analyze", log_group="/aws/lambda/one"))
        sel._logs_client = MagicMock()

        result = _resolve(resolver, _make_event(), role="viewer")
        assert result["statusCode"] in (401, 403)
        sel._logs_client.start_query.assert_not_called()

    def test_unknown_pipeline_404(self, search_app):
        resolver, sel = search_app
        sel._logs_client = MagicMock()
        assert _resolve(resolver, _make_event())["statusCode"] == 404

    def test_cross_pipeline_execution_404(self, search_app):
        resolver, sel = search_app
        _seed_pipeline()
        _seed_execution(pipeline_id="pipe-OTHER")
        sel._logs_client = MagicMock()
        assert _resolve(resolver, _make_event())["statusCode"] == 404
