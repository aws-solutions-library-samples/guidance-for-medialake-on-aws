"""A write that reaches a missing tenant ``entities`` index is parked, not failed.

``action.auto_create_index`` refuses a write to a missing family index with
``index_not_found``, so a tenant whose index is still provisioning would otherwise
dead-letter every write within minutes of creation. Pinned here: the first such failure
sends the message to the parked queue and succeeds the record; a parked message that fails
again is raised so the parked queue's own redrive counts it; any other failure is raised.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from infra import parked_writes
from workers.index_entities import handler as indexer

from shared_utilities import parked_writes as shared

PARKED_QUEUE = "https://sqs.us-east-1.amazonaws.com/1/m2-dev-entities-index-parked"


class NotFound(Exception):
    def __init__(self) -> None:
        super().__init__("index_not_found_exception: no such index [entities_default_write]")
        self.status_code = 404


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_message(self, *, QueueUrl: str, MessageBody: str) -> dict:  # noqa: N803
        self.sent.append({"url": QueueUrl, "body": json.loads(MessageBody)})
        return {"MessageId": "m"}


@pytest.fixture
def sqs(monkeypatch) -> FakeSqs:
    fake = FakeSqs()
    monkeypatch.setenv(parked_writes.PARKED_QUEUE_ENV, PARKED_QUEUE)
    monkeypatch.setattr(parked_writes, "_client", lambda: fake)
    return fake


def _record(body: dict) -> Any:
    class Record:
        pass

    record = Record()
    record.body = json.dumps(body)
    return record


ENVELOPE = {
    "id": "e1",
    "detail-type": "EntityUpdated",
    "detail": {"tenant_id": "default", "entity_id": "e1"},
}


def test_a_missing_index_parks_the_message_and_succeeds_the_record(sqs, monkeypatch):
    def fail(*_a, **_k):
        raise NotFound()

    monkeypatch.setattr(indexer.logic, "process_event", fail)
    indexer.record_handler(_record(ENVELOPE))
    assert len(sqs.sent) == 1
    sent = sqs.sent[0]
    assert sent["url"] == PARKED_QUEUE
    body, envelope = shared.unwrap(sent["body"])
    assert body == ENVELOPE
    assert envelope is not None and envelope.tenant == "default"


def test_a_parked_message_is_unwrapped_and_processed(sqs, monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(indexer.logic, "process_event", lambda *a: seen.append(a))
    parked = json.loads(
        shared.parked_body(ENVELOPE, tenant="default", family="entities", error=NotFound())
    )
    indexer.record_handler(_record(parked))
    assert seen == [("e1", "default", "EntityUpdated", ENVELOPE["detail"])]
    assert not sqs.sent


def test_a_parked_message_that_fails_again_is_raised_not_re_sent(sqs, monkeypatch):
    """The parked queue's visibility timeout and redrive do the retrying and the counting."""

    def fail(*_a, **_k):
        raise NotFound()

    monkeypatch.setattr(indexer.logic, "process_event", fail)
    parked = json.loads(
        shared.parked_body(ENVELOPE, tenant="default", family="entities", error=NotFound())
    )
    with pytest.raises(NotFound):
        indexer.record_handler(_record(parked))
    assert not sqs.sent


def test_any_other_failure_is_raised_unchanged(sqs, monkeypatch):
    def fail(*_a, **_k):
        raise RuntimeError("mapper_parsing_exception")

    monkeypatch.setattr(indexer.logic, "process_event", fail)
    with pytest.raises(RuntimeError, match="mapper_parsing"):
        indexer.record_handler(_record(ENVELOPE))
    assert not sqs.sent
