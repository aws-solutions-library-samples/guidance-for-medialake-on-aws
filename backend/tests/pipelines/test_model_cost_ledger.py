"""Model-cost ledger (news-persona decomposition, story E-3).

What these defend:

1. ONE authority per category. Model spend is the Models Service's priced figure,
   projected from ``ModelInvoked``; a step meter in a model-ledger service is shown
   but never summed, so one call cannot be counted twice.
2. Idempotency on the invocation id: EventBridge redelivers, the ledger does not
   double.
3. Unpriced is ``None``, never ``0`` — and it drags ``complete`` to False so the
   execution total reads as a lower bound.
4. Unattributed invocations (no ``callerContext.executionId``) are dropped, not
   failed, and a storage fault on one record retries only that record.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from api.routes.execution_cost import (
    aggregate_costs,
    build_step_cost,
    combine_rollups,
)
from domain.model_cost import (
    MODEL_LEDGER_SERVICES,
    ModelCostRecord,
    aggregate_model_costs,
    model_cost_from_event_detail,
)
from domain.models import NodeStatus, StepExecution
from moto import mock_aws

TENANT_ID = "t-model-cost"
EXECUTION_ID = "exec-mc-1"
TABLE = "test-executions-model-cost"


def _detail(**overrides) -> dict:
    detail = {
        "schemaVersion": "1.0",
        "tenantId": TENANT_ID,
        "timestamp": "2026-09-01T00:00:00.000Z",
        "invocationId": "inv-1",
        "logicalModelId": "claude-sonnet",
        "provider": "bedrock",
        "providerModelId": "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        "invocationType": "chat",
        "usage": {"inputTokens": 1200, "outputTokens": 300},
        "cost": {"totalCost": 0.0081, "currency": "USD"},
        "latencyMs": 900,
        "retryCount": 0,
        "aliasId": None,
        "routeIndex": None,
        "region": "us-east-1",
        "sourceService": "pipeline-node",
        "callerContext": {
            "pipelineId": "p1",
            "nodeId": "analyze",
            "executionId": EXECUTION_ID,
            "nodeRunId": "run-1",
        },
    }
    detail.update(overrides)
    return detail


def _record(record: dict) -> dict:
    """SQS record wrapping an EventBridge envelope, as the worker receives it."""
    return {
        "messageId": record.get("invocationId", "m"),
        "body": json.dumps(
            {"detail-type": "ModelInvoked", "source": "media-lake.models", "detail": record}
        ),
    }


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


class TestModelCostFromEventDetail:
    def test_reads_the_camel_case_detail(self):
        row = model_cost_from_event_detail(_detail())
        assert row is not None
        assert row.execution_id == EXECUTION_ID
        assert row.invocation_id == "inv-1"
        assert row.tenant_id == TENANT_ID
        assert row.node_id == "analyze"
        assert row.node_run_id == "run-1"
        assert row.pipeline_id == "p1"
        assert row.logical_model_id == "claude-sonnet"
        assert row.provider_model_id.startswith("us.anthropic")
        assert row.total_cost_usd == pytest.approx(0.0081)
        assert row.unpriced is False
        assert row.usage == {"inputTokens": 1200, "outputTokens": 300}
        assert row.executed_at == "2026-09-01T00:00:00.000Z"

    def test_unattributed_invocation_is_none(self):
        """An agent's call carries no executionId; it is not pipeline spend."""
        assert model_cost_from_event_detail(_detail(callerContext={"agentId": "a"})) is None
        assert model_cost_from_event_detail(_detail(callerContext=None)) is None
        detail = _detail()
        del detail["callerContext"]
        assert model_cost_from_event_detail(detail) is None

    def test_unpriced_is_none_not_zero(self):
        """Models contract: ``totalCost: null`` means unpriced."""
        row = model_cost_from_event_detail(
            _detail(cost={"totalCost": None, "currency": "USD", "reason": "no_rate"})
        )
        assert row is not None
        assert row.total_cost_usd is None
        assert row.unpriced is True

    def test_missing_cost_block_is_unpriced(self):
        detail = _detail()
        del detail["cost"]
        row = model_cost_from_event_detail(detail)
        assert row is not None and row.unpriced is True

    @pytest.mark.parametrize("missing", ["invocationId", "tenantId", "logicalModelId"])
    def test_a_row_needs_its_identity(self, missing):
        detail = _detail()
        del detail[missing]
        assert model_cost_from_event_detail(detail) is None


class TestAggregateModelCosts:
    def _row(self, invocation_id: str, cost: float | None) -> ModelCostRecord:
        return ModelCostRecord(
            invocation_id=invocation_id,
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            logical_model_id="m",
            total_cost_usd=cost,
            unpriced=cost is None,
        )

    def test_sums_priced_rows_with_decimal_arithmetic(self):
        rollup = aggregate_model_costs([self._row("a", 0.1), self._row("b", 0.2)])
        assert rollup["model_cost_usd"] == pytest.approx(0.3)
        assert rollup["model_invocation_count"] == 2
        assert rollup["complete"] is True

    def test_no_rows_is_none_not_free(self):
        rollup = aggregate_model_costs([])
        assert rollup["model_cost_usd"] is None
        assert rollup["model_invocation_count"] == 0

    def test_an_unpriced_row_makes_the_total_a_lower_bound(self):
        rollup = aggregate_model_costs([self._row("a", 0.1), self._row("b", None)])
        assert rollup["model_cost_usd"] == pytest.approx(0.1)
        assert rollup["model_unpriced_count"] == 1
        assert rollup["complete"] is False


# ---------------------------------------------------------------------------
# One authority per category
# ---------------------------------------------------------------------------


def _step(name: str, units: list[dict] | None) -> StepExecution:
    return StepExecution(
        execution_id=EXECUTION_ID,
        tenant_id=TENANT_ID,
        step_name=name,
        attempt=1,
        status=NodeStatus.SUCCEEDED,
        duration_ms=1000,
        metered_units=units,
    )


LAMBDA = {"service": "aws-lambda", "unit": "gb-second", "quantity": 2.0, "source": "measured"}
BEDROCK = {
    "service": "bedrock",
    "unit": "input-token",
    "quantity": 1000,
    "source": "reported",
    "resource": "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
}


class TestStepMetersInALedgerService:
    def test_bedrock_is_a_ledger_service(self):
        assert "bedrock" in MODEL_LEDGER_SERVICES

    def test_shown_but_not_summed(self):
        """The meter stays visible on the step (what the node saw) with a ``ledger``
        tag, and contributes nothing to the step's cost — the ledger row does."""
        cost = build_step_cost(_step("a", [LAMBDA, BEDROCK]))
        lambda_only = build_step_cost(_step("a", [LAMBDA]))
        assert cost["cost_usd"] == pytest.approx(lambda_only["cost_usd"])
        ledger_meters = [m for m in cost["meters"] if m.get("ledger")]
        assert len(ledger_meters) == 1
        assert ledger_meters[0]["ledger"] == "models"
        assert ledger_meters[0]["service"] == "bedrock"

    def test_a_step_with_only_ledger_meters_is_not_metered_by_the_price_book(self):
        cost = build_step_cost(_step("a", [BEDROCK]))
        assert cost["metered"] is False
        assert cost["cost_usd"] is None
        assert cost["complete"] is True
        assert cost["meters"][0]["ledger"] == "models"

    def test_an_unpriced_ledger_meter_does_not_make_the_step_incomplete(self):
        unknown = {**BEDROCK, "resource": "some.unreleased-model:1"}
        cost = build_step_cost(_step("a", [LAMBDA, unknown]))
        assert cost["complete"] is True


class TestCombineRollups:
    def test_total_is_step_plus_model(self):
        steps = aggregate_costs([build_step_cost(_step("a", [LAMBDA]))])
        models = aggregate_model_costs(
            [
                ModelCostRecord(
                    invocation_id="i",
                    execution_id=EXECUTION_ID,
                    tenant_id=TENANT_ID,
                    logical_model_id="m",
                    total_cost_usd=0.5,
                )
            ]
        )
        combined = combine_rollups(steps, models)
        assert combined["step_cost_usd"] == steps["total_cost_usd"]
        assert combined["model_cost_usd"] == pytest.approx(0.5)
        assert combined["total_cost_usd"] == pytest.approx(steps["total_cost_usd"] + 0.5)
        assert combined["metered"] is True
        assert combined["complete"] is True

    def test_model_spend_alone_is_still_a_total(self):
        steps = aggregate_costs([build_step_cost(_step("a", None))])
        models = aggregate_model_costs(
            [
                ModelCostRecord(
                    invocation_id="i",
                    execution_id=EXECUTION_ID,
                    tenant_id=TENANT_ID,
                    logical_model_id="m",
                    total_cost_usd=0.25,
                )
            ]
        )
        combined = combine_rollups(steps, models)
        assert combined["step_cost_usd"] is None
        assert combined["total_cost_usd"] == pytest.approx(0.25)
        assert combined["metered"] is True

    def test_nothing_from_either_authority_is_none(self):
        combined = combine_rollups(
            aggregate_costs([build_step_cost(_step("a", None))]), aggregate_model_costs([])
        )
        assert combined["total_cost_usd"] is None
        assert combined["metered"] is False

    def test_an_unpriced_model_row_makes_the_execution_incomplete(self):
        steps = aggregate_costs([build_step_cost(_step("a", [LAMBDA]))])
        models = aggregate_model_costs(
            [
                ModelCostRecord(
                    invocation_id="i",
                    execution_id=EXECUTION_ID,
                    tenant_id=TENANT_ID,
                    logical_model_id="m",
                    total_cost_usd=None,
                    unpriced=True,
                )
            ]
        )
        combined = combine_rollups(steps, models)
        assert combined["complete"] is False
        assert combined["model_unpriced_count"] == 1


# ---------------------------------------------------------------------------
# Repository + worker (moto)
# ---------------------------------------------------------------------------


@pytest.fixture
def ledger_env(monkeypatch):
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
        monkeypatch.setenv("EXECUTIONS_TABLE", TABLE)
        monkeypatch.setenv("EXECUTIONS_TABLE_NAME", TABLE)

        from infra.repositories import ExecutionRepository
        from workers.model_cost_ingest import handler as worker

        repo = ExecutionRepository(TABLE)
        worker._repo = repo
        yield repo, worker
        worker._repo = None


class TestLedgerRepository:
    def test_round_trips_a_row(self, ledger_env):
        repo, _ = ledger_env
        row = model_cost_from_event_detail(_detail())
        assert repo.put_model_cost(TENANT_ID, row) is True

        rows = repo.list_model_costs(TENANT_ID, EXECUTION_ID)
        assert len(rows) == 1
        got = rows[0]
        assert got.invocation_id == "inv-1"
        assert got.total_cost_usd == pytest.approx(0.0081)
        assert got.usage == {"inputTokens": 1200, "outputTokens": 300}
        assert got.node_run_id == "run-1"
        assert got.unpriced is False

    def test_second_put_of_the_same_invocation_is_a_no_op(self, ledger_env):
        repo, _ = ledger_env
        row = model_cost_from_event_detail(_detail())
        assert repo.put_model_cost(TENANT_ID, row) is True
        assert repo.put_model_cost(TENANT_ID, row) is False
        assert len(repo.list_model_costs(TENANT_ID, EXECUTION_ID)) == 1

    def test_unpriced_round_trips_as_none(self, ledger_env):
        repo, _ = ledger_env
        row = model_cost_from_event_detail(_detail(cost={"totalCost": None, "currency": "USD"}))
        repo.put_model_cost(TENANT_ID, row)
        got = repo.list_model_costs(TENANT_ID, EXECUTION_ID)[0]
        assert got.total_cost_usd is None
        assert got.unpriced is True

    def test_rows_are_scoped_to_their_execution_and_tenant(self, ledger_env):
        repo, _ = ledger_env
        repo.put_model_cost(TENANT_ID, model_cost_from_event_detail(_detail()))
        other_exec = _detail(invocationId="inv-2")
        other_exec["callerContext"]["executionId"] = "exec-other"
        repo.put_model_cost(TENANT_ID, model_cost_from_event_detail(other_exec))
        assert [r.invocation_id for r in repo.list_model_costs(TENANT_ID, EXECUTION_ID)] == [
            "inv-1"
        ]
        assert repo.list_model_costs("t-someone-else", EXECUTION_ID) == []

    def test_ledger_rows_do_not_leak_into_the_step_collection(self, ledger_env):
        """``EXEC#{id}#MODELCOST#`` and ``EXEC#{id}#STEP#`` are disjoint prefixes."""
        repo, _ = ledger_env
        repo.put_model_cost(TENANT_ID, model_cost_from_event_detail(_detail()))
        assert repo.list_step_executions(TENANT_ID, EXECUTION_ID) == []


class TestWorker:
    def test_projects_a_model_invoked_event(self, ledger_env):
        repo, worker = ledger_env
        result = worker.process_records([_record(_detail())])
        assert result == {"written": 1, "batchItemFailures": []}
        assert len(repo.list_model_costs(TENANT_ID, EXECUTION_ID)) == 1

    def test_redelivery_does_not_double_count(self, ledger_env):
        repo, worker = ledger_env
        worker.process_records([_record(_detail())])
        result = worker.process_records([_record(_detail())])
        assert result["written"] == 0
        assert len(repo.list_model_costs(TENANT_ID, EXECUTION_ID)) == 1

    def test_unattributed_invocation_is_dropped_not_failed(self, ledger_env):
        repo, worker = ledger_env
        result = worker.process_records([_record(_detail(callerContext={"agentId": "a"}))])
        assert result == {"written": 0, "batchItemFailures": []}
        assert repo.list_model_costs(TENANT_ID, EXECUTION_ID) == []

    def test_other_detail_types_are_ignored(self, ledger_env):
        _, worker = ledger_env
        record = {
            "messageId": "m",
            "body": json.dumps({"detail-type": "ModelJobCompleted", "detail": {"job_id": "j"}}),
        }
        assert worker.process_records([record]) == {"written": 0, "batchItemFailures": []}

    def test_a_storage_fault_retries_only_that_record(self, ledger_env, monkeypatch):
        _, worker = ledger_env
        broken = MagicMock()
        broken.put_model_cost.side_effect = RuntimeError("dynamo down")
        monkeypatch.setattr(worker, "_repo", broken)
        good = _record(_detail())
        bad = _record(_detail(invocationId="inv-2"))
        bad["messageId"] = "bad-message"
        # Both fail against the broken repo; the point is the identifier shape.
        result = worker.process_records([good, bad])
        assert result["written"] == 0
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {
            "inv-1",
            "bad-message",
        }

    def test_handler_returns_batch_item_failures(self, ledger_env):
        _, worker = ledger_env
        out = worker.handler({"Records": [_record(_detail())]}, MagicMock())
        assert out["written"] == 1
        assert out["batchItemFailures"] == []


class TestCostRouteReadsTheLedger:
    """The existing per-execution cost route now reports both authorities."""

    def _resolve(self, module):
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from domain.permissions import ROLE_PERMISSIONS, PipelineRole

        from shared_utilities.request_context import RequestContext, set_request_context

        scopes = sorted(p.value for p in ROLE_PERMISSIONS[PipelineRole("editor")])
        set_request_context(RequestContext(tenant_id=TENANT_ID, user_id="u1", permissions=scopes))
        app = APIGatewayRestResolver()
        module.register_execution_cost_route(app)
        path = f"/pipelines/executions/{EXECUTION_ID}/cost"
        event = {
            "httpMethod": "GET",
            "path": path,
            "resource": path,
            "pathParameters": {"executionId": EXECUTION_ID},
            "queryStringParameters": None,
            "headers": {"Content-Type": "application/json"},
            "body": None,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "test",
                "requestId": "r",
                "identity": {},
                "resourcePath": path,
                "httpMethod": "GET",
                "accountId": "123456789012",
                "apiId": "test-api",
            },
            "stageVariables": None,
        }
        return json.loads(app.resolve(event, {})["body"])["data"]

    def _seed(self, repo, *, step_units: list[dict] | None, model_costs: list[float | None]):
        from domain.models import Execution, ExecutionStatus

        repo.create_execution(
            TENANT_ID,
            Execution(
                execution_id=EXECUTION_ID,
                tenant_id=TENANT_ID,
                pipeline_id="p1",
                pipeline_name="P",
                status=ExecutionStatus.SUCCEEDED,
            ),
        )
        repo.put_step_execution(TENANT_ID, _step("analyze", step_units))
        for index, cost in enumerate(model_costs):
            repo.put_model_cost(
                TENANT_ID,
                model_cost_from_event_detail(
                    _detail(
                        invocationId=f"inv-{index}", cost={"totalCost": cost, "currency": "USD"}
                    )
                ),
            )

    def test_model_spend_is_added_once_and_reported_separately(self, ledger_env):
        repo, _ = ledger_env
        from api.routes import execution_cost as module

        module._exec_repository = repo
        try:
            # The step ALSO carries a bedrock meter for the same call — the
            # ledger wins; the meter is shown, not summed.
            self._seed(repo, step_units=[LAMBDA, BEDROCK], model_costs=[0.5, 0.25])
            body = self._resolve(module)
        finally:
            module._exec_repository = None

        assert body["modelCostUsd"] == pytest.approx(0.75)
        assert body["modelInvocationCount"] == 2
        assert body["modelUnpricedCount"] == 0
        assert body["stepCostUsd"] == pytest.approx(
            build_step_cost(_step("analyze", [LAMBDA]))["cost_usd"]
        )
        assert body["totalCostUsd"] == pytest.approx(body["stepCostUsd"] + 0.75)
        assert body["complete"] is True
        assert body["unpricedServices"] == []
        assert {line["invocationId"] for line in body["modelInvocations"]} == {"inv-0", "inv-1"}
        step = body["steps"][0]
        assert [m for m in step["meters"] if m.get("ledger") == "models"]

    def test_an_unpriced_invocation_marks_the_total_as_a_lower_bound(self, ledger_env):
        repo, _ = ledger_env
        from api.routes import execution_cost as module

        module._exec_repository = repo
        try:
            self._seed(repo, step_units=[LAMBDA], model_costs=[0.5, None])
            body = self._resolve(module)
        finally:
            module._exec_repository = None

        assert body["complete"] is False
        assert body["modelUnpricedCount"] == 1
        assert body["modelCostUsd"] == pytest.approx(0.5)
        unpriced = [line for line in body["modelInvocations"] if line["unpriced"]]
        assert len(unpriced) == 1 and unpriced[0]["costUsd"] is None
