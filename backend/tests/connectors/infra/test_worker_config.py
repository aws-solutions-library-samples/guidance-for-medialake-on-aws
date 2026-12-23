"""A connector's settings reach its running worker as CONNECTOR_CONFIG."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from connectors.domain.declaration import ConfigInvalid
from connectors.domain.worker_settings import (
    MAX_ENVIRONMENT_BYTES,
    MAX_SETTINGS_BYTES,
    check_deliverable,
    check_environment,
    config_of,
    encode_settings,
    environment_bytes,
    environment_with_settings,
)
from connectors.infra.worker_config import push_worker_config, set_worker_max_concurrency
from shared_utilities.sdk_retry import sdk_retry_env

#: The SDK retry policy every push applies to a function reporting no Timeout.
_RETRY = sdk_retry_env(None)

ITEM = {
    "connector_id": "c-1",
    "lambda_function_name": "ml-dev-connector-c1-ingest",
    "event_source_mapping_uuid": "esm-1",
}


def _client(variables: dict | None = None) -> MagicMock:
    client = MagicMock()
    client.get_function_configuration.return_value = {
        "Environment": {"Variables": dict(variables or {})}
    }
    return client


class TestEncoding:
    def test_compact_sorted_json_with_dynamodb_numbers_as_json_numbers(self):
        encoded = encode_settings({"b": Decimal("2"), "a": Decimal("0.5"), "c": [Decimal("1")]})
        assert encoded == '{"a":0.5,"b":2,"c":[1]}'

    def test_the_environment_holds_one_copy_of_the_settings(self):
        env = environment_with_settings(
            {"CONNECTOR_ID": "c-1", "PREFIX_FILTER": "{}", "DEDUP_CONFIG": "{}"},
            {"dedupStrategy": "prevent"},
        )
        assert env == {"CONNECTOR_ID": "c-1", "CONNECTOR_CONFIG": '{"dedupStrategy":"prevent"}'}

    def test_settings_too_large_for_a_worker_are_refused(self):
        check_deliverable({"x": "y" * (MAX_SETTINGS_BYTES - 20)})
        with pytest.raises(ConfigInvalid, match="at most"):
            check_deliverable({"x": "y" * MAX_SETTINGS_BYTES})

    def test_an_environment_weighs_its_variables_object_as_compact_json(self):
        # Lambda's measure: {"AB":"cd","É":"é"} — quotes, colon, comma and braces count,
        # and non-ASCII is raw UTF-8 (2 bytes for É), not a \u escape.
        assert environment_bytes({"AB": "cd", "É": "é"}) == len('{"AB":"cd","":""}') + 4
        # A quote inside a value costs its escape too.
        assert environment_bytes({"A": '{"k":1}'}) == len('{"A":"{\\"k\\":1}"}')

    def test_the_whole_environment_is_held_to_lambdas_cap(self):
        """Settings under their own cap can still overflow beside long platform variables."""
        overhead = len('{"A":""}')
        at_cap = {"A": "x" * (MAX_ENVIRONMENT_BYTES - overhead)}
        check_environment(at_cap)
        with pytest.raises(ConfigInvalid):
            check_environment({"A": "x" * (MAX_ENVIRONMENT_BYTES - overhead + 1)})
        settings = encode_settings({"note": "y" * (MAX_SETTINGS_BYTES - 20)})
        too_big = {"PLATFORM_URL": "z" * 1200, "CONNECTOR_CONFIG": settings}
        weight = len(json.dumps(settings)) - 2  # escapes included, the string's quotes not
        with pytest.raises(ConfigInvalid, match=f"{weight} of them settings") as refused:
            check_environment(too_big)
        assert str(MAX_ENVIRONMENT_BYTES) in str(refused.value.errors[0]["message"])

    def test_settings_are_weighed_as_they_sit_in_the_environment(self):
        """Every quote in the settings is escaped inside the environment, so it counts twice."""
        quotes = {f"k{i:03}": "" for i in range(250)}  # 250 keys, 4 quotes each
        encoded = len(encode_settings(quotes).encode("utf-8"))
        assert encoded < MAX_SETTINGS_BYTES
        with pytest.raises(ConfigInvalid, match="at most"):
            check_deliverable(quotes)

    def test_a_record_without_settings_has_none(self):
        assert config_of({"config": {"a": 1}}) == {"a": 1}
        assert config_of({}) == {}
        assert config_of({"config": "not a map"}) == {}
        assert config_of(None) == {}


class TestPush:
    def test_the_worker_gets_its_settings_and_keeps_everything_else(self):
        client = _client(
            {"CONNECTOR_ID": "c-1", "PREFIX_FILTER": "{}", "DEPLOYED_VERSION": "s3#3.4.0"}
        )

        assert push_worker_config(
            ITEM, {"dedupStrategy": "prevent"}, lambda_client_resolver=lambda _item: client
        )

        kwargs = client.update_function_configuration.call_args.kwargs
        assert kwargs["FunctionName"] == "ml-dev-connector-c1-ingest"
        env = kwargs["Environment"]["Variables"]
        assert json.loads(env["CONNECTOR_CONFIG"]) == {"dedupStrategy": "prevent"}
        assert env["DEPLOYED_VERSION"] == "s3#3.4.0"
        assert "PREFIX_FILTER" not in env
        # An in-progress update is waited out before and after the change.
        assert client.get_waiter.return_value.wait.call_count == 2

    def test_a_connector_without_a_worker_has_nothing_to_push(self):
        client = _client()
        assert not push_worker_config(
            {"connector_id": "c-1"}, {}, lambda_client_resolver=lambda _item: client
        )
        client.update_function_configuration.assert_not_called()

    def test_a_failed_push_raises_so_nothing_claims_it_applied(self):
        client = _client()
        client.update_function_configuration.side_effect = RuntimeError("ResourceConflict")
        with pytest.raises(RuntimeError):
            push_worker_config(ITEM, {}, lambda_client_resolver=lambda _item: client)

    def test_an_environment_lambda_would_refuse_is_never_written(self):
        client = _client({"PLATFORM_URL": "z" * 1200})
        # ConfigInvalid, as the Lambda imports it (``domain.…``); matched as its base
        # because this suite imports the same module under ``connectors.domain.…``.
        with pytest.raises(ValueError, match="environment would be"):
            push_worker_config(
                ITEM,
                {"note": "y" * (MAX_SETTINGS_BYTES - 20)},
                lambda_client_resolver=lambda _item: client,
            )
        client.update_function_configuration.assert_not_called()

    def test_the_push_goes_wherever_the_worker_runs(self):
        """The resolver is the event-source toggle's, which assumes into a satellite."""
        seen: list[dict] = []
        client = _client()
        push_worker_config(
            {**ITEM, "deployment_account_id": "210987654321"},
            {},
            lambda_client_resolver=lambda item: seen.append(item) or client,
        )
        assert seen[0]["deployment_account_id"] == "210987654321"

    def test_brings_an_older_worker_onto_the_sdk_retry_policy(self):
        """A Worker created before the policy gains it on its next config push."""
        client = _client({"PREFIX_FILTER": "{}"})
        client.get_function_configuration.return_value["Timeout"] = 300

        push_worker_config(
            ITEM, {"dedupStrategy": "prevent"}, lambda_client_resolver=lambda _item: client
        )

        env = client.update_function_configuration.call_args.kwargs["Environment"]["Variables"]
        assert (env["AWS_RETRY_MODE"], env["AWS_MAX_ATTEMPTS"]) == ("standard", "8")


class TestConcurrency:
    def test_a_cap_and_its_removal(self):
        client = MagicMock()
        resolver = lambda _item: client  # noqa: E731

        set_worker_max_concurrency(ITEM, 8, lambda_client_resolver=resolver)
        set_worker_max_concurrency(ITEM, None, lambda_client_resolver=resolver)

        calls = [c.kwargs for c in client.update_event_source_mapping.call_args_list]
        assert calls == [
            {"UUID": "esm-1", "ScalingConfig": {"MaximumConcurrency": 8}},
            # An empty ScalingConfig removes the cap.
            {"UUID": "esm-1", "ScalingConfig": {}},
        ]

    def test_a_scheduled_worker_has_no_event_source(self):
        client = MagicMock()
        assert not set_worker_max_concurrency(
            {"connector_id": "c-1"}, 8, lambda_client_resolver=lambda _item: client
        )
        client.update_event_source_mapping.assert_not_called()


class TestHooksVariables:
    """Webhook mode merges its three variables into the worker's environment and takes
    them out again, keeping every other variable, ``CONNECTOR_CONFIG`` included
    (step 5)."""

    CURRENT = {"CONNECTOR_ID": "c-1", "CONNECTOR_CONFIG": '{"a":1}', "OTHER": "x"}
    # Every push also applies the SDK retry policy (no Timeout reported: in-request).

    def test_set_variables_keeps_everything_else(self):
        client = _client(self.CURRENT)
        assert push_worker_config(
            ITEM,
            None,
            lambda_client_resolver=lambda item: client,
            set_variables={"HOOKS_QUEUE_URL": "https://q"},
            pre_wait={"Delay": 2, "MaxAttempts": 5},
        )
        written = client.update_function_configuration.call_args.kwargs["Environment"]
        assert written == {"Variables": {**self.CURRENT, "HOOKS_QUEUE_URL": "https://q", **_RETRY}}
        first_wait = client.get_waiter.return_value.wait.call_args_list[0]
        assert first_wait.kwargs["WaiterConfig"] == {"Delay": 2, "MaxAttempts": 5}

    def test_remove_variables_removes_only_those(self):
        client = _client({**self.CURRENT, "HOOKS_QUEUE_URL": "https://q"})
        push_worker_config(
            ITEM,
            None,
            lambda_client_resolver=lambda item: client,
            remove_variables=("HOOKS_QUEUE_URL", "WEBHOOK_ENDPOINT_URL"),
        )
        written = client.update_function_configuration.call_args.kwargs["Environment"]
        assert written == {"Variables": {**self.CURRENT, **_RETRY}}

    def test_the_read_back_is_the_live_environment(self):
        from connectors.infra.worker_config import worker_variables

        client = _client(self.CURRENT)
        assert worker_variables(ITEM, lambda_client_resolver=lambda item: client) == self.CURRENT


def test_a_settings_push_keeps_the_landing_bucket_and_the_queue_url():
    """A copying type's worker reads where to write from its environment; a settings push
    merges into what Lambda reports and never rebuilds it."""
    target = {
        "LANDING_BUCKET": "ml-dev-connector-c1-x1234567",
        "COPY_QUEUE_URL": "https://sqs.example/copy",
    }
    client = _client({"CONNECTOR_ID": "c-1", "CONNECTOR_CONFIG": "{}", **target})
    push_worker_config(
        ITEM, {"pollIntervalMinutes": 5}, lambda_client_resolver=lambda _item: client
    )
    written = client.update_function_configuration.call_args.kwargs["Environment"]["Variables"]
    assert {k: written[k] for k in target} == target
    assert written["CONNECTOR_CONFIG"] == '{"pollIntervalMinutes":5}'


LANDING_ITEM = {
    **ITEM,
    "lambda_function_name": "ml-dev-connector-c1-poll",
    "worker_function_names": "ml-dev-connector-c1-fn-copy,ml-dev-connector-c1-fn-report",
}


def _written(client: MagicMock) -> dict[str, dict]:
    return {
        call.kwargs["FunctionName"]: call.kwargs["Environment"]["Variables"]
        for call in client.update_function_configuration.call_args_list
    }


def test_a_settings_push_reaches_the_copy_and_report_functions_too():
    """Seen on a real Azure connector: the client id typed after the customer's deployment
    reached the control function only, and no copy could sign in."""
    client = _client({"CONNECTOR_ID": "c-1", "CONNECTOR_CONFIG": "{}", "LANDING_BUCKET": "b"})
    push_worker_config(
        LANDING_ITEM, {"clientId": "abc"}, lambda_client_resolver=lambda _item: client
    )
    written = _written(client)
    assert list(written) == [
        "ml-dev-connector-c1-poll",
        "ml-dev-connector-c1-fn-copy",
        "ml-dev-connector-c1-fn-report",
    ]
    for variables in written.values():
        assert variables["CONNECTOR_CONFIG"] == '{"clientId":"abc"}'
        assert variables["LANDING_BUCKET"] == "b"


def test_a_variables_only_push_goes_to_the_control_function_alone():
    # The hooks variables are the control function's; the other functions never read them.
    client = _client({"CONNECTOR_ID": "c-1"})
    push_worker_config(
        LANDING_ITEM,
        None,
        lambda_client_resolver=lambda _item: client,
        set_variables={"HOOKS_QUEUE_URL": "https://sqs.example/hooks"},
        remove_variables=("OLD",),
    )
    assert list(_written(client)) == ["ml-dev-connector-c1-poll"]


def test_a_settings_push_that_fails_on_a_later_function_raises():
    client = _client({"CONNECTOR_ID": "c-1"})
    client.update_function_configuration.side_effect = [None, RuntimeError("ResourceConflict")]
    with pytest.raises(RuntimeError):
        push_worker_config(
            LANDING_ITEM, {"clientId": "abc"}, lambda_client_resolver=lambda _item: client
        )


def test_a_variables_only_push_keeps_the_landing_bucket_too():
    target = {"LANDING_BUCKET": "ml-dev-connector-c1-x1234567"}
    client = _client({"CONNECTOR_ID": "c-1", **target})
    push_worker_config(
        ITEM, None, lambda_client_resolver=lambda _item: client, set_variables={"X": "1"}
    )
    written = client.update_function_configuration.call_args.kwargs["Environment"]["Variables"]
    assert {k: written[k] for k in target} == target and written["X"] == "1"
