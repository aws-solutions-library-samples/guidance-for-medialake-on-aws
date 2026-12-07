"""Tests for the asset-registered correlation worker (session → asset linkage)."""

from __future__ import annotations

import importlib
import os
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-upload-sessions")

TABLE = os.environ.get("ASSET_UPLOADS_TABLE", "test-upload-sessions")
TENANT = "t-1"


@pytest.fixture
def worker():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import sys
        from pathlib import Path

        worker_dir = str(
            Path(__file__).resolve().parents[2] / "src" / "uploads" / "workers" / "asset_registered"
        )
        if worker_dir not in sys.path:
            sys.path.insert(0, worker_dir)
        import handler as mod  # noqa: PLC0415

        importlib.reload(mod)
        yield mod, ddb.Table(TABLE)


def _seed_session(table, upload_id="up-1", metadata=None):
    item = {
        "PK": f"TENANT#{TENANT}#UPLOAD#{upload_id}",
        "SK": "METADATA",
        "uploadId": upload_id,
        "userId": "u-1",
        "fileName": "clip.mp4",
        "status": "completed",
        "context": "asset",
    }
    if metadata:
        item["metadata"] = metadata
    table.put_item(Item=item)


class TestCorrelation:
    def test_correlates_session_to_asset_and_emits(self, worker):
        mod, table = worker
        _seed_session(table)
        published = []
        with patch.object(mod, "publish_event", lambda e: published.append(e)):
            mod._correlate({"upload_session_id": "up-1", "tenant_id": TENANT, "asset_id": "a-9"})
        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-1", "SK": "METADATA"})["Item"]
        assert row["assetId"] == "a-9"
        assert row["registrationStatus"] == "registered"
        assert len(published) == 1
        event = published[0]
        assert event.upload_id == "up-1" and event.asset_id == "a-9"
        assert event.user_id == "u-1" and event.tenant_id == TENANT

    def test_non_upload_events_are_skipped(self, worker):
        mod, table = worker
        published = []
        with patch.object(mod, "publish_event", lambda e: published.append(e)):
            mod._correlate({"upload_session_id": "", "tenant_id": TENANT, "asset_id": "a-1"})
            mod._correlate({"tenant_id": TENANT, "asset_id": "a-2"})
        assert published == []

    def test_expired_session_is_an_idempotent_noop(self, worker):
        mod, _table = worker
        published = []
        with patch.object(mod, "publish_event", lambda e: published.append(e)):
            mod._correlate({"upload_session_id": "gone", "tenant_id": TENANT, "asset_id": "a-1"})
        assert published == []

    def test_collection_intent_is_preserved_as_pending_actions(self, worker):
        mod, table = worker
        _seed_session(table, upload_id="up-2", metadata={"collectionId": "col-7"})
        with patch.object(mod, "publish_event", lambda e: None):
            mod._correlate({"upload_session_id": "up-2", "tenant_id": TENANT, "asset_id": "a-3"})
        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-2", "SK": "METADATA"})["Item"]
        assert row["pendingActions"] == [
            {"action": "collection-add", "collectionId": "col-7", "assetId": "a-3"}
        ]

    def test_duplicate_delivery_is_acknowledged_without_second_event(self, worker):
        """Idempotency: SQS at-least-once delivery must not double-notify."""
        mod, table = worker
        _seed_session(table, upload_id="up-dup")
        published = []

        # publish_event returns the event id on success and None on failure
        # (shared_utilities.events). The double MUST return a truthy id, or it
        # models a FAILED publish -- which is now deliberately retried.
        def _ok(event):
            published.append(event)
            return "evt-1"

        with patch.object(mod, "publish_event", _ok):
            detail = {"upload_session_id": "up-dup", "tenant_id": TENANT, "asset_id": "a-5"}
            mod._correlate(detail)
            mod._correlate(detail)  # redelivery
        assert len(published) == 1  # only the FIRST transition emits
        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-dup", "SK": "METADATA"})["Item"]
        assert row["assetId"] == "a-5"

    def test_failed_emission_is_retried_on_redelivery(self, worker):
        """publish_event swallows PutEvents errors and returns None.

        Correlation state must not be treated as 'notified' in that case, or the
        UploadRegistered event is lost silently with no retry -- the failure mode
        the missing events:PutEvents grant produced.
        """
        mod, table = worker
        _seed_session(table, upload_id="up-fail")
        attempts = []

        def _failing(event):
            attempts.append(event)
            return None  # emission failed

        detail = {"upload_session_id": "up-fail", "tenant_id": TENANT, "asset_id": "a-6"}
        with patch.object(mod, "publish_event", _failing):
            mod._correlate(detail)
            mod._correlate(detail)  # redelivery retries the lost emission
        assert len(attempts) == 2

        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-fail", "SK": "METADATA"})[
            "Item"
        ]
        assert "notifiedAt" not in row  # never marked notified
        assert row["assetId"] == "a-6"  # correlation still recorded

        # Once emission succeeds, the marker lands and redelivery stops emitting.
        with patch.object(mod, "publish_event", lambda e: "evt-ok"):
            mod._correlate(detail)
        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-fail", "SK": "METADATA"})[
            "Item"
        ]
        assert row["notifiedAt"]

    def test_record_handler_unwraps_eventbridge_envelope(self, worker):
        mod, table = worker
        _seed_session(table, upload_id="up-3")

        class _Record:
            body = (
                '{"detail-type": "AssetCreated", "detail": '
                '{"upload_session_id": "up-3", "tenant_id": "t-1", "asset_id": "a-4"}}'
            )

        with patch.object(mod, "publish_event", lambda e: None):
            mod._record_handler(_Record())
        row = table.get_item(Key={"PK": f"TENANT#{TENANT}#UPLOAD#up-3", "SK": "METADATA"})["Item"]
        assert row["assetId"] == "a-4"
