"""Tests for replay and discard against a real store and a real queue (moto).

The step ordering is the whole design, and it is only observable end to end:

1. claim before sending, so two actors cannot both deliver the payload;
2. release the claim if the send fails, so the item stays actionable;
3. resolve after a successful send, so it leaves the pending inbox.

A mocked repository would let all three be wrong while every assertion passed —
the conditional write that makes step 1 safe only exists inside DynamoDB.
"""

from __future__ import annotations

import json

import boto3
import pytest
from infra.dlq_events_repository import DlqEventsRepository
from moto import mock_aws
from services import dlq_inbox

from shared_utilities.dlq_events import build_dlq_event_item, event_id

TABLE_NAME = "ml2-dev-platform-dlq-events"
MAIN_QUEUE = "ml2-dev-entities-index"
REGION = "us-east-1"
ACTOR = "u-operator"


def _create_table(resource) -> None:
    resource.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": name, "AttributeType": "S"}
            for name in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": index,
                "KeySchema": [
                    {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
            for index in ("GSI1", "GSI2", "GSI3")
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def world(monkeypatch):
    """A store with one pending item and the queue it can be replayed into."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name=REGION)
        _create_table(dynamodb)

        sqs = boto3.client("sqs", region_name=REGION)
        queue_url = sqs.create_queue(QueueName=MAIN_QUEUE)["QueueUrl"]

        monkeypatch.setattr(dlq_inbox, "_sqs_client", sqs)
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)

        repository = DlqEventsRepository(TABLE_NAME, dynamodb_resource=dynamodb)

        def store(**overrides):
            kwargs = {
                "tenant_id": "t-123",
                "domain": "entities",
                "dedupe_key": "s3://bucket/a.mp4",
                "failure_class": "processing",
                "error_code": "ASSET_NOT_FOUND",
                "retryability": "terminal",
                "severity": "HIGH",
                "queue_name": f"{MAIN_QUEUE}-dlq",
                "replay_target_url": queue_url,
                "original_message": '{"detail":{"assetId":"a-1"}}',
            }
            extra = {
                key: overrides.pop(key)
                for key in ("dlq_kind", "payload_truncated", "message_group_id")
                if key in overrides
            }
            kwargs.update(overrides)
            item = build_dlq_event_item(**kwargs)
            item.update(extra)
            repository.upsert(item)
            return repository.get(item["PK"], item["SK"])

        yield {
            "repository": repository,
            "sqs": sqs,
            "queue_url": queue_url,
            "store": store,
        }


def _received(world) -> list[dict]:
    response = world["sqs"].receive_message(
        QueueUrl=world["queue_url"],
        MaxNumberOfMessages=10,
        MessageAttributeNames=["All"],
    )
    return response.get("Messages", [])


class TestReplay:
    def test_the_payload_reaches_the_source_queue(self, world):
        outcome = dlq_inbox.replay_item(world["repository"], world["store"](), actor=ACTOR)
        assert outcome.outcome == "replayed"

        messages = _received(world)
        assert len(messages) == 1
        assert json.loads(messages[0]["Body"])["detail"]["assetId"] == "a-1"

    def test_the_target_comes_from_the_item_not_from_domain_knowledge(self, world):
        """The reason there is no per-domain replay code anywhere in the platform:
        the item records where it came from, so it knows its own way home."""
        other = world["sqs"].create_queue(QueueName="ml2-dev-assets-index")["QueueUrl"]
        item = world["store"](dedupe_key="s3://bucket/b.mp4", replay_target_url=other)

        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        assert _received(world) == []
        assert len(world["sqs"].receive_message(QueueUrl=other).get("Messages", [])) == 1

    def test_the_tenant_is_re_stamped_on_the_replayed_message(self, world):
        """Every queued message carries its tenant on the envelope. A replay that
        dropped it would be unattributable if it failed again, and would land in the
        platform partition where its owner cannot see it."""
        dlq_inbox.replay_item(world["repository"], world["store"](), actor=ACTOR)
        attributes = _received(world)[0]["MessageAttributes"]
        assert attributes["tenant_id"]["StringValue"] == "t-123"

    def test_an_untenanted_message_is_stamped_platform_explicitly(self, world):
        """Rather than omitted — an absent attribute is indistinguishable from a
        producer that forgot, which is the gap the convention exists to close."""
        item = world["store"](tenant_id=None)
        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        attributes = _received(world)[0]["MessageAttributes"]
        assert attributes["tenant_id"]["StringValue"] == "PLATFORM"

    def test_the_replay_is_marked_so_a_consumer_can_recognise_it(self, world):
        """Useful when a replay storm needs distinguishing from organic traffic."""
        outcome = dlq_inbox.replay_item(world["repository"], world["store"](), actor=ACTOR)
        attributes = _received(world)[0]["MessageAttributes"]
        assert attributes["replay_source"]["StringValue"] == "replay"
        assert attributes["replay_id"]["StringValue"] == outcome.replay_id

    def test_a_successful_replay_resolves_the_item(self, world):
        item = world["store"]()
        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        assert world["repository"].get(item["PK"], item["SK"])["status"] == "resolved"

    def test_a_resolved_item_leaves_the_pending_inbox(self, world):
        """Storing the status is not enough — it has to move in the index the inbox
        actually queries."""
        dlq_inbox.replay_item(world["repository"], world["store"](), actor=ACTOR)
        pending, _ = world["repository"].list_by_status(tenant_id="t-123")
        assert pending == []

    def test_the_actor_is_recorded(self, world):
        item = world["store"]()
        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        assert world["repository"].get(item["PK"], item["SK"])["resolved_by"] == ACTOR


class TestReplayToAFifoQueue:
    """SQS refuses a FIFO send without a group id, so the replay must carry one."""

    @staticmethod
    def _fifo(world) -> str:
        return world["sqs"].create_queue(
            QueueName="ml2-dev-graph-sync.fifo",
            Attributes={"FifoQueue": "true"},
        )["QueueUrl"]

    @staticmethod
    def _receive(world, url: str) -> list[dict]:
        return (
            world["sqs"]
            .receive_message(
                QueueUrl=url, MaxNumberOfMessages=10, MessageSystemAttributeNames=["All"]
            )
            .get("Messages", [])
        )

    def test_the_replay_rejoins_its_original_message_group(self, world):
        url = self._fifo(world)
        item = world["store"](replay_target_url=url, message_group_id="t-123:asset_id:a-1")

        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        assert outcome.outcome == "replayed"
        (message,) = self._receive(world, url)
        assert message["Attributes"]["MessageGroupId"] == "t-123:asset_id:a-1"
        assert message["Attributes"]["MessageDeduplicationId"] == outcome.replay_id

    def test_a_record_without_a_stored_group_still_replays(self, world):
        url = self._fifo(world)
        item = world["store"](replay_target_url=url)

        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        assert outcome.outcome == "replayed"
        (message,) = self._receive(world, url)
        assert message["Attributes"]["MessageGroupId"] == f"replay:{outcome.replay_id}"

    def test_a_second_replay_is_not_dropped_as_a_duplicate(self, world):
        """Each replay has its own dedup id, so SQS keeps both."""
        url = self._fifo(world)
        first = world["store"](replay_target_url=url, message_group_id="g")
        dlq_inbox.replay_item(world["repository"], first, actor=ACTOR)
        second = world["store"](
            dedupe_key="s3://bucket/b.mp4", replay_target_url=url, message_group_id="g"
        )
        dlq_inbox.replay_item(world["repository"], second, actor=ACTOR)
        assert len(self._receive(world, url)) == 2

    def test_a_standard_queue_gets_no_fifo_parameters(self):
        assert dlq_inbox._fifo_parameters("https://q/ml2-dev-x", group_id="g", replay_id="r") == {}


class TestReplayRefusals:
    def test_an_ineligible_item_is_skipped_without_sending(self, world):
        """Skipped, not raised: a bulk action needs this as a per-item result."""
        item = world["store"]()
        item["payload_truncated"] = True

        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        assert outcome.outcome == "skipped"
        assert "truncated" in outcome.reason
        assert _received(world) == []

    def test_an_ineligible_item_is_not_transitioned(self, world):
        """A refused action must leave no trace, or the item drifts state every time
        somebody looks at it."""
        item = world["store"]()
        item["dlq_kind"] = "lambda-failure"
        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        assert world["repository"].get(item["PK"], item["SK"])["status"] == "pending"

    def test_a_second_actor_loses_the_race_cleanly(self, world):
        """The claim-before-send ordering. Both attempts see a pending item, exactly
        one claim succeeds, and the payload is delivered once."""
        item = world["store"]()

        first = dlq_inbox.replay_item(world["repository"], item, actor="u-1")
        second = dlq_inbox.replay_item(world["repository"], item, actor="u-2")

        assert first.outcome == "replayed"
        assert second.outcome == "skipped"
        assert len(_received(world)) == 1


class TestReplayFailure:
    def test_a_send_failure_releases_the_claim(self, world, monkeypatch):
        """Otherwise the item is stranded in ``replaying``, where no operator action
        can reach it — a permanent loss dressed up as a transient one."""
        item = world["store"]()

        class Exploding:
            def send_message(self, **kwargs):
                raise RuntimeError("queue is gone")

        monkeypatch.setattr(dlq_inbox, "_sqs_client", Exploding())
        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        assert outcome.outcome == "failed"
        assert world["repository"].get(item["PK"], item["SK"])["status"] == "pending"

    def test_a_released_item_stays_in_the_pending_inbox(self, world, monkeypatch):
        item = world["store"]()

        class Exploding:
            def send_message(self, **kwargs):
                raise RuntimeError("queue is gone")

        monkeypatch.setattr(dlq_inbox, "_sqs_client", Exploding())
        dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        pending, _ = world["repository"].list_by_status(tenant_id="t-123")
        assert len(pending) == 1

    def test_a_failure_reason_names_the_cause_without_leaking_detail(self, world, monkeypatch):
        item = world["store"]()

        class Exploding:
            def send_message(self, **kwargs):
                raise RuntimeError("secret-bearing internal detail")

        monkeypatch.setattr(dlq_inbox, "_sqs_client", Exploding())
        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)

        assert "RuntimeError" in outcome.reason
        assert "secret-bearing" not in outcome.reason


class TestModifiedReplay:
    def test_the_edited_body_is_what_gets_sent(self, world):
        item = world["store"]()
        dlq_inbox.replay_item(
            world["repository"], item, actor=ACTOR, modified_body={"detail": {"assetId": "fixed"}}
        )
        assert json.loads(_received(world)[0]["Body"])["detail"]["assetId"] == "fixed"

    def test_the_stored_original_is_never_overwritten(self, world):
        """So the audit trail shows what actually failed, not what somebody decided to
        send instead."""
        item = world["store"]()
        dlq_inbox.replay_item(
            world["repository"], item, actor=ACTOR, modified_body={"detail": {"assetId": "fixed"}}
        )
        stored = world["repository"].get(item["PK"], item["SK"])
        assert json.loads(stored["original_message"])["detail"]["assetId"] == "a-1"

    def test_a_string_body_is_sent_verbatim(self, world):
        """Some queues carry NDJSON or plain text; JSON-encoding those would corrupt
        them."""
        dlq_inbox.replay_item(
            world["repository"], world["store"](), actor=ACTOR, modified_body="line1\nline2"
        )
        assert _received(world)[0]["Body"] == "line1\nline2"

    def test_a_modified_replay_is_marked_differently(self, world):
        dlq_inbox.replay_item(
            world["repository"], world["store"](), actor=ACTOR, modified_body={"a": 1}
        )
        attributes = _received(world)[0]["MessageAttributes"]
        assert attributes["replay_source"]["StringValue"] == "modify-replay"


class TestDiscard:
    def test_a_discard_records_the_reason(self, world):
        item = world["store"]()
        outcome = dlq_inbox.discard_item(
            world["repository"], item, actor=ACTOR, reason="re-ingested from source"
        )
        assert outcome.outcome == "discarded"
        stored = world["repository"].get(item["PK"], item["SK"])
        assert stored["status"] == "discarded"
        assert stored["discard_reason"] == "re-ingested from source"

    def test_a_discard_sends_nothing(self, world):
        dlq_inbox.discard_item(world["repository"], world["store"](), actor=ACTOR, reason="x-ray")
        assert _received(world) == []

    def test_a_discarded_item_leaves_the_pending_inbox(self, world):
        dlq_inbox.discard_item(world["repository"], world["store"](), actor=ACTOR, reason="handled")
        pending, _ = world["repository"].list_by_status(tenant_id="t-123")
        assert pending == []

    def test_a_long_reason_is_truncated_not_rejected(self, world):
        """The API caps the field, but the service truncates defensively too — a
        rejected discard leaves the item in the inbox for a formatting reason."""
        item = world["store"]()
        dlq_inbox.discard_item(world["repository"], item, actor=ACTOR, reason="x" * 5000)
        stored = world["repository"].get(item["PK"], item["SK"])
        assert len(stored["discard_reason"]) <= 520

    def test_discarding_an_already_terminal_item_is_a_skip(self, world):
        item = world["store"]()
        dlq_inbox.discard_item(world["repository"], item, actor=ACTOR, reason="first")
        refreshed = world["repository"].get(item["PK"], item["SK"])

        outcome = dlq_inbox.discard_item(
            world["repository"], refreshed, actor=ACTOR, reason="second"
        )
        assert outcome.outcome == "skipped"

    def test_the_first_reason_survives_a_second_attempt(self, world):
        item = world["store"]()
        dlq_inbox.discard_item(world["repository"], item, actor=ACTOR, reason="the real reason")
        refreshed = world["repository"].get(item["PK"], item["SK"])
        dlq_inbox.discard_item(world["repository"], refreshed, actor=ACTOR, reason="overwrite me")

        stored = world["repository"].get(item["PK"], item["SK"])
        assert stored["discard_reason"] == "the real reason"


class TestOutcomeShape:
    def test_an_outcome_always_names_the_item(self, world):
        item = world["store"]()
        outcome = dlq_inbox.replay_item(world["repository"], item, actor=ACTOR)
        assert outcome.event_id == event_id(item["PK"], item["SK"])

    def test_a_skip_always_carries_a_reason(self, world):
        """An outcome without a reason is what makes a bulk result summary useless."""
        item = world["store"]()
        item["payload_truncated"] = True
        assert dlq_inbox.replay_item(world["repository"], item, actor=ACTOR).to_dict()["reason"]

    def test_a_success_carries_a_replay_id_and_no_reason(self, world):
        payload = dlq_inbox.replay_item(
            world["repository"], world["store"](), actor=ACTOR
        ).to_dict()
        assert payload["outcome"] == "replayed"
        assert payload["replay_id"]
        assert "reason" not in payload


class TestOperatorActionEventsCarryATenant:
    """Every event that reaches the audit ingest MUST carry ``detail.tenant_id``;
    the ingest raises on a missing one and the record dead-letters.

    Without it an operator replay or discard event is itself dead-lettered by
    audit and escalated as a CRITICAL audit failure. ``DlqEventEscalated``
    already stamps ``PLATFORM`` where no tenant is attributable; the operator
    actions do the same.
    """

    @staticmethod
    def _capture(monkeypatch):
        published: list = []
        monkeypatch.setattr(dlq_inbox, "publish_event", published.append)
        return published

    def test_a_replay_event_carries_the_items_tenant(self, world, monkeypatch):
        published = self._capture(monkeypatch)
        item = world["store"]()
        dlq_inbox.replay_item(world["repository"], item, actor="op")
        assert [e.detail_type for e in published] == ["DlqEventReplayed"]
        assert published[0].tenant_id == "t-123"

    def test_a_discard_event_carries_the_items_tenant(self, world, monkeypatch):
        published = self._capture(monkeypatch)
        item = world["store"]()
        dlq_inbox.discard_item(world["repository"], item, actor="op", reason="poison")
        assert [e.detail_type for e in published] == ["DlqEventDiscarded"]
        assert published[0].tenant_id == "t-123"

    def test_an_unattributed_item_is_stamped_platform_not_left_blank(self, world, monkeypatch):
        """Blank is what the audit ingest rejects; PLATFORM records the decision."""
        published = self._capture(monkeypatch)
        item = world["store"](tenant_id="")
        dlq_inbox.discard_item(world["repository"], item, actor="op", reason="poison")
        assert published[0].tenant_id == dlq_inbox.PLATFORM_TENANT
        assert published[0].tenant_id
