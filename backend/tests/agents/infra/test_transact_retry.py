"""A run write that loses a race on one of its rows is written again, not refused.

Seen live: a new Claude chat sends its first calls together, both refresh the chat's
external run, and DynamoDB cancels one transaction with TransactionConflict. The
interceptor then refused that call as POLICY_DENIED.
"""

from __future__ import annotations

import infra.fabric_repositories as fr
import pytest
from botocore.exceptions import ClientError


def _cancelled(*codes: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
            "CancellationReasons": [{"Code": c} for c in codes],
        },
        "TransactWriteItems",
    )


class _Client:
    def __init__(self, failures: list[ClientError]) -> None:
        self.failures = list(failures)
        self.calls = 0

    def transact_write_items(self, TransactItems):  # noqa: N803 - boto3's name
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return {}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import time

    monkeypatch.setattr(time, "sleep", lambda _s: None)


def test_a_lost_race_is_written_again():
    client = _Client([_cancelled("None", "TransactionConflict")])
    fr._transact_write(client, [{"Put": {}}])
    assert client.calls == 2


def test_a_failed_condition_is_raised_at_once():
    client = _Client([_cancelled("ConditionalCheckFailed", "None")])
    with pytest.raises(ClientError):
        fr._transact_write(client, [{"Put": {}}])
    assert client.calls == 1


def test_it_gives_up_after_a_few_attempts():
    client = _Client([_cancelled("TransactionConflict")] * 10)
    with pytest.raises(ClientError):
        fr._transact_write(client, [{"Put": {}}])
    assert client.calls == fr._TRANSACT_ATTEMPTS


def test_another_error_is_raised_at_once():
    error = ClientError({"Error": {"Code": "ValidationException"}}, "TransactWriteItems")
    client = _Client([error])
    with pytest.raises(ClientError):
        fr._transact_write(client, [{"Put": {}}])
    assert client.calls == 1
