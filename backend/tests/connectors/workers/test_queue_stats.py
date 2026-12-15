"""Tests for the event-driven debounced queue-stats sampler (realtime gauges)."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")

from connectors.domain.queue_stats import (  # noqa: E402
    build_realtime_payload,
    dedupe_targets,
    parse_trigger,
    tenant_channel,
)
from connectors.infra import queue_stats_gateway as gateway  # noqa: E402
from connectors.workers.queue_stats import handler as worker  # noqa: E402


def _conditional_failure() -> ClientError:
    return ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")


class TestParseTrigger:
    def test_snake_case_eventbridge_detail(self) -> None:
        body = {"detail": {"tenant_id": "t1", "connector_id": "c1"}}
        assert parse_trigger(body) == ("t1", "c1", False)

    def test_camelcase_eventbridge_detail(self) -> None:
        # API-published events (EventPublisher) enrich camelCase details.
        body = {"detail": {"tenantId": "t1", "connectorId": "c1"}}
        assert parse_trigger(body) == ("t1", "c1", False)

    def test_trailing_marker(self) -> None:
        body = {"trailing": True, "tenant_id": "t1", "connector_id": "c1"}
        assert parse_trigger(body) == ("t1", "c1", True)

    def test_missing_ids_yield_none(self) -> None:
        assert parse_trigger({"detail": {"tenant_id": "t1"}}) is None
        assert parse_trigger({"detail": "nope"}) is None
        assert parse_trigger({"trailing": True, "tenant_id": "t1"}) is None


class TestDedupeTargets:
    def test_collapses_per_connector(self) -> None:
        out = dedupe_targets([("t1", "c1", False), ("t1", "c1", False), ("t1", "c2", False)])
        assert out == [("t1", "c1", False), ("t1", "c2", False)]

    def test_trailing_wins_the_collapse(self) -> None:
        # A trailing marker must never be swallowed by ordinary events.
        out = dedupe_targets([("t1", "c1", False), ("t1", "c1", True), ("t1", "c1", False)])
        assert out == [("t1", "c1", True)]


class TestGatewayDebounce:
    def test_acquire_win_returns_item(self) -> None:
        table = MagicMock()
        table.update_item.return_value = {"Attributes": {"connector_id": "c1"}}
        item = gateway.try_acquire_sample_slot(table, "t1", "c1", now_ms=1000, interval_ms=1000)
        assert item == {"connector_id": "c1"}
        kwargs = table.update_item.call_args.kwargs
        assert kwargs["ExpressionAttributeValues"][":cutoff"] == 0
        assert kwargs["ReturnValues"] == "ALL_NEW"

    def test_acquire_guards_item_existence(self) -> None:
        # DynamoDB update_item upserts: without attribute_exists(PK) a late
        # trigger for a deleted connector would CREATE a phantom item.
        table = MagicMock()
        table.update_item.return_value = {"Attributes": {}}
        gateway.try_acquire_sample_slot(table, "t1", "c1", now_ms=1000, interval_ms=1000)
        condition = table.update_item.call_args.kwargs["ConditionExpression"]
        assert "attribute_exists(PK)" in condition

    def test_mark_trailing_guards_item_existence(self) -> None:
        table = MagicMock()
        gateway.try_mark_trailing(table, "t1", "c1")
        condition = table.update_item.call_args.kwargs["ConditionExpression"]
        assert "attribute_exists(PK)" in condition

    def test_acquire_loss_returns_none(self) -> None:
        table = MagicMock()
        table.update_item.side_effect = _conditional_failure()
        assert (
            gateway.try_acquire_sample_slot(table, "t1", "c1", now_ms=1000, interval_ms=1000)
            is None
        )

    def test_mark_trailing_first_loser_only(self) -> None:
        table = MagicMock()
        assert gateway.try_mark_trailing(table, "t1", "c1") is True
        table.update_item.side_effect = _conditional_failure()
        assert gateway.try_mark_trailing(table, "t1", "c1") is False

    def test_count_human_review_zero_on_any_error(self) -> None:
        # Best-effort per docstring: non-ClientError failures (timeouts, etc.)
        # must degrade to 0, not fail the whole sample.
        hr_table = MagicMock()
        hr_table.query.side_effect = ConnectionError("socket timeout")
        assert gateway.count_human_review(hr_table, "t1", "c1") == 0

    def test_sample_depths_best_effort(self) -> None:
        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = [
            {"Attributes": {"ApproximateNumberOfMessages": "7"}},
            Exception("denied"),
        ]
        item = {"sqs_queue_url": "q", "dlq_tier1_url": "d1"}  # no tier2
        depths = gateway.sample_depths(sqs, item)
        assert depths == {"queue_depth": 7, "sqs_dlq_depth": 0, "lambda_dlq_depth": 0}


class TestWorker:
    def _sqs_event(self, bodies: list[dict]) -> dict:
        return {"Records": [{"body": json.dumps(b)} for b in bodies]}

    def test_win_samples_stamps_and_publishes(self) -> None:
        table = MagicMock()
        table.update_item.return_value = {
            "Attributes": {"sqs_queue_url": "q", "dlq_tier1_url": "d1", "dlq_tier2_url": "d2"}
        }
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "3"}}

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "HUMAN_REVIEW_TABLE", ""),
            patch.object(worker, "publish_realtime") as publish,
        ):
            result = worker.handler(
                self._sqs_event([{"detail": {"tenant_id": "t1", "connector_id": "c1"}}]),
                MagicMock(),
            )

        assert result == {"sampled": 1, "batchItemFailures": []}
        publish.assert_called_once()
        kwargs = publish.call_args.kwargs
        assert kwargs["channels"] == [tenant_channel("t1")]
        assert kwargs["coalesce_key"] == "c1"
        assert kwargs["payload"]["connectorId"] == "c1"
        assert kwargs["payload"]["queueDepth"] == 3

    def test_debounce_loss_schedules_single_trailing(self) -> None:
        table = MagicMock()
        # 1st update (acquire) loses; 2nd (mark trailing) wins.
        table.update_item.side_effect = [_conditional_failure(), None]
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "TRIGGER_QUEUE_URL", "https://sqs/q"),
            patch.object(worker, "publish_realtime") as publish,
        ):
            result = worker.handler(
                self._sqs_event([{"detail": {"tenant_id": "t1", "connector_id": "c1"}}]),
                MagicMock(),
            )

        assert result == {"trailing_scheduled": 1, "batchItemFailures": []}
        publish.assert_not_called()
        sent = sqs.send_message.call_args.kwargs
        assert json.loads(sent["MessageBody"]) == {
            "trailing": True,
            "tenant_id": "t1",
            "connector_id": "c1",
        }
        assert sent["DelaySeconds"] == 2

    def test_trailing_marker_forces_sample(self) -> None:
        table = MagicMock()
        table.update_item.return_value = {"Attributes": {"sqs_queue_url": "q"}}
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "0"}}

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "publish_realtime") as publish,
        ):
            result = worker.handler(
                self._sqs_event([{"trailing": True, "tenant_id": "t1", "connector_id": "c1"}]),
                MagicMock(),
            )

        assert result == {"sampled": 1, "batchItemFailures": []}
        # Forced acquire: cutoff == now (interval 0).
        acquire_kwargs = table.update_item.call_args_list[0].kwargs
        values = acquire_kwargs["ExpressionAttributeValues"]
        assert values[":cutoff"] == values[":now"]
        assert publish.call_args.kwargs["payload"]["queueDepth"] == 0

    def test_batch_dedupes_before_sampling(self) -> None:
        table = MagicMock()
        table.update_item.return_value = {"Attributes": {"sqs_queue_url": "q"}}
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "1"}}

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "publish_realtime") as publish,
        ):
            result = worker.handler(
                self._sqs_event(
                    [{"detail": {"tenant_id": "t1", "connector_id": "c1"}} for _ in range(5)]
                ),
                MagicMock(),
            )

        assert result == {"sampled": 1, "batchItemFailures": []}
        assert publish.call_count == 1

    def test_one_bad_connector_does_not_poison_batch(self) -> None:
        table = MagicMock()
        table.update_item.side_effect = [
            RuntimeError("boom"),  # c1 acquire explodes
            {"Attributes": {"sqs_queue_url": "q"}},  # c2 acquire wins
            None,  # c2 stamp
        ]
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "1"}}

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "publish_realtime") as publish,
        ):
            result = worker.handler(
                self._sqs_event(
                    [
                        {"detail": {"tenant_id": "t1", "connector_id": "c1"}},
                        {"detail": {"tenant_id": "t1", "connector_id": "c2"}},
                    ]
                ),
                MagicMock(),
            )

        assert result == {"failed": 1, "sampled": 1, "batchItemFailures": []}
        assert publish.call_args.kwargs["payload"]["connectorId"] == "c2"

    def test_failed_connector_reports_every_message_id_that_asked_for_it(self) -> None:
        table = MagicMock()
        table.update_item.side_effect = [
            RuntimeError("boom"),  # c1 acquire explodes
            {"Attributes": {"sqs_queue_url": "q"}},  # c2 acquire wins
            None,  # c2 stamp
        ]
        ddb = MagicMock()
        ddb.Table.return_value = table
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "1"}}
        records = [
            {
                "messageId": "m1",
                "body": json.dumps({"detail": {"tenant_id": "t1", "connector_id": "c1"}}),
            },
            {
                "messageId": "m2",
                "body": json.dumps({"detail": {"tenant_id": "t1", "connector_id": "c2"}}),
            },
            {
                "messageId": "m3",
                "body": json.dumps({"detail": {"tenant_id": "t1", "connector_id": "c1"}}),
            },
        ]

        with (
            patch.object(worker, "_ddb", return_value=ddb),
            patch.object(worker, "_sqs_client", return_value=sqs),
            patch.object(worker, "CONNECTORS_TABLE", "ct"),
            patch.object(worker, "publish_realtime"),
        ):
            result = worker.handler({"Records": records}, MagicMock())

        # c2 succeeded (m2 is acknowledged); both messages behind c1 redeliver.
        assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}, {"itemIdentifier": "m3"}]


class TestRealtimePayload:
    def test_camelcase_wire_shape(self) -> None:
        stats = {
            "queue_depth": 4,
            "sqs_dlq_depth": 1,
            "lambda_dlq_depth": 2,
            "human_review_pending": 3,
            "sampled_at": "2026-07-20T00:00:00+00:00",
        }
        payload = build_realtime_payload("c1", stats)
        assert payload == {
            "connectorId": "c1",
            "queueDepth": 4,
            "sqsDlqDepth": 1,
            "lambdaDlqDepth": 2,
            "humanReviewPending": 3,
            "sampledAt": "2026-07-20T00:00:00+00:00",
        }
