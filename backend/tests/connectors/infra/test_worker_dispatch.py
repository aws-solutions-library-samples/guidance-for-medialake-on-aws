"""Dispatching an action to a connector's worker (connectors.infra.worker_dispatch)."""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from connectors.infra import worker_dispatch
from connectors.infra.worker_dispatch import WorkerCallFailed, invoke_worker, parse_envelope

ARN = "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-c1-poll"
ITEM = {"connector_id": "c1", "lambda_function_name": "ml-dev-connector-c1-poll"}


@pytest.fixture(autouse=True)
def _primary(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCOUNT_ID", "123456789012")


def _client(payload=None, **response):
    client = MagicMock()
    body = payload if isinstance(payload, (bytes, type(None))) else json.dumps(payload).encode()
    client.invoke.return_value = {"StatusCode": 200, "Payload": io.BytesIO(body or b""), **response}
    return client


def _failure(call) -> WorkerCallFailed:
    with pytest.raises(WorkerCallFailed) as caught:
        call()
    return caught.value


class TestSynchronous:
    def test_the_result_of_an_ok_envelope(self) -> None:
        client = _client({"ok": True, "result": {"items": []}})

        result = invoke_worker(ITEM, "list_available_sources", {"limit": 5}, lambda_client=client)

        assert result == {"items": []}
        kwargs = client.invoke.call_args.kwargs
        assert kwargs["FunctionName"] == "ml-dev-connector-c1-poll"
        assert kwargs["InvocationType"] == "RequestResponse"
        assert json.loads(kwargs["Payload"]) == {"action": "list_available_sources", "limit": 5}

    def test_the_payload_cannot_rename_the_action(self) -> None:
        client = _client({"ok": True, "result": {}})
        invoke_worker(ITEM, "read_range", {"action": "tick"}, lambda_client=client)
        assert json.loads(client.invoke.call_args.kwargs["Payload"])["action"] == "read_range"

    def test_a_refusal_passes_its_status_and_code_through(self) -> None:
        client = _client(
            {
                "ok": False,
                "error": {"status": 409, "code": "WAITING_FOR_TAMS_MEDIA", "message": "m"},
            }
        )
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code, failure.message) == (
            409,
            "WAITING_FOR_TAMS_MEDIA",
            "m",
        )

    def test_a_function_error_is_a_502(self) -> None:
        client = _client({"errorMessage": "boom"}, FunctionError="Unhandled")
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (502, "WORKER_FAILED")
        assert "boom" not in failure.message

    @pytest.mark.parametrize(
        "payload",
        [
            b"not json",
            b"",
            {"result": {}},
            {"ok": "yes"},
            {"ok": False, "error": {"status": 200, "code": "X"}},
            {"ok": False, "error": {"status": 404}},
            {"ok": False, "error": "nope"},
        ],
    )
    def test_an_answer_that_is_not_an_envelope_is_a_502(self, payload) -> None:
        client = _client(payload)
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (502, "WORKER_RESPONSE_INVALID")

    def test_throttling_is_a_429(self) -> None:
        client = MagicMock()
        client.invoke.side_effect = ClientError(
            {"Error": {"Code": "TooManyRequestsException", "Message": "slow"}}, "Invoke"
        )
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (429, "WORKER_THROTTLED")

    def test_a_missing_function_is_not_provisioned(self) -> None:
        client = MagicMock()
        client.invoke.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "Invoke"
        )
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (409, "CONNECTOR_NOT_PROVISIONED")

    def test_another_client_error_is_a_502(self) -> None:
        client = MagicMock()
        client.invoke.side_effect = ClientError(
            {"Error": {"Code": "ServiceException", "Message": "x"}}, "Invoke"
        )
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (502, "WORKER_UNAVAILABLE")

    def test_a_slow_worker_is_a_504(self) -> None:
        client = MagicMock()
        client.invoke.side_effect = ReadTimeoutError(endpoint_url="https://lambda")
        failure = _failure(lambda: invoke_worker(ITEM, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (504, "WORKER_TIMEOUT")


class TestAsynchronous:
    def test_an_event_returns_once_accepted(self) -> None:
        client = MagicMock()
        client.invoke.return_value = {"StatusCode": 202}

        assert (
            invoke_worker(
                ITEM, "observe", {"sourceRef": "s"}, asynchronous=True, lambda_client=client
            )
            is None
        )
        kwargs = client.invoke.call_args.kwargs
        assert kwargs["InvocationType"] == "Event"
        assert json.loads(kwargs["Payload"]) == {"action": "observe", "sourceRef": "s"}

    def test_an_event_lambda_did_not_accept_is_a_502(self) -> None:
        client = MagicMock()
        client.invoke.return_value = {"StatusCode": 500}
        failure = _failure(
            lambda: invoke_worker(ITEM, "observe", {}, asynchronous=True, lambda_client=client)
        )
        assert failure.status == 502


class TestWhereTheWorkerRuns:
    def test_the_recorded_arn_is_preferred(self) -> None:
        assert worker_dispatch.worker_function({**ITEM, "lambda_function_arn": ARN}) == ARN

    def test_a_connector_without_a_worker_is_not_provisioned(self) -> None:
        failure = _failure(lambda: worker_dispatch.worker_function({"connector_id": "c1"}))
        assert (failure.status, failure.code) == (409, "CONNECTOR_NOT_PROVISIONED")

    @pytest.mark.parametrize(
        "item",
        [
            {**ITEM, "lambda_function_arn": ARN.replace("us-east-1", "eu-west-1")},
            {**ITEM, "lambda_function_arn": ARN.replace("123456789012", "210987654321")},
            {**ITEM, "deployment_region": "eu-west-1"},
            {**ITEM, "deployment_account_id": "210987654321"},
        ],
    )
    def test_a_worker_outside_this_deployment_is_refused(self, item) -> None:
        client = MagicMock()
        failure = _failure(lambda: invoke_worker(item, "read_range", {}, lambda_client=client))
        assert (failure.status, failure.code) == (409, "WORKER_UNREACHABLE")
        client.invoke.assert_not_called()


def test_parse_envelope_defaults_a_missing_message_to_the_code() -> None:
    failure = _failure(
        lambda: parse_envelope(json.dumps({"ok": False, "error": {"status": 404, "code": "X"}}))
    )
    assert failure.message == "X"
