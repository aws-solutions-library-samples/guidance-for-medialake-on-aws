"""Sync relay → connector ingestion queue message contract.

The relayed message MUST look like a real EventBridge S3 event (``source: aws.s3``) —
the Worker's record handler skips any other source, so a sync-flavored source would
silently drop every relayed object. ``_origin: sync`` tags the ingest as sync-origin so
failures land in Human Review with ``origin=sync`` and stay out of realtime health.
"""

import json
from unittest.mock import MagicMock, patch


def _relay_record(body: dict):
    record = MagicMock()
    record.body = json.dumps(body)
    return record


class TestRelayMessageContract:
    @patch("connectors.workers.sync.relay.handler.sqs")
    def test_relayed_event_is_a_processable_s3_event_tagged_sync(self, mock_sqs):
        from connectors.workers.sync.relay.handler import record_handler

        result = record_handler(
            _relay_record(
                {
                    "connectorId": "conn-1",
                    "jobId": "job-1",
                    "bucketName": "bkt",
                    "targetQueueUrl": "https://sqs/q",
                    "object": {"key": "a/b.mp4", "size": 5, "eTag": "e1"},
                }
            )
        )

        assert result["status"] == "relayed"
        sent = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
        # The Worker only processes source == "aws.s3" — anything else is skipped.
        assert sent["source"] == "aws.s3"
        assert sent["detail-type"] == "Object Created"
        # Sync tagging: the Worker files failures under origin=sync (excluded from
        # realtime health) and the Debug Console stream shows the sync origin.
        assert sent["_origin"] == "sync"
        assert sent["detail"]["bucket"]["name"] == "bkt"
        assert sent["detail"]["object"]["key"] == "a/b.mp4"

    @patch("connectors.workers.sync.relay.handler.sqs")
    def test_unknown_size_is_omitted_not_zeroed(self, mock_sqs):
        """An S3 Batch task carries no size — the relay must NOT invent a 0.

        S3 Batch Operations manifest tasks expose only key / version / bucket ARN, so the
        sync processor forwards ``{"key": ...}``. Defaulting the size to 0 here made every
        backfilled asset register ``size_bytes = 0`` ("0 B" on its source_original
        representation). Omitting the key leaves the Worker's ``S3Object.size`` as None so
        it resolves the real size from HeadObject instead.
        """
        from connectors.workers.sync.relay.handler import record_handler

        record_handler(
            _relay_record(
                {
                    "connectorId": "conn-1",
                    "jobId": "job-1",
                    "bucketName": "bkt",
                    "targetQueueUrl": "https://sqs/q",
                    "object": {"key": "backfill/photo.png"},
                }
            )
        )

        sent = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
        s3_object = sent["detail"]["object"]
        assert s3_object["key"] == "backfill/photo.png"
        assert "size" not in s3_object
        assert "etag" not in s3_object

    @patch("connectors.workers.sync.relay.handler.sqs")
    def test_known_size_is_forwarded_including_a_real_zero(self, mock_sqs):
        """A size the processor DID supply rides through untouched — 0 included.

        A genuinely empty object reports 0; only an *absent* size is unknown.
        """
        from connectors.workers.sync.relay.handler import record_handler

        for supplied, expected in ((5, 5), (0, 0)):
            mock_sqs.reset_mock()
            record_handler(
                _relay_record(
                    {
                        "connectorId": "conn-1",
                        "jobId": "job-1",
                        "bucketName": "bkt",
                        "targetQueueUrl": "https://sqs/q",
                        "object": {"key": "a/b.mp4", "size": supplied, "eTag": "e1"},
                    }
                )
            )
            sent = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
            assert sent["detail"]["object"]["size"] == expected
            assert sent["detail"]["object"]["etag"] == "e1"

    @patch("connectors.workers.sync.relay.handler.sqs")
    def test_missing_target_queue_is_skipped(self, mock_sqs):
        from connectors.workers.sync.relay.handler import record_handler

        result = record_handler(_relay_record({"connectorId": "c", "object": {}}))

        assert result["status"] == "skipped"
        mock_sqs.send_message.assert_not_called()


class TestRetriedObjects:
    @patch("connectors.workers.sync.relay.handler.dynamodb_resource")
    @patch("connectors.workers.sync.relay.handler.sqs")
    def test_a_retried_object_is_forwarded_but_not_counted_again(self, mock_sqs, mock_ddb):
        from connectors.workers.sync.relay import handler as relay

        body = {
            "connectorId": "c1",
            "jobId": "job-1",
            "bucketName": "b",
            "targetQueueUrl": "https://sqs/q",
            "object": {"key": "a.png"},
            "retry": True,
        }
        with patch.object(relay, "SYNC_JOB_TABLE", "jobs"):
            relay.record_handler(_relay_record(body))

        mock_sqs.send_message.assert_called_once()
        mock_ddb.Table.return_value.update_item.assert_not_called()
