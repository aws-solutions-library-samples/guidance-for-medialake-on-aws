"""Unit tests for S3 Connector Handler.

Tests S3 event processing, classification via classifier module, and batch handling.
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

# Set environment variables before importing handler
os.environ["CONNECTOR_ID"] = "test-connector-123"
os.environ["TENANT_ID"] = "test-tenant-456"
os.environ["EVENT_BUS_NAME"] = "test-event-bus"
os.environ["POWERTOOLS_SERVICE_NAME"] = "s3-connector-test"
os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "MediaLake/Connectors"
# The connectors service always sets the worker's settings; an empty object is a
# connector with every setting at its default.
os.environ.setdefault("CONNECTOR_CONFIG", "{}")


def _registered_new_asset(method, path, body=None, timeout=10):
    """Asset Service fake: every POST /assets mints a new asset, everything else is 200."""
    if method == "POST" and path == "/assets":
        return 201, {"data": {"decision": "new_asset", "assetId": "a-new"}}
    return 200, {"data": {}}


class TestClassifierExtensionMap:
    """Tests for extension-based classification via classifier module."""

    def test_image_types(self):
        """Test image extension classification."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".jpg"][0] == "image"
        assert EXTENSION_MAP[".jpeg"][0] == "image"
        assert EXTENSION_MAP[".png"][0] == "image"
        assert EXTENSION_MAP[".gif"][0] == "image"
        assert EXTENSION_MAP[".webp"][0] == "image"

    def test_video_types(self):
        """Test video extension classification."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".mp4"][0] == "video"
        assert EXTENSION_MAP[".mov"][0] == "video"
        assert EXTENSION_MAP[".mkv"][0] == "video"

    def test_audio_types(self):
        """Test audio extension classification."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".mp3"][0] == "audio"
        assert EXTENSION_MAP[".wav"][0] == "audio"
        assert EXTENSION_MAP[".flac"][0] == "audio"

    def test_document_types(self):
        """Test document extension classification."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".pdf"][0] == "document"
        assert EXTENSION_MAP[".docx"][0] == "document"

    def test_3d_model_types(self):
        """Test 3D model extension classification."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".obj"][1] == "model/obj"
        assert EXTENSION_MAP[".gltf"][1] == "model/gltf+json"
        assert EXTENSION_MAP[".glb"][1] == "model/gltf-binary"
        # 3D assets classify to the closed mediaType "model" so pipeline
        # triggers can filter on detail.asset_type == "model".
        for ext in (".obj", ".fbx", ".gltf", ".glb", ".usdz", ".usd", ".ply"):
            assert EXTENSION_MAP[ext][0] == "model", ext

    def test_office_document_types(self):
        """Office formats classify as document (office pipeline trigger)."""
        from src.classifier import EXTENSION_MAP

        for ext in (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"):
            assert EXTENSION_MAP[ext][0] == "document", ext

    def test_mime_types(self):
        """Test MIME type values in extension map."""
        from src.classifier import EXTENSION_MAP

        assert EXTENSION_MAP[".jpg"][1] == "image/jpeg"
        assert EXTENSION_MAP[".mp4"][1] == "video/mp4"
        assert EXTENSION_MAP[".mp3"][1] == "audio/mpeg"
        assert EXTENSION_MAP[".pdf"][1] == "application/pdf"


class TestS3EventRecord:
    """Tests for S3EventRecord Pydantic model."""

    def test_parse_create_event(self):
        """Test parsing S3 object created event record."""
        from src.handler import S3EventRecord

        record = S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-01-08T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={
                "bucket": {"name": "test-bucket", "arn": "arn:aws:s3:::test-bucket"},
                "object": {"key": "uploads/photo.jpg", "size": 1024, "etag": "abc123"},
            },
        )

        assert record.bucket.name == "test-bucket"
        assert record.object.key == "uploads/photo.jpg"
        assert record.object.size == 1024
        assert record.eventName == "ObjectCreated:Put"

    def test_parse_delete_event(self):
        """Test parsing S3 object deleted event record."""
        from src.handler import S3EventRecord

        record = S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-01-08T12:00:00.000Z",
            eventName="ObjectRemoved:Delete",
            s3={
                "bucket": {"name": "test-bucket"},
                "object": {"key": "uploads/photo.jpg"},
            },
        )

        assert record.eventName == "ObjectRemoved:Delete"
        assert "Removed" in record.eventName

    @pytest.mark.parametrize("key", ["a+b.png", "100%25.png", "my file.jpg", "a%2Bb.png"])
    def test_eventbridge_key_is_not_decoded(self, key):
        """EventBridge keys are not URL-encoded: use them exactly as received."""
        from src.handler import S3EventRecord

        record = S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-01-08T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={"bucket": {"name": "test-bucket"}, "object": {"key": key}},
        )

        assert record.object.key == key


class TestFilenameFromKey:
    """Tests for filename extraction from S3 keys."""

    def test_simple_key(self):
        """Test simple filename extraction."""
        key = "photo.jpg"
        filename = key.rsplit("/", 1)[-1] if "/" in key else key
        assert filename == "photo.jpg"

    def test_nested_key(self):
        """Test nested path filename extraction."""
        key = "folder/subfolder/photo.jpg"
        filename = key.rsplit("/", 1)[-1] if "/" in key else key
        assert filename == "photo.jpg"

    def test_deep_nested_key(self):
        """Test deeply nested path filename extraction."""
        key = "a/b/c/d/e/file.txt"
        filename = key.rsplit("/", 1)[-1] if "/" in key else key
        assert filename == "file.txt"


class TestRecordHandler:
    """Tests for SQS record handling."""

    @pytest.fixture
    def mock_sqs_record(self):
        """Create a mock SQS record."""

        class MockSQSRecord:
            def __init__(self, body: str):
                self.message_id = "test-message-123"
                self.body = body

        return MockSQSRecord

    def test_process_create_event(self, mock_sqs_record):
        """Test processing S3 create event from SQS (EventBridge format)."""
        from src.handler import record_handler

        eventbridge_event = {
            "version": "0",
            "source": "aws.s3",
            "detail-type": "Object Created",
            "region": "us-east-1",
            "time": "2026-01-08T12:00:00Z",
            "detail": {
                "bucket": {"name": "test-bucket"},
                "object": {"key": "photo.jpg", "size": 1024, "etag": "abc123"},
            },
        }

        record = mock_sqs_record(json.dumps(eventbridge_event))
        result = record_handler(record)

        assert result["status"] == "success"
        assert len(result["results"]) == 1

    def test_process_non_s3_event(self, mock_sqs_record):
        """Test processing non-S3 event is skipped."""
        from src.handler import record_handler

        eventbridge_event = {
            "version": "0",
            "source": "custom.app",
            "detail-type": "CustomEvent",
            "region": "us-east-1",
            "detail": {},
        }

        record = mock_sqs_record(json.dumps(eventbridge_event))
        result = record_handler(record)

        assert result["status"] == "skipped"
        assert result["reason"] == "not_s3_event"

    def test_missing_detail_fields(self, mock_sqs_record):
        """Test handling S3 event with missing bucket/object detail."""
        from src.handler import record_handler

        eventbridge_event = {
            "version": "0",
            "source": "aws.s3",
            "detail-type": "Object Created",
            "region": "us-east-1",
            "detail": {},
        }

        record = mock_sqs_record(json.dumps(eventbridge_event))
        result = record_handler(record)

        assert result["status"] == "skipped"
        assert result["reason"] == "missing_detail_fields"

    def test_invalid_json(self, mock_sqs_record):
        """Test handling invalid JSON raises exception."""
        from src.handler import record_handler

        record = mock_sqs_record("not valid json")

        with pytest.raises(json.JSONDecodeError):
            record_handler(record)


class TestLambdaHandler:
    """Tests for main Lambda handler."""

    @pytest.fixture
    def mock_lambda_context(self):
        """Create a proper mock Lambda context."""

        class MockLambdaContext:
            function_name = "test-function"
            function_version = "$LATEST"
            invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
            memory_limit_in_mb = 256
            aws_request_id = "test-request-id"
            log_group_name = "/aws/lambda/test"
            log_stream_name = "2026/01/08/[$LATEST]abc123"

            @staticmethod
            def get_remaining_time_in_millis():
                return 30000

        return MockLambdaContext()

    @patch("src.handler.process_partial_response")
    def test_handler_calls_batch_processor(self, mock_process, mock_lambda_context):
        """Test handler invokes batch processor (with ASSET_SERVICE_URL set)."""
        import src.handler as h
        from src.handler import handler

        mock_process.return_value = {"batchItemFailures": []}

        event = {"Records": []}

        with patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"):
            result = handler(event, mock_lambda_context)

        mock_process.assert_called_once()
        assert result == {"batchItemFailures": []}

    def test_handler_fails_fast_when_asset_service_url_unset(self, mock_lambda_context):
        """The Worker aborts (fail-fast) when ASSET_SERVICE_URL is unset —
        the batch is not silently acked, so messages stay on the queue."""
        import src.handler as h
        from src.handler import handler

        with patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""), pytest.raises(RuntimeError):
            handler({"Records": []}, mock_lambda_context)

    def test_handler_fails_fast_without_its_settings(self, mock_lambda_context):
        """Without CONNECTOR_CONFIG the Worker would ingest every key, ignoring the
        connector's filter — it refuses the batch instead, leaving it on the queue."""
        import src.handler as h
        from src.handler import handler

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", None),
            pytest.raises(RuntimeError, match="CONNECTOR_CONFIG"),
        ):
            handler({"Records": []}, mock_lambda_context)


class TestConnectorConfig:
    """The worker reads its declared settings from CONNECTOR_CONFIG."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ('{"dedupStrategy": "prevent"}', {"dedupStrategy": "prevent"}),
            ("{}", {}),
            ("", None),
            ("not json", None),
            ('["a list"]', None),
        ],
    )
    def test_the_settings_are_a_json_object_or_nothing(self, raw, expected):
        import src.handler as h

        with patch.dict(os.environ, {"CONNECTOR_CONFIG": raw}):
            assert h._load_connector_config() == expected

    def test_the_key_filter_comes_from_the_settings(self):
        import src.handler as h

        record = h.S3EventRecord(
            eventName="ObjectCreated:Put",
            eventTime="2026-03-14T12:00:00Z",
            awsRegion="us-east-1",
            s3={"bucket": {"name": "b"}, "object": {"key": "other/x.mp4", "size": 10}},
        )
        calls = []
        with (
            patch.object(
                h.worker_runtime, "CONNECTOR_CONFIG", {"prefixFilter": {"include": ["media/"], "exclude": []}}
            ),
            patch.object(
                h.asset_client, "_asset_service_request", side_effect=lambda *a, **k: calls.append(a)
            ),
        ):
            result = h.handle_object_created(record)
        assert result == {"action": "skipped", "reason": "prefix_filter", "key": "other/x.mp4"}
        assert calls == []


# =============================================================================
# 3.0.0 neutral location contract
# =============================================================================


class _FakeS3:
    """Minimal S3 client stub for _acquire_checksum (returns a CRC64NVME checksum)."""

    def get_object_attributes(self, **kwargs):
        return {"ETag": "etag-abc", "Checksum": {"ChecksumCRC64NVME": "crc64-value"}}

    def head_object(self, **kwargs):
        # Still used by _current_storage_class (storage class lookup).
        return {"ETag": '"etag-abc"', "ChecksumCRC64NVME": "crc64-value"}

    def get_object_tagging(self, **kwargs):
        return {"TagSet": []}


class _FakeEvents:
    """Captures put_events Entries for assertion."""

    def __init__(self):
        self.entries = []

    def put_events(self, Entries):  # noqa: N803 — boto3 kwarg name
        self.entries.extend(Entries)
        return {"FailedEntryCount": 0}


class TestNeutralStorageLocation:
    """B2/B3/B4 — provider-agnostic storage_location contract for 3.0.0."""

    def _make_record(self):
        from src.handler import S3EventRecord

        return S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={
                "bucket": {"name": "b"},
                "object": {"key": "dir/x.mp4", "size": 2048, "etag": "etag-abc"},
            },
        )

    def test_storage_location_helper(self):
        """_storage_location renders s3:// URI + locator, omitting null members."""
        from src.handler import _storage_location

        loc = _storage_location("b", "dir/x.mp4", region="us-west-2")
        assert loc == {
            # 3.6.0: the asset service addresses the object by this connector's root.
            "rootId": "test-connector-123",
            "key": "dir/x.mp4",
            "provider": "s3",
            "uri": "s3://b/dir/x.mp4",
            "locator": {"bucket": "b", "key": "dir/x.mp4", "region": "us-west-2"},
        }

        full = _storage_location(
            "b", "k", region="us-west-2", account_id="123", version_id="v1"
        )
        assert full["locator"] == {
            "bucket": "b",
            "key": "k",
            "region": "us-west-2",
            "accountId": "123",
            "versionId": "v1",
        }

        minimal = _storage_location("b", "k")
        assert minimal["locator"] == {"bucket": "b", "key": "k"}

    def test_post_body_uses_four_axis_register(self):
        """3.0.0 registers via a single POST /assets with a four-axis body
        (camelCase storageLocation + classification{mediaType,format,grouping})."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "new-asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        posts = [c for c in calls if c[0] == "POST" and c[1] == "/assets"]
        assert len(posts) == 1
        body = posts[0][2]
        assert "s3_location" not in body and "storage_location" not in body
        # 3.6.0: root and key only; the asset service derives bucket and URI.
        assert body["storageLocation"] == {
            "rootId": "test-connector-123",
            "key": "dir/x.mp4",
            "storageClass": "STANDARD",
        }
        assert body["classification"]["mediaType"] == "video"
        assert body["classification"]["format"] == "mp4"
        assert body["classification"]["grouping"] == "standalone"
        assert body["source"] == "connector"
        assert body["connectorId"] == "test-connector-123"
        # Object size is forwarded so the Asset Service records size_bytes on the
        # representation (otherwise the asset shows no size).
        assert body["size"] == 2048

    def test_the_events_etag_is_recorded_not_the_objects_current_one(self):
        """4.1.1: the ETag the event names is the version this registration is about; the
        object may already hold another by the time the Worker reads its attributes."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "new-asset"}}

        record = self._make_record()
        record.s3["object"]["etag"] = "etag-of-the-event"
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(record)

        posts = [c for c in calls if c[0] == "POST" and c[1] == "/assets"]
        assert posts[0][2]["eTag"] == "etag-of-the-event"

    def test_modify_replay_override_feeds_post_assets(self):
        """A replayed message's _overrides correct the classification + dedup that
        feed POST /assets, overriding what the Worker would otherwise classify."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "a"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "document",
                    "format": "pdf",
                    "mimeType": "application/pdf",
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(
                self._make_record(),
                overrides={
                    "classification": {"mediaType": "image", "format": "tiff"},
                    "dedup": {"strategy": "link_and_review"},
                },
            )

        body = next(c[2] for c in calls if c[0] == "POST" and c[1] == "/assets")
        # Override wins over classify_object's "document/pdf".
        assert body["classification"]["mediaType"] == "image"
        assert body["classification"]["format"] == "tiff"
        assert body["dedupStrategy"] == "link_and_review"

    def test_post_body_includes_real_storage_class(self):
        """3.0.0 captures the object's REAL S3 storage class (HeadObject) on Object Created and
        forwards it as storageLocation.storageClass — so effective_storage_class reflects reality
        and a copy-object class change can be reconciled on the NO_OP re-ingest path."""
        import src.handler as h

        class _S3Glacier:
            def head_object(self, **kwargs):
                return {
                    "ETag": '"etag-abc"',
                    "ChecksumCRC64NVME": "crc64-value",
                    "StorageClass": "GLACIER_IR",
                }

            def get_object_tagging(self, **kwargs):
                return {"TagSet": []}

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "new-asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3Glacier()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        posts = [c for c in calls if c[0] == "POST" and c[1] == "/assets"]
        assert len(posts) == 1
        assert posts[0][2]["storageLocation"]["storageClass"] == "GLACIER_IR"

    def test_post_body_storage_class_defaults_standard_when_omitted(self):
        """S3 omits StorageClass from HeadObject for STANDARD objects -> forward STANDARD."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        posts = [c for c in calls if c[0] == "POST" and c[1] == "/assets"]
        assert posts[0][2]["storageLocation"]["storageClass"] == "STANDARD"

    def test_create_path_makes_no_by_location_lookup(self):
        """3.0.0 create path submits one register POST and does NO by-location GET
        (the decision rule dedups server-side, keyed on the canonical storage_uri)."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "new-asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        assert not [
            c for c in calls if c[0] == "GET"
        ]  # no by-location lookup on create
        assert [c for c in calls if c[0] == "POST" and c[1] == "/assets"]

    def test_register_submits_once_server_decides(self):
        """3.0.0: the connector submits ONE register call regardless of whether the
        object already exists — the decision rule returns no_op / new_version
        server-side; the connector does NOT branch to a client-side PATCH/replace.
        """
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            # server decides the object already exists -> no_op
            return 200, {"data": {"decision": "no_op", "assetId": "ast-existing"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        # exactly one register POST; no client-side PATCH or files/replace branching
        assert len([c for c in calls if c[0] == "POST" and c[1] == "/assets"]) == 1
        assert not [c for c in calls if c[0] == "PATCH"]
        assert not [c for c in calls if "files/replace" in c[1]]

    def test_create_path_fetches_and_forwards_object_tags(self):
        """handle_object_created fetches S3 object tags and forwards them in the register
        body, so the decision rule can route reconcile/derivative/purpose server-side."""
        import src.handler as h

        class _S3WithTags:
            def head_object(self, **kw):
                return {}

            def get_object_tagging(self, **kw):
                return {
                    "TagSet": [
                        {"Key": "medialake-representation-purpose", "Value": "master"}
                    ]
                }

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "a1"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3WithTags()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(self._make_record())

        posts = [c for c in calls if c[0] == "POST" and c[1] == "/assets"]
        assert len(posts) == 1
        assert posts[0][2]["objectTags"]["medialake-representation-purpose"] == "master"

    def test_ingest_posts_single_register_with_object_tags(self):
        """_ingest_to_asset_service makes one POST /assets and propagates
        objectTags (for the decision rule's tag-based routing) when present."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "a1"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_ID", "conn-1"),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h._ingest_to_asset_service(
                {
                    "storageLocation": h._storage_location("b", "k.mp4"),
                    "checksum": {"algorithm": "CRC64NVME", "value": "abc"},
                    "classification": {
                        "mediaType": "video",
                        "format": "mp4",
                        "container_format": "mp4",
                    },
                    "objectTags": {"medialake-representation-purpose": "master"},
                }
            )

        assert len(calls) == 1
        method, path, body = calls[0]
        assert method == "POST" and path == "/assets"
        assert body["checksum"]["algorithm"] == "CRC64NVME"
        assert body["connectorId"] == "conn-1"
        assert body["objectTags"]["medialake-representation-purpose"] == "master"

    def test_ingested_event_uses_storage_location(self):
        """ObjectIngested event detail is snake_case (storage_location) + asset_type."""
        import src.handler as h

        fake_events = _FakeEvents()

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.asset_client, "_asset_service_request", side_effect=_registered_new_asset),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
        ):
            result = h.handle_object_created(self._make_record())

        # Internal result key renamed
        assert "s3Location" not in result
        assert result["storageLocation"]["uri"] == "s3://b/dir/x.mp4"
        assert result["storageLocation"]["provider"] == "s3"

        # Published event detail — Media Lake service events are snake_case.
        assert len(fake_events.entries) == 1
        detail = json.loads(fake_events.entries[0]["Detail"])
        assert fake_events.entries[0]["DetailType"] == "ObjectIngested"
        assert "s3Location" not in detail
        assert "storageLocation" not in detail  # no camelCase leak
        assert detail["storage_location"]["uri"] == "s3://b/dir/x.mp4"
        assert detail["storage_location"]["locator"]["bucket"] == "b"
        # snake_case envelope + asset_type/asset_sub_type so pipeline EventBridge
        # triggers (which filter detail.tenant_id / asset_type) actually match.
        assert detail["tenant_id"] == h.TENANT_ID
        assert detail["connector_id"] == h.worker_runtime.CONNECTOR_ID
        assert detail["asset_type"] == "video"
        assert detail["asset_sub_type"] == "mp4"

    def test_grouping_candidate_emitted_for_multi_file_set(self):
        """A multi-file member emits GroupingCandidateDetected (advisory,
        emit-only) in addition to ObjectIngested — the connector never coalesces."""
        import src.handler as h

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.asset_client, "_asset_service_request", side_effect=_registered_new_asset),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mxf",
                    "grouping": "package_member",
                    "groupKey": "imf/title/",
                    "mimeType": "video/mxf",
                },
            ),
        ):
            h.handle_object_created(self._make_record())

        types = [e["DetailType"] for e in fake_events.entries]
        assert "ObjectIngested" in types
        assert "GroupingCandidateDetected" in types
        grouping_entry = next(
            e
            for e in fake_events.entries
            if e["DetailType"] == "GroupingCandidateDetected"
        )
        detail = json.loads(grouping_entry["Detail"])
        assert detail["grouping"] == "package_member"
        assert detail["group_key"] == "imf/title/"
        assert detail["tenant_id"] == h.TENANT_ID

    def test_standalone_object_emits_no_grouping_candidate(self):
        """A standalone object never emits GroupingCandidateDetected."""
        import src.handler as h

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "grouping": "standalone",
                    "mimeType": "video/mp4",
                },
            ),
        ):
            h.handle_object_created(self._make_record())

        types = [e["DetailType"] for e in fake_events.entries]
        assert "GroupingCandidateDetected" not in types

    def test_ingested_event_stamps_asset_id_and_keeps_api_camelcase(self):
        """ObjectIngested stamps the minted asset_id (from the POST /assets decision
        response) so the source-media-info node can write technical metadata back;
        the asset-service request BODY stays camelCase (REST contract, not an event)."""
        import src.handler as h

        posts = []

        def fake_request(method, path, body=None, timeout=10):
            posts.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "ast-xyz"}}

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
        ):
            h.handle_object_created(self._make_record())

        # Event (snake_case) carries the minted asset_id + asset_type.
        detail = json.loads(fake_events.entries[0]["Detail"])
        assert detail["asset_id"] == "ast-xyz"
        assert detail["asset_type"] == "video"
        assert detail["storage_location"]["uri"] == "s3://b/dir/x.mp4"
        assert detail["tenant_id"] == h.TENANT_ID
        # The asset-service POST body stays camelCase (it is an API request, not an event).
        post_bodies = [b for (m, p, b) in posts if p == "/assets"]
        assert post_bodies and "storageLocation" in post_bodies[0]

    def test_non_2xx_asset_service_response_suppresses_object_ingested(self):
        """3.0.1: a terminal 4xx from POST /assets means the asset was never
        registered — ObjectIngested must NOT publish at all. An asset-less event
        can only produce one guaranteed NodePermanentError execution per matching
        pipeline ("Missing or unresolved asset_id")."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            # Server rejects the ingest (e.g. validation error) — note a stray
            # assetId in the error body must still be ignored.
            return 409, {"data": {"assetId": "ast-should-be-ignored"}}

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(h.failure_store, "write_terminal_failure", return_value=True),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
        ):
            result = h.handle_object_created(self._make_record())

        # The non-2xx ingest branch was actually exercised (POST /assets happened).
        assert [(m, p) for (m, p, _b) in calls if m == "POST" and p == "/assets"] == [
            ("POST", "/assets")
        ]
        # No ObjectIngested — nothing entered the catalog.
        assert [e["DetailType"] for e in fake_events.entries] == []
        assert result["decision"] == "terminal_rejected"

    def test_terminal_4xx_writes_human_review_and_acks(self):
        """A terminal 4xx writes DIRECTLY to Human Review + acks (no raise)."""
        import src.handler as h

        def fake_request(method, path, body=None, timeout=10):
            return 422, {"error": {"code": "VALIDATION_ERROR"}}

        writes = []
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.failure_store,
                "write_terminal_failure",
                side_effect=lambda **kw: writes.append(kw) or True,
            ),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
        ):
            # Does not raise — the message is acked after the Human Review write.
            h.handle_object_created(self._make_record())

        assert len(writes) == 1
        assert writes[0]["error_code"] == "VALIDATION_ERROR"
        assert writes[0]["storage_uri"] == "s3://b/dir/x.mp4"

    def test_terminal_4xx_raises_when_human_review_write_fails(self):
        """If the Human Review write fails, the batch item fails (Tier-1 catches it) — no drop."""
        import src.handler as h

        def fake_request(method, path, body=None, timeout=10):
            return 422, {"error": {"code": "VALIDATION_ERROR"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.failure_store,
                "write_terminal_failure",
                side_effect=RuntimeError("no table"),
            ),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
            pytest.raises(h.AssetServiceIngestError),
        ):
            h.handle_object_created(self._make_record())

    def test_retryable_4xx_raises_for_retry(self):
        """A 429 (throttling) is retryable — raise so the SQS record redrives, not escalates."""
        import src.handler as h

        def fake_request(method, path, body=None, timeout=10):
            return 429, {"error": {"code": "THROTTLED"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
            pytest.raises(h.AssetServiceIngestError),
        ):
            h.handle_object_created(self._make_record())

    def test_publish_event_handles_failed_entry_count(self):
        """A non-zero FailedEntryCount from put_events must not raise — publishing is
        fire-and-forget, so a dropped event is logged, not propagated to the handler."""
        import src.handler as h

        class _FailingEvents:
            def __init__(self):
                self.entries = []

            def put_events(self, Entries):  # noqa: N803 — boto3 kwarg name
                self.entries.extend(Entries)
                return {
                    "FailedEntryCount": 1,
                    "Entries": [{"ErrorCode": "InternalFailure"}],
                }

        failing = _FailingEvents()
        with patch.object(h.worker_runtime, "_get_events_client", return_value=failing):
            # Must not raise despite the failed entry.
            h._publish_connector_event(
                "ObjectIngested", {"storageLocation": {"uri": "s3://b/k"}}
            )
        assert len(failing.entries) == 1

    def test_delete_event_uses_storage_location(self):
        """AssetDeleted event detail is snake_case (storage_location)."""
        import src.handler as h
        from src.handler import S3EventRecord

        fake_events = _FakeEvents()
        record = S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="ObjectRemoved:Delete",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4"}},
        )

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
        ):
            result = h.handle_object_deleted(record)

        assert "s3Location" not in result
        assert result["storageLocation"]["uri"] == "s3://b/dir/x.mp4"
        assert len(fake_events.entries) == 1
        detail = json.loads(fake_events.entries[0]["Detail"])
        assert "s3Location" not in detail
        assert "storageLocation" not in detail
        assert detail["storage_location"]["uri"] == "s3://b/dir/x.mp4"
        assert detail["deletion_source"] == "user"

    def test_no_storage_service_url_reference(self):
        """B4 — the dormant STORAGE_SERVICE_URL hook is fully removed."""
        from pathlib import Path

        import src.handler as h

        handler_src = Path(h.__file__).read_text()
        assert "STORAGE_SERVICE_URL" not in handler_src
        assert not hasattr(h, "STORAGE_SERVICE_URL")

    def test_ingest_forwards_dedup_strategy(self):
        """_ingest_to_asset_service passes dedupStrategy to /assets
        when CONNECTOR_CONFIG carries a non-default dedupStrategy."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_ID", "conn-1"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {"dedupStrategy": "link_auto_accept"}),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h._ingest_to_asset_service(
                {
                    "storageLocation": h._storage_location("b", "k.mp4"),
                    "classification": {"mediaType": "video", "subtype": "video/mp4"},
                }
            )

        assert calls[0][2]["dedupStrategy"] == "link_auto_accept"

    def test_ingest_forwards_independent_copy_strategy(self):
        """independent_copy MUST be forwarded: an absent strategy resolves to the
        server default link_and_review, so omitting it made independent_copy
        unreachable — every same-content ingest quarantined instead of minting a
        standalone copy."""
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_ID", "conn-1"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {"dedupStrategy": "independent_copy"}),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h._ingest_to_asset_service(
                {
                    "storageLocation": h._storage_location("b", "k.mp4"),
                    "classification": {"mediaType": "video", "subtype": "video/mp4"},
                }
            )

        assert calls[0][2]["dedupStrategy"] == "independent_copy"

    def test_per_location_patch_on_storage_event(self):
        """Storage-lifecycle events resolve the landed Location via by-location (unwrapping
        the {data:...} envelope) and issue ONE per-Location PATCH with the change
        discriminator plus a valid storageClass (from HeadObject)."""
        import src.handler as h
        from src.handler import S3EventRecord

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            if method == "GET":
                return 200, {
                    "data": {
                        "assetId": "a1",
                        "representationId": "r1",
                        "componentId": "c1",
                        "locationId": "loc-1",
                    }
                }
            return 200, {}

        class _S3Glacier:
            def head_object(self, **kw):
                return {"StorageClass": "GLACIER"}

        record = S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="LifecycleTransition",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4"}},
        )

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3Glacier()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_lifecycle_transition(record)

        patches = [c for c in calls if c[0] == "PATCH"]
        assert len(patches) == 1
        _method, path, body = patches[0]
        assert path == "/assets/a1/locations/loc-1"
        assert body == {"change": "storage-class", "storageClass": "GLACIER"}

    def test_delete_marks_location_deleted_per_location(self):
        """Permanent delete marks the landed Location deleted via the per-Location PATCH
        (change=mark-deleted) — it does NOT delete the whole asset, which may have other
        Locations."""
        import src.handler as h
        from src.handler import S3EventRecord

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            if method == "GET":
                return 200, {"data": {"assetId": "a1", "locationId": "loc-1"}}
            return 200, {}

        record = S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="ObjectRemoved:Delete",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4"}},
        )

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_deleted(record)

        patches = [c for c in calls if c[0] == "PATCH"]
        assert len(patches) == 1
        _method, path, body = patches[0]
        assert path == "/assets/a1/locations/loc-1"
        assert body == {"change": "mark-deleted"}

    def test_tag_change_emits_event_without_asset_patch(self):
        """Object-tag changes are emitted as AssetTagsSynced for downstream
        reconciliation; the connector does NOT PATCH the asset. Connector key->value
        object tags are the asset's source_tags (set at registration) — there is no
        per-object tags endpoint for them (/assets/{id}/tags is editorial labels)."""
        import src.handler as h
        from src.handler import S3EventRecord

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 200, {}

        class _S3Tags:
            def get_object_tagging(self, **kw):
                return {"TagSet": [{"Key": "team", "Value": "marketing"}]}

        fake_events = _FakeEvents()
        record = S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="ObjectTagging:Put",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4"}},
        )

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3Tags()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_tags_put(record)

        # No asset-service interaction at all (no by-location GET, no tags PATCH).
        assert calls == []
        # The change is still surfaced as an event for downstream reconciliation.
        assert len(fake_events.entries) == 1
        assert fake_events.entries[0]["DetailType"] == "AssetTagsSynced"
        detail = json.loads(fake_events.entries[0]["Detail"])
        assert detail["tag_operation"] == "put"
        assert detail["tag_count"] == 1


# =============================================================================
# 3.0.0 checksum acquisition — CRC64NVME-only (no waterfall)
# =============================================================================
class TestAcquireChecksum:
    """S3 uses CRC64NVME as the only dedup algorithm; ETag is captured, never a checksum."""

    def test_crc64nvme_is_used(self):
        import src.handler as h

        class _S3:
            def get_object_attributes(self, **kw):
                return {"ETag": "e1", "Checksum": {"ChecksumCRC64NVME": "crc64=="}}

        with patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3()):
            r = h._acquire_checksum("b", "k")
        assert r["algorithm"] == "CRC64NVME"
        assert r["value"] == "crc64=="
        assert r["eTag"] == "e1"

    def test_no_waterfall_when_crc64nvme_absent(self):
        """A CRC32C/SHA256-only object yields NO checksum value — the waterfall is gone.

        The ETag is still captured for diagnostics but is never used as a checksum.
        """
        import src.handler as h

        class _S3:
            def get_object_attributes(self, **kw):
                return {
                    "ETag": "e2",
                    "Checksum": {"ChecksumCRC32C": "c32", "ChecksumSHA256": "s256"},
                }

        with patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3()):
            r = h._acquire_checksum("b", "k")
        assert r["algorithm"] is None
        assert r["value"] is None
        assert r["eTag"] == "e2"

    def test_get_object_attributes_failure_yields_no_checksum(self):
        """A GetObjectAttributes failure degrades to no checksum (registration not blocked)."""
        import src.handler as h

        class _S3:
            def get_object_attributes(self, **kw):
                raise RuntimeError("access denied")

        with patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3()):
            r = h._acquire_checksum("b", "k")
        assert r["algorithm"] is None
        assert r["value"] is None


class TestIdempotencyKey:
    """Writes carry a deterministic Idempotency-Key."""

    def test_key_is_stable_for_same_object_version(self):
        import src.handler as h

        body = {"storageLocation": {"uri": "s3://b/k.mp4"}, "eTag": "abc"}
        # Same operation + object version -> same key (a 90-day-later replay reuses it).
        assert h._idempotency_key("POST", "/assets", body) == h._idempotency_key(
            "POST", "/assets", body
        )

    def test_key_differs_for_new_object_version(self):
        import src.handler as h

        v1 = {"storageLocation": {"uri": "s3://b/k.mp4"}, "eTag": "abc"}
        v2 = {"storageLocation": {"uri": "s3://b/k.mp4"}, "eTag": "def"}
        assert h._idempotency_key("POST", "/assets", v1) != h._idempotency_key(
            "POST", "/assets", v2
        )

    def test_patch_key_keyed_by_change_discriminator(self):
        import src.handler as h

        p1 = {"change": "mark-deleted"}
        p2 = {"change": "storage-class"}
        path = "/assets/a1/locations/l1"
        assert h._idempotency_key("PATCH", path, p1) != h._idempotency_key(
            "PATCH", path, p2
        )

    def test_write_request_sends_idempotency_key_header(self):
        import os
        from unittest.mock import patch

        import src.handler as h

        captured = {}

        class _Resp:
            status = 201

            def read(self):
                return b'{"data": {"decision": "new_asset", "assetId": "a1"}}'

        def _fake_urlopen(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _Resp()

        creds = {
            "AWS_ACCESS_KEY_ID": "AKIATEST",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.dict(os.environ, creds),
            patch("urllib.request.urlopen", _fake_urlopen),
        ):
            status, _ = h.asset_client._asset_service_request(
                "POST",
                "/assets",
                {"storageLocation": {"uri": "s3://b/k.mp4"}, "eTag": "abc"},
            )
        assert status == 201
        assert "idempotency-key" in captured["headers"]

    def test_get_request_has_no_idempotency_key(self):
        import os
        from unittest.mock import patch

        import src.handler as h

        captured = {}

        class _Resp:
            status = 200

            def read(self):
                return b"{}"

        def _fake_urlopen(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _Resp()

        creds = {
            "AWS_ACCESS_KEY_ID": "AKIATEST",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.dict(os.environ, creds),
            patch("urllib.request.urlopen", _fake_urlopen),
        ):
            h.asset_client._asset_service_request("GET", "/assets/by-location?storageUri=x")
        assert "idempotency-key" not in captured["headers"]


class TestIngestionResilienceLocks:
    """Verify/lock (prefix skip, not dead-letter) and 3.9 (partial-batch retry)."""

    def _record(self):
        import src.handler as h

        return h.S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-01-08T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4", "size": 10}},
        )

    def test_prefix_excluded_object_is_skipped_not_dead_lettered(self):
        """A prefix-excluded object is a logged skip — no POST, no raise (not DLQ)."""
        import src.handler as h

        calls = []
        with (
            patch.object(h.prefix_filter, "matches_prefix_filter", return_value=False),
            patch.object(
                h.asset_client, "_asset_service_request", side_effect=lambda *a, **k: calls.append(a)
            ),
        ):
            result = h.handle_object_created(self._record())
        assert result["action"] == "skipped"
        assert result["reason"] == "prefix_filter"
        assert calls == []  # never called the Asset Service — not dead-lettered

    def test_transient_5xx_raises_for_partial_batch_retry(self):
        """A transient 5xx raises AssetServiceIngestError so the SQS record
        is reported as a partial-batch failure and redriven (never silently dropped)."""
        import src.handler as h

        def fake_request(method, path, body=None, timeout=10):
            return 503, {}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
            pytest.raises(h.AssetServiceIngestError),
        ):
            h.handle_object_created(self._record())


class TestAsyncChecksumEnqueue:
    """When the native CRC64NVME is absent the Worker enqueues an async compute."""

    def _record(self):
        import src.handler as h

        return h.S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-01-08T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={"bucket": {"name": "b"}, "object": {"key": "dir/x.mp4", "size": 10}},
        )

    class _NoChecksumS3:
        def get_object_attributes(self, **kw):
            return {"ETag": "e1"}  # no Checksum block → hashless

        def head_object(self, **kw):
            return {}

        def get_object_tagging(self, **kw):
            return {"TagSet": []}

    def test_enqueues_compute_when_checksum_absent(self):
        import src.handler as h

        sqs = MagicMock()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.checksum_gate, "CHECKSUM_COMPUTE_QUEUE_URL", "https://sqs/compute"),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=self._NoChecksumS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.worker_runtime, "_get_sqs_client", return_value=sqs),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
        ):
            h.handle_object_created(self._record())
        sqs.send_message.assert_called_once()
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["bucket"] == "b"
        assert body["key"] == "dir/x.mp4"

    def test_no_enqueue_when_checksum_present(self):
        import src.handler as h

        sqs = MagicMock()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.checksum_gate, "CHECKSUM_COMPUTE_QUEUE_URL", "https://sqs/compute"),
            patch.object(
                h.worker_runtime, "_get_s3_client", return_value=_FakeS3()
            ),  # returns a CRC64NVME
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.worker_runtime, "_get_sqs_client", return_value=sqs),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
        ):
            h.handle_object_created(self._record())
        sqs.send_message.assert_not_called()

    def test_no_enqueue_when_queue_not_configured(self):
        import src.handler as h

        sqs = MagicMock()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", ""),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.checksum_gate, "CHECKSUM_COMPUTE_QUEUE_URL", ""),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=self._NoChecksumS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(h.worker_runtime, "_get_sqs_client", return_value=sqs),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                },
            ),
        ):
            h.handle_object_created(self._record())
        sqs.send_message.assert_not_called()


class TestConnectorScopedMetrics:
    """Worker metrics carry a connector-scoped identity + realtime/sync origin."""

    def test_default_dimensions_are_connector_scoped(self):
        import handler

        # CONNECTOR_ID / TENANT_ID were set in the environment before import, so every
        # emitted metric is addressable by connector + tenant under MediaLake/Connectors.
        dims = handler.metrics.default_dimensions
        assert dims.get("ConnectorId") == "test-connector-123"
        assert dims.get("TenantId") == "test-tenant-456"

    def test_origin_realtime_for_ingestion_queue(self):
        import handler

        event = {
            "Records": [
                {
                    "eventSourceARN": "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-abc-ingestion"
                }
            ]
        }
        assert handler._origin_for_event(event) == "realtime"

    def test_origin_sync_for_sync_queue(self):
        import handler

        event = {
            "Records": [
                {
                    "eventSourceARN": "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-abc-sync"
                }
            ]
        }
        assert handler._origin_for_event(event) == "sync"

    def test_origin_defaults_realtime_when_absent(self):
        import handler

        assert handler._origin_for_event({}) == "realtime"
        assert handler._origin_for_event({"Records": [{}]}) == "realtime"


class TestSyncOriginPropagation:
    """Sync-relayed messages are processed and their failures carry origin=sync."""

    @pytest.fixture
    def sync_relayed_record(self):
        """An SQS record shaped exactly like the sync relay's simulated EventBridge event."""

        class MockSQSRecord:
            def __init__(self, body: str):
                self.message_id = "sync-msg-1"
                self.body = body
                # Relayed messages arrive on the realtime ingestion queue.
                self.event_source_arn = (
                    "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-abc-ingestion"
                )

        body = {
            "detail-type": "Object Created",
            "source": "aws.s3",
            "region": "us-east-1",
            "time": "2026-07-12T12:00:00Z",
            "_origin": "sync",
            "detail": {
                "bucket": {"name": "test-bucket"},
                "object": {"key": "backfill/clip.mp4", "size": 10, "etag": "e-1"},
            },
        }
        return MockSQSRecord(json.dumps(body))

    def test_sync_relayed_message_is_processed_not_skipped(self, sync_relayed_record):
        """The relay emits source=aws.s3 so the Worker must NOT skip it as not_s3_event."""
        from src.handler import record_handler

        result = record_handler(sync_relayed_record)
        assert result["status"] == "success"

    def test_explicit_origin_marker_wins_over_queue_arn(self, sync_relayed_record):
        """A sync backfill relayed onto the realtime queue is still logged origin=sync."""
        from unittest.mock import patch

        from src import handler as h

        with patch.object(h, "_log_invocation") as mock_log:
            h.record_handler(sync_relayed_record)
        assert mock_log.call_args.args[1] == "sync"

    def test_terminal_failure_files_human_review_with_sync_origin(self, monkeypatch):
        """A terminal 4xx during a sync-origin ingest writes origin=sync to Human Review."""
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.worker_runtime, "ASSET_SERVICE_URL", "https://api.example.com")
        monkeypatch.setattr(
            h.asset_client,
            "_asset_service_request",
            lambda *a, **k: (403, {"errorCode": "ACCESS_DENIED"}),
        )
        monkeypatch.setattr(h.breaker, "guard", lambda: None)
        monkeypatch.setattr(h.breaker, "on_success", lambda: None)
        write = MagicMock(return_value=True)
        monkeypatch.setattr(h.failure_store, "write_terminal_failure", write)

        result = {
            "storageLocation": h._storage_location("b", "k.mp4"),
            "classification": {
                "mediaType": "video",
                "format": "mp4",
                "grouping": "standalone",
            },
        }
        assert h._ingest_to_asset_service(result, origin="sync") == (
            None,
            "terminal_rejected",
        )
        assert write.call_args.kwargs["origin"] == "sync"

    def test_terminal_failure_defaults_to_realtime_origin(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.worker_runtime, "ASSET_SERVICE_URL", "https://api.example.com")
        monkeypatch.setattr(
            h.asset_client,
            "_asset_service_request",
            lambda *a, **k: (403, {"errorCode": "ACCESS_DENIED"}),
        )
        monkeypatch.setattr(h.breaker, "guard", lambda: None)
        monkeypatch.setattr(h.breaker, "on_success", lambda: None)
        write = MagicMock(return_value=True)
        monkeypatch.setattr(h.failure_store, "write_terminal_failure", write)

        result = {
            "storageLocation": h._storage_location("b", "k2.mp4"),
            "classification": {
                "mediaType": "video",
                "format": "mp4",
                "grouping": "standalone",
            },
        }
        assert h._ingest_to_asset_service(result) == (None, "terminal_rejected")
        assert write.call_args.kwargs["origin"] == "realtime"


class TestSourceServiceHeader:
    """The custom authorizer's IAM strategy resolves internal callers
    from X-Source-Service; without it every Worker call fails closed as 401."""

    def test_asset_service_request_carries_source_service_header(self):
        import os
        from unittest.mock import patch

        import src.handler as h

        captured = {}

        class _Resp:
            status = 200

            def read(self):
                return b'{"data": {}}'

        def _fake_urlopen(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _Resp()

        creds = {
            "AWS_ACCESS_KEY_ID": "AKIATEST",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.dict(os.environ, creds),
            patch("urllib.request.urlopen", _fake_urlopen),
        ):
            status, _ = h.asset_client._asset_service_request(
                "POST", "/assets", {"storageLocation": {"uri": "s3://b/k.mp4"}}
            )
        assert status == 200
        assert captured["headers"].get("x-source-service") == "connector-worker"

    def test_asset_service_request_carries_a_signed_identity_proof(self):
        """The authorizer identifies the Worker from its identity proof, never from a
        header: a presigned GetCallerIdentity bound to the API host, inside SigV4."""
        import os
        from unittest.mock import patch
        from urllib.parse import parse_qs

        import identity_proof
        import src.handler as h

        identity_proof.clear_identity_proof_cache()
        captured = {}

        class _Resp:
            status = 200

            def read(self):
                return b'{"data": {}}'

        def _fake_urlopen(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _Resp()

        creds = {
            "AWS_ACCESS_KEY_ID": "AKIATEST",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/v1"),
            patch.dict(os.environ, creds),
            patch("urllib.request.urlopen", _fake_urlopen),
        ):
            status, _ = h.asset_client._asset_service_request(
                "POST", "/assets", {"storageLocation": {"uri": "s3://b/k.mp4"}}
            )
        assert status == 200
        query = parse_qs(captured["headers"]["x-ml-identity-proof"])
        assert query["Action"] == ["GetCallerIdentity"]
        assert query["X-Amz-SignedHeaders"] == ["host;x-ml-audience"]
        signed = captured["headers"]["authorization"].split("SignedHeaders=")[1].split(",")[0]
        assert "x-ml-identity-proof" in signed.split(";")


class TestDeleteRestoreReconciliation:
    """Delete/restore reconciliation: 'Object Deleted' must
    disambiguate marker creation
    from permanent removal, and a deletion event for a still-visible object (marker
    removed / out-of-order) must send the REAPPEARED signal, not a harder tombstone."""

    def test_delete_marker_created_resolves_to_marker_event(self):
        from src.handler import _resolve_event_name

        detail = {"deletion-type": "Delete Marker Created", "object": {"key": "k"}}
        assert (
            _resolve_event_name("Object Deleted", detail)
            == "ObjectRemoved:DeleteMarkerCreated"
        )

    def test_permanent_delete_resolves_to_object_removed(self):
        from src.handler import _resolve_event_name

        detail = {"deletion-type": "Permanently Deleted", "object": {"key": "k"}}
        assert _resolve_event_name("Object Deleted", detail) == "ObjectRemoved:Delete"

    def _record(self):
        from src.handler import S3EventRecord

        return S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-07-13T00:00:00Z",
            eventName="ObjectRemoved:Delete",
            s3={
                "bucket": {"name": "b"},
                "object": {"key": "k.png", "sequencer": "01A"},
            },
        )

    def test_visible_object_sends_reappeared_signal(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.s3_access, "_object_is_visible", lambda b, k: True)
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        result = h.handle_object_deleted(self._record())

        assert result["action"] == "reappeared"
        args, kwargs = patch_mock.call_args
        assert args[2] == "storage-status"
        assert args[3] == {"status": "available"}
        assert kwargs["sequencer"] == "01A"

    def test_gone_object_marks_deleted(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.s3_access, "_object_is_visible", lambda b, k: False)
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        result = h.handle_object_deleted(self._record())

        assert result["action"] == "delete"
        assert patch_mock.call_args.args[2] == "mark-deleted"

    def test_delete_marker_created_routes_to_the_marker_handler(self, monkeypatch):
        """Routing regression: startswith() matching in dict order sent
        DeleteMarkerCreated to handle_object_deleted (permanent delete) because
        'ObjectRemoved:DeleteMarkerCreated'.startswith('ObjectRemoved:Delete') is True.
        The marker handler must win."""
        from unittest.mock import MagicMock

        from src import handler as h

        marker = MagicMock(return_value={"action": "delete_marker"})
        deleted = MagicMock(return_value={"action": "delete"})
        monkeypatch.setattr(h.delete_events, "handle_delete_marker", marker)
        monkeypatch.setattr(h.delete_events, "handle_object_deleted", deleted)

        record = self._record()
        record_marker = h.S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-07-13T00:00:00Z",
            eventName="ObjectRemoved:DeleteMarkerCreated",
            s3={"bucket": {"name": "b"}, "object": {"key": "k.png"}},
        )
        assert h.route_event(record_marker)["action"] == "delete_marker"
        marker.assert_called_once()
        deleted.assert_not_called()

        # Permanent deletes still route to the delete handler.
        assert h.route_event(record)["action"] == "delete"
        deleted.assert_called_once()


# =============================================================================
# 3.0.1 ObjectIngested publish gate (decision matrix)
# =============================================================================


class TestObjectIngestedPublishGate:
    """3.0.1: ``ObjectIngested`` publishes ONLY for decisions that put new
    processable content into the catalog (``INGESTED_DECISIONS``).

    Root cause fixed here: a ``duplicate_review``
    quarantine returned no assetId, yet the connector still published
    ``ObjectIngested`` — without ``asset_id`` — so every matching default
    pipeline started an execution that permanently failed at its first content
    node (``NodePermanentError: Missing or unresolved asset_id``). Suppressing
    ``no_op`` also stops the realtime+sync overlap from running the same
    pipelines twice for one object.
    """

    def _make_record(self):
        from src.handler import S3EventRecord

        return S3EventRecord(
            awsRegion="us-west-2",
            eventTime="2026-06-16T12:00:00.000Z",
            eventName="ObjectCreated:Put",
            s3={
                "bucket": {"name": "b"},
                "object": {"key": "dir/x.mp4", "size": 2048, "etag": "etag-abc"},
            },
        )

    def _run(self, decision: str, asset_id: str | None):
        import src.handler as h

        def fake_request(method, path, body=None, timeout=10):
            data: dict = {"decision": decision}
            if asset_id:
                data["assetId"] = asset_id
            return 200, {"data": data}

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
        ):
            result = h.handle_object_created(self._make_record())
        return result, fake_events

    @pytest.mark.parametrize(
        ("decision", "asset_id"),
        [
            ("new_asset", "ast-new"),
            ("independent", "ast-ind"),
            ("duplicate_linked", "ast-link"),
            ("new_version", "ast-ver"),
        ],
    )
    def test_ingested_decisions_publish_with_asset_id(self, decision, asset_id):
        """Every catalog-changing decision publishes ObjectIngested WITH asset_id."""
        result, fake_events = self._run(decision, asset_id)

        types = [e["DetailType"] for e in fake_events.entries]
        assert "ObjectIngested" in types
        detail = json.loads(
            next(e for e in fake_events.entries if e["DetailType"] == "ObjectIngested")[
                "Detail"
            ]
        )
        assert detail["asset_id"] == asset_id
        assert result["decision"] == decision

    @pytest.mark.parametrize(
        ("decision", "asset_id"),
        [
            # Quarantined pending human review — nothing minted (the live failure).
            ("duplicate_review", None),
            # Idempotent re-ingest (same key, unchanged bytes) — includes the
            # realtime+sync overlap and duplicate S3 notifications.
            ("no_op", None),
            # Rejected copy under strategy=prevent — canonical id returned, but
            # THIS object was not registered.
            ("duplicate_prevented", "ast-canonical"),
            # Same content merged as an extra Location — no new processable bytes.
            ("duplicate_merged", "ast-canonical"),
            # Storage-class drift reconcile — metadata only.
            ("storage_class_reconciled", "ast-canonical"),
            # Pipeline-produced artifacts landing in a watched bucket — announcing
            # these as fresh ingests is the re-trigger loop hazard.
            ("reconciled", "ast-target"),
            ("derived_representation", "ast-target"),
        ],
    )
    def test_non_ingested_decisions_suppress_object_ingested(self, decision, asset_id):
        """No new content -> no ObjectIngested (regardless of any assetId in the
        response) -> no pipeline fan-out."""
        result, fake_events = self._run(decision, asset_id)

        assert [e["DetailType"] for e in fake_events.entries] == []
        assert result["decision"] == decision


class TestObjectSizeResolution:
    """Object size is resolved from HeadObject when the event does not carry one.

    The SYNC/backfill path fabricates its event from an S3 Batch Operations manifest
    task, which exposes only key / version / bucket ARN. Before this, the relay filled
    the missing size with a literal 0 and the Worker forwarded it verbatim, so every
    backfilled asset registered ``size_bytes = 0`` — "0 B" on its source_original
    representation — and was classified against a zero size: for example, 65 of 70 assets sat at 0
    while the S3 objects were 1.5-28 MB.
    """

    class _HeadS3(_FakeS3):
        """_FakeS3 whose HeadObject reports a real ContentLength (and storage class)."""

        def __init__(self, content_length=1_734_637, storage_class=None):
            self.content_length = content_length
            self.storage_class = storage_class
            self.head_calls = 0

        def head_object(self, **kwargs):
            self.head_calls += 1
            head = {"ETag": '"etag-abc"', "ContentLength": self.content_length}
            if self.storage_class:
                head["StorageClass"] = self.storage_class
            return head

    @staticmethod
    def _record(size):
        """An ObjectCreated record whose event size is ``size`` (None == key omitted)."""
        from src.handler import S3EventRecord

        s3_object = {"key": "backfill/photo.png", "etag": "e-1"}
        if size is not None:
            s3_object["size"] = size
        return S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-07-20T22:37:00.000Z",
            eventName="ObjectCreated:Put",
            s3={"bucket": {"name": "b"}, "object": s3_object},
        )

    def _post_body(self, record, fake_s3):
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "a-1"}}

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=fake_s3),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "image",
                    "format": "png",
                    "mimeType": "image/png",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            h.handle_object_created(record)

        return next(c[2] for c in calls if c[0] == "POST" and c[1] == "/assets")

    @pytest.mark.parametrize("event_size", [None, 0])
    def test_absent_or_zero_event_size_falls_back_to_head_object(self, event_size):
        """A 0 (relay's old default) or missing size means unknown -> ask S3."""
        body = self._post_body(self._record(event_size), self._HeadS3())

        assert body["size"] == 1_734_637

    def test_event_size_wins_when_present(self):
        """The realtime path is unchanged — a reported size is not re-fetched."""
        body = self._post_body(self._record(2048), self._HeadS3())

        assert body["size"] == 2048

    def test_genuinely_empty_object_registers_zero(self):
        """ContentLength 0 IS the object's size — not treated as unknown."""
        body = self._post_body(self._record(None), self._HeadS3(content_length=0))

        assert body["size"] == 0

    def test_size_omitted_when_head_object_fails(self):
        """Unresolvable size stays ABSENT so the rep gets size_bytes=null, never 0.

        Null is hidden in the UI; 0 renders as "0 B", which is the lie being fixed.
        """

        class _BrokenHeadS3(_FakeS3):
            def head_object(self, **kwargs):
                raise RuntimeError("AccessDenied")

        body = self._post_body(self._record(None), _BrokenHeadS3())

        assert "size" not in body

    def test_one_head_object_serves_size_and_storage_class(self):
        """The class lookup reuses the ingest head — no second HeadObject per object."""
        fake_s3 = self._HeadS3(storage_class="GLACIER_IR")
        body = self._post_body(self._record(None), fake_s3)

        assert body["size"] == 1_734_637
        assert body["storageLocation"]["storageClass"] == "GLACIER_IR"
        assert fake_s3.head_calls == 1

    def test_object_ingested_event_carries_the_resolved_size(self):
        """Pipeline triggers consume this detail — it must not advertise 0 either."""
        import src.handler as h

        fake_events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.asset_client, "_asset_service_request", side_effect=_registered_new_asset),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=self._HeadS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=fake_events),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "image",
                    "format": "png",
                    "mimeType": "image/png",
                    "confidence": 0.9,
                },
            ),
        ):
            h.handle_object_created(self._record(None))

        detail = json.loads(
            next(e for e in fake_events.entries if e["DetailType"] == "ObjectIngested")[
                "Detail"
            ]
        )
        assert detail["size"] == 1_734_637


# =============================================================================
# 4.0.0 — the object's version as EventBridge names it
# =============================================================================


class TestEventBridgeObjectVersion:
    """4.0.0: EventBridge names the object's version ``version-id`` (and its ETag ``etag``)
    in ``detail.object``. 4.0.0 read only ``versionId``, so every realtime event lost its
    version: the storage location recorded none and a delete marker carried none.

    The events below are EventBridge's own S3 event shape, delivered through the
    ingestion queue to ``record_handler`` unchanged.
    """

    VERSION_ID = "IYV3p45BT0ac8hjHg1houSdS1a.Mro8e"
    MARKER_VERSION_ID = "1QW9g1Z99LUNbvaaYVpW9xDlOLU.qxgF"

    class _SQSRecord:
        def __init__(self, body: dict):
            self.message_id = "msg-version-1"
            self.body = json.dumps(body)
            self.event_source_arn = (
                "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-abc-ingestion"
            )

    @staticmethod
    def _eventbridge(detail_type: str, s3_object: dict, **detail: str) -> dict:
        return {
            "version": "0",
            "id": "17793124-05d4-b198-2fde-7ededc63b103",
            "detail-type": detail_type,
            "source": "aws.s3",
            "account": "123456789012",
            "time": "2026-10-20T09:00:00Z",
            "region": "us-east-1",
            "resources": ["arn:aws:s3:::media-bucket"],
            "detail": {
                "version": "0",
                "bucket": {"name": "media-bucket"},
                "object": s3_object,
                "request-id": "N4N7GDK58NMKJ12R",
                "requester": "123456789012",
                "source-ip-address": "192.0.2.10",
                **detail,
            },
        }

    def test_both_spellings_fill_the_fields(self):
        from src.handler import S3Object

        eventbridge = S3Object(**{"key": "k", "version-id": "v1", "etag": "e1"})
        notification = S3Object(key="k", versionId="v1", eTag="e1")

        assert (eventbridge.versionId, eventbridge.eTag) == ("v1", "e1")
        assert (notification.versionId, notification.eTag) == ("v1", "e1")
        assert S3Object(key="k").versionId is None

    def test_an_object_created_event_records_its_version(self):
        import src.handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append((method, path, body))
            return 201, {"data": {"decision": "new_asset", "assetId": "a-1"}}

        event = self._eventbridge(
            "Object Created",
            {
                "key": "uploads/object-1.mp4",
                "size": 2048,
                "etag": "b1946ac92492d2347c6235b4d2611184",
                "version-id": self.VERSION_ID,
                "sequencer": "00617F08299329D189",
            },
            reason="PutObject",
        )
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_FakeS3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={
                    "mediaType": "video",
                    "format": "mp4",
                    "mimeType": "video/mp4",
                    "confidence": 0.9,
                },
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            result = h.record_handler(self._SQSRecord(event))

        (ingest,) = result["results"]
        assert ingest["versionId"] == self.VERSION_ID
        post = next(c[2] for c in calls if c[0] == "POST" and c[1] == "/assets")
        # The registration sends the asset service's Location (root, key, object
        # version), not the event-side {provider, uri, locator} shape (3.6.0); the
        # provider's version is objectVersionId since the object-version model (4.3.0).
        assert post["storageLocation"]["objectVersionId"] == self.VERSION_ID
        assert post["storageLocation"]["rootId"] == h.worker_runtime.CONNECTOR_ID
        assert post["storageLocation"]["key"] == "uploads/object-1.mp4"

    def test_a_delete_marker_event_carries_the_marker_version(self):
        import src.handler as h

        patches = []

        def fake_request(method, path, body=None, timeout=10):
            patches.append((method, path, body))
            return 200, {"data": {}}

        event = self._eventbridge(
            "Object Deleted",
            {
                "key": "uploads/object-1.mp4",
                "etag": "d41d8cd98f00b204e9800998ecf8427e",
                "version-id": self.MARKER_VERSION_ID,
                "sequencer": "00617F0D5C8E4C2B1A",
            },
            reason="DeleteObject",
            **{"deletion-type": "Delete Marker Created"},
        )
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "_get_events_client", return_value=_FakeEvents()),
            patch.object(
                h.asset_client,
                "_lookup_asset_by_location",
                return_value=(200, {"assetId": "a-1", "locationId": "loc-1"}),
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            result = h.record_handler(self._SQSRecord(event))

        (marker,) = result["results"]
        assert marker["action"] == "delete_marker"
        assert marker["deleteMarkerVersionId"] == self.MARKER_VERSION_ID
        assert patches == [
            (
                "PATCH",
                "/assets/a-1/locations/loc-1",
                {
                    "change": "storage-status",
                    "status": "delete_marker",
                    "canRestore": True,
                    "objectVersionId": self.MARKER_VERSION_ID,
                    "sequencer": "00617F0D5C8E4C2B1A",
                },
            )
        ]


class TestEventsV2Publish:
    """With EVENT_BUS_ARN set, connector events go to EventsV2, grouped per connector."""

    ARN = "arn:aws:events:us-east-1:1:event-busv2/test-event-bus/abcdefghijklmnopqrstuvwxy"

    def _publish(self, codes=None):
        from src import handler as h

        v2 = MagicMock()
        v2.put_events.return_value = {
            "Entries": [{"ErrorCode": c} if c else {"EventId": "e1"} for c in (codes or [None])]
        }
        classic = MagicMock()
        with (
            patch.object(h.worker_runtime, "EVENT_BUS_ARN", self.ARN),
            patch.object(h.event_publisher, "_events_v2_client", v2),
            patch.object(h.worker_runtime, "_get_events_client", return_value=classic),
        ):
            h._publish_connector_event("ObjectIngested", {"assetId": "a-1"})
        return v2, classic

    def test_the_event_goes_to_the_v2_bus(self):
        v2, classic = self._publish()
        classic.put_events.assert_not_called()
        kwargs = v2.put_events.call_args.kwargs
        assert kwargs["EventBusArn"] == self.ARN
        (entry,) = kwargs["Entries"]
        assert (entry["Source"], entry["DetailType"]) == ("media-lake.connectors", "ObjectIngested")
        assert "EventBusName" not in entry
        assert (
            entry["SystemMetadata"]["EventGroupId"]
            == "test-tenant-456:connector:test-connector-123"
        )
        assert json.loads(entry["Detail"])["asset_id"] == "a-1"

    def test_without_a_v2_arn_it_stays_classic(self):
        from src import handler as h

        classic = MagicMock()
        classic.put_events.return_value = {"FailedEntryCount": 0}
        with (
            patch.object(h.worker_runtime, "EVENT_BUS_ARN", ""),
            patch.object(h.worker_runtime, "_get_events_client", return_value=classic),
        ):
            h._publish_connector_event("ObjectIngested", {"assetId": "a-1"})
        (entry,) = classic.put_events.call_args.kwargs["Entries"]
        assert entry["EventBusName"] == "test-event-bus"

    def test_a_v2_rejection_is_reported_as_a_failed_entry(self):
        from src import handler as h

        assert h._put_connector_events  # the classic response shape is returned
        v2, _ = self._publish(codes=["DEDUPLICATED"])
        assert v2.put_events.called


# =============================================================================
# 3.6.0 — storage-root intake refusals (ROOT_NOT_ACCEPTING / ROOT_DELETED)
# =============================================================================


class TestRootNotAccepting:
    """A paused or not-yet-projected root keeps the message; a deleted one drops it."""

    QUEUE_ARN = "arn:aws:sqs:eu-west-1:123456789012:ml-dev-connector-abc-ingestion"
    QUEUE_URL = "https://sqs.eu-west-1.amazonaws.com/123456789012/ml-dev-connector-abc-ingestion"
    #: An hour ago: well inside the queue's 14-day retention.
    _recent_ms = int(__import__("time").time() * 1000) - 3_600_000

    def _record(self, receive_count=1, first_ms=None, extra_body=None):
        from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord

        body = {
            "detail-type": "Object Created",
            "source": "aws.s3",
            "region": "eu-west-1",
            "time": "2026-11-17T00:00:00Z",
            "detail": {
                "bucket": {"name": "test-bucket"},
                "object": {"key": "in/clip.mp4", "size": 10, "etag": "e-1"},
            },
            **(extra_body or {}),
        }
        import time as _time

        return SQSRecord(
            {
                "messageId": "m-1",
                "receiptHandle": "rh-1",
                "body": json.dumps(body),
                "eventSourceARN": self.QUEUE_ARN,
                "attributes": {
                    "ApproximateReceiveCount": str(receive_count),
                    "ApproximateFirstReceiveTimestamp": str(
                        first_ms if first_ms is not None else int(_time.time() * 1000)
                    ),
                },
            }
        )

    @pytest.fixture
    def worker(self, monkeypatch):
        from src import handler as h

        monkeypatch.setattr(h.worker_runtime, "ASSET_SERVICE_URL", "https://api.example.com")
        monkeypatch.setattr(h.breaker, "guard", lambda: None)
        monkeypatch.setattr(h.breaker, "on_success", lambda: None)
        monkeypatch.setattr(h.worker_runtime, "_get_s3_client", lambda: _FakeS3())
        monkeypatch.setattr(h.worker_runtime, "_get_events_client", lambda: _FakeEvents())
        monkeypatch.setattr(
            h.classifier,
            "classify_object",
            lambda *a, **k: {"mediaType": "video", "format": "mp4", "confidence": 0.9},
        )
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {
            "Attributes": {"RedrivePolicy": json.dumps({"maxReceiveCount": 3})}
        }
        monkeypatch.setattr(h.worker_runtime, "_get_sqs_client", lambda: sqs)
        h.asset_client._max_receive_cache.clear()
        write = MagicMock(return_value=True)
        monkeypatch.setattr(h.failure_store, "write_terminal_failure", write)
        return h, sqs, write

    def _refuse(self, h, monkeypatch, status, code):
        monkeypatch.setattr(
            h.asset_client,
            "_asset_service_request",
            lambda *a, **k: (status, {"error": {"code": code, "message": "no"}}),
        )

    def test_a_first_refusal_defers_the_message_and_fails_the_record(self, worker, monkeypatch):
        h, sqs, write = worker
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        with pytest.raises(h.RootNotAcceptingError):
            h.record_handler(self._record(receive_count=1))
        call = sqs.change_message_visibility.call_args.kwargs
        assert call["QueueUrl"] == self.QUEUE_URL and call["ReceiptHandle"] == "rh-1"
        assert 30 <= call["VisibilityTimeout"] <= 900
        sqs.send_message.assert_not_called()
        write.assert_not_called()

    def test_the_backoff_grows_and_is_capped(self):
        from src import handler as h

        assert h._defer_seconds(1) < h._defer_seconds(3)
        assert h._defer_seconds(20) == 900

    def test_near_the_redrive_limit_a_copy_is_sent_and_the_original_acked(
        self, worker, monkeypatch
    ):
        h, sqs, _write = worker
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        result = h.record_handler(self._record(receive_count=2, first_ms=self._recent_ms))
        assert result == {"status": "deferred"}
        sent = sqs.send_message.call_args.kwargs
        assert sent["QueueUrl"] == self.QUEUE_URL
        body = json.loads(sent["MessageBody"])
        assert body[h.FIRST_RECEIVED_FIELD] == self._recent_ms
        assert body["detail"]["object"]["key"] == "in/clip.mp4"
        assert 0 < sent["DelaySeconds"] <= 900
        sqs.change_message_visibility.assert_not_called()

    def test_a_copy_keeps_its_first_receipt_time(self, worker, monkeypatch):
        h, sqs, _write = worker
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        record = self._record(
            receive_count=2, extra_body={h.FIRST_RECEIVED_FIELD: self._recent_ms + 7}
        )
        h.record_handler(record)
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body[h.FIRST_RECEIVED_FIELD] == self._recent_ms + 7

    def test_a_message_older_than_the_retention_is_dropped(self, worker, monkeypatch):
        h, sqs, write = worker
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        result = h.record_handler(self._record(receive_count=1, first_ms=1))
        assert result == {"status": "deferred"}
        sqs.send_message.assert_not_called()
        sqs.change_message_visibility.assert_not_called()
        write.assert_not_called()

    def test_the_default_redrive_limit_applies_when_the_policy_is_unreadable(
        self, worker, monkeypatch
    ):
        h, sqs, _write = worker
        sqs.get_queue_attributes.side_effect = RuntimeError("denied")
        assert h._max_receive_count(self.QUEUE_URL) == 3

    def test_a_deleted_connector_drops_the_object(self, worker, monkeypatch):
        h, sqs, write = worker
        self._refuse(h, monkeypatch, 410, "ROOT_DELETED")
        result = h.record_handler(self._record())
        assert result["status"] == "success"
        assert result["results"][0]["decision"] == "root_deleted"
        write.assert_not_called()
        sqs.send_message.assert_not_called()

    def test_an_object_outside_the_root_goes_to_human_review(self, worker, monkeypatch):
        h, _sqs, write = worker
        self._refuse(h, monkeypatch, 422, "LOCATION_OUTSIDE_ROOT")
        result = h.record_handler(self._record())
        assert result["status"] == "success"
        assert write.call_args.kwargs["error_code"] == "LOCATION_OUTSIDE_ROOT"

    def test_queue_urls_come_from_the_source_arn(self):
        from src import handler as h

        assert h._queue_url_for_arn(self.QUEUE_ARN) == self.QUEUE_URL
        assert h._queue_url_for_arn("") == ""
        assert h._queue_url_for_arn("arn:aws:sns:r:a:n") == ""


class TestRootNotAcceptingWithoutPermissions(TestRootNotAccepting):
    """A role that predates 3.6.0 cannot change visibility or send: plain redelivery."""

    def test_a_failed_resend_falls_back_to_redelivery(self, worker, monkeypatch):
        h, sqs, _write = worker
        sqs.send_message.side_effect = RuntimeError("AccessDenied")
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        with pytest.raises(h.RootNotAcceptingError):
            h.record_handler(self._record(receive_count=2, first_ms=self._recent_ms))

    def test_a_failed_visibility_change_still_fails_the_record(self, worker, monkeypatch):
        h, sqs, _write = worker
        sqs.change_message_visibility.side_effect = RuntimeError("AccessDenied")
        self._refuse(h, monkeypatch, 409, "ROOT_NOT_ACCEPTING")
        with pytest.raises(h.RootNotAcceptingError):
            h.record_handler(self._record(receive_count=1))


class TestRootAddressedLocations:
    """3.6.0 addresses objects by this connector's storage root and the key."""

    def test_the_register_location_carries_root_key_version_and_class(self):
        from src import handler as h

        location = h._storage_location("b", "in/a b+c.mov", version_id="v9")
        location["storageClass"] = "GLACIER"
        assert h._register_location(location) == {
            "rootId": "test-connector-123",
            "key": "in/a b+c.mov",
            "objectVersionId": "v9",
            "storageClass": "GLACIER",
        }

    def test_by_location_names_the_root_and_the_encoded_key(self):
        from src import handler as h

        calls = []

        def fake_request(method, path, body=None, timeout=10):
            calls.append(path)
            return 200, {"data": {"assetId": "a", "locationId": "l"}}

        with patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request):
            status, hit = h.asset_client._lookup_asset_by_location("b", "in/a b?.mov")
        assert (status, hit) == (200, {"assetId": "a", "locationId": "l"})
        assert calls == ["/assets/by-location?rootId=test-connector-123&key=in%2Fa%20b%3F.mov"]

    def test_the_checksum_request_carries_the_register_location(self, monkeypatch):
        from src import handler as h

        sqs = MagicMock()
        monkeypatch.setattr(h.checksum_gate, "CHECKSUM_COMPUTE_QUEUE_URL", "https://sqs/q")
        monkeypatch.setattr(h.worker_runtime, "_get_sqs_client", lambda: sqs)
        h.checksum_gate._enqueue_checksum_compute(
            "b", "in/a.mov", h._register_location(h._storage_location("b", "in/a.mov"))
        )
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["storageLocation"] == {"rootId": "test-connector-123", "key": "in/a.mov"}
        assert body["connectorId"] == "test-connector-123"


# =============================================================================
# Storage tiering: access tier and restore expiry
# =============================================================================


class TestAccessTierAndRestoreExpiry:
    """What the Worker tells the catalog about Intelligent-Tiering and restored copies."""

    def _record(self, event_name, **extra):
        from src.handler import S3EventRecord

        return S3EventRecord(
            awsRegion="us-east-1",
            eventTime="2026-07-13T00:00:00Z",
            eventName=event_name,
            s3={"bucket": {"name": "b"}, "object": {"key": "k.mxf", "versionId": "v1"}},
            **extra,
        )

    def test_intelligent_tiering_records_the_archive_access_tier_from_head(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(
            h.s3_access,
            "_head_object",
            lambda b, k, v=None: {
                "StorageClass": "INTELLIGENT_TIERING",
                "ArchiveStatus": "DEEP_ARCHIVE_ACCESS",
            },
        )
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        h.handle_intelligent_tiering(self._record("IntelligentTiering"))

        args = patch_mock.call_args.args
        assert args[2] == "storage-class"
        assert args[3] == {
            "storageClass": "INTELLIGENT_TIERING",
            "accessTier": "DEEP_ARCHIVE_ACCESS",
        }

    def test_intelligent_tiering_falls_back_to_the_events_destination_tier(self, monkeypatch):
        """HEAD reports ``ArchiveStatus`` only for the two archive tiers; a move back to
        Frequent Access is known only from the event."""
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(
            h.s3_access, "_head_object", lambda b, k, v=None: {"StorageClass": "INTELLIGENT_TIERING"}
        )
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        h.handle_intelligent_tiering(
            self._record("IntelligentTiering", destinationAccessTier="FREQUENT_ACCESS")
        )

        assert patch_mock.call_args.args[3] == {
            "storageClass": "INTELLIGENT_TIERING",
            "accessTier": "FREQUENT_ACCESS",
        }

    def test_intelligent_tiering_without_any_tier_sends_only_the_class(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.s3_access, "_head_object", lambda b, k, v=None: {})
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        h.handle_intelligent_tiering(self._record("IntelligentTiering"))

        assert patch_mock.call_args.args[3] == {"storageClass": "STANDARD"}

    def test_restore_completed_carries_the_copys_expiry(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(
            h.s3_access,
            "_head_object",
            lambda b, k, v=None: {
                "StorageClass": "DEEP_ARCHIVE",
                "Restore": 'ongoing-request="false", expiry-date="Fri, 21 Dec 2026 00:00:00 GMT"',
            },
        )
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        h.handle_restore_completed(self._record("ObjectRestore:Completed"))

        args = patch_mock.call_args.args
        assert args[2] == "storage-status"
        assert args[3] == {"status": "restore_completed", "restoreExpiry": "2026-12-21T00:00:00Z"}

    def test_restore_completed_without_a_head_still_reports_the_status(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.s3_access, "_head_object", lambda b, k, v=None: {})
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        h.handle_restore_completed(self._record("ObjectRestore:Completed"))

        assert patch_mock.call_args.args[3] == {"status": "restore_completed"}

    def test_eventbridge_detail_carries_the_destination_access_tier(self):
        from src.handler import S3EventRecord

        record = S3EventRecord(
            awsRegion="us-east-1",
            eventTime="t",
            eventName="IntelligentTiering",
            s3={"bucket": {"name": "b"}, "object": {"key": "k"}},
            destinationAccessTier="ARCHIVE_ACCESS",
        )
        from src.handler import _access_tier_from_event

        assert _access_tier_from_event(record) == "ARCHIVE_ACCESS"


# =============================================================================
# Storage tiering commands
# =============================================================================


def _client_error(code: str, message: str = "") -> Exception:
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": message or code}}, "Op")


class TestRestoreArchivedCommand:
    COMMAND = {
        "_command": "restore_archived",
        "bucket": "b",
        "key": "masters/clip.mxf",
        "objectVersionId": "ov-1",
        "retrievalTier": "Expedited",
        "days": 7,
        "assetId": "a-1",
        "representationId": "rep-1",
        "requestId": "tr-1",
    }

    def _wire(self, monkeypatch, s3):
        from unittest.mock import MagicMock

        from src import handler as h

        monkeypatch.setattr(h.worker_runtime, "_get_s3_client", lambda: s3)
        patch_mock, publish_mock = MagicMock(), MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", publish_mock)
        return h, patch_mock, publish_mock

    def test_restore_object_with_days_and_tier_then_restore_initiated(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        h, patch_mock, publish_mock = self._wire(monkeypatch, s3)

        result = h._restore_archived(self.COMMAND)

        assert result["status"] == "processed" and result["retrievalTier"] == "Expedited"
        kwargs = s3.restore_object.call_args.kwargs
        assert kwargs["RestoreRequest"] == {
            "GlacierJobParameters": {"Tier": "Expedited"},
            "Days": 7,
        }
        assert kwargs["VersionId"] == "ov-1"
        assert patch_mock.call_args.args[2:] == ("storage-status", {"status": "restore_initiated"})
        publish_mock.assert_not_called()

    def test_intelligent_tiering_sends_no_days(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        h, _, _ = self._wire(monkeypatch, s3)
        h._restore_archived({**self.COMMAND, "days": None})
        assert "Days" not in s3.restore_object.call_args.kwargs["RestoreRequest"]

    def test_expedited_unavailable_falls_back_to_standard_and_says_so(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        s3.restore_object.side_effect = [_client_error("GlacierExpeditedRetrievalNotAvailable"), {}]
        h, _, publish_mock = self._wire(monkeypatch, s3)

        result = h._restore_archived(self.COMMAND)

        assert result["retrievalTier"] == "Standard" and result["retrievalTierDowngraded"] is True
        tiers = [
            c.kwargs["RestoreRequest"]["GlacierJobParameters"]["Tier"]
            for c in s3.restore_object.call_args_list
        ]
        assert tiers == ["Expedited", "Standard"]
        event, detail = publish_mock.call_args.args
        assert event == "StorageTierRetrievalDowngraded" and detail["requestId"] == "tr-1"

    def test_already_in_progress_is_success(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        s3.restore_object.side_effect = _client_error("RestoreAlreadyInProgress")
        h, _, publish_mock = self._wire(monkeypatch, s3)
        result = h._restore_archived(self.COMMAND)
        assert result["status"] == "processed" and result["alreadyInProgress"] is True
        publish_mock.assert_not_called()

    def test_an_active_tier_object_is_recorded_readable(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        s3.restore_object.side_effect = _client_error(
            "InvalidObjectState", "not in an archive tier"
        )
        h, patch_mock, _ = self._wire(monkeypatch, s3)
        result = h._restore_archived(self.COMMAND)
        assert result["alreadyReadable"] is True
        assert patch_mock.call_args.args[3] == {"status": "available"}

    def test_any_other_error_is_reported_as_a_failure(self, monkeypatch):
        from unittest.mock import MagicMock

        s3 = MagicMock()
        s3.restore_object.side_effect = _client_error("AccessDenied", "no")
        h, _, publish_mock = self._wire(monkeypatch, s3)
        result = h._restore_archived(self.COMMAND)
        assert result == {
            "action": "restore_archived",
            "status": "failed",
            "error": "AccessDenied",
            "requestId": "tr-1",
        }
        event, detail = publish_mock.call_args.args
        assert event == "StorageTierRequestFailed"
        assert (detail["kind"], detail["error"], detail["requestId"]) == (
            "retrieve",
            "AccessDenied",
            "tr-1",
        )
        assert detail["assetId"] == "a-1" and detail["representationId"] == "rep-1"


class TestSetTierCommand:
    COMMAND = {
        "_command": "set_tier",
        "bucket": "b",
        "key": "masters/clip.mxf",
        "objectVersionId": "ov-1",
        "storageClass": "DEEP_ARCHIVE",
        "assetId": "a-1",
        "representationId": "rep-1",
        "requestId": "tp-1",
    }

    def test_the_tier_tag_is_merged_with_existing_tags(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        s3 = MagicMock()
        s3.get_object_tagging.return_value = {"TagSet": [{"Key": "owner", "Value": "news"}]}
        s3.head_object.return_value = {"StorageClass": "STANDARD"}
        monkeypatch.setattr(h.worker_runtime, "_get_s3_client", lambda: s3)
        patch_mock = MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", MagicMock())

        result = h._set_tier(self.COMMAND)

        assert result["status"] == "processed"
        tagging = s3.put_object_tagging.call_args.kwargs
        assert tagging["VersionId"] == "ov-1"
        assert tagging["Tagging"]["TagSet"] == [
            {"Key": "owner", "Value": "news"},
            {"Key": "medialake-tier", "Value": "DEEP_ARCHIVE"},
        ]
        assert patch_mock.call_args.args[2:] == (
            "storage-class",
            {"storageClass": "STANDARD", "tierTag": "DEEP_ARCHIVE"},
        )

    def test_a_refused_tag_is_reported(self, monkeypatch):
        from unittest.mock import MagicMock

        from src import handler as h

        s3 = MagicMock()
        s3.get_object_tagging.return_value = {"TagSet": []}
        s3.put_object_tagging.side_effect = _client_error("AccessDenied")
        monkeypatch.setattr(h.worker_runtime, "_get_s3_client", lambda: s3)
        monkeypatch.setattr(h.asset_client, "_patch_location", MagicMock())
        publish_mock = MagicMock()
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", publish_mock)

        result = h._set_tier(self.COMMAND)

        assert result["status"] == "failed" and result["error"] == "AccessDenied"
        assert publish_mock.call_args.args[1]["kind"] == "tier"


class TestCopyClassCommand:
    COMMAND = {
        "_command": "copy_class",
        "bucket": "b",
        "key": "masters/clip.mxf",
        "objectVersionId": "ov-1",
        "storageClass": "STANDARD",
        "assetId": "a-1",
        "representationId": "rep-1",
        "requestId": "tp-2",
    }

    def _wire(self, monkeypatch, head, tags=None):
        from unittest.mock import MagicMock

        from src import handler as h

        s3 = MagicMock()
        s3.head_object.return_value = head
        s3.get_object_tagging.return_value = {"TagSet": tags or []}
        s3.copy_object.return_value = {"VersionId": "ov-2"}
        monkeypatch.setattr(h.worker_runtime, "_get_s3_client", lambda: s3)
        patch_mock, publish_mock = MagicMock(), MagicMock()
        monkeypatch.setattr(h.asset_client, "_patch_location", patch_mock)
        monkeypatch.setattr(h.event_publisher, "_publish_connector_event", publish_mock)
        return h, s3, patch_mock, publish_mock

    def test_a_readable_object_is_copied_in_place_without_the_tier_tag(self, monkeypatch):
        h, s3, _, _ = self._wire(
            monkeypatch,
            {"StorageClass": "GLACIER_IR", "ContentLength": 1024},
            tags=[
                {"Key": "medialake-tier", "Value": "GLACIER_IR"},
                {"Key": "owner", "Value": "news"},
            ],
        )

        result = h._copy_class(self.COMMAND)

        assert result["status"] == "processed" and result["newObjectVersionId"] == "ov-2"
        kwargs = s3.copy_object.call_args.kwargs
        assert kwargs["StorageClass"] == "STANDARD"
        assert kwargs["MetadataDirective"] == "COPY" and kwargs["TaggingDirective"] == "REPLACE"
        assert kwargs["Tagging"] == "owner=news"
        assert kwargs["CopySource"] == {
            "Bucket": "b",
            "Key": "masters/clip.mxf",
            "VersionId": "ov-1",
        }

    def test_an_offline_object_is_restored_first(self, monkeypatch):
        h, s3, patch_mock, _ = self._wire(
            monkeypatch, {"StorageClass": "DEEP_ARCHIVE", "ContentLength": 1}
        )

        result = h._copy_class(self.COMMAND)

        assert result["restoring"] is True
        assert s3.restore_object.call_args.kwargs["RestoreRequest"] == {
            "GlacierJobParameters": {"Tier": "Standard"},
            "Days": 1,
        }
        s3.copy_object.assert_not_called()
        assert patch_mock.call_args.args[3] == {"status": "restore_initiated"}

    def test_a_restore_in_progress_waits(self, monkeypatch):
        h, s3, _, _ = self._wire(
            monkeypatch, {"StorageClass": "DEEP_ARCHIVE", "Restore": 'ongoing-request="true"'}
        )
        assert h._copy_class(self.COMMAND)["restoring"] is True
        s3.restore_object.assert_not_called()
        s3.copy_object.assert_not_called()

    def test_a_restored_offline_object_is_copied(self, monkeypatch):
        h, s3, _, _ = self._wire(
            monkeypatch,
            {
                "StorageClass": "DEEP_ARCHIVE",
                "ContentLength": 10,
                "Restore": 'ongoing-request="false", expiry-date="Fri, 21 Dec 2026 00:00:00 GMT"',
            },
        )
        assert h._copy_class(self.COMMAND)["status"] == "processed"
        s3.copy_object.assert_called_once()

    def test_objects_over_five_gigabytes_copy_by_parts(self, monkeypatch):
        from src import handler as h

        size = h.COPY_SINGLE_CALL_LIMIT + 1
        h, s3, _, _ = self._wire(
            monkeypatch,
            {"StorageClass": "STANDARD_IA", "ContentLength": size, "ContentType": "video/mxf"},
        )
        s3.create_multipart_upload.return_value = {"UploadId": "up-1"}
        s3.upload_part_copy.return_value = {"CopyPartResult": {"ETag": '"e"'}}
        s3.complete_multipart_upload.return_value = {"VersionId": "ov-3"}

        result = h._copy_class(self.COMMAND)

        assert result["newObjectVersionId"] == "ov-3"
        s3.copy_object.assert_not_called()
        assert s3.create_multipart_upload.call_args.kwargs["StorageClass"] == "STANDARD"
        assert s3.create_multipart_upload.call_args.kwargs["ContentType"] == "video/mxf"
        parts = s3.upload_part_copy.call_args_list
        assert len(parts) == 6
        assert parts[0].kwargs["CopySourceRange"] == f"bytes=0-{h.COPY_PART_SIZE - 1}"
        assert parts[-1].kwargs["CopySourceRange"] == f"bytes={5 * h.COPY_PART_SIZE}-{size - 1}"
        completed = s3.complete_multipart_upload.call_args.kwargs["MultipartUpload"]["Parts"]
        assert [p["PartNumber"] for p in completed] == [1, 2, 3, 4, 5, 6]

    def test_a_failed_part_aborts_the_upload_and_reports(self, monkeypatch):
        from src import handler as h

        h, s3, _, publish_mock = self._wire(
            monkeypatch,
            {"StorageClass": "STANDARD_IA", "ContentLength": h.COPY_SINGLE_CALL_LIMIT + 1},
        )
        s3.create_multipart_upload.return_value = {"UploadId": "up-1"}
        s3.upload_part_copy.side_effect = _client_error("AccessDenied")

        result = h._copy_class(self.COMMAND)

        assert result["status"] == "failed"
        s3.abort_multipart_upload.assert_called_once()
        assert publish_mock.call_args.args[0] == "StorageTierRequestFailed"


def test_tier_commands_are_routed_from_the_queue(monkeypatch):
    from unittest.mock import MagicMock

    from src import handler as h

    seen = {}
    monkeypatch.setattr(
        h,
        "_TIER_COMMANDS",
        {"set_tier": lambda body: seen.setdefault("body", body) or {"ok": True}},
    )
    record = MagicMock()
    record.body = json.dumps({"_command": "set_tier", "bucket": "b", "key": "k"})
    record.message_id = "m1"
    record.event_source_arn = ""

    result = h.record_handler(record)

    assert result["status"] == "success" and seen["body"]["key"] == "k"
