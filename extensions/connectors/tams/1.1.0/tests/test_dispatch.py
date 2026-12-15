"""The action table and the worker's one input object."""

from __future__ import annotations

import pytest
import yaml
from handler import ACTION_TABLE, ACTIONS, Worker, answer
from worker_input import WorkerInput

from tests._store import CONFIG, PK

#: What the platform may send (backend/src/connectors/domain/declaration.py names the
#: capabilities; the actions are 1.0.0's, in 1.0.0's order).
EXPECTED = (
    "tick",
    "reconcile",
    "observe",
    "republish",
    "list_available_sources",
    "read_range",
    "release",
    "check_watchable",
    "webhook_activate",
    "webhook_deactivate",
    "webhook_rotate",
    "webhook_pause",
    "webhook_resume",
)


def test_the_table_answers_exactly_the_actions_1_0_0_answered():
    assert ACTIONS == EXPECTED
    assert tuple(ACTION_TABLE) == EXPECTED


def test_only_the_tick_and_the_queued_actions_run_without_settings():
    assert {name for name, a in ACTION_TABLE.items() if not a.needs_settings} == {
        "tick",
        "webhook_rotate",
        "webhook_pause",
        "webhook_resume",
    }


@pytest.mark.parametrize("action", [None, "", "TICK", "nope", ["tick"], {"a": 1}, 3])
def test_anything_else_is_an_unknown_action(table, platform, action):
    worker = Worker(table=table, pk=PK, connector_config=CONFIG, platform=platform)
    result = answer(worker, {"action": action})
    assert result["ok"] is False
    assert (result["error"]["status"], result["error"]["code"]) == (400, "UNKNOWN_ACTION")


ENVIRONMENT = {
    "CONNECTORS_TABLE": "table",
    "CONNECTOR_STATE_PK": PK,
    "CONNECTOR_CONFIG": CONFIG,
    "PLATFORM_API_BASE_URL": "https://api.example.test/v1",
    "TENANT_ID": "t-1",
    "CONNECTOR_ID": "c-1",
    "DEPLOYMENT_NAME": "mlake-test",
    "EVENT_BUS_NAME": "bus",
    "HOOKS_QUEUE_URL": "https://sqs.example.test/q.fifo",
    "WEBHOOK_KEY_SECRET_ARN": "arn:secret",
    "WEBHOOK_ENDPOINT_URL": "https://hooks.example.test/h",
    "AWS_LAMBDA_FUNCTION_NAME": "fn",
}


def test_the_input_reads_the_declared_environment_once(table):
    inputs = WorkerInput.from_environment(env=ENVIRONMENT, table=table)

    assert inputs.table is table and inputs.pk == PK
    assert inputs.connector_config == CONFIG
    assert (inputs.platform.tenant_id, inputs.platform.connector_id) == ("t-1", "c-1")
    assert inputs.deployment == "mlake-test" and inputs.event_bus_name == "bus"
    assert inputs.function_name == "fn"
    assert inputs.hooks_env.queue_url == "https://sqs.example.test/q.fifo"
    assert inputs.hooks_env.secret_arn == "arn:secret"
    assert inputs.hooks_env.endpoint_url == "https://hooks.example.test/h"


def test_the_optional_variables_may_be_absent(table):
    env = {
        k: v
        for k, v in ENVIRONMENT.items()
        if k
        not in {
            "CONNECTOR_CONFIG",
            "DEPLOYMENT_NAME",
            "HOOKS_QUEUE_URL",
            "AWS_LAMBDA_FUNCTION_NAME",
        }
    }
    inputs = WorkerInput.from_environment(env=env, table=table)
    assert inputs.connector_config is None and inputs.deployment == ""
    assert inputs.hooks_env.queue_url is None and inputs.function_name is None


def test_the_function_arn_of_the_context_wins(table):
    class Context:
        invoked_function_arn = "arn:aws:lambda:::function:x"

    inputs = WorkerInput.from_environment(Context(), env=ENVIRONMENT, table=table)
    assert inputs.function_name == "arn:aws:lambda:::function:x"


def test_a_missing_required_variable_is_a_key_error(table):
    env = {k: v for k, v in ENVIRONMENT.items() if k != "EVENT_BUS_NAME"}
    with pytest.raises(KeyError):
        WorkerInput.from_environment(env=env, table=table)


def test_the_worker_is_built_from_its_input(table):
    inputs = WorkerInput.from_environment(env=ENVIRONMENT, table=table)
    published: list = []

    def publisher(entries):
        published.append(entries)

    worker = Worker.from_input(inputs, publisher=publisher)

    assert (worker.table, worker.pk, worker.connector_config) == (table, PK, CONFIG)
    assert worker.platform is inputs.platform
    assert worker.deployment == "mlake-test" and worker.function_name == "fn"
    assert worker.hooks.env == inputs.hooks_env
    # An injected collaborator replaces the bus publisher, as in every other test.
    assert worker.publisher is publisher
    assert Worker.from_input(inputs).publisher is not None


def test_the_input_variables_are_the_templates_declared_environment():
    template = yaml.safe_load(
        (__import__("pathlib").Path(__file__).resolve().parents[1] / "template.yaml").read_text()
    )
    declared = set(template["environment"]["required"]) | set(template["environment"]["optional"])
    assert set(ENVIRONMENT) - {"AWS_LAMBDA_FUNCTION_NAME", "CONNECTORS_TABLE"} <= declared
