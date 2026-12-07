"""Correlation view routes (news-persona decomposition, story E-4).

What these defend:

1. An edge is drawn ONLY from a resolved cause whose execution is in the set.
   ``unresolved`` and ``none`` causes draw nothing; a resolved cause pointing
   outside the set is ``dangling``, counted, and never a phantom node.
2. ``graph_complete`` is a three-part claim (not truncated, no unresolved, no
   dangling) and ``final`` is a separate one (every run terminal).
3. Cost sums each authority once across the set; a missing execution row is a
   MISSING figure, not a free one; coverage says ``pending`` while anything runs.
4. Path order: ``/pipelines/executions/correlations/{id}`` resolves as the
   correlation route, not as execution id "correlations"; the authorizer table
   maps both arities to the right capability.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest
from domain.correlation import (
    CORRELATION_MAX_NODES,
    aggregate_correlation_cost,
    build_correlation_graph,
    snapshot_revision,
)
from moto import mock_aws

TENANT_ID = "t-corr"
CORR = "corr-story-1"
TABLE = "test-executions-correlation"


def _exec(execution_id: str, **overrides) -> dict:
    doc = {
        "execution_id": execution_id,
        "tenant_id": TENANT_ID,
        "pipeline_id": f"p-{execution_id}",
        "pipeline_name": f"Pipeline {execution_id}",
        "pipeline_version": 1,
        "status": "succeeded",
        "status_category": "terminal_success",
        "start_time": 1700000000,
        "end_time": 1700000100,
        "duration_seconds": 100,
        "error_type": None,
        "trigger_source": "event",
        "trigger_detail_type": None,
        "correlation_id": CORR,
        "correlation_quality": "event",
        "cause_resolution": "none",
        "cause_execution_id": None,
        "cause_node_run_id": None,
        "trigger_depth": 0,
        "root_execution_id": execution_id,
        "parent_execution_id": None,
        "environment_slug": "dev",
        "is_test": False,
    }
    doc.update(overrides)
    return doc


def _caused(execution_id: str, by: str, **overrides) -> dict:
    return _exec(
        execution_id,
        cause_resolution="resolved",
        cause_execution_id=by,
        cause_node_run_id=f"run-{by}",
        trigger_detail_type="RepresentationRegistered",
        trigger_depth=1,
        root_execution_id=by,
        **overrides,
    )


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------


class TestBuildCorrelationGraph:
    def test_draws_an_edge_only_from_a_resolved_in_set_cause(self):
        graph = build_correlation_graph(
            CORR, [_exec("producer"), _caused("interview", by="producer")]
        )
        assert [
            (e["from_execution_id"], e["to_execution_id"], e["kind"]) for e in graph["edges"]
        ] == [("producer", "interview", "cause")]
        assert graph["edges"][0]["via_node_run_id"] == "run-producer"
        assert graph["roots"] == ["producer"]
        assert graph["graph_complete"] is True
        assert graph["unresolved_edges"] == 0

    def test_never_infers_an_edge_from_adjacency(self):
        """Two runs in the same story, one event-started with no execution named:
        the view must NOT draw producer → consumer just because they are adjacent."""
        graph = build_correlation_graph(
            CORR,
            [_exec("producer"), _exec("consumer", cause_resolution="unresolved", trigger_depth=1)],
        )
        assert graph["edges"] == []
        assert sorted(graph["roots"]) == ["consumer", "producer"]
        assert graph["unresolved_edges"] == 1
        assert graph["graph_complete"] is False

    def test_a_resolved_cause_outside_the_set_is_dangling_not_a_phantom_node(self):
        graph = build_correlation_graph(CORR, [_caused("consumer", by="archived-producer")])
        assert graph["edges"] == []
        assert [n["execution_id"] for n in graph["nodes"]] == ["consumer"]
        assert graph["dangling_causes"] == [
            {"execution_id": "consumer", "cause_execution_id": "archived-producer"}
        ]
        assert graph["unresolved_edges"] == 1
        assert graph["graph_complete"] is False

    def test_spawn_edges_come_from_parent_execution_id(self):
        graph = build_correlation_graph(
            CORR, [_exec("parent"), _exec("child", parent_execution_id="parent")]
        )
        assert [
            (e["from_execution_id"], e["to_execution_id"], e["kind"]) for e in graph["edges"]
        ] == [("parent", "child", "spawn")]
        assert graph["roots"] == ["parent"]

    def test_a_pre_vocabulary_document_reads_as_none(self):
        doc = _exec("old")
        del doc["cause_resolution"]
        graph = build_correlation_graph(CORR, [doc])
        assert graph["nodes"][0]["cause_resolution"] == "none"
        assert graph["graph_complete"] is True

    def test_truncation_is_reported_and_defeats_completeness(self):
        graph = build_correlation_graph(CORR, [_exec("a")], truncated=True)
        assert graph["truncated"] is True
        assert graph["graph_complete"] is False

    def test_counts_and_final(self):
        graph = build_correlation_graph(
            CORR,
            [
                _exec("a"),
                _caused("b", by="a", status="running", status_category="active"),
                _caused("c", by="a", status="failed", status_category="terminal_failure"),
            ],
        )
        assert graph["counts"]["executions"] == 3
        assert graph["counts"]["edges"] == 2
        assert graph["counts"]["terminal"] == 2
        assert graph["counts"]["by_status"] == {"succeeded": 1, "running": 1, "failed": 1}
        assert graph["final"] is False
        assert graph["graph_complete"] is True  # completeness is about edges, not status

    def test_duplicate_documents_collapse_to_one_node(self):
        graph = build_correlation_graph(CORR, [_exec("a"), _exec("a")])
        assert graph["counts"]["executions"] == 1

    def test_a_self_cause_is_dangling_not_a_loop(self):
        graph = build_correlation_graph(CORR, [_caused("a", by="a")])
        assert graph["edges"] == []
        assert graph["dangling_causes"][0]["cause_execution_id"] == "a"


class TestSnapshotRevision:
    def test_is_order_independent(self):
        a, b = _exec("a"), _exec("b")
        assert snapshot_revision([a, b]) == snapshot_revision([b, a])

    def test_changes_when_a_status_changes(self):
        before = snapshot_revision([_exec("a", status="running")])
        after = snapshot_revision([_exec("a", status="succeeded")])
        assert before != after

    def test_changes_when_a_cause_resolves(self):
        before = snapshot_revision([_exec("b")])
        after = snapshot_revision([_caused("b", by="a")])
        assert before != after

    def test_is_carried_on_the_graph(self):
        docs = [_exec("a")]
        assert build_correlation_graph(CORR, docs)["snapshot_revision"] == snapshot_revision(docs)


# ---------------------------------------------------------------------------
# Cost rollup
# ---------------------------------------------------------------------------


def _entry(execution_id: str, **overrides) -> dict:
    entry = {
        "execution_id": execution_id,
        "status": "succeeded",
        "total_cost_usd": 1.0,
        "step_cost_usd": 1.0,
        "model_cost_usd": None,
        "metered": True,
        "complete": True,
        "model_invocation_count": 0,
        "model_unpriced_count": 0,
        "unpriced_services": [],
        "has_ledger_service_meters": False,
    }
    entry.update(overrides)
    return entry


class TestAggregateCorrelationCost:
    def _roll(self, entries, missing=(), truncated=False):
        return aggregate_correlation_cost(
            entries, missing_execution_ids=list(missing), truncated=truncated
        )

    def test_sums_each_authority_once(self):
        rollup = self._roll(
            [
                _entry(
                    "a",
                    step_cost_usd=1.0,
                    model_cost_usd=0.5,
                    total_cost_usd=1.5,
                    model_invocation_count=2,
                ),
                _entry("b", step_cost_usd=2.0),
            ]
        )
        assert rollup["step_cost_usd"] == pytest.approx(3.0)
        assert rollup["model_cost_usd"] == pytest.approx(0.5)
        assert rollup["total_cost_usd"] == pytest.approx(3.5)
        assert rollup["model_invocation_count"] == 2
        assert rollup["metered_any"] is True
        assert rollup["complete"] is True
        assert rollup["amount_is_lower_bound"] is False
        assert rollup["model_coverage"] == "complete"
        assert rollup["final"] is True
        assert rollup["execution_count"] == 2

    def test_nothing_metered_anywhere_is_none_not_free(self):
        rollup = self._roll([_entry("a", step_cost_usd=None, total_cost_usd=None, metered=False)])
        assert rollup["total_cost_usd"] is None
        assert rollup["metered_any"] is False
        assert rollup["amount_is_lower_bound"] is False

    def test_a_missing_execution_is_a_gap_not_zero(self):
        rollup = self._roll([_entry("a")], missing=["archived"])
        assert rollup["execution_count"] == 2
        assert rollup["missing_execution_count"] == 1
        assert rollup["missing_execution_ids"] == ["archived"]
        assert rollup["complete"] is False
        assert rollup["amount_is_lower_bound"] is True
        assert rollup["total_cost_usd"] == pytest.approx(1.0)

    def test_one_incomplete_execution_makes_the_whole_a_lower_bound(self):
        rollup = self._roll(
            [
                _entry("a"),
                _entry(
                    "b",
                    complete=False,
                    unpriced_services=[{"service": "some-new-service", "unit": "widget"}],
                ),
            ]
        )
        assert rollup["complete"] is False
        assert rollup["unpriced_services"] == [{"service": "some-new-service", "unit": "widget"}]

    def test_unpriced_services_are_deduplicated_across_executions(self):
        gap = {"service": "some-new-service", "unit": "widget"}
        rollup = self._roll(
            [
                _entry("a", complete=False, unpriced_services=[gap]),
                _entry("b", complete=False, unpriced_services=[gap]),
            ]
        )
        assert len(rollup["unpriced_services"]) == 1

    def test_coverage_is_pending_while_anything_runs(self):
        rollup = self._roll([_entry("a"), _entry("b", status="running")])
        assert rollup["model_coverage"] == "pending"
        assert rollup["final"] is False

    def test_coverage_names_a_ledger_gap(self):
        """A step saw a model call (a bedrock meter) but the ledger has no row for
        that run: the model figure is missing something nameable."""
        rollup = self._roll([_entry("a", has_ledger_service_meters=True, model_invocation_count=0)])
        assert rollup["model_coverage"] == "ledger_gap"
        assert rollup["final"] is False

    def test_a_ledger_row_satisfies_the_meter(self):
        rollup = self._roll(
            [
                _entry(
                    "a",
                    has_ledger_service_meters=True,
                    model_invocation_count=1,
                    model_cost_usd=0.1,
                )
            ]
        )
        assert rollup["model_coverage"] == "complete"

    def test_truncation_defeats_completeness_and_finality(self):
        rollup = self._roll([_entry("a")], truncated=True)
        assert rollup["truncated"] is True
        assert rollup["complete"] is False
        assert rollup["final"] is False


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


class _FakeSearchClient:
    """Pages a fixed document list the way PipelineSearchClient would."""

    docs: list[dict] = []
    captured: list[dict] = []
    page: int = 200

    def __init__(self, tenant_id):
        self.tenant_id = tenant_id

    def search_executions(self, **kwargs):
        from infra.search_client import ExecutionDocumentMapper

        _FakeSearchClient.captured.append(kwargs)
        filters = kwargs["filters"]
        matching = [d for d in self.docs if d.get("correlation_id") == filters.correlation_id]
        start = int(kwargs.get("cursor") or 0)
        limit = min(kwargs.get("limit", 20), self.page)
        chunk = matching[start : start + limit]
        next_cursor = str(start + limit) if start + limit < len(matching) else None
        return [ExecutionDocumentMapper.from_document(d) for d in chunk], next_cursor


def _make_event(path: str, params: dict | None = None) -> dict:
    parts = path.strip("/").split("/")
    path_params: dict = {}
    if len(parts) >= 4 and parts[2] == "correlations":
        path_params["correlationId"] = parts[3]
    elif len(parts) >= 3:
        path_params["executionId"] = parts[2]
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": path_params or None,
        "queryStringParameters": params,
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


def _set_context(role: str = "editor"):
    from domain.permissions import ROLE_PERMISSIONS, PipelineRole

    from shared_utilities.request_context import RequestContext, set_request_context

    scopes = sorted(p.value for p in ROLE_PERMISSIONS.get(PipelineRole(role), frozenset()))
    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id="u1", permissions=scopes))


@pytest.fixture
def corr_env(monkeypatch):
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=TABLE,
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
        monkeypatch.setenv("EXECUTIONS_TABLE_NAME", TABLE)

        from api.routes import correlation as module
        from infra.repositories import ExecutionRepository

        repo = ExecutionRepository(TABLE)
        module._exec_repository = repo
        monkeypatch.setattr(module, "PipelineSearchClient", _FakeSearchClient)
        _FakeSearchClient.docs = []
        _FakeSearchClient.captured = []
        _FakeSearchClient.page = 200
        _set_context()
        yield module, repo
        module._exec_repository = None
        from shared_utilities.request_context import clear_request_context

        clear_request_context()


def _app(module):
    from api.routes.get_execution import register_get_execution_route
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    app = APIGatewayRestResolver(enable_validation=True)
    # Production order (handler.py): correlations BEFORE the executionId wildcard.
    module.register_correlation_routes(app)
    register_get_execution_route(app)
    return app


def _seed_execution(
    repo, execution_id: str, *, units: list[dict] | None = None, model_cost: float | None = "skip"
):
    from domain.model_cost import ModelCostRecord
    from domain.models import Execution, ExecutionStatus, NodeStatus, StepExecution

    repo.create_execution(
        TENANT_ID,
        Execution(
            execution_id=execution_id,
            tenant_id=TENANT_ID,
            pipeline_id=f"p-{execution_id}",
            pipeline_name=f"Pipeline {execution_id}",
            status=ExecutionStatus.SUCCEEDED,
            correlation_id=CORR,
        ),
    )
    repo.put_step_execution(
        TENANT_ID,
        StepExecution(
            execution_id=execution_id,
            tenant_id=TENANT_ID,
            step_name="work",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            duration_ms=1000,
            metered_units=units,
        ),
    )
    if model_cost != "skip":
        repo.put_model_cost(
            TENANT_ID,
            ModelCostRecord(
                invocation_id=f"inv-{execution_id}",
                execution_id=execution_id,
                tenant_id=TENANT_ID,
                logical_model_id="m",
                total_cost_usd=model_cost,
                unpriced=model_cost is None,
            ),
        )


LAMBDA = {"service": "aws-lambda", "unit": "gb-second", "quantity": 2.0, "source": "measured"}


class TestCorrelationGraphRoute:
    def test_returns_the_graph_for_a_correlation(self, corr_env):
        module, _ = corr_env
        _FakeSearchClient.docs = [_exec("producer"), _caused("consumer", by="producer")]
        result = _app(module).resolve(_make_event(f"/pipelines/executions/correlations/{CORR}"), {})
        assert result["statusCode"] == 200
        body = json.loads(result["body"])["data"]
        assert body["correlationId"] == CORR
        assert {n["executionId"] for n in body["nodes"]} == {"producer", "consumer"}
        assert body["edges"][0]["fromExecutionId"] == "producer"
        assert body["edges"][0]["toExecutionId"] == "consumer"
        assert body["graphComplete"] is True
        assert body["snapshotRevision"]
        assert body["counts"]["executions"] == 2

    def test_the_literal_correlations_segment_wins_over_the_execution_id_wildcard(self, corr_env):
        """Path-ordering rule: 'correlations' must not resolve as an execution id."""
        module, _ = corr_env
        _FakeSearchClient.docs = [_exec("a")]
        result = _app(module).resolve(_make_event(f"/pipelines/executions/correlations/{CORR}"), {})
        assert result["statusCode"] == 200
        assert "nodes" in json.loads(result["body"])["data"]

    def test_unknown_correlation_404s(self, corr_env):
        module, _ = corr_env
        result = _app(module).resolve(_make_event("/pipelines/executions/correlations/nope"), {})
        assert result["statusCode"] == 404

    def test_pages_the_search_to_read_the_whole_correlation(self, corr_env):
        module, _ = corr_env
        _FakeSearchClient.page = 2
        _FakeSearchClient.docs = [_exec(f"e{i}") for i in range(5)]
        result = _app(module).resolve(_make_event(f"/pipelines/executions/correlations/{CORR}"), {})
        body = json.loads(result["body"])["data"]
        assert body["counts"]["executions"] == 5
        assert body["truncated"] is False
        assert len(_FakeSearchClient.captured) == 3
        # Every page narrows by the correlation and reads in a stable order.
        for call in _FakeSearchClient.captured:
            assert call["filters"].correlation_id == CORR
            assert call["sort_by"] == "start_time"

    def test_truncates_at_the_cap_and_says_so(self, corr_env, monkeypatch):
        module, _ = corr_env
        monkeypatch.setattr(module, "CORRELATION_MAX_NODES", 3)
        _FakeSearchClient.page = 2
        _FakeSearchClient.docs = [_exec(f"e{i}") for i in range(5)]
        result = _app(module).resolve(_make_event(f"/pipelines/executions/correlations/{CORR}"), {})
        body = json.loads(result["body"])["data"]
        assert body["counts"]["executions"] == 3
        assert body["truncated"] is True
        assert body["graphComplete"] is False

    def test_cap_is_generous_but_finite(self):
        assert 100 <= CORRELATION_MAX_NODES <= 5000

    def test_search_outage_is_a_503_not_an_empty_graph(self, corr_env, monkeypatch):
        module, _ = corr_env
        from infra.search_client import SearchUnavailableError

        class _Down:
            def __init__(self, tenant_id):
                pass

            def search_executions(self, **kwargs):
                raise SearchUnavailableError()

        monkeypatch.setattr(module, "PipelineSearchClient", _Down)
        result = _app(module).resolve(_make_event(f"/pipelines/executions/correlations/{CORR}"), {})
        assert result["statusCode"] == 503

    def test_include_test_is_forwarded(self, corr_env):
        module, _ = corr_env
        _FakeSearchClient.docs = [_exec("a")]
        _app(module).resolve(
            _make_event(f"/pipelines/executions/correlations/{CORR}", {"include_test": "true"}), {}
        )
        assert _FakeSearchClient.captured[0]["include_test"] is True


class TestCorrelationCostRoute:
    def _get(self, module, path=None):
        return _app(module).resolve(
            _make_event(path or f"/pipelines/executions/correlations/{CORR}/cost"), {}
        )

    def test_sums_the_per_execution_figures(self, corr_env):
        module, repo = corr_env
        _seed_execution(repo, "producer", units=[LAMBDA], model_cost=0.5)
        _seed_execution(repo, "consumer", units=[LAMBDA], model_cost=0.25)
        _FakeSearchClient.docs = [_exec("producer"), _caused("consumer", by="producer")]

        from api.routes.execution_cost import build_step_cost

        result = self._get(module)
        assert result["statusCode"] == 200
        body = json.loads(result["body"])["data"]
        one_step = build_step_cost(repo.list_step_executions(TENANT_ID, "producer")[0])["cost_usd"]
        assert body["stepCostUsd"] == pytest.approx(2 * one_step)
        assert body["modelCostUsd"] == pytest.approx(0.75)
        assert body["totalCostUsd"] == pytest.approx(2 * one_step + 0.75)
        assert body["complete"] is True
        assert body["amountIsLowerBound"] is False
        assert body["modelCoverage"] == "complete"
        assert body["executionCount"] == 2
        assert body["missingExecutionCount"] == 0
        assert body["priceBookVersion"]
        assert body["asOf"]
        assert {e["executionId"] for e in body["executions"]} == {"producer", "consumer"}
        assert body["final"] is True

    def test_agrees_with_the_per_execution_route_to_the_cent(self, corr_env):
        module, repo = corr_env
        _seed_execution(repo, "only", units=[LAMBDA], model_cost=0.3)
        _FakeSearchClient.docs = [_exec("only")]

        from api.routes import execution_cost as single
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        single._exec_repository = repo
        try:
            app = APIGatewayRestResolver()
            single.register_execution_cost_route(app)
            one = json.loads(
                app.resolve(_make_event("/pipelines/executions/only/cost"), {})["body"]
            )["data"]
        finally:
            single._exec_repository = None
        many = json.loads(self._get(module)["body"])["data"]
        assert many["totalCostUsd"] == pytest.approx(one["totalCostUsd"])
        assert many["executions"][0]["totalCostUsd"] == pytest.approx(one["totalCostUsd"])

    def test_an_execution_whose_rows_are_gone_is_missing_not_free(self, corr_env):
        module, repo = corr_env
        _seed_execution(repo, "present", units=[LAMBDA])
        _FakeSearchClient.docs = [_exec("present"), _exec("archived")]
        body = json.loads(self._get(module)["body"])["data"]
        assert body["executionCount"] == 2
        assert body["missingExecutionCount"] == 1
        assert body["missingExecutionIds"] == ["archived"]
        assert body["complete"] is False
        assert body["amountIsLowerBound"] is True

    def test_pending_while_a_run_is_still_going(self, corr_env):
        module, repo = corr_env
        _seed_execution(repo, "a", units=[LAMBDA])
        _FakeSearchClient.docs = [_exec("a", status="running", status_category="active")]
        body = json.loads(self._get(module)["body"])["data"]
        assert body["modelCoverage"] == "pending"
        assert body["final"] is False

    def test_a_ledger_gap_is_named(self, corr_env):
        module, repo = corr_env
        bedrock = {
            "service": "bedrock",
            "unit": "input-token",
            "quantity": 10,
            "source": "reported",
            "resource": "m",
        }
        _seed_execution(repo, "a", units=[LAMBDA, bedrock])  # no ledger row
        _FakeSearchClient.docs = [_exec("a")]
        body = json.loads(self._get(module)["body"])["data"]
        assert body["modelCoverage"] == "ledger_gap"

    def test_viewer_cannot_read_costs(self, corr_env):
        module, repo = corr_env
        _seed_execution(repo, "a", units=[LAMBDA])
        _FakeSearchClient.docs = [_exec("a")]
        _set_context("viewer")
        result = self._get(module)
        assert result["statusCode"] in (401, 403)

    def test_unknown_correlation_404s(self, corr_env):
        module, _ = corr_env
        result = self._get(module, "/pipelines/executions/correlations/nope/cost")
        assert result["statusCode"] == 404


# ---------------------------------------------------------------------------
# Authorizer table — both arities, right capability
# ---------------------------------------------------------------------------


class TestAuthorizerTable:
    @staticmethod
    def _table():
        root = Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        import route_permissions  # noqa: PLC0415

        return route_permissions.get_required_permission

    def test_graph_is_an_executions_list_read(self):
        get = self._table()
        assert (
            get("GET", f"pipelines/executions/correlations/{CORR}") == "pipelines.executions:list"
        )

    def test_cost_is_the_costs_capability(self):
        get = self._table()
        assert (
            get("GET", f"pipelines/executions/correlations/{CORR}/cost") == "pipelines.costs:read"
        )

    def test_per_execution_routes_are_unchanged(self):
        get = self._table()
        assert get("GET", "pipelines/executions/exec-1") == "pipelines.executions:list"
        assert get("GET", "pipelines/executions/exec-1/cost") == "pipelines.costs:read"


def test_handler_registers_correlations_before_the_execution_wildcard():
    """The order in handler.py is the whole reason the literal segment resolves."""
    source = (Path(__file__).resolve().parents[2] / "src/pipelines/api/handler.py").read_text()
    assert source.index("register_correlation_routes(app)") < source.index(
        "register_get_execution_route(app)"
    )


# ---------------------------------------------------------------------------
# E-5: the stories one asset took part in
# ---------------------------------------------------------------------------


class TestSummarizeAssetCorrelations:
    def test_groups_by_correlation_and_counts_the_rest(self):
        from domain.correlation import summarize_asset_correlations

        docs = [
            _exec("p1", correlation_id="story-a", start_time=100),
            _caused("c1", by="p1", correlation_id="story-a", start_time=200),
            _exec(
                "p2",
                correlation_id="story-b",
                start_time=300,
                status="running",
                status_category="active",
            ),
            _exec("manual", correlation_id=None, start_time=50),
        ]
        summary = summarize_asset_correlations("asset-1", docs)
        assert summary["asset_id"] == "asset-1"
        assert summary["execution_count"] == 4
        assert summary["uncorrelated_execution_count"] == 1
        assert summary["correlation_count"] == 2
        # Newest story first.
        assert [line["correlation_id"] for line in summary["correlations"]] == [
            "story-b",
            "story-a",
        ]

        story_a = summary["correlations"][1]
        assert story_a["execution_count"] == 2
        assert story_a["terminal_count"] == 2
        assert story_a["by_status"] == {"succeeded": 2}
        assert story_a["root_execution_ids"] == ["p1"]
        assert story_a["graph_complete"] is True
        assert story_a["final"] is True
        assert story_a["first_start_time"] == 100
        assert sorted(story_a["pipeline_names"]) == ["Pipeline c1", "Pipeline p1"]

        story_b = summary["correlations"][0]
        assert story_b["final"] is False
        assert story_b["terminal_count"] == 0

    def test_a_story_the_asset_only_partly_saw_is_not_pretended_whole(self):
        """The consumer ran on this asset; the producer ran on another. The asset lens
        cannot see the producer, so the cause is dangling and the story incomplete."""
        from domain.correlation import summarize_asset_correlations

        summary = summarize_asset_correlations(
            "asset-1", [_caused("consumer", by="producer-elsewhere", correlation_id="story")]
        )
        line = summary["correlations"][0]
        assert line["graph_complete"] is False
        assert line["unresolved_edges"] == 1
        assert line["root_execution_ids"] == ["consumer"]

    def test_empty_is_empty_not_an_error(self):
        from domain.correlation import summarize_asset_correlations

        summary = summarize_asset_correlations("asset-1", [])
        assert summary["correlations"] == []
        assert summary["execution_count"] == 0

    def test_truncation_is_carried(self):
        from domain.correlation import summarize_asset_correlations

        assert summarize_asset_correlations("a", [_exec("x")], truncated=True)["truncated"] is True


class _FakeAssetSearchClient(_FakeSearchClient):
    """Pages by the asset lens instead of the correlation filter."""

    def search_executions(self, **kwargs):
        from infra.search_client import ExecutionDocumentMapper

        _FakeSearchClient.captured.append(kwargs)
        lens = kwargs.get("asset_lens_ids") or set()
        matching = [d for d in self.docs if set(d.get("involved_assets") or []) & set(lens)]
        start = int(kwargs.get("cursor") or 0)
        limit = min(kwargs.get("limit", 20), self.page)
        chunk = matching[start : start + limit]
        next_cursor = str(start + limit) if start + limit < len(matching) else None
        return [ExecutionDocumentMapper.from_document(d) for d in chunk], next_cursor


def _asset_event(asset_id: str, params: dict | None = None) -> dict:
    event = _make_event(f"/pipelines/executions/by-asset/{asset_id}/correlations", params)
    event["pathParameters"] = {"assetId": asset_id}
    return event


class TestAssetCorrelationsRoute:
    def test_summarises_every_run_the_asset_lens_can_see(self, corr_env, monkeypatch):
        module, _ = corr_env
        monkeypatch.setattr(module, "PipelineSearchClient", _FakeAssetSearchClient)
        _FakeSearchClient.page = 2
        _FakeSearchClient.docs = [
            _exec("p1", involved_assets=["asset-1"], correlation_id="story-a", start_time=1),
            _caused(
                "c1", by="p1", involved_assets=["asset-1"], correlation_id="story-a", start_time=2
            ),
            _exec("other", involved_assets=["asset-2"], correlation_id="story-z", start_time=3),
            _exec("m", involved_assets=["asset-1"], correlation_id=None, start_time=4),
        ]
        result = _app(module).resolve(_asset_event("asset-1"), {})
        assert result["statusCode"] == 200
        body = json.loads(result["body"])["data"]
        assert body["assetId"] == "asset-1"
        assert body["executionCount"] == 3
        assert body["uncorrelatedExecutionCount"] == 1
        assert [c["correlationId"] for c in body["correlations"]] == ["story-a"]
        assert body["correlations"][0]["executionCount"] == 2
        assert body["correlations"][0]["graphComplete"] is True
        # Read through the mandatory asset-lens predicate, paged to the end.
        assert all(call["asset_lens_ids"] == {"asset-1"} for call in _FakeSearchClient.captured)
        assert len(_FakeSearchClient.captured) == 2

    def test_an_asset_with_no_runs_is_an_empty_summary_not_a_404(self, corr_env, monkeypatch):
        module, _ = corr_env
        monkeypatch.setattr(module, "PipelineSearchClient", _FakeAssetSearchClient)
        result = _app(module).resolve(_asset_event("asset-none"), {})
        assert result["statusCode"] == 200
        assert json.loads(result["body"])["data"]["correlations"] == []

    def test_the_literal_by_asset_segment_wins_over_the_execution_id_wildcard(
        self, corr_env, monkeypatch
    ):
        module, _ = corr_env
        monkeypatch.setattr(module, "PipelineSearchClient", _FakeAssetSearchClient)
        result = _app(module).resolve(_asset_event("asset-1"), {})
        assert result["statusCode"] == 200
        assert "correlations" in json.loads(result["body"])["data"]

    def test_search_outage_is_a_503(self, corr_env, monkeypatch):
        module, _ = corr_env
        from infra.search_client import SearchUnavailableError

        class _Down:
            def __init__(self, tenant_id):
                pass

            def search_executions(self, **kwargs):
                raise SearchUnavailableError()

        monkeypatch.setattr(module, "PipelineSearchClient", _Down)
        assert _app(module).resolve(_asset_event("asset-1"), {})["statusCode"] == 503

    def test_authorizer_maps_the_five_segment_path(self):
        get = TestAuthorizerTable._table()
        assert (
            get("GET", "pipelines/executions/by-asset/asset-1/correlations")
            == "pipelines.executions:list"
        )
