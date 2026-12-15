"""Recorded events and boundary answers for the S3 worker characterisation.

One scenario is one SQS batch. Events are EventBridge S3 events in the shape S3 sends them
(the three captured live ones are read from ``tests/fixtures/s3-events``; the rest follow the
same envelope). Boundary answers are fixed so a run depends only on the worker's own code.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "s3-events"
QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:ml-conn-char-realtime"
SYNC_QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:ml-conn-char-sync"
BUCKET = "char-bucket"
V2_BUS = "arn:aws:events:us-east-1:123456789012:event-busv2/char"
CHECKSUM_QUEUE = "https://sqs.us-east-1.amazonaws.com/123456789012/char-checksum"

#: Environment each profile starts the worker with. A profile is one process per version.
PROFILES: dict[str, dict[str, Any]] = {
    "classic": {"env": {}},
    "v2bus": {"env": {"EVENT_BUS_ARN": V2_BUS}},
    "checksum": {
        "env": {
            "CHECKSUM_COMPUTE_QUEUE_URL": CHECKSUM_QUEUE,
            "VERSION_RETENTION": json.dumps({"max_versions": 5, "source": "connector"}),
        }
    },
}


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def eb(
    detail_type: str,
    key: str,
    *,
    size: int | None = 2048,
    etag: str | None = "etag-1",
    version: str | None = None,
    sequencer: str | None = "seq-0001",
    **detail_extra: Any,
) -> dict[str, Any]:
    """An EventBridge S3 event."""
    obj: dict[str, Any] = {"key": key, "sequencer": sequencer}
    if size is not None:
        obj["size"] = size
    if etag:
        obj["etag"] = etag
    if version:
        obj["version-id"] = version
    detail: dict[str, Any] = {"version": "0", "bucket": {"name": BUCKET}, "object": obj}
    detail.update(detail_extra)
    return {
        "version": "0",
        "id": "11111111-2222-3333-4444-555555555555",
        "detail-type": detail_type,
        "source": "aws.s3",
        "account": "123456789012",
        "time": "2026-12-01T10:00:00Z",
        "region": "us-east-1",
        "resources": [f"arn:aws:s3:::{BUCKET}"],
        "detail": detail,
    }


def part_event(detail_type: str, key: str, upload: str, **upload_fields: Any) -> dict[str, Any]:
    event = eb(detail_type, key, size=None, etag=None, sequencer=None)
    event["detail"]["multipart-upload-event-data"] = {"upload-id": upload, **upload_fields}
    return event


def command(name: str, **fields: Any) -> dict[str, Any]:
    return {"_command": name, "bucket": BUCKET, "requestId": "req-1", "assetId": "a-1", **fields}


def sc(name: str, *bodies: Any, profile: str = "classic", arn: str = QUEUE_ARN, **opts: Any) -> dict[str, Any]:
    return {"name": name, "profile": profile, "bodies": list(bodies), "arn": arn, **opts}


PART_CONFIG = {"partIngest": True}
EXCLUDE = {"prefixFilter": {"include": [], "exclude": ["private/"]}}
INCLUDE = {"prefixFilter": {"include": ["media/"], "exclude": []}}

_CLASSIC: list[dict[str, Any]] = [
    # ---- ObjectCreated: ingest -------------------------------------------------------------
    sc("created_image", eb("Object Created", "media/photo.jpg")),
    sc("created_video_versioned", eb("Object Created", "media/clip.mp4", version="v-77", size=9_000_000)),
    sc("created_unversioned_null", eb("Object Created", "media/a.png", version="null")),
    sc("created_glacier", eb("Object Created", "media/cold.mp4"), storage_class="GLACIER"),
    sc("created_key_with_specials", eb("Object Created", "media/a b+c%20d.jpg")),
    sc("created_no_size_uses_head", eb("Object Created", "media/nosize.jpg", size=None), head_size=4096),
    sc("created_head_missing", eb("Object Created", "media/gone.jpg"), head_404=True),
    sc("created_multipart_complete", _fixture("object-created-complete-multipart.json")),
    sc("created_bracket_stl", eb("Object Created", "media/bracket-mount-binary.stl")),
    sc("created_unknown_extension", eb("Object Created", "media/blob.zzz")),
    sc("created_with_tags", eb("Object Created", "media/tagged.jpg"), tags=[("project", "alpha"), ("rights", "own")]),
    sc("created_batch_of_three", eb("Object Created", "media/b1.jpg"), eb("Object Created", "media/b2.mp4"), eb("Object Created", "media/b3.png")),
    sc("created_sync_origin", eb("Object Created", "media/synced.jpg"), arn=SYNC_QUEUE_ARN),
    sc("created_explicit_origin_marker", {**eb("Object Created", "media/m.jpg"), "_origin": "sync"}),
    sc(
        "created_replay_overrides_history",
        {
            **eb("Object Created", "media/replay.jpg"),
            "_overrides": {"classification": {"mediaType": "image", "format": "png"}, "dedupStrategy": "merge"},
            "_history": [{"versionId": "v-1", "eTag": "e-1", "size": 10, "lastModified": "2026-01-01T00:00:00Z"}],
        },
    ),
    # decisions the Asset Service can answer
    *[
        sc(f"created_decision_{d}", eb("Object Created", f"media/{d}.jpg"), decision=d)
        for d in (
            "independent",
            "duplicate_linked",
            "new_version",
            "version_of",
            "link_as_version",
            "upload_finalized",
            "duplicate_review",
            "duplicate_prevented",
            "duplicate_merged",
            "storage_class_reconciled",
            "no_op",
            "reconciled",
            "derived_representation",
        )
    ],
    sc("created_prefix_excluded", eb("Object Created", "private/secret.jpg"), config=EXCLUDE),
    sc("created_prefix_not_included", eb("Object Created", "other/x.jpg"), config=INCLUDE),
    sc("created_prefix_included", eb("Object Created", "media/x.jpg"), config=INCLUDE),
    sc("created_asset_5xx", eb("Object Created", "media/five.jpg"), post_status=503),
    sc("created_asset_unreachable", eb("Object Created", "media/down.jpg"), post_status=0),
    sc("created_asset_4xx_terminal", eb("Object Created", "media/four.jpg"), post_status=422, post_body={"error": {"code": "VALIDATION_ERROR", "message": "bad"}}),
    sc("created_asset_409_other", eb("Object Created", "media/conflict.jpg"), post_status=409, post_body={"error": {"code": "CONFLICT"}}),
    sc("created_root_not_accepting", eb("Object Created", "media/paused.jpg"), post_status=409, post_body={"error": {"code": "ROOT_NOT_ACCEPTING"}}),
    sc("created_root_deleted", eb("Object Created", "media/rootgone.jpg"), post_status=409, post_body={"error": {"code": "ROOT_DELETED"}}),
    sc("created_root_not_accepting_retried", eb("Object Created", "media/paused2.jpg"), post_status=409, post_body={"error": {"code": "ROOT_NOT_ACCEPTING"}}, receive_count=3),
    sc("created_no_asset_url", eb("Object Created", "media/x.jpg"), no_asset_url=True),
    sc("created_no_config", eb("Object Created", "media/x.jpg"), no_config=True),
    # ---- multipart first-part intake and aborts ---------------------------------------------
    sc("part_first", _fixture("part-created-complete-upload-part2.json"), config=PART_CONFIG),
    sc("part_first_number_one", part_event("Object Multipart Upload Part Created", "mp/first.mp4", "up-1", **{"part-number": 1, "part-size": 5242880, "part-etag": "pe-1"}), config=PART_CONFIG),
    sc("part_later", part_event("Object Multipart Upload Part Created", "mp/first.mp4", "up-1", **{"part-number": 2, "part-size": 5242880, "part-etag": "pe-2"}), config=PART_CONFIG),
    sc("part_asset_exists", part_event("Object Multipart Upload Part Created", "mp/known.mp4", "up-2", **{"part-number": 1, "part-size": 5242880, "part-etag": "pe-1"}), config=PART_CONFIG, by_location="found"),
    sc("part_getpart_denied", part_event("Object Multipart Upload Part Created", "mp/denied.mp4", "up-3", **{"part-number": 1, "part-size": 5242880, "part-etag": "pe-1"}), config=PART_CONFIG, get_part_error="AccessDenied"),
    sc("part_getpart_nosuchupload", part_event("Object Multipart Upload Part Created", "mp/late.mp4", "up-4", **{"part-number": 1, "part-size": 5242880, "part-etag": "pe-1"}), config=PART_CONFIG, get_part_error="NoSuchUpload"),
    sc("part_prefix_excluded", part_event("Object Multipart Upload Part Created", "private/p.mp4", "up-5", **{"part-number": 1, "part-size": 5242880, "part-etag": "pe-1"}), config={**PART_CONFIG, **EXCLUDE}),
    sc("part_upload_aborted", _fixture("multipart-upload-aborted.json"), config=PART_CONFIG, by_location="found", head_404=True),
    sc("part_upload_aborted_unknown", part_event("Object Multipart Upload Aborted", "mp/none.mp4", "up-6"), config=PART_CONFIG, head_404=True),
    sc("part_upload_aborted_object_exists", part_event("Object Multipart Upload Aborted", "mp/exists.mp4", "up-7"), config=PART_CONFIG, by_location="found", object_exists=True),
    # ---- deletes ------------------------------------------------------------------------------
    sc("deleted_gone", eb("Object Deleted", "media/del.jpg", reason="DeleteObject", **{"deletion-type": "Permanently Deleted"}), by_location="found", head_404=True),
    sc("deleted_visible_again", eb("Object Deleted", "media/back.jpg", **{"deletion-type": "Permanently Deleted"}, reason="DeleteObject"), by_location="found"),
    sc("deleted_unknown_asset", eb("Object Deleted", "media/never.jpg", **{"deletion-type": "Permanently Deleted"}), by_location="missing", head_404=True),
    sc("deleted_version_removed", eb("Object Deleted", "media/ver.jpg", version="v-old", **{"deletion-type": "Permanently Deleted"}, reason="Lifecycle Expiration"), by_location="found", current_version="v-cur"),
    sc("deleted_served_version_removed_nothing_left", eb("Object Deleted", "media/ver2.jpg", version="v-old", **{"deletion-type": "Permanently Deleted"}), by_location="found", head_404=True),
    sc("deleted_version_unknown_to_catalog", eb("Object Deleted", "media/ver3.jpg", version="v-x", **{"deletion-type": "Permanently Deleted"}), by_location="found", current_version="v-cur"),
    sc("deleted_head_error", eb("Object Deleted", "media/ver4.jpg", **{"deletion-type": "Permanently Deleted"}), by_location="found", head_error="InternalError"),
    sc("delete_marker_created", eb("Object Deleted", "media/hide.jpg", version="v-dm", **{"deletion-type": "Delete Marker Created"}), by_location="found"),
    sc("delete_marker_unknown", eb("Object Deleted", "media/hide2.jpg", **{"deletion-type": "Delete Marker Created"}), by_location="missing"),
    # ---- restores -------------------------------------------------------------------------------
    sc("restore_initiated", eb("Object Restore Initiated", "media/cold.mp4"), by_location="found"),
    sc("restore_completed", eb("Object Restore Completed", "media/cold.mp4", **{"restore-expiry-time": "2026-12-20T00:00:00Z"}), by_location="found", restore='ongoing-request="false", expiry-date="Sun, 20 Dec 2026 00:00:00 GMT"'),
    sc("restore_completed_no_head", eb("Object Restore Completed", "media/cold2.mp4"), by_location="found", head_404=True),
    sc("restore_expired", eb("Object Restore Expired", "media/cold.mp4"), by_location="found"),
    sc("restore_initiated_unknown_asset", eb("Object Restore Initiated", "media/unk.mp4"), by_location="missing"),
    # ---- storage class and tiering events --------------------------------------------------------
    sc("lifecycle_transition", eb("Object Storage Class Changed", "media/aged.mp4"), by_location="found", storage_class="GLACIER_IR"),
    sc("lifecycle_transition_head_missing", eb("Object Storage Class Changed", "media/aged2.mp4"), by_location="found", head_404=True),
    sc("intelligent_tiering_head_tier", eb("Object Access Tier Changed", "media/it.mp4", **{"destination-access-tier": "ARCHIVE_ACCESS"}), by_location="found", storage_class="INTELLIGENT_TIERING", access_tier="ARCHIVE_ACCESS"),
    sc("intelligent_tiering_event_tier", eb("Object Access Tier Changed", "media/it2.mp4", **{"destination-access-tier": "DEEP_ARCHIVE_ACCESS"}), by_location="found", storage_class="INTELLIGENT_TIERING"),
    sc("intelligent_tiering_no_tier", eb("Object Access Tier Changed", "media/it3.mp4"), by_location="found", storage_class="INTELLIGENT_TIERING"),
    # ---- tags, ACL, annotations ---------------------------------------------------------------
    sc("tags_put", eb("Object Tags Added", "media/t.jpg"), by_location="found", tags=[("k", "v")]),
    sc("tags_put_unknown_asset", eb("Object Tags Added", "media/t2.jpg"), by_location="missing"),
    sc("tags_deleted", eb("Object Tags Deleted", "media/t.jpg"), by_location="found"),
    sc("acl_updated", eb("Object ACL Updated", "media/acl.jpg")),
    sc("annotation_created_version_link", eb("Object Annotation Created", "media/v2.jpg", version="v-2", **{"object-annotation": [{"name": "medialake.version-of", "size": 10}]})),
    sc("annotation_created_other", eb("Object Annotation Created", "media/v3.jpg", **{"object-annotation": {"name": "owner.note", "size": 5}})),
    sc("annotation_removed", eb("Object Annotation Removed", "media/v2.jpg", **{"object-annotation": [{"name": "medialake.version-of"}]})),
    # ---- platform commands -----------------------------------------------------------------------
    sc("command_restore_version", command("restore_version", key="media/rv.jpg", objectVersionId="v-old", representationId="r-1", versionId="ver-2")),
    sc("command_restore_version_incomplete", command("restore_version", key="media/rv.jpg")),
    sc("command_restore_version_denied", command("restore_version", key="media/rv.jpg", objectVersionId="v-old"), copy_error="AccessDenied"),
    sc("command_restore_archived", command("restore_archived", key="media/cold.mp4", days=7, retrievalTier="Standard")),
    sc("command_restore_archived_expedited_unavailable", command("restore_archived", key="media/cold.mp4", days=3, retrievalTier="Expedited"), restore_error_once="GlacierExpeditedRetrievalNotAvailable"),
    sc("command_restore_archived_in_progress", command("restore_archived", key="media/cold.mp4", days=3), restore_error="RestoreAlreadyInProgress"),
    sc("command_restore_archived_active_tier", command("restore_archived", key="media/it.mp4", days=3), storage_class="INTELLIGENT_TIERING", restore_error="InvalidObjectState"),
    sc("command_restore_archived_failure", command("restore_archived", key="media/cold.mp4", days=3), restore_error="AccessDenied"),
    sc("command_set_tier", command("set_tier", key="media/hot.mp4", storageClass="GLACIER_IR"), tags=[("owner", "me")]),
    sc("command_set_tier_refused", command("set_tier", key="media/hot.mp4", storageClass="GLACIER_IR"), tag_error="AccessDenied"),
    sc("command_copy_class_readable", command("copy_class", key="media/hot.mp4", storageClass="STANDARD_IA")),
    sc("command_copy_class_offline_restore_first", command("copy_class", key="media/cold.mp4", storageClass="STANDARD"), storage_class="GLACIER"),
    sc("command_copy_class_restore_in_progress", command("copy_class", key="media/cold.mp4", storageClass="STANDARD"), storage_class="GLACIER", restore='ongoing-request="true"'),
    sc("command_copy_class_restored", command("copy_class", key="media/cold.mp4", storageClass="STANDARD"), storage_class="GLACIER", restore='ongoing-request="false", expiry-date="Sun, 20 Dec 2026 00:00:00 GMT"'),
    sc("command_copy_class_over_5gb", command("copy_class", key="media/huge.mov", storageClass="STANDARD_IA"), head_size=12 * 1024**3),
    sc("command_copy_class_part_fails", command("copy_class", key="media/huge.mov", storageClass="STANDARD_IA"), head_size=12 * 1024**3, part_error="InternalError"),
    sc("command_unknown", command("no_such_command", key="x")),
    # ---- malformed and foreign input ---------------------------------------------------------------
    sc("body_invalid_json", "{not json"),
    sc("body_wrong_source", {**eb("Object Created", "media/x.jpg"), "source": "aws.ec2"}),
    sc("body_missing_detail_fields", {"source": "aws.s3", "detail-type": "Object Created", "detail": {"bucket": {"name": BUCKET}}}),
    sc("body_unhandled_detail_type", eb("Object Something New", "media/x.jpg")),
    sc("body_missing_key", {**eb("Object Created", "media/x.jpg"), "detail": {"bucket": {"name": BUCKET}, "object": {"size": 1}}}),
    sc("body_mixed_batch", eb("Object Created", "media/ok.jpg"), "{bad", eb("Object Deleted", "media/ok.jpg", **{"deletion-type": "Permanently Deleted"})),
]

_V2: list[dict[str, Any]] = [
    sc("v2_created_image", eb("Object Created", "media/photo.jpg", version="v-1"), profile="v2bus"),
    sc("v2_created_throttled_then_ok", eb("Object Created", "media/throttle.jpg"), profile="v2bus", v2_throttle=2),
    sc("v2_created_batch", eb("Object Created", "media/a.jpg", version="v-1"), eb("Object Created", "media/b.jpg", sequencer=None), profile="v2bus"),
    sc("v2_publish_failure", eb("Object Created", "media/fail.jpg"), profile="v2bus", v2_throttle=99),
    sc("v2_restore_completed", eb("Object Restore Completed", "media/cold.mp4"), profile="v2bus", by_location="found"),
]

_CHECKSUM: list[dict[str, Any]] = [
    sc("checksum_present", eb("Object Created", "media/c1.jpg"), profile="checksum"),
    sc("checksum_absent_enqueued", eb("Object Created", "media/c2.jpg"), profile="checksum", no_checksum=True),
    sc("checksum_absent_enqueue_fails", eb("Object Created", "media/c3.jpg"), profile="checksum", no_checksum=True, sqs_error="QueueDoesNotExist"),
    sc("checksum_hash_pending_held", eb("Object Created", "media/c4.jpg"), profile="checksum", no_checksum=True, decision="hash_pending"),
    sc(
        "checksum_replayed_with_value",
        {**eb("Object Created", "media/c5.jpg"), "_checksum": {"crc64nvme": "cmVwbGF5", "unavailable": False}},
        profile="checksum",
        no_checksum=True,
    ),
    sc(
        "checksum_replayed_unavailable",
        {**eb("Object Created", "media/c6.jpg"), "_checksum": {"unavailable": True}},
        profile="checksum",
        no_checksum=True,
    ),
]

_ALL = {"classic": _CLASSIC, "v2bus": _V2, "checksum": _CHECKSUM}


def scenarios_for(profile: str) -> list[dict[str, Any]]:
    return copy.deepcopy(_ALL[profile])


def all_scenario_names() -> list[str]:
    return [s["name"] for items in _ALL.values() for s in items]


def sqs_event(scenario: dict[str, Any]) -> dict[str, Any]:
    records = []
    for i, body in enumerate(scenario["bodies"]):
        records.append(
            {
                "messageId": f"msg-{scenario['name']}-{i}",
                "receiptHandle": f"rh-{i}",
                "body": body if isinstance(body, str) else json.dumps(body),
                "attributes": {
                    "ApproximateReceiveCount": str(scenario.get("receive_count", 1)),
                    "SentTimestamp": "1799999990000",
                    "ApproximateFirstReceiveTimestamp": "1799999991000",
                },
                "messageAttributes": {},
                "md5OfBody": "x",
                "eventSource": "aws:sqs",
                "eventSourceARN": scenario["arn"],
                "awsRegion": "us-east-1",
            }
        )
    return {"Records": records}


# ------------------------------------------------------------------------------------------------
# Boundary answers
# ------------------------------------------------------------------------------------------------

_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 64
_MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * 64
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _body_for(key: str) -> bytes:
    lower = key.lower()
    if lower.endswith((".mp4", ".mov")):
        return _MP4
    if lower.endswith(".png"):
        return _PNG
    return _JPEG


_STATE: dict[str, Any] = {}


def answer(service: str, method: str, kwargs: dict[str, Any], sc_: dict[str, Any]) -> Any:
    """What a boto3 call returns in this scenario (or an exception / ('client_error', code))."""
    key = kwargs.get("Key", "")
    if service == "s3":
        if method == "head_object":
            if sc_.get("head_404"):
                return ("client_error", "404")
            if sc_.get("head_error"):
                return ("client_error", sc_["head_error"])
            out: dict[str, Any] = {
                "ContentLength": sc_.get("head_size", 2048),
                "ETag": '"etag-head"',
                "LastModified": dt.datetime(2026, 11, 1, 12, 0, tzinfo=dt.UTC),
                "VersionId": sc_.get("current_version", "v-head"),
                "ContentType": "application/octet-stream",
            }
            if sc_.get("storage_class"):
                out["StorageClass"] = sc_["storage_class"]
            if sc_.get("restore"):
                out["Restore"] = sc_["restore"]
            if sc_.get("access_tier"):
                out["ArchiveStatus"] = sc_["access_tier"]
            return out
        if method == "get_object":
            return {"Body": _body_for(key), "ContentLength": 64, "ContentRange": "bytes 0-63/2048"}
        if method == "get_object_tagging":
            return {"TagSet": [{"Key": k, "Value": v} for k, v in sc_.get("tags", [])]}
        if method == "get_object_attributes":
            if sc_.get("no_checksum"):
                return {"ObjectSize": 2048}
            return {"Checksum": {"ChecksumCRC64NVME": "Y2hhcmFjdA==", "ChecksumType": "FULL_OBJECT"}, "ObjectSize": 2048}
        if method == "get_part":
            if sc_.get("get_part_error"):
                return ("client_error", sc_["get_part_error"])
            return {"Body": _MP4, "MultipartUploadStatus": "IN_PROGRESS", "ContentRange": "bytes 0-95/5242880"}
        if method == "list_objects_v2":
            return {"KeyCount": 0, "Contents": []}
        if method == "restore_object":
            if sc_.get("restore_error"):
                return ("client_error", sc_["restore_error"])
            if sc_.get("restore_error_once") and not _STATE.get(("restore_once", sc_["name"])):
                _STATE[("restore_once", sc_["name"])] = True
                return ("client_error", sc_["restore_error_once"])
            return {}
        if method == "copy_object":
            if sc_.get("copy_error"):
                return ("client_error", sc_["copy_error"])
            return {"VersionId": "v-new", "CopyObjectResult": {"ETag": '"e"'}}
        if method == "put_object_tagging":
            if sc_.get("tag_error"):
                return ("client_error", sc_["tag_error"])
            return {}
        if method == "create_multipart_upload":
            return {"UploadId": "mpu-1"}
        if method == "upload_part_copy":
            if sc_.get("part_error"):
                return ("client_error", sc_["part_error"])
            return {"CopyPartResult": {"ETag": '"p"'}}
        if method == "complete_multipart_upload":
            return {"VersionId": "v-new"}
        return {}
    if service == "sqs":
        if method == "get_queue_attributes":
            return {"Attributes": {"RedrivePolicy": json.dumps({"maxReceiveCount": 3})}}
        if method == "send_message" and sc_.get("sqs_error"):
            return ("client_error", sc_["sqs_error"])
        return {"MessageId": "m-1"}
    if service == "events":
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "e-1"} for _ in kwargs.get("Entries", [])]}
    if service == "eventbridgev2":
        entries = kwargs.get("Entries", [])
        left = _STATE.setdefault(("throttle", sc_["name"]), sc_.get("v2_throttle", 0))
        if left > 0:
            _STATE[("throttle", sc_["name"])] = left - 1
            return {"FailedEntryCount": len(entries), "Entries": [{"ErrorCode": "Throttling", "ErrorMessage": "slow"} for _ in entries]}
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "e-2"} for _ in entries]}
    return {}


def asset_answer(method: str, path: str, body: Any, sc_: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """What the Asset Service returns for this call in this scenario."""
    if method == "POST" and path == "/assets":
        status = sc_.get("post_status", 201)
        if status >= 400 or status == 0:
            return status, sc_.get("post_body", {"error": {"code": "ERR"}})
        decision = sc_.get("decision", "new_asset")
        return status, {"data": {"decision": decision, "assetId": "a-new", "canonicalAssetId": "a-canon", "targetAssetId": "a-target"}}
    if method == "GET" and path.startswith("/assets/by-location"):
        if sc_.get("by_location", "found") == "missing":
            return 404, {"error": {"code": "NOT_FOUND"}}
        if sc_.get("by_location") == "found" or "by_location" in sc_:
            return 200, {
                "data": {
                    "assetId": "a-1",
                    "representationId": "r-1",
                    "componentId": "c-1",
                    "locationId": "l-1",
                    "objectVersionId": "v-old",
                    "knownObjectVersionIds": ["v-old", "v-older"],
                }
            }
        return 404, {"error": {"code": "NOT_FOUND"}}
    return 200, {"data": {}}
