"""Registering an object from the first part of its multipart upload (S3 GetPart).

Covers the ingest handler's part path (``handle_part_uploaded``), the abort path
(``handle_upload_aborted``), the completion's ``upload_finalized`` publish, and how
``record_handler`` reads S3's own multipart-upload EventBridge events (captured live,
in ``fixtures/s3-events``).
"""

import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

os.environ["CONNECTOR_ID"] = "test-connector-123"
os.environ["TENANT_ID"] = "test-tenant-456"
os.environ["EVENT_BUS_NAME"] = "test-event-bus"
os.environ["POWERTOOLS_SERVICE_NAME"] = "s3-connector-test"
os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "MediaLake/Connectors"
# The connectors service always sets the worker's settings; an empty object is a
# connector with every setting at its default.
os.environ.setdefault("CONNECTOR_CONFIG", "{}")

MP4_HEAD = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * 64


class _Body(io.BytesIO):
    pass


class _PartS3:
    """get_part / head_object double. ``error`` is raised from get_part when set."""

    def __init__(self, *, status="IN_PROGRESS", error=None, exists=False):
        self.status = status
        self.error = error
        self.exists = exists
        self.get_part_calls: list[dict] = []

    def get_part(self, **kwargs):
        self.get_part_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {
            "Body": _Body(MP4_HEAD),
            "MultipartUploadStatus": self.status,
            "ContentRange": f"bytes 0-{len(MP4_HEAD) - 1}/5242880",
        }

    def head_object(self, **_kwargs):
        if self.exists:
            return {"ContentLength": 10}
        raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")


class _FakeEvents:
    def __init__(self):
        self.entries: list[dict] = []

    def put_events(self, Entries):
        self.entries.extend(Entries)
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "GetPart")


def _part_record(part_number=1, upload_id="up-1", key="incoming/feed.mp4"):
    from src.handler import S3EventRecord

    return S3EventRecord(
        awsRegion="ca-central-1",
        eventTime="2026-11-03T12:00:00Z",
        eventName="MultipartUpload:PartUploaded",
        s3={
            "bucket": {"name": "getpart-bucket"},
            "object": {"key": key, "upload-id": upload_id, "part-number": part_number},
        },
    )


@pytest.fixture
def run():
    """Run a handler with fakes; returns (result, asset_service_bodies, events, s3)."""
    import src.handler as h

    def _run(fn, record, *, s3=None, decision="new_asset", asset_id="ast-1"):
        s3 = s3 or _PartS3()
        bodies: list[tuple[str, str, dict | None]] = []

        def fake_request(method, path, body=None, timeout=10):
            bodies.append((method, path, body))
            if method == "GET":
                return 200, {"data": {"assetId": asset_id, "locationId": "loc-1"}}
            data = {"decision": decision}
            if asset_id:
                data["assetId"] = asset_id
            return 200, {"data": data}

        events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {"dedupStrategy": "link_and_review"}),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=s3),
            patch.object(h.worker_runtime, "_get_events_client", return_value=events),
            patch.object(h.asset_client, "_asset_service_request", side_effect=fake_request),
        ):
            result = fn(record)
        return result, bodies, events, s3

    return _run


def _published(events, detail_type):
    return [json.loads(e["Detail"]) for e in events.entries if e["DetailType"] == detail_type]


class TestPartUploaded:
    def test_routes_through_the_eventbridge_mapping(self):
        from src.handler import _resolve_event_name

        assert (
            _resolve_event_name("Object Multipart Upload Part Created", {})
            == "MultipartUpload:PartUploaded"
        )
        assert (
            _resolve_event_name("Object Multipart Upload Aborted", {}) == "MultipartUpload:Aborted"
        )

    def test_first_part_is_checked_and_registered_in_progress(self, run):
        from src.handler import handle_part_uploaded

        result, bodies, events, s3 = run(handle_part_uploaded, _part_record())

        call = s3.get_part_calls[0]
        assert call["UploadId"] == "up-1"
        assert call["PartNumber"] == 1
        assert call["Range"] == "bytes=0-10485759"

        [(method, path, body)] = bodies
        assert (method, path) == ("POST", "/assets")
        assert body["uploadId"] == "up-1"
        assert body["uploadStatus"] == "in_progress"
        # Addressed by the connector's storage root and the key, as every
        # registration is.
        assert body["storageLocation"] == {
            "rootId": "test-connector-123",
            "key": "incoming/feed.mp4",
        }
        # Classified from the part's bytes (magic sees an ISO-BMFF ftyp box).
        assert body["classification"]["mediaType"] == "video"
        # Nothing the object does not have yet is claimed.
        assert "size" not in body and "checksum" not in body and "eTag" not in body
        assert body["dedupStrategy"] == "link_and_review"

        assert result["decision"] == "new_asset"
        # Announced as started, never as ingested: nothing can read the object yet.
        assert _published(events, "ObjectIngested") == []
        [started] = _published(events, "ObjectIngestStarted")
        assert started["asset_id"] == "ast-1"
        assert started["upload_id"] == "up-1"
        assert started["ingest_phase"] == "started"
        assert started["asset_type"] == "video"
        # A trigger can start a run from it: the canonical envelope, camelCase intact.
        assert started["envelope"]["schema"] == "trigger-output/3"
        assert started["envelope"]["subject"] == {"kind": "asset", "assetId": "ast-1"}
        assert started["envelope"]["params"]["uploadId"] == "up-1"

    def test_later_parts_announce_progress_without_reading(self, run):
        from src.handler import handle_part_uploaded

        record = _part_record(part_number=3)
        record.s3["object"].update({"part-size": 8388608, "part-etag": "abc123"})
        result, bodies, events, s3 = run(handle_part_uploaded, record)
        assert result["action"] == "part_observed"
        assert s3.get_part_calls == []  # the part's bytes are not read
        # Only the asset lookup; no registration.
        assert [(m, path.split("?")[0]) for m, path, _b in bodies] == [
            ("GET", "/assets/by-location")
        ]
        [part] = _published(events, "ObjectPartReceived")
        assert part["asset_id"] == "ast-1"
        assert part["upload_id"] == "up-1"
        assert part["part_number"] == 3
        assert part["size"] == 8388608
        assert part["etag"] == "abc123"
        assert "envelope" not in part  # informational: never starts a pipeline

    def test_a_part_of_an_unregistered_upload_publishes_nothing(self, run):
        from src.handler import handle_part_uploaded

        result, _bodies, events, _s3 = run(
            handle_part_uploaded, _part_record(part_number=2), asset_id=None
        )
        assert result["action"] == "part_observed"
        assert _published(events, "ObjectPartReceived") == []

    def test_part_one_says_whether_it_is_decodable_from_the_start(self, run):
        from src.handler import handle_part_uploaded

        _result, _bodies, events, _s3 = run(handle_part_uploaded, _part_record())
        [started] = _published(events, "ObjectIngestStarted")
        # MP4_HEAD is an ftyp box with no moov yet: not decodable from the start.
        assert started["decodable_from_start"] is False

    def test_a_repeat_announcement_publishes_nothing(self, run):
        from src.handler import handle_part_uploaded

        result, _bodies, events, _s3 = run(
            handle_part_uploaded, _part_record(), decision="no_op", asset_id=None
        )
        assert result["decision"] == "no_op"
        assert events.entries == []

    def test_an_upload_completed_before_processing_is_left_to_object_created(self, run):
        from src.handler import handle_part_uploaded

        result, bodies, _events, _s3 = run(
            handle_part_uploaded, _part_record(), s3=_PartS3(status="COMPLETED")
        )
        assert result["reason"] == "upload_already_completed"
        assert bodies == []

    @pytest.mark.parametrize(
        ("code", "reason"),
        [
            ("NoSuchUpload", "upload_gone"),
            ("NoSuchPart", "part_missing"),
            ("MethodNotAllowed", "getpart_not_allowed"),
        ],
    )
    def test_unregistrable_uploads_are_skipped_not_retried(self, run, code, reason):
        from src.handler import handle_part_uploaded

        result, bodies, _events, _s3 = run(
            handle_part_uploaded, _part_record(), s3=_PartS3(error=_client_error(code))
        )
        assert result["reason"] == reason
        assert bodies == []

    def test_access_denied_raises_for_redrive(self, run):
        """A missing s3:GetIncompleteUpload must be loud, not a silent skip."""
        from src.handler import handle_part_uploaded

        with pytest.raises(ClientError):
            run(
                handle_part_uploaded,
                _part_record(),
                s3=_PartS3(error=_client_error("AccessDenied")),
            )

    def test_prefix_filter_applies_to_parts(self, run):
        import src.handler as h

        with patch.object(h.prefix_filter, "matches_prefix_filter", return_value=False):
            result, bodies, _events, s3 = run(h.handle_part_uploaded, _part_record())
        assert result["reason"] == "prefix_filter"
        assert s3.get_part_calls == [] and bodies == []

    def test_part_and_completion_never_share_an_idempotency_key(self):
        from src.handler import _idempotency_key

        loc = {"uri": "s3://b/k.mp4"}
        part = _idempotency_key(
            "POST",
            "/assets",
            {"storageLocation": loc, "uploadId": "u", "uploadStatus": "in_progress"},
        )
        done = _idempotency_key("POST", "/assets", {"storageLocation": loc, "uploadId": "u"})
        plain = _idempotency_key("POST", "/assets", {"storageLocation": loc})
        assert part != done
        # The completion keys exactly as a whole-object registration of the object did.
        assert done == plain


class TestCompletion:
    def test_upload_finalized_publishes_object_ingested(self):
        from src.handler import INGESTED_DECISIONS

        assert "upload_finalized" in INGESTED_DECISIONS

    def _run_created(self, decision):
        import src.handler as h
        from src.handler import S3EventRecord

        record = S3EventRecord(
            awsRegion="ca-central-1",
            eventTime="2026-11-03T12:00:00Z",
            eventName="ObjectCreated:Put",
            s3={"bucket": {"name": "b"}, "object": {"key": "in/feed.mp4", "size": 10}},
        )

        class _S3:
            def get_object_attributes(self, **_k):
                return {"ETag": "e", "Checksum": {"ChecksumCRC64NVME": "h"}}

            def head_object(self, **_k):
                return {"ContentLength": 10}

            def get_object_tagging(self, **_k):
                return {"TagSet": []}

        events = _FakeEvents()
        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=_S3()),
            patch.object(h.worker_runtime, "_get_events_client", return_value=events),
            patch.object(
                h.asset_client,
                "_asset_service_request",
                return_value=(200, {"data": {"decision": decision, "assetId": "ast-1"}}),
            ),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={"mediaType": "video", "format": "mp4", "mimeType": "video/mp4"},
            ),
        ):
            h.handle_object_created(record)
        return events

    def test_finalize_announces_completed_and_marks_the_ingest_finalized(self):
        events = self._run_created("upload_finalized")
        [ingested] = _published(events, "ObjectIngested")
        assert ingested["ingest_phase"] == "finalized"
        [completed] = _published(events, "ObjectIngestCompleted")
        assert completed["asset_id"] == "ast-1"
        assert completed["ingest_status"] == "completed"
        assert completed["envelope"]["subject"] == {"kind": "asset", "assetId": "ast-1"}

    def test_an_ordinary_ingest_is_not_a_completion(self):
        events = self._run_created("new_asset")
        [ingested] = _published(events, "ObjectIngested")
        assert ingested["ingest_phase"] == "ingested"
        assert _published(events, "ObjectIngestCompleted") == []


class TestAborted:
    def _record(self):
        from src.handler import S3EventRecord

        return S3EventRecord(
            awsRegion="ca-central-1",
            eventTime="2026-11-03T12:00:00Z",
            eventName="MultipartUpload:Aborted",
            s3={
                "bucket": {"name": "getpart-bucket"},
                "object": {"key": "incoming/feed.mp4", "upload-id": "up-1"},
            },
        )

    def test_an_aborted_upload_tombstones_its_receiving_asset(self, run):
        from src.handler import handle_upload_aborted

        result, bodies, events, _s3 = run(handle_upload_aborted, self._record())
        assert result["action"] == "upload_aborted"
        lookup = "/assets/by-location?rootId=test-connector-123&key=incoming%2Ffeed.mp4"
        assert [(m, p) for m, p, _ in bodies] == [
            ("GET", lookup),
            ("GET", lookup),
            ("PATCH", "/assets/ast-1/locations/loc-1"),
        ]
        assert bodies[2][2]["change"] == "mark-deleted"
        [deleted] = _published(events, "AssetDeleted")
        assert deleted["deletion_source"] == "upload_aborted"
        [aborted] = _published(events, "ObjectIngestAborted")
        assert aborted["asset_id"] == "ast-1"
        assert aborted["ingest_status"] == "aborted"

    def test_an_abort_over_an_existing_object_changes_nothing(self, run):
        from src.handler import handle_upload_aborted

        result, bodies, _events, _s3 = run(
            handle_upload_aborted, self._record(), s3=_PartS3(exists=True)
        )
        assert result["reason"] == "object_exists"
        assert bodies == []


class TestPartClassification:
    def test_prefetched_bytes_are_classified_without_an_s3_read(self):
        from src.classifier import classify_object

        with patch("boto3.client", side_effect=AssertionError("no S3 read expected")):
            result = classify_object("in/feed.mp4", size=None, bucket="b", prefetched=MP4_HEAD)
        assert result["mediaType"] == "video"


# ---------------------------------------------------------------------------
# S3's multipart-upload events, as delivered (EventBridge envelope in the SQS body)
# ---------------------------------------------------------------------------

EVENTS = Path(__file__).parent / "fixtures" / "s3-events"


class _SQSRecord:
    def __init__(self, body: str):
        self.message_id = "m-1"
        self.body = body
        self.event_source_arn = "arn:aws:sqs:ca-central-1:111122223333:ml-dev-connector-x-ingestion"


def _routed(fixture: str):
    """The S3EventRecord ``record_handler`` routes for a captured event."""
    import src.handler as h

    seen = []
    with patch.object(h, "route_event", side_effect=lambda r, **_k: seen.append(r) or {}):
        result = h.record_handler(_SQSRecord((EVENTS / fixture).read_text()))
    assert result["status"] == "success"
    [record] = seen
    return record


class TestS3MultipartEvents:
    def test_a_part_created_event_carries_its_upload_identity(self):
        record = _routed("part-created-complete-upload-part2.json")
        assert record.eventName == "MultipartUpload:PartUploaded"
        assert record.bucket.name == "s3pe-tmp-1795123417"
        assert record.object.key == "mp/complete.bin"
        assert record.object.uploadId.startswith("XdfxW1FUCUU0")
        assert record.object.partNumber == 2
        assert record.object.partSize == 1048576
        assert record.object.partETag == "e97514de642d37989fe8bd3dbe75d22d"

    def test_the_completion_carries_the_same_upload_id(self):
        part = _routed("part-created-complete-upload-part2.json")
        done = _routed("object-created-complete-multipart.json")
        assert done.eventName == "ObjectCreated:Put"
        assert done.object.uploadId == part.object.uploadId
        assert done.object.size == 6291456
        assert done.object.partNumber is None

    def test_an_abort_routes_to_the_abort_handler_with_its_upload_id(self):
        record = _routed("multipart-upload-aborted.json")
        assert record.eventName == "MultipartUpload:Aborted"
        assert record.object.key == "mp/aborted.bin"
        assert record.object.uploadId.startswith("vc86ebR7")
        assert record.object.partNumber is None

    def test_the_part_size_and_etag_reach_object_part_received(self, run):
        from src.handler import handle_part_uploaded

        record = _routed("part-created-complete-upload-part2.json")
        _result, _bodies, events, _s3 = run(handle_part_uploaded, record)
        [part] = _published(events, "ObjectPartReceived")
        assert part["part_number"] == 2
        assert part["size"] == 1048576
        assert part["etag"] == record.object.partETag


# ---------------------------------------------------------------------------
# decodable_from_start
# ---------------------------------------------------------------------------


def _box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


class TestDecodableFromStart:
    def _check(self, head: bytes) -> bool:
        from src.handler import decodable_from_start

        return decodable_from_start(head)

    def test_mp4_with_its_index_before_the_media(self):
        head = (
            _box(b"ftyp", b"isom" + b"\x00" * 8)
            + _box(b"moov", b"\x00" * 500)
            + _box(b"mdat", b"\x00" * 64)
        )
        assert self._check(head) is True

    def test_mp4_with_its_index_at_the_end(self):
        head = _box(b"ftyp", b"isom" + b"\x00" * 8) + _box(b"free") + _box(b"mdat", b"\x00" * 4096)
        assert self._check(head) is False

    def test_index_not_yet_reached_in_the_bytes_read(self):
        # moov is larger than the head we have: it still precedes the media.
        moov = (10_000_000).to_bytes(4, "big") + b"moov" + b"\x00" * 100
        assert self._check(_box(b"ftyp", b"isom") + moov) is True

    def test_a_64_bit_mdat_before_the_index(self):
        large_mdat = (1).to_bytes(4, "big") + b"mdat" + (5_000_000_000).to_bytes(8, "big")
        assert self._check(_box(b"ftyp", b"isom") + large_mdat) is False

    def test_fragmented_mp4(self):
        head = _box(b"ftyp", b"iso5") + _box(b"moov", b"mvex") + _box(b"moof", b"\x00" * 16)
        assert self._check(head) is True

    def test_mpeg_ts(self):
        packet = b"\x47" + b"\xff" * 187
        assert self._check(packet * 4) is True

    def test_matroska(self):
        assert self._check(b"\x1a\x45\xdf\xa3" + b"\x00" * 60) is True

    def test_anything_else(self):
        assert self._check(b"\x06\x0e\x2b\x34" + b"\x00" * 100) is False  # MXF key
        assert self._check(b"") is False
