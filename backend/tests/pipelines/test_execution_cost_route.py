"""Cost attribution — price book + GET /pipelines/executions/{id}/cost.

The tests here exist because a cost figure that lies is worse than no figure. The
three claims they defend:

1. An UNPRICED metered unit is never reported as ``0``. A zero says "this service
   is free", which is the most misleading thing a cost view can assert. It must
   surface as ``cost_usd: null`` plus a named entry in ``unpriced_services``, and
   it must drag ``complete`` to false so the total reads as a lower bound.
2. "No units recorded" and "units recorded, total is zero" are DIFFERENT answers.
   The first is ``metered: false``; conflating them would let an unmetered run
   look free.
3. The price book VERSION rides on every response, so a number can always be
   traced to the rates that produced it — and a rate correction reprices history
   visibly rather than silently.
"""

from __future__ import annotations

import json
from decimal import Decimal

import boto3
import pytest
from api.routes.execution_cost import (
    aggregate_costs,
    build_step_cost,
    top_contributors,
    unpriced_services,
)
from domain.models import NodeStatus, StepExecution
from domain.price_book import (
    PRICE_BOOK_VERSION,
    price_for,
    price_units,
)
from moto import mock_aws

TENANT_ID = "t-cost"
EXECUTION_ID = "exec-cost-1"

LAMBDA_GB_SECOND = {
    "service": "aws-lambda",
    "unit": "gb-second",
    "quantity": 2.0,
    "source": "measured",
}
LAMBDA_REQUEST = {
    "service": "aws-lambda",
    "unit": "request",
    "quantity": 1,
    "source": "measured",
}
UNKNOWN_UNIT = {
    "service": "some-new-service",
    "unit": "widget",
    "quantity": 10,
    "source": "reported",
}


# ---------------------------------------------------------------------------
# Price book
# ---------------------------------------------------------------------------


class TestPriceFor:
    def test_known_rate_is_returned_as_decimal(self):
        rate = price_for("aws-lambda", "gb-second")
        assert isinstance(rate, Decimal)
        assert rate > 0

    def test_unknown_service_has_no_rate(self):
        assert price_for("some-new-service", "widget") is None

    def test_known_service_unknown_unit_has_no_rate(self):
        assert price_for("aws-lambda", "petabyte-year") is None

    def test_resource_specific_rate_wins(self):
        model = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
        assert price_for("bedrock", "input-token", model) is not None

    def test_unknown_model_is_unpriced_not_defaulted(self):
        # Charging an unknown Bedrock model at another model's rate would be a
        # confident wrong number; the spread between models is >10x.
        assert price_for("bedrock", "input-token", "some.unreleased-model:1") is None

    def test_resource_priced_service_has_no_generic_fallback(self):
        assert price_for("bedrock", "input-token") is None

    def test_fargate_compute_is_priced_on_both_dimensions(self):
        """A container step must be attributable, not silently unpriced.

        The container tier is the most expensive one in the platform (it exists
        for multi-minute ffmpeg work), so an absent rate here would render the
        heaviest steps as unpriced in the execution cost view.
        """
        assert price_for("aws-fargate", "vcpu-second") is not None
        assert price_for("aws-fargate", "gb-second") is not None

    def test_fargate_and_lambda_are_priced_differently(self):
        """Distinct service tokens must not collapse onto one rate.

        Pricing Fargate consumption at the Lambda GB-second rate would be a
        confident wrong number — the whole reason the meter carries its own
        service token.
        """
        assert price_for("aws-fargate", "gb-second") != price_for("aws-lambda", "gb-second")

    def test_fargate_vcpu_costs_more_than_memory(self):
        """Sanity-check the rates were not transposed on entry.

        Published ARM Fargate rates are $0.03238 per vCPU-hour against $0.00356
        per GB-hour, so vCPU is roughly 9x memory. A swap would quietly skew
        every container step's cost.
        """
        vcpu = price_for("aws-fargate", "vcpu-second")
        memory = price_for("aws-fargate", "gb-second")
        assert vcpu is not None and memory is not None
        assert vcpu > memory


class TestPriceUnits:
    def test_prices_a_known_unit(self):
        entries, total, complete = price_units([LAMBDA_GB_SECOND])
        assert len(entries) == 1
        assert entries[0].priced
        assert total > 0
        assert complete is True

    def test_unpriced_unit_is_null_not_zero(self):
        entries, total, complete = price_units([UNKNOWN_UNIT])
        assert entries[0].cost_usd is None
        assert entries[0].to_dict()["cost_usd"] is None
        # The unit is still REPORTED — it is not dropped just because it has no
        # rate; the reader has to be able to see what was consumed.
        assert entries[0].quantity == 10
        assert total == Decimal("0")
        assert complete is False

    def test_a_mixed_list_totals_only_what_it_could_price(self):
        entries, total, complete = price_units([LAMBDA_GB_SECOND, UNKNOWN_UNIT])
        assert len(entries) == 2
        assert total == price_for("aws-lambda", "gb-second") * Decimal("2.0")
        assert complete is False, "an unpriced unit must make the total a lower bound"

    def test_no_units_is_complete_and_zero(self):
        entries, total, complete = price_units(None)
        assert entries == []
        assert total == Decimal("0")
        assert complete is True

    def test_malformed_records_do_not_raise(self):
        # A cost view is a read-only lens; one bad row must not take the whole
        # execution's view down.
        entries, _total, complete = price_units(
            ["not-a-dict", {}, {"service": "x"}, {"service": "x", "unit": "y", "quantity": "abc"}]
        )
        assert entries == []
        assert complete is False

    def test_zero_quantity_is_skipped_rather_than_priced(self):
        entries, _total, complete = price_units(
            [{"service": "aws-lambda", "unit": "request", "quantity": 0}]
        )
        assert entries == []
        assert complete is True

    def test_uses_decimal_arithmetic(self):
        # Summed over thousands of steps, binary float error is exactly where a
        # money total goes wrong.
        _entries, total, _complete = price_units([LAMBDA_GB_SECOND])
        assert isinstance(total, Decimal)


# ---------------------------------------------------------------------------
# Per-step + rollup shaping
# ---------------------------------------------------------------------------


def _step(
    step_name: str = "s1",
    *,
    attempt: int = 0,
    units: list[dict] | None = None,
    reused: bool = False,
    duration_ms: int | None = 1000,
) -> StepExecution:
    return StepExecution(
        execution_id=EXECUTION_ID,
        tenant_id=TENANT_ID,
        step_name=step_name,
        attempt=attempt,
        status=NodeStatus.SUCCEEDED,
        duration_ms=duration_ms,
        reused=reused,
        metered_units=units,
    )


class TestBuildStepCost:
    def test_unmetered_step_reports_null_cost_not_zero(self):
        # "Nothing was recorded" is not "it was free".
        result = build_step_cost(_step(units=None))
        assert result["metered"] is False
        assert result["cost_usd"] is None

    def test_metered_step_reports_a_cost(self):
        result = build_step_cost(_step(units=[LAMBDA_GB_SECOND, LAMBDA_REQUEST]))
        assert result["metered"] is True
        assert result["cost_usd"] > 0
        assert result["complete"] is True
        assert len(result["meters"]) == 2

    def test_partially_priced_step_is_incomplete(self):
        result = build_step_cost(_step(units=[LAMBDA_GB_SECOND, UNKNOWN_UNIT]))
        assert result["complete"] is False
        assert result["cost_usd"] > 0, "the priced portion is still reported"

    def test_reuse_is_labelled(self):
        result = build_step_cost(_step(units=[LAMBDA_REQUEST], reused=True))
        assert result["reused"] is True


class TestAggregateCosts:
    def test_sums_priced_steps(self):
        steps = [
            build_step_cost(_step("a", units=[LAMBDA_GB_SECOND])),
            build_step_cost(_step("b", units=[LAMBDA_GB_SECOND])),
        ]
        rollup = aggregate_costs(steps)
        assert rollup["metered"] is True
        assert rollup["complete"] is True
        assert rollup["total_cost_usd"] == pytest.approx(
            steps[0]["cost_usd"] + steps[1]["cost_usd"]
        )

    def test_one_incomplete_step_makes_the_execution_incomplete(self):
        steps = [
            build_step_cost(_step("a", units=[LAMBDA_GB_SECOND])),
            build_step_cost(_step("b", units=[UNKNOWN_UNIT])),
        ]
        assert aggregate_costs(steps)["complete"] is False

    def test_all_unmetered_reports_null_total(self):
        steps = [build_step_cost(_step("a")), build_step_cost(_step("b"))]
        rollup = aggregate_costs(steps)
        assert rollup["metered"] is False
        assert rollup["total_cost_usd"] is None


class TestUnpricedServices:
    def test_names_the_gap(self):
        steps = [build_step_cost(_step("a", units=[UNKNOWN_UNIT, LAMBDA_GB_SECOND]))]
        assert unpriced_services(steps) == [{"service": "some-new-service", "unit": "widget"}]

    def test_deduplicates_across_steps(self):
        steps = [
            build_step_cost(_step("a", units=[UNKNOWN_UNIT])),
            build_step_cost(_step("b", units=[UNKNOWN_UNIT])),
        ]
        assert len(unpriced_services(steps)) == 1

    def test_carries_the_resource_when_the_rate_is_per_resource(self):
        steps = [
            build_step_cost(
                _step(
                    "a",
                    units=[
                        {
                            "service": "some-new-service",
                            "unit": "widget",
                            "quantity": 100,
                            "resource": "some.unreleased-model:1",
                        }
                    ],
                )
            )
        ]
        assert unpriced_services(steps) == [
            {
                "service": "some-new-service",
                "unit": "widget",
                "resource": "some.unreleased-model:1",
            }
        ]

    def test_a_model_ledger_meter_is_not_a_price_book_gap(self):
        """E-3: model spend is the Models Service's to price. An unpriced bedrock
        meter on a step is a diagnostic, not a hole in the price book, so it must
        not appear as an actionable gap."""
        steps = [
            build_step_cost(
                _step(
                    "a",
                    units=[
                        {
                            "service": "bedrock",
                            "unit": "input-token",
                            "quantity": 100,
                            "resource": "some.unreleased-model:1",
                        }
                    ],
                )
            )
        ]
        assert unpriced_services(steps) == []

    def test_empty_when_everything_priced(self):
        steps = [build_step_cost(_step("a", units=[LAMBDA_GB_SECOND]))]
        assert unpriced_services(steps) == []


class TestTopContributors:
    def test_ranks_the_costliest_step_first(self):
        cheap = build_step_cost(_step("cheap", units=[LAMBDA_REQUEST]))
        pricey = build_step_cost(_step("pricey", units=[{**LAMBDA_GB_SECOND, "quantity": 500.0}]))
        ranked = top_contributors([cheap, pricey])
        assert ranked[0]["step_name"] == "pricey"

    def test_omits_unpriced_steps_rather_than_ranking_them_as_zero(self):
        # Ranking an unpriced step at the bottom would imply it was cheap.
        steps = [build_step_cost(_step("unknown", units=[UNKNOWN_UNIT]))]
        assert top_contributors(steps) == []

    def test_is_bounded(self):
        steps = [
            build_step_cost(_step(f"s{i}", units=[{**LAMBDA_GB_SECOND, "quantity": i + 1.0}]))
            for i in range(20)
        ]
        assert len(top_contributors(steps, limit=5)) == 5


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

TABLE = "test-executions-cost"


@pytest.fixture
def cost_env(monkeypatch):
    """Executions table + a resolver with the cost route registered."""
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

        from api.routes import execution_cost as module

        module._exec_repository = None
        yield module
        module._exec_repository = None


def _seed(module, *, units_by_step: dict[str, list[dict] | None]):
    from domain.models import Execution, ExecutionStatus
    from infra.repositories import ExecutionRepository

    repo = ExecutionRepository(TABLE)
    repo.create_execution(
        TENANT_ID,
        Execution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            pipeline_id="p1",
            pipeline_name="Cost Pipeline",
            status=ExecutionStatus.SUCCEEDED,
            start_time="2026-07-28T00:00:00Z",
        ),
    )
    for step_name, units in units_by_step.items():
        repo.put_step_execution(TENANT_ID, _step(step_name, units=units))
    module._exec_repository = repo
    return repo


def _resolve(module, *, role: str = "editor", execution_id: str = EXECUTION_ID):
    """Invoke the route through the resolver as ``role``.

    Editor by default: cost is its own capability (``pipelines.costs:read``) and
    a Viewer deliberately does not hold it.
    """
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    # Production shape: the authorizer populates `permissions` from the
    # `custom:permissions` claim. RequestContext has no `role` field, so a test
    # that set an ad-hoc ctx.role exercised a path no real caller takes.
    from domain.permissions import ROLE_PERMISSIONS, PipelineRole

    from shared_utilities.request_context import RequestContext, set_request_context

    scopes = sorted(p.value for p in ROLE_PERMISSIONS.get(PipelineRole(role), frozenset()))
    ctx = RequestContext(tenant_id=TENANT_ID, user_id="u1", permissions=scopes)
    set_request_context(ctx)

    app = APIGatewayRestResolver()
    module.register_execution_cost_route(app)
    path = f"/pipelines/executions/{execution_id}/cost"
    event = {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": {"executionId": execution_id},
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
    return app.resolve(event, {})


class TestExecutionCostRoute:
    def test_stamps_the_price_book_version(self, cost_env):
        # A figure with no stated basis cannot be reproduced or disputed.
        _seed(cost_env, units_by_step={"a": [LAMBDA_GB_SECOND]})
        response = _resolve(cost_env)
        assert response["statusCode"] == 200
        body = json.loads(response["body"])["data"]
        assert body["priceBookVersion"] == PRICE_BOOK_VERSION
        assert body["currency"] == "USD"

    def test_reports_a_total_and_a_per_step_breakdown(self, cost_env):
        _seed(
            cost_env,
            units_by_step={"a": [LAMBDA_GB_SECOND], "b": [LAMBDA_GB_SECOND, LAMBDA_REQUEST]},
        )
        body = json.loads(_resolve(cost_env)["body"])["data"]
        assert body["metered"] is True
        assert body["totalCostUsd"] > 0
        assert {step["stepName"] for step in body["steps"]} == {"a", "b"}

    def test_an_unmetered_run_is_not_reported_as_free(self, cost_env):
        _seed(cost_env, units_by_step={"a": None})
        body = json.loads(_resolve(cost_env)["body"])["data"]
        assert body["metered"] is False
        assert body["totalCostUsd"] is None

    def test_an_unpriced_service_is_named_and_marks_the_total_partial(self, cost_env):
        _seed(cost_env, units_by_step={"a": [LAMBDA_GB_SECOND, UNKNOWN_UNIT]})
        body = json.loads(_resolve(cost_env)["body"])["data"]
        assert body["complete"] is False
        assert body["unpricedServices"] == [{"service": "some-new-service", "unit": "widget"}]

    def test_ranks_the_costliest_steps(self, cost_env):
        _seed(
            cost_env,
            units_by_step={
                "cheap": [LAMBDA_REQUEST],
                "pricey": [{**LAMBDA_GB_SECOND, "quantity": 900.0}],
            },
        )
        body = json.loads(_resolve(cost_env)["body"])["data"]
        assert body["topContributors"][0]["stepName"] == "pricey"

    def test_viewer_cannot_read_costs(self, cost_env):
        # Spend is commercially sensitive in a way run status is not.
        _seed(cost_env, units_by_step={"a": [LAMBDA_GB_SECOND]})
        # The framework surfaces a denied capability as 401 or 403 depending on
        # where it is caught; either is a refusal, and neither is a cost figure.
        assert _resolve(cost_env, role="viewer")["statusCode"] in (401, 403)

    def test_admin_can_read_costs(self, cost_env):
        _seed(cost_env, units_by_step={"a": [LAMBDA_GB_SECOND]})
        assert _resolve(cost_env, role="admin")["statusCode"] == 200

    def test_unknown_execution_404s(self, cost_env):
        _seed(cost_env, units_by_step={"a": [LAMBDA_GB_SECOND]})
        assert _resolve(cost_env, execution_id="exec-nope")["statusCode"] == 404


class TestBatchGpuPricing:
    """The aws_batch tier prices the GPU-second only; vCPU/GB rows are attributed, unpriced."""

    def test_gpu_second_is_priced(self):
        rate = price_for("aws-batch-ec2", "gpu-second")
        assert rate is not None and rate > 0
        # g4dn.xlarge on-demand us-east-1 ($0.526/h) per second.
        assert abs(float(rate) * 3600 - 0.526) < 0.001

    def test_vcpu_and_gb_seconds_are_deliberately_unpriced(self):
        assert price_for("aws-batch-ec2", "vcpu-second") is None
        assert price_for("aws-batch-ec2", "gb-second") is None
