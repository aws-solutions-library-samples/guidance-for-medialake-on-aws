"""The bulk-placement fan-out sends one tenant-stamped message per chunk of items."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from infra import tier_bulk_queue


@pytest.fixture
def sqs(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()
    monkeypatch.setattr(tier_bulk_queue, "_client", lambda: client)
    monkeypatch.setenv("TIER_BULK_QUEUE_URL", "https://sqs/tier-bulk")
    return client


def test_each_chunk_is_one_message_stamped_with_the_tenant(sqs: MagicMock) -> None:
    sent = tier_bulk_queue.fan_out("t-1", "bulk-1", 1, user_id="u-1")

    assert sent == 1
    kwargs = sqs.send_message.call_args.kwargs
    assert kwargs["QueueUrl"] == "https://sqs/tier-bulk"
    assert json.loads(kwargs["MessageBody"]) == {
        "tenant_id": "t-1",
        "bulk_id": "bulk-1",
        "indexes": [0],
        "user_id": "u-1",
    }
    assert kwargs["MessageAttributes"]["tenant_id"]["StringValue"] == "t-1"


def test_an_unconfigured_queue_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TIER_BULK_QUEUE_URL", raising=False)
    with pytest.raises(RuntimeError, match="TIER_BULK_QUEUE_URL"):
        tier_bulk_queue.fan_out("t-1", "bulk-1", 1, user_id="u-1")
