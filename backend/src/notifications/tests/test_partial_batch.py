"""SQS partial-batch contract for the notification consumers.

The Durable Event Handoff puts every consumer behind an SQS queue with
``ReportBatchItemFailures``. (The router Lambda no longer exists: bridges deliver
in process, so the bridge is the consumer whose contract is pinned here.) That only helps if the handlers honour the contract:

* a **transient** failure on one record reports exactly that record in
  ``batchItemFailures`` (so the other nine are not redelivered);
* a **poison** record (unparseable, no envelope id, invalid request) is refused
  and counted, and is NOT reported for retry (it can never succeed);
* on a **direct** (non-SQS) invocation a transient failure re-raises, because
  failing the invocation is the only way to get a retry there.

These are pinned here against the real handlers with the bus mocked.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from conftest import capture_deliveries
from notifications import entity_views_bridge_handler as bridge
from utils import dynamodb as _ddb  # noqa: F401  (pin config -> notifications/config)


def _sqs_batch(*envelopes: dict) -> dict:
    return {
        "Records": [
            {"messageId": f"m{i}", "body": json.dumps(env)} for i, env in enumerate(envelopes, 1)
        ]
    }


def _env(detail: dict, *, event_id: str = "evt-1") -> dict:
    return {
        "id": event_id,
        "time": "2026-01-01T00:00:00Z",
        "detail-type": "EntityViewPublished",
        "detail": detail,
    }


GOOD = {
    "tenant_id": "tenant-a",
    "entity_type_id": "person",
    "version": 3,
    "superseded_version": 2,
    "superseded_author": "user-author",
    "performed_by": "user-admin",
}


class TestBridgePartialBatch:
    def test_one_transient_failure_retries_only_that_record(self):
        # The second recipient's delivery throttles; records 1 and 3 succeed.
        with capture_deliveries(fail_on_call=2, fail_with=RuntimeError("throttled")):
            result = bridge.handler(
                _sqs_batch(
                    _env(GOOD, event_id="a"), _env(GOOD, event_id="b"), _env(GOOD, event_id="c")
                ),
                MagicMock(),
            )

        assert result["processed"] == 2
        assert result["batchItemFailures"] == [{"itemIdentifier": "m2"}]

    def test_poison_record_is_refused_not_retried(self):
        with capture_deliveries():
            no_id = {k: v for k, v in _env(GOOD).items() if k != "id"}
            result = bridge.handler(
                {
                    "Records": [
                        {"messageId": "m1", "body": "not json at all"},
                        {"messageId": "m2", "body": json.dumps(no_id)},
                        {"messageId": "m3", "body": json.dumps(_env(GOOD))},
                    ]
                },
                MagicMock(),
            )
        assert result["refused"] == 2
        assert result["processed"] == 1
        assert result["batchItemFailures"] == []  # poison is never retried

    def test_direct_invocation_transient_failure_raises(self):
        with capture_deliveries(fail_on_call=1, fail_with=RuntimeError("throttled")):
            with pytest.raises(RuntimeError):
                bridge.handler(_env(GOOD), MagicMock())
