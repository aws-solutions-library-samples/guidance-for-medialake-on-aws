"""S3 object versions through the connector.

Each test states one required behaviour of S3 object versions. Tests for behaviour
not yet implemented are ``xfail(strict=True)``: they run,
fail for the stated reason and report xfailed, so the suite stays green. When the
fix lands the test passes, strict turns that into a failure, and the marker must be
removed in the same change. A marker therefore cannot outlive its fix.

Events are built in the two shapes the worker receives:

* ``classic``: the EventBridge envelope a classic rule delivers to SQS.
* ``eventsv2``: what a connector's EventsV2 subscriber delivers. The ``aws.s3``
  event source's ``Data`` passed through ``EventsV2.ENVELOPE_JSONATA``, which
  merges ``version``, ``id`` (``aws:EventId``), ``time`` (``aws:IngestionTime``) and
  ``resources`` under the event's own fields.

Payload fields follow the AWS EventBridge event structure for S3
(https://docs.aws.amazon.com/AmazonS3/latest/userguide/ev-events.html):
``object.version-id``, ``object.etag``, ``object.sequencer``, ``deletion-type``,
``object-annotation``.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("CONNECTOR_ID", "test-connector-123")
os.environ.setdefault("TENANT_ID", "test-tenant-456")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "s3-connector-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Connectors")
# The connectors service always sets the worker's settings; an empty object is a
# connector with every setting at its default.
os.environ.setdefault("CONNECTOR_CONFIG", "{}")

BUCKET = "versioned-bucket"
KEY = "shows/ep01.mp4"
V2_ARN = "arn:aws:events:us-east-1:1:event-busv2/test-event-bus/abcdefghijklmnopqrstuvwxy"


def _s3_event(detail_type: str, obj: dict[str, Any], **detail: Any) -> dict[str, Any]:
    """An ``aws.s3`` EventBridge event as a classic rule delivers it."""
    return {
        "version": "0",
        "id": "17793124-05d4-b198-2fde-7ededc63b103",
        "detail-type": detail_type,
        "source": "aws.s3",
        "account": "111122223333",
        "time": "2026-11-16T12:00:00Z",
        "region": "us-east-1",
        "resources": [f"arn:aws:s3:::{BUCKET}"],
        "detail": {
            "version": "0",
            "event-version": "1.2",
            "bucket": {"name": BUCKET},
            "object": obj,
            **detail,
        },
    }


def _eventsv2_delivered(event: dict[str, Any]) -> dict[str, Any]:
    """The same event after an EventsV2 subscriber's ENVELOPE_JSONATA transform.

    ``$merge([{version, id, time, resources}, $events.Data])``: the event's own
    fields win, the bus fills what ``Data`` lacks.
    """
    data = {k: v for k, v in event.items() if k not in ("id", "version", "resources")}
    return {
        "version": "0",
        "id": "01JD0000000000000000000000",
        "time": "2026-11-16T12:00:01Z",
        "resources": [],
        **data,
    }


SHAPES = {"classic": lambda e: e, "eventsv2": _eventsv2_delivered}


def _created(version_id: str = "v-2", etag: str = "etag-2", sequencer: str = "0002") -> dict:
    return _s3_event(
        "Object Created",
        {
            "key": KEY,
            "size": 2048,
            "etag": etag,
            "version-id": version_id,
            "sequencer": sequencer,
        },
        reason="PutObject",
    )


class _Record:
    """The two SQS record attributes ``record_handler`` reads."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.message_id = "msg-1"
        self.body = json.dumps(body)
        self.event_source_arn = "arn:aws:sqs:us-east-1:1:connector-ingest"


class _RecordingS3:
    """S3 stub that records every call and its kwargs."""

    def __init__(self, current_version_id: str = "v-2") -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.current_version_id = current_version_id

    def get_object_attributes(self, **kwargs):
        self.calls.append(("get_object_attributes", kwargs))
        return {"ETag": '"etag-2"', "Checksum": {"ChecksumCRC64NVME": "crc-2"}}

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        return {"ContentLength": 2048, "VersionId": self.current_version_id}

    def get_object_tagging(self, **kwargs):
        self.calls.append(("get_object_tagging", kwargs))
        return {"TagSet": []}


class _Harness:
    """Runs ``record_handler`` with S3, the Asset Service and the buses faked."""

    def __init__(self, *, decision: str = "new_version", v2: bool = False) -> None:
        self.decision = decision
        self.v2 = v2
        self.s3 = _RecordingS3()
        self.requests: list[tuple[str, str, dict | None]] = []
        self.classic = MagicMock()
        self.classic.put_events.return_value = {"FailedEntryCount": 0, "Entries": []}
        self.v2_client = MagicMock()
        self.v2_client.put_events.return_value = {"Entries": [{"EventId": "e-1"}]}

    def _request(self, method, path, body=None, timeout=10):
        self.requests.append((method, path, body))
        if method == "GET":
            return 200, {
                "data": {
                    "assetId": "a-1",
                    "locationId": "loc-1",
                    "objectVersionId": "v-2",
                    "knownObjectVersionIds": ["v-1", "v-2"],
                }
            }
        if method == "POST" and path == "/assets":
            return 200, {"data": {"decision": self.decision, "assetId": "a-1"}}
        return 200, {}

    def run(self, body: dict[str, Any]) -> dict[str, Any]:
        import src.handler as h

        with (
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "EVENT_BUS_ARN", V2_ARN if self.v2 else ""),
            patch.object(h.event_publisher, "_events_v2_client", self.v2_client),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=self.s3),
            patch.object(h.worker_runtime, "_get_events_client", return_value=self.classic),
            patch.object(h.checksum_gate, "_enqueue_checksum_compute"),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={"mediaType": "video", "format": "mp4", "mimeType": "video/mp4"},
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=self._request),
        ):
            return h.record_handler(_Record(body))

    def register_body(self) -> dict[str, Any]:
        posts = [b for m, p, b in self.requests if m == "POST" and p == "/assets"]
        assert len(posts) == 1, self.requests
        return posts[0] or {}

    def published(self) -> list[dict[str, Any]]:
        """Every connector event entry, from whichever bus the harness used."""
        client = self.v2_client if self.v2 else self.classic
        return [e for c in client.put_events.call_args_list for e in c.kwargs["Entries"]]


# ---------------------------------------------------------------------------
# V1 — the S3 version id and ETag reach the Asset Service
# ---------------------------------------------------------------------------


def test_event_field_names_parse():
    from src.handler import S3Object

    obj = S3Object(**{"key": KEY, "etag": "etag-2", "version-id": "v-2", "sequencer": "0002"})
    assert (obj.versionId, obj.eTag, obj.sequencer) == ("v-2", "etag-2", "0002")


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_version_id_reaches_the_register_body(shape):
    harness = _Harness()
    harness.run(SHAPES[shape](_created()))
    body = harness.register_body()
    assert body["storageLocation"]["objectVersionId"] == "v-2"
    assert "versionId" not in body and "versionId" not in body["storageLocation"]
    # When storage wrote the version orders it among the asset's versions.
    assert body["objectModifiedAt"]


def test_the_events_etag_is_recorded_not_the_one_read_back():
    """3.5.1, carried into 3.6.0: the event names its version's ETag; the read-back
    (``GetObjectAttributes``) is only a fallback."""
    harness = _Harness()
    harness.run(_created(etag="etag-from-event"))
    assert harness.register_body()["eTag"] == "etag-from-event"


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_sequencer_reaches_the_register_body(shape):
    harness = _Harness()
    harness.run(SHAPES[shape](_created(sequencer="00A1")))
    assert harness.register_body().get("sequencer") == "00A1"


# ---------------------------------------------------------------------------
# V4 — every S3 read on the ingest path targets the event's version
# ---------------------------------------------------------------------------


def test_s3_reads_target_the_event_version():
    harness = _Harness()
    harness.run(_created(version_id="v-2"))
    reads = [(name, kw) for name, kw in harness.s3.calls]
    assert {name for name, _ in reads} >= {"head_object", "get_object_attributes"}
    assert all(kw.get("VersionId") == "v-2" for _, kw in reads), reads


# ---------------------------------------------------------------------------
# V6 — the idempotency key tells two versions with the same ETag apart
# ---------------------------------------------------------------------------


def test_idempotency_key_differs_per_version_with_same_etag():
    from src.handler import _idempotency_key

    def body(version_id: str) -> dict[str, Any]:
        return {
            "storageLocation": {
                "uri": f"s3://{BUCKET}/{KEY}",
                "locator": {"bucket": BUCKET, "key": KEY, "versionId": version_id},
            },
            "eTag": "same-etag",
            "versionId": version_id,
        }

    assert _idempotency_key("POST", "/assets", body("v-1")) != _idempotency_key(
        "POST", "/assets", body("v-2")
    )


def test_idempotency_key_is_stable_for_a_redelivery():
    """Already true; pinned so the V6 fix cannot break replay idempotency."""
    from src.handler import _idempotency_key

    body = {"storageLocation": {"uri": f"s3://{BUCKET}/{KEY}"}, "eTag": "e", "versionId": "v-1"}
    assert _idempotency_key("POST", "/assets", body) == _idempotency_key("POST", "/assets", body)


# ---------------------------------------------------------------------------
# V8 — removing a noncurrent version is not a restore
# ---------------------------------------------------------------------------


def _noncurrent_version_expired() -> dict[str, Any]:
    """S3 Lifecycle permanently deleting an OLD version; the current one stays."""
    return _s3_event(
        "Object Deleted",
        {"key": KEY, "etag": "etag-1", "version-id": "v-1", "sequencer": "0003"},
        reason="Lifecycle Expiration",
        **{"deletion-type": "Permanently Deleted"},
    )


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_noncurrent_version_expiry_is_not_announced_as_a_restore(shape):
    harness = _Harness()
    harness.run(SHAPES[shape](_noncurrent_version_expired()))
    types = [e["DetailType"] for e in harness.published()]
    assert "AssetFileRestored" not in types, types
    status_patches = [
        b
        for m, _p, b in harness.requests
        if m == "PATCH" and (b or {}).get("change") == "storage-status"
    ]
    assert not any((b or {}).get("status") == "available" for b in status_patches)
    removed = [
        b for m, _p, b in harness.requests if m == "PATCH" and b["change"] == "version-removed"
    ]
    assert removed == [{"change": "version-removed", "objectVersionId": "v-1", "sequencer": "0003"}]
    assert "AssetVersionRemoved" in types


def test_removing_a_delete_marker_still_reappears():
    """A removed marker is not a registered version: the reappear path stays."""
    harness = _Harness()
    harness.run(
        _s3_event(
            "Object Deleted",
            {"key": KEY, "version-id": "dm-1", "sequencer": "0009"},
            reason="DeleteObject",
            **{"deletion-type": "Permanently Deleted"},
        )
    )
    patches = [b for m, _p, b in harness.requests if m == "PATCH"]
    assert patches and patches[0]["change"] == "storage-status"
    assert patches[0]["status"] == "available"


# ---------------------------------------------------------------------------
# E5 — a redelivered S3 event is published once on EventsV2
# ---------------------------------------------------------------------------


def _object_ingested_dedup_ids(harness: _Harness) -> list[str | None]:
    return [
        e.get("SystemMetadata", {}).get("DeduplicationId")
        for e in harness.published()
        if e["DetailType"] == "ObjectIngested"
    ]


def test_redelivered_event_publishes_with_the_same_deduplication_id():
    harness = _Harness(v2=True)
    event = _eventsv2_delivered(_created(version_id="v-2"))
    harness.run(event)
    harness.run(event)
    ids = _object_ingested_dedup_ids(harness)
    assert len(ids) == 2 and ids[0] and ids[0] == ids[1], ids


def test_a_new_version_publishes_with_a_new_deduplication_id():
    harness = _Harness(v2=True)
    harness.run(_eventsv2_delivered(_created(version_id="v-2", sequencer="0002")))
    harness.run(_eventsv2_delivered(_created(version_id="v-3", sequencer="0003")))
    ids = _object_ingested_dedup_ids(harness)
    assert len(ids) == 2 and all(ids) and ids[0] != ids[1], ids


def test_eventsv2_publishes_keep_the_connector_event_group():
    """Already true; pinned so the E5 change keeps per-connector grouping (E6)."""
    harness = _Harness(v2=True)
    harness.run(_eventsv2_delivered(_created()))
    groups = {
        e["SystemMetadata"]["EventGroupId"]
        for e in harness.published()
        if e["DetailType"] == "ObjectIngested"
    }
    assert groups == {"test-tenant-456:connector:test-connector-123"}


# ---------------------------------------------------------------------------
# annotation events are handled, not ignored
# ---------------------------------------------------------------------------


def _annotation_created(name: str = "medialake.version-of") -> dict[str, Any]:
    return _s3_event(
        "Object Annotation Created",
        {"key": KEY, "etag": "etag-2", "version-id": "v-2", "sequencer": "0004"},
        reason="PutObjectAnnotation",
        **{"object-annotation": {"name": name, "size": 48, "etag": "ann-etag"}},
    )


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_annotation_created_is_routed(shape):
    harness = _Harness()
    result = harness.run(SHAPES[shape](_annotation_created()))
    (outcome,) = result["results"]
    assert outcome.get("action") != "ignored", outcome


def test_an_unversioned_bucket_reports_no_version():
    from src.handler import S3Object

    assert S3Object(**{"key": KEY, "version-id": "null"}).versionId is None
    assert S3Object(**{"key": KEY}).versionId is None


def test_the_etag_is_unquoted():
    from src.handler import S3Object

    assert S3Object(**{"key": KEY, "etag": '"abc"'}).eTag == "abc"


def test_unversioned_register_body_has_no_version_id():
    harness = _Harness()
    harness.run(_created(version_id="null"))
    body = harness.register_body()
    assert "versionId" not in body
    assert "objectVersionId" not in body["storageLocation"]


def test_classic_entries_carry_no_internal_keys():
    harness = _Harness(v2=False)
    harness.run(_created())
    assert all(not k.startswith("_") for e in harness.published() for k in e)


def test_no_deduplication_id_without_version_or_sequencer():
    harness = _Harness(v2=True)
    event = _s3_event("Object Created", {"key": KEY, "size": 5, "etag": "e"})
    harness.run(_eventsv2_delivered(event))
    assert _object_ingested_dedup_ids(harness) == [None]


def test_the_effective_retention_rides_the_registration():
    import src.handler as h

    harness = _Harness()
    with patch.object(h.worker_runtime, "VERSION_RETENTION", {"max_versions": 4, "source": "s3_lifecycle"}):
        harness.run(_created())
    assert harness.register_body()["versionRetention"] == {
        "maxVersions": 4,
        "source": "s3_lifecycle",
    }


def test_sync_history_rides_the_registration():
    harness = _Harness(decision="new_asset")
    body = _created()
    body["_origin"] = "sync"
    body["_history"] = [{"versionId": "v-1", "size": 1, "lastModified": "2026-01-01T00:00:00Z"}]
    harness.run(body)
    assert harness.register_body()["history"] == [
        {"objectVersionId": "v-1", "size": 1, "lastModified": "2026-01-01T00:00:00Z"}
    ]


def test_a_realtime_event_sends_no_history():
    harness = _Harness()
    harness.run(_created())
    assert "history" not in harness.register_body()


class _AnnotatedS3(_RecordingS3):
    def __init__(self, payload: dict | None) -> None:
        super().__init__()
        self.payload = payload

    def get_object_annotation(self, **kwargs):
        self.calls.append(("get_object_annotation", kwargs))
        if self.payload is None:
            err = Exception("none")
            err.response = {"Error": {"Code": "NoSuchAnnotation"}}
            raise err

        class _Body:
            def __init__(self, raw):
                self.raw = raw

            def read(self):
                return self.raw

        return {"AnnotationPayload": _Body(json.dumps(self.payload).encode())}

    def get_object_tagging(self, **kwargs):
        self.calls.append(("get_object_tagging", kwargs))
        return {"TagSet": [{"Key": "medialake-version-of", "Value": "tag-asset/tag-rep"}]}


LINK = {"assetId": "a-target", "representationId": "rep-target"}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_an_annotation_event_re_registers_with_the_link(shape):
    harness = _Harness(decision="link_as_version")
    harness.s3 = _AnnotatedS3(LINK)
    harness.run(SHAPES[shape](_annotation_created()))
    body = harness.register_body()
    assert body["versionOf"] == {**LINK, "carrier": "annotation"}
    reads = [kw for name, kw in harness.s3.calls if name == "get_object_annotation"]
    assert reads[0]["AnnotationName"] == "medialake.version-of"
    assert reads[0]["VersionId"] == "v-2"


def test_the_annotation_list_shape_live_events_carry_is_read():
    """Live ``Object Annotation Created`` events (us-east-1, 2026-11) carry a LIST under
    ``object-annotation``, not the single object the S3 docs show. Before the fix the
    record failed validation and the link never ran (test deployment, e2e run)."""
    harness = _Harness(decision="link_as_version")
    harness.s3 = _AnnotatedS3(LINK)
    event = _s3_event(
        "Object Annotation Created",
        {"key": KEY, "etag": "etag-2", "version-id": "v-2", "sequencer": "0004"},
        reason="PutObjectAnnotation",
        **{
            "object-annotation": [
                {"name": "ml-labels", "size": 12, "etag": "e-1"},
                {"name": "medialake.version-of", "size": 48, "etag": "ann-etag"},
            ]
        },
    )
    (outcome,) = harness.run(event)["results"]
    assert outcome.get("trigger") == "annotation", outcome
    assert harness.register_body()["versionOf"] == {**LINK, "carrier": "annotation"}


def test_an_existing_annotation_is_read_on_object_created():
    harness = _Harness(decision="version_of")
    harness.s3 = _AnnotatedS3(LINK)
    harness.run(_created())
    body = harness.register_body()
    assert body["versionOf"] == {**LINK, "carrier": "annotation"}


def test_the_version_of_tag_is_not_a_link():
    """Object tags carry no version link. The tag the fake S3 returns
    still rides objectTags untouched, but the registration sends no ``versionOf``."""
    harness = _Harness(decision="new_asset")
    harness.s3 = _AnnotatedS3(None)
    harness.run(_created())
    body = harness.register_body()
    assert "versionOf" not in body
    assert "medialake-version-of-overridden-tag" not in body.get("objectTags", {})


def test_a_malformed_annotation_is_ignored():
    harness = _Harness(decision="new_asset")
    harness.s3 = _AnnotatedS3({"assetId": "a/b"})
    harness.run(_created())
    assert "versionOf" not in harness.register_body()


def test_another_annotation_is_ignored():
    harness = _Harness()
    harness.s3 = _AnnotatedS3(LINK)
    result = harness.run(_annotation_created(name="ml-labels"))
    (outcome,) = result["results"]
    assert outcome["action"] == "annotation_ignored"
    assert not [m for m, p, _b in harness.requests if m == "POST"]


def test_removing_the_link_annotation_does_not_unlink():
    harness = _Harness()
    event = _s3_event(
        "Object Annotation Removed",
        {"key": KEY, "etag": "etag-2", "version-id": "v-2", "sequencer": "0005"},
        **{"object-annotation": {"name": "medialake.version-of"}},
    )
    (outcome,) = harness.run(event)["results"]
    assert outcome["action"] == "annotation_removed"
    assert harness.requests == []


# ---------------------------------------------------------------------------
# Hashless versions: native checksums, holding, the returned event
# ---------------------------------------------------------------------------

COMPUTE_QUEUE = "https://sqs.us-east-1.amazonaws.com/1/checksum-compute"


class _HashlessS3(_RecordingS3):
    """An object boto3 uploaded with its default CRC32: no CRC64NVME."""

    def get_object_attributes(self, **kwargs):
        self.calls.append(("get_object_attributes", kwargs))
        return {
            "ETag": '"etag-2"',
            "Checksum": {"ChecksumCRC32": "AAAAAQ==", "ChecksumType": "FULL_OBJECT"},
        }


class _HashlessHarness(_Harness):
    def __init__(self, *, decision: str, answer: dict | None = None) -> None:
        super().__init__(decision=decision)
        self.s3 = _HashlessS3()
        self.answer = answer or {}
        self.sqs = MagicMock()
        self.plain = MagicMock()

    def _request(self, method, path, body=None, timeout=10):
        status, payload = super()._request(method, path, body, timeout)
        if method == "POST" and path == "/assets":
            payload["data"].update(self.answer)
        return status, payload

    def run(self, body: dict[str, Any]) -> dict[str, Any]:
        import src.handler as h

        with (
            patch.object(h.checksum_gate, "CHECKSUM_COMPUTE_QUEUE_URL", COMPUTE_QUEUE),
            patch.object(h.worker_runtime, "_get_sqs_client", return_value=self.sqs),
            patch.object(h.worker_runtime, "ASSET_SERVICE_URL", "https://assets.example"),
            patch.object(h.worker_runtime, "CONNECTOR_CONFIG", {}),
            patch.object(h.worker_runtime, "EVENT_BUS_ARN", ""),
            patch.object(h.worker_runtime, "_get_s3_client", return_value=self.s3),
            patch.object(h.worker_runtime, "_get_events_client", return_value=self.classic),
            patch.object(h.checksum_gate, "_enqueue_checksum_compute", self.plain),
            patch.object(
                h.classifier,
                "classify_object",
                return_value={"mediaType": "video", "format": "mp4", "mimeType": "video/mp4"},
            ),
            patch.object(h.asset_client, "_asset_service_request", side_effect=self._request),
        ):
            return h.record_handler(_Record(body))

    def ingested(self) -> list[dict]:
        return [e for e in self.published() if e["DetailType"] == "ObjectIngested"]


def test_native_checksums_ride_a_registration_that_may_be_held():
    """The hold is the only behaviour: an event that can wait sends no flag."""
    harness = _HashlessHarness(decision="new_version")
    harness.run(_created())
    body = harness.register_body()
    assert body["nativeChecksums"] == [
        {"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "AAAAAQ=="}
    ]
    assert "checksum" not in body
    assert "checksumUnavailable" not in body
    assert "deferHashless" not in body


def test_a_crc64nvme_object_never_says_its_checksum_is_unavailable():
    harness = _Harness()
    harness.run(_created())
    assert "checksumUnavailable" not in harness.register_body()


def test_a_held_version_publishes_nothing_and_queues_its_checksum_with_the_event():
    harness = _HashlessHarness(
        decision="hash_pending", answer={"priorObjectVersionId": "v-1", "priorHashed": False}
    )
    event = _created()
    harness.run(event)

    assert harness.ingested() == []
    harness.plain.assert_not_called()
    kwargs = harness.sqs.send_message.call_args.kwargs
    assert kwargs["QueueUrl"] == COMPUTE_QUEUE
    request = json.loads(kwargs["MessageBody"])
    assert request["versionId"] == "v-2"
    assert request["replay"] == {
        "queueUrl": "https://sqs.us-east-1.amazonaws.com/1/connector-ingest",
        "body": event,
        "priorObjectVersionId": "v-1",
        "priorHashed": False,
    }


def test_a_held_version_that_cannot_be_queued_redrives():
    harness = _HashlessHarness(decision="hash_pending")
    harness.sqs.send_message.side_effect = RuntimeError("throttled")
    with pytest.raises(Exception, match="held version"):
        harness.run(_created())


def test_a_hashless_registration_still_queues_the_plain_compute():
    harness = _HashlessHarness(decision="new_version")
    harness.run(_created())
    harness.plain.assert_called_once()
    assert len(harness.ingested()) == 1


def test_the_returned_event_registers_with_its_checksum_and_is_never_held_again():
    harness = _HashlessHarness(decision="new_version")
    event = _created()
    event["_checksum"] = {"algorithm": "CRC64NVME", "value": "crc-computed", "versionId": "v-2"}
    harness.run(event)

    body = harness.register_body()
    assert body["checksum"] == {"algorithm": "CRC64NVME", "value": "crc-computed"}
    assert "checksumUnavailable" not in body
    harness.plain.assert_not_called()
    assert len(harness.ingested()) == 1


def test_a_checksum_for_another_version_is_not_used():
    harness = _HashlessHarness(decision="new_version")
    event = _created()
    event["_checksum"] = {"algorithm": "CRC64NVME", "value": "crc-other", "versionId": "v-9"}
    harness.run(event)
    body = harness.register_body()
    assert "checksum" not in body
    assert body["checksumUnavailable"] is True  # back once already: never held again


def test_an_event_returned_without_a_checksum_registers_as_it_stands():
    harness = _HashlessHarness(decision="new_version")
    event = _created()
    event["_checksum"] = {"unavailable": True}
    harness.run(event)
    body = harness.register_body()
    assert "checksum" not in body and body["checksumUnavailable"] is True
    assert len(harness.ingested()) == 1


def test_composite_checksums_keep_their_type():
    from src.handler import _native_checksums

    assert _native_checksums(
        {
            "ChecksumSHA256": "abc-3",
            "ChecksumCRC64NVME": "ignored",
            "ChecksumXXHASH128": "new-algorithm",
            "ChecksumType": "COMPOSITE",
        }
    ) == [
        {"algorithm": "SHA256", "type": "COMPOSITE", "value": "abc-3"},
        {"algorithm": "XXHASH128", "type": "COMPOSITE", "value": "new-algorithm"},
    ]


def test_the_queue_url_is_derived_from_the_source_arn():
    from src.handler import _queue_url_for_arn

    assert _queue_url_for_arn("arn:aws:sqs:sa-east-1:123:m2-cls-connector-x-ingestion") == (
        "https://sqs.sa-east-1.amazonaws.com/123/m2-cls-connector-x-ingestion"
    )
    assert _queue_url_for_arn("") == ""
    assert _queue_url_for_arn("arn:aws:lambda:us-east-1:1:function:f") == ""
