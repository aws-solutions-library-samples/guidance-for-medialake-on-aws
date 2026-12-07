"""End-to-end tests for the DLQ escalator.

The escalator is the consumer all 27 dead-letter queues did not have. Its
contract is narrow and absolute: **every** record that arrives produces a stored,
queryable item, whatever state that record is in. So most of these tests feed it
progressively worse input and assert that something recoverable still lands in the
table.

The one place failing loudly is correct is the DynamoDB write. A swallowed write is
a message we told SQS we had saved and did not — so that case asserts the record is
reported as a batch failure and redelivered.

Run against moto with the real table and real queue tags, because the behaviours
that matter (convergence, tag resolution, partial batch reporting) are all
integration behaviours that a mocked client would report as working while broken.
"""

from __future__ import annotations

import importlib
import json
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

ACCOUNT = "123456789012"
REGION = "us-east-1"
TABLE_NAME = "ml2-dev-platform-dlq-events"
DLQ_NAME = "ml2-dev-entities-index-dlq"
MAIN_NAME = "ml2-dev-entities-index"
DLQ_ARN = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{DLQ_NAME}"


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


def _record(
    *,
    body: str = '{"detail": {"tenant_id": "t-123", "storage_uri": "s3://bucket/a.mp4"}}',
    attributes: dict[str, Any] | None = None,
    arn: str = DLQ_ARN,
    message_id: str = "m-1",
) -> dict[str, Any]:
    """A raw SQS event record, as Lambda delivers it."""
    return {
        "messageId": message_id,
        "receiptHandle": "rh",
        "body": body,
        "attributes": {"ApproximateReceiveCount": "4", "SentTimestamp": "1700000000000"},
        "messageAttributes": attributes or {},
        "md5OfBody": "x",
        "eventSource": "aws:sqs",
        "eventSourceARN": arn,
        "awsRegion": REGION,
    }


def _event(*records: dict[str, Any]) -> dict[str, Any]:
    return {"Records": list(records)}


@pytest.fixture
def context():
    """Minimal Lambda context — Powertools' logger reads several attributes off it."""
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-lambda-dlq-escalator"
    ctx.memory_limit_in_mb = 1024
    ctx.invoked_function_arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:dlq-escalator"
    ctx.aws_request_id = "req-1"
    ctx.get_remaining_time_in_millis.return_value = 300000
    return ctx


@pytest.fixture
def escalator(monkeypatch):
    """The handler module, wired to moto-backed clients.

    The module caches its repository and resolver in globals for warm-invocation
    reuse, so those are reset per test — otherwise the first test's table leaks into
    the rest and passing tests stop meaning anything.
    """
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name=REGION)
        _create_table(dynamodb)

        sqs = boto3.client("sqs", region_name=REGION)
        created = sqs.create_queue(QueueName=DLQ_NAME)
        sqs.tag_queue(
            QueueUrl=created["QueueUrl"],
            Tags={
                "medialake:domain": "entities",
                "medialake:queue-role": "dlq",
                "medialake:dlq-kind": "redrive",
                "medialake:replay-target": MAIN_NAME,
            },
        )

        monkeypatch.setenv("DLQ_EVENTS_TABLE", TABLE_NAME)
        monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
        # No bus configured: publish_event returns None without calling EventBridge,
        # which keeps these tests about escalation rather than about notification.
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)

        module = importlib.import_module("workers.dlq_escalator.handler")
        importlib.reload(module)

        from infra.dlq_events_repository import DlqEventsRepository
        from infra.queue_metadata import QueueMetadataResolver

        module._repository = DlqEventsRepository(TABLE_NAME, dynamodb_resource=dynamodb)
        module._queue_metadata = QueueMetadataResolver(sqs_client=sqs)

        module._table = dynamodb.Table(TABLE_NAME)
        yield module


def _stored(module) -> list[dict[str, Any]]:
    return module._table.scan().get("Items", [])


def _one(module) -> dict[str, Any]:
    items = _stored(module)
    assert len(items) == 1, f"expected exactly one stored item, got {len(items)}"
    return items[0]


class TestHappyPath:
    def test_a_dead_lettered_message_is_stored(self, escalator, context):
        response = escalator.handler(_event(_record()), context)
        assert response == {"batchItemFailures": []}
        assert len(_stored(escalator)) == 1

    def test_a_fifo_message_group_is_kept_for_replay(self, escalator, context):
        """A replay to a FIFO queue needs the group the message came from."""
        record = _record()
        record["attributes"]["MessageGroupId"] = "t-123:asset_id:a-1"
        escalator.handler(_event(record), context)
        assert _one(escalator)["message_group_id"] == "t-123:asset_id:a-1"

    def test_a_standard_queue_message_stores_no_group(self, escalator, context):
        escalator.handler(_event(_record()), context)
        # Written as null on every upsert, like the other per-delivery fields.
        assert not _one(escalator).get("message_group_id")

    def test_the_stored_item_carries_the_queue_identity(self, escalator, context):
        escalator.handler(_event(_record()), context)
        item = _one(escalator)
        assert item["domain"] == "entities"
        assert item["queue_name"] == DLQ_NAME
        assert item["source_dlq_arn"] == DLQ_ARN
        assert item["dlq_kind"] == "redrive"

    def test_the_replay_target_is_captured_from_the_tag(self, escalator, context):
        """This is what makes replay work with no per-domain code: the item knows its
        own way home, so the inbox never needs to know what a connector is."""
        escalator.handler(_event(_record()), context)
        assert _one(escalator)["replay_target_url"].endswith(f"/{MAIN_NAME}")

    def test_the_payload_is_preserved(self, escalator, context):
        """Without the payload there is nothing to replay and the record is only a
        tombstone."""
        escalator.handler(_event(_record()), context)
        assert json.loads(_one(escalator)["original_message"])["detail"]["tenant_id"] == "t-123"

    def test_the_item_starts_pending(self, escalator, context):
        escalator.handler(_event(_record()), context)
        assert _one(escalator)["status"] == "pending"

    def test_the_item_is_reachable_by_the_inbox_query(self, escalator, context):
        """Storing it is not enough — it has to be findable by the index the inbox
        actually queries."""
        escalator.handler(_event(_record()), context)
        items, _ = escalator._repo().list_by_status(tenant_id="t-123")
        assert len(items) == 1


class TestAttribution:
    def test_the_tenant_comes_from_the_body_when_unstamped(self, escalator, context):
        escalator.handler(_event(_record()), context)
        assert _one(escalator)["PK"] == "TENANT#t-123"

    def test_a_stamped_envelope_wins_over_the_body(self, escalator, context):
        record = _record(
            body='{"detail": {"tenant_id": "from-body"}}',
            attributes={"tenant_id": {"stringValue": "from-envelope", "dataType": "String"}},
        )
        escalator.handler(_event(record), context)
        assert _one(escalator)["PK"] == "TENANT#from-envelope"

    def test_an_unattributable_message_lands_in_the_platform_partition(self, escalator, context):
        """Still stored, but visible only to platform administrators — which is why
        the escalator emits a metric for this case rather than accepting it
        silently."""
        escalator.handler(_event(_record(body='{"detail": {"assetId": "a-1"}}')), context)
        assert _one(escalator)["PK"] == "PLATFORM"

    def test_a_non_json_message_is_still_stored(self, escalator, context):
        escalator.handler(_event(_record(body="a plain text failure")), context)
        item = _one(escalator)
        assert item["PK"] == "PLATFORM"
        assert item["original_message"] == "a plain text failure"


class TestTheEscalationEventCannotFeedItself:
    """The escalation event must be attributable, or the escalator amplifies forever.

    ``DlqEventEscalated`` goes onto the platform bus, where the audit worker consumes
    every ``media-lake.*`` event and fail-closes on one carrying no tenant. When this
    event published ``tenant_id=""`` the consequence was a closed loop: audit rejected
    it, the rejection dead-lettered, the escalator escalated *that*, and published
    another unattributed escalation. Self-sustaining once any tenant-less message failed
    anywhere, and found on a live deployment by an in-flight count that only ever grew.

    So the property is not "the field is populated" but "the value is a real scope the
    consumer accepts" — an empty string is a missing value wearing a tenant's clothes.
    """

    @staticmethod
    def _published(escalator, monkeypatch) -> list:
        """Capture the published events instead of letting them reach EventBridge."""
        events = []
        monkeypatch.setattr(escalator, "publish_event", lambda event: events.append(event))
        return events

    def test_an_unattributed_escalation_carries_the_platform_scope(
        self, escalator, context, monkeypatch
    ):
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record(body='{"detail": {"assetId": "a-1"}}')), context)
        assert events, "no DlqEventEscalated was published"
        assert events[0].tenant_id == "PLATFORM"

    def test_it_is_never_an_empty_string(self, escalator, context, monkeypatch):
        """The regression guard. An empty ``tenant_id`` is what the audit worker
        rejects, and rejection is what closes the loop."""
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record(body="a plain text failure")), context)
        assert events
        assert events[0].tenant_id
        assert events[0].tenant_id.strip() != ""

    def test_a_real_tenant_still_travels_unchanged(self, escalator, context, monkeypatch):
        """The sentinel must not overwrite a genuine attribution — that would make
        every failure look like a platform failure."""
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record()), context)
        assert events
        assert events[0].tenant_id == "t-123"

    def test_the_event_scope_matches_the_stored_partition(self, escalator, context, monkeypatch):
        """The event and the record must agree on what an unattributed failure is
        called, since an operator moves between the inbox and the audit trail."""
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record(body='{"detail": {"assetId": "a-1"}}')), context)
        assert _one(escalator)["PK"] == f"{events[0].tenant_id}"


class TestClassification:
    def test_a_stamped_error_code_is_classified(self, escalator, context):
        record = _record(attributes={"error_code": {"stringValue": "ACCESS_DENIED"}})
        escalator.handler(_event(record), context)
        item = _one(escalator)
        assert item["error_code"] == "ACCESS_DENIED"
        assert item["retryability"] == "terminal"
        assert item["severity"] == "CRITICAL"

    def test_an_unknown_code_is_retryable_not_terminal(self, escalator, context):
        """A plain SQS redrive DLQ carries no code at all. Treating the unknown as
        terminal would permanently escalate a transient failure on a guess."""
        escalator.handler(_event(_record()), context)
        item = _one(escalator)
        assert item["error_code"] == "UNKNOWN"
        assert item["retryability"] == "retryable"

    def test_a_lambda_failure_destination_envelope_is_classified(self, escalator, context):
        body = json.dumps(
            {
                "requestContext": {"condition": "RetryAttemptsExhausted"},
                "responsePayload": {"errorType": "AccessDenied"},
                "requestPayload": {"detail": {"tenant_id": "t-9"}},
            }
        )
        escalator.handler(_event(_record(body=body)), context)
        assert _one(escalator)["error_code"] == "ACCESSDENIED"

    def test_the_taxonomy_version_is_stamped(self, escalator, context):
        """So a record written today stays interpretable after the taxonomy evolves."""
        escalator.handler(_event(_record()), context)
        assert _one(escalator)["taxonomy_version"] == 1


class TestIdempotency:
    def test_a_redelivery_converges_onto_one_item(self, escalator, context):
        """The escalator's own failures are retried by SQS, so successful records get
        redelivered. A non-idempotent write would double-count the backlog every time
        the escalator had a bad minute."""
        escalator.handler(_event(_record()), context)
        escalator.handler(_event(_record(message_id="m-2")), context)
        assert len(_stored(escalator)) == 1

    def test_a_redelivery_increments_the_attempt_count(self, escalator, context):
        for index in range(3):
            escalator.handler(_event(_record(message_id=f"m-{index}")), context)
        assert _one(escalator)["attempt_count"] == 3

    def test_a_whole_batch_of_the_same_failure_is_one_item(self, escalator, context):
        """One bad batch of 10 identical failures is one problem."""
        records = [_record(message_id=f"m-{index}") for index in range(10)]
        escalator.handler(_event(*records), context)
        assert len(_stored(escalator)) == 1

    def test_different_objects_are_different_items(self, escalator, context):
        for index in range(3):
            escalator.handler(
                _event(
                    _record(
                        message_id=f"m-{index}",
                        body=json.dumps(
                            {"detail": {"tenant_id": "t-1", "storage_uri": f"s3://b/{index}"}}
                        ),
                    )
                ),
                context,
            )
        assert len(_stored(escalator)) == 3

    def test_a_group_collapses_the_same_error_across_objects(self, escalator, context):
        for index in range(4):
            escalator.handler(
                _event(
                    _record(
                        message_id=f"m-{index}",
                        body=json.dumps(
                            {"detail": {"tenant_id": "t-1", "storage_uri": f"s3://b/{index}"}}
                        ),
                        attributes={"error_code": {"stringValue": "ASSET_NOT_FOUND"}},
                    )
                ),
                context,
            )
        members, _ = escalator._repo().list_by_group(
            domain="entities", error_code="ASSET_NOT_FOUND"
        )
        assert len(members) == 4


class TestDegradation:
    """Every one of these used to be a silently expired message."""

    def test_an_untagged_queue_still_escalates(self, escalator, context, monkeypatch):
        """Filed under ``unknown``: visible and obviously wrong, rather than lost."""
        from infra.queue_metadata import QueueMetadataResolver

        sqs = boto3.client("sqs", region_name=REGION)
        sqs.create_queue(QueueName="ml2-dev-untagged-dlq")
        escalator._queue_metadata = QueueMetadataResolver(sqs_client=sqs)

        arn = f"arn:aws:sqs:{REGION}:{ACCOUNT}:ml2-dev-untagged-dlq"
        escalator.handler(_event(_record(arn=arn)), context)
        assert _one(escalator)["domain"] == "unknown"

    def test_a_record_with_no_source_arn_still_escalates(self, escalator, context):
        record = _record()
        del record["eventSourceARN"]
        escalator.handler(_event(record), context)
        assert len(_stored(escalator)) == 1

    def test_an_empty_body_still_escalates(self, escalator, context):
        escalator.handler(_event(_record(body="")), context)
        assert _one(escalator)["dedupe_key"] == "EMPTY_MESSAGE"

    def test_an_oversized_payload_is_stored_truncated_and_flagged(self, escalator, context):
        """DynamoDB would reject the item outright, losing the record and — because
        the batch is not retried indefinitely — the message with it. A flagged partial
        record beats nothing, and the flag is what lets the inbox refuse to replay an
        incomplete payload."""
        from domain.escalation import MAX_STORED_PAYLOAD_BYTES

        body = json.dumps({"detail": {"tenant_id": "t-1", "blob": "x" * MAX_STORED_PAYLOAD_BYTES}})
        escalator.handler(_event(_record(body=body)), context)
        item = _one(escalator)
        assert item["payload_truncated"] is True
        assert len(item["original_message"].encode("utf-8")) <= MAX_STORED_PAYLOAD_BYTES


class TestBatchFailure:
    def test_a_totally_failed_batch_raises_rather_than_reporting_quietly(
        self, escalator, context, monkeypatch
    ):
        """When nothing in the batch can be written, the invocation should fail.

        Powertools raises ``BatchProcessingError`` rather than returning every record
        as a batch item failure, and that is the behaviour we want: SQS redelivers
        either way, but raising also registers a Lambda invocation error, and "the
        escalator cannot write at all" is an alarm-worthy condition rather than
        routine partial failure. Reporting it quietly would make a total outage of
        the failure store look like ordinary throughput noise.
        """
        from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError

        def exploding_upsert(item):
            raise RuntimeError("throughput exceeded")

        monkeypatch.setattr(escalator._repo(), "upsert", exploding_upsert)
        with pytest.raises(BatchProcessingError):
            escalator.handler(_event(_record(message_id="m-boom")), context)

    def test_one_poisonous_record_does_not_fail_its_batch_mates(
        self, escalator, context, monkeypatch
    ):
        """Without partial batch reporting, the whole batch is redelivered forever
        behind the one record that cannot be written."""
        original = escalator._repo().upsert

        def selective(item):
            if "poison" in (item.get("original_message") or ""):
                raise RuntimeError("throughput exceeded")
            return original(item)

        monkeypatch.setattr(escalator._repo(), "upsert", selective)

        good = _record(
            message_id="m-good",
            body=json.dumps({"detail": {"tenant_id": "t-1", "storage_uri": "s3://b/ok"}}),
        )
        bad = _record(message_id="m-bad", body=json.dumps({"detail": {"poison": True}}))

        response = escalator.handler(_event(good, bad), context)
        assert response == {"batchItemFailures": [{"itemIdentifier": "m-bad"}]}
        assert len(_stored(escalator)) == 1


class TestPerQueueMetricDimensions:
    """The per-queue escalation metric must be emitted with EXACTLY the dimension
    set ManagedQueue's alarm declares — (Domain, Queue) — or the alarm watches a
    series that never gets a datapoint.

    Powertools' ``single_metric`` appends a ``service`` dimension from
    POWERTOOLS_SERVICE_NAME, so a series emitted through it is (Domain, Queue,
    service) and never matches the alarm. The metric is raw EMF so the sets are
    literal.
    """

    def _emitted(self, escalator, monkeypatch, capsys, **kw):
        # A service name MUST be set, to prove it does not leak into the sets.
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "dlq-escalator")
        escalator._emit_escalated_by_queue(
            domain="notifications", queue_name="q-dlq", failure_path="transport", **kw
        )
        lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("{")]
        docs = [json.loads(ln) for ln in lines]
        docs = [d for d in docs if "DlqEventEscalatedByQueue" in d]
        assert len(docs) == 1, docs
        return docs[0]

    def test_dimension_sets_are_exactly_the_alarm_set_plus_failure_path(
        self, escalator, monkeypatch, capsys
    ):
        doc = self._emitted(escalator, monkeypatch, capsys)
        sets = doc["_aws"]["CloudWatchMetrics"][0]["Dimensions"]
        assert sets == [["Domain", "Queue"], ["Domain", "Queue", "FailurePath"]]
        assert "service" not in {d for s in sets for d in s}

    def test_dimension_values_and_namespace(self, escalator, monkeypatch, capsys):
        doc = self._emitted(escalator, monkeypatch, capsys)
        assert doc["Domain"] == "notifications"
        assert doc["Queue"] == "q-dlq"  # the DLQ's own name: what the alarm uses
        assert doc["FailurePath"] == "transport"
        assert doc["_aws"]["CloudWatchMetrics"][0]["Namespace"] == escalator._NAMESPACE
        assert doc["DlqEventEscalatedByQueue"] == 1


def _envelope(detail_type: str, *, source: str = "media-lake.platform", detail=None) -> str:
    return json.dumps(
        {
            "version": "0",
            "id": "evt-1",
            "detail-type": detail_type,
            "source": source,
            "detail": detail or {"event_id": "e-1", "tenant_id": "default"},
        }
    )


class TestAFailedNotificationIsStoredButNeverAnnounced:
    """The live loop: the audit archiver failed on a batch, its messages (all
    ``DlqEventEscalated``) dead-lettered, each was announced again, and the archive
    queue refilled to 170,000+ messages."""

    @staticmethod
    def _published(escalator, monkeypatch) -> list:
        events: list = []
        monkeypatch.setattr(escalator, "publish_event", lambda event: events.append(event))
        return events

    @pytest.mark.parametrize(
        "detail_type", ["DlqEventEscalated", "DlqEventReplayed", "DlqEventDiscarded"]
    )
    def test_no_announcement_but_the_row_is_stored(
        self, escalator, context, monkeypatch, detail_type
    ):
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record(body=_envelope(detail_type))), context)
        assert events == []
        assert len(_stored(escalator)) == 1

    def test_a_depth_marked_body_is_not_announced(self, escalator, context, monkeypatch):
        events = self._published(escalator, monkeypatch)
        body = _envelope(
            "SomethingElse", source="media-lake.x", detail={"tenant_id": "t", "escalation_depth": 1}
        )
        escalator.handler(_event(_record(body=body)), context)
        assert events == []

    def test_an_ordinary_failure_is_still_announced_at_depth_zero(
        self, escalator, context, monkeypatch
    ):
        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record()), context)
        assert len(events) == 1
        assert events[0].escalation_depth == 0

    def test_a_same_named_event_from_another_source_is_announced(
        self, escalator, context, monkeypatch
    ):
        events = self._published(escalator, monkeypatch)
        body = _envelope("DlqEventEscalated", source="media-lake.connectors")
        escalator.handler(_event(_record(body=body)), context)
        assert len(events) == 1

    def test_feeding_the_handler_its_own_output_stops_after_one_hop(
        self, escalator, context, monkeypatch
    ):
        """Simulated loop: each published event is dead-lettered and fed back."""
        from dataclasses import asdict

        events = self._published(escalator, monkeypatch)
        escalator.handler(_event(_record()), context)
        for hop in range(20):
            if not events:
                break
            published = events.pop()
            detail = asdict(published)
            detail_type = detail.pop("detail_type")
            source = detail.pop("source")
            body = json.dumps(
                {"id": f"h{hop}", "source": source, "detail-type": detail_type, "detail": detail}
            )
            escalator.handler(_event(_record(body=body, message_id=f"h{hop}")), context)
        assert events == []
