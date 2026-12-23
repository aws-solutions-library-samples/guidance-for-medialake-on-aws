"""The trash purge worker deletes a removed representation's files (``RepresentationRemoved``).

The remove route deletes the rows and records the event in the same transaction; a rule puts
the event on the worker's queue. These tests drive the worker with that SQS record on a moto
bucket: the files are deleted, a file the asset still names is kept, only the asset's own
prefix is touched, and a refused delete is reported for redelivery (then the DLQ).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

DERIVED = "derived-bucket"
T = "tenant-1"
PREFIX = f"tenant/{T}/assets/a1/"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("DERIVED_BUCKET_NAME", DERIVED)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def bucket():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=DERIVED)
        import workers.trash_purge.handler as h

        h._s3 = None
        yield client


def _put(client, *keys):
    for key in keys:
        client.put_object(Bucket=DERIVED, Key=key, Body=b"x")


def _keys(client):
    return {o["Key"] for o in client.list_objects_v2(Bucket=DERIVED).get("Contents") or []}


def _record(files, message_id="m-1", asset_id="a1"):
    body = {
        "detail-type": "RepresentationRemoved",
        "source": "media-lake.assets",
        "detail": {
            "tenant_id": T,
            "asset_id": asset_id,
            "representation_id": "rep-proxy",
            "rev": 5,
        },
    }
    # ``files`` is what the remove recorded; the message itself carries no file list.
    return {
        "eventSource": "aws:sqs",
        "messageId": message_id,
        "body": json.dumps(body),
        "_recorded_files": files,
    }


_FROM_MESSAGE = object()


def _live(*uris, record=_FROM_MESSAGE):
    """The asset's remaining rows (one location row per uri) and its removal record.

    By default the record lists the files the test's ``_record`` names, as after a real remove. ``record``
    ``None`` is a remove that never committed; a list is the record's own file list.
    """
    repo = MagicMock()
    repo.get_representation.return_value = None  # the removed representation is gone
    repo.read_asset_partition.return_value = [
        {"entity_type": "location", "uri": u, "provider": "s3"} for u in uris
    ]
    repo._record = record
    return repo


def _run(records, repo, lambda_context):
    from workers.trash_purge.handler import handler

    if repo._record is _FROM_MESSAGE:
        files = records[0].get("_recorded_files", [])
        repo.get_representation_removal.return_value = {"managed_files": files}
    elif repo._record is None:
        repo.get_representation_removal.return_value = None
    else:
        repo.get_representation_removal.return_value = {"managed_files": repo._record}
    with patch("workers.trash_purge.handler._repository", repo):
        return handler({"Records": records}, lambda_context)


def test_the_removed_files_are_deleted(bucket, lambda_context):
    _put(bucket, PREFIX + "proxy.mp4", PREFIX + "proxy.m4a", PREFIX + "source.mxf")
    files = [f"s3://{DERIVED}/{PREFIX}proxy.mp4", f"s3://{DERIVED}/{PREFIX}proxy.m4a"]
    result = _run([_record(files)], _live(f"s3://{DERIVED}/{PREFIX}source.mxf"), lambda_context)
    assert result == {"batchItemFailures": []}
    assert _keys(bucket) == {PREFIX + "source.mxf"}


def test_a_file_the_asset_still_names_is_kept(bucket, lambda_context):
    shared = PREFIX + "shared.mov"
    _put(bucket, shared, PREFIX + "proxy.mp4")
    files = [f"s3://{DERIVED}/{shared}", f"s3://{DERIVED}/{PREFIX}proxy.mp4"]
    _run([_record(files)], _live(f"s3://{DERIVED}/{shared}"), lambda_context)
    assert _keys(bucket) == {shared}


def test_a_file_under_a_prefix_the_asset_still_names_is_kept(bucket, lambda_context):
    _put(bucket, PREFIX + "frames/0001.jpg", PREFIX + "frames/0002.jpg")
    files = [f"s3://{DERIVED}/{PREFIX}frames/0001.jpg"]
    _run([_record(files)], _live(f"s3://{DERIVED}/{PREFIX}frames/"), lambda_context)
    assert _keys(bucket) == {PREFIX + "frames/0001.jpg", PREFIX + "frames/0002.jpg"}


def test_a_recorded_prefix_is_listed_and_deleted(bucket, lambda_context):
    frames = PREFIX + "representations/rep-proxy/frames/"
    _put(bucket, frames + "0001.jpg", frames + "0002.jpg", PREFIX + "keep.mp4")
    _run([_record([f"s3://{DERIVED}/{frames}"])], _live(), lambda_context)
    assert _keys(bucket) == {PREFIX + "keep.mp4"}


def test_only_the_assets_own_prefix_and_the_derived_bucket_are_touched(bucket, lambda_context):
    other = f"tenant/{T}/assets/a2/stolen.mp4"
    _put(bucket, other)
    files = [f"s3://{DERIVED}/{other}", "s3://customer-bucket/clips/a.mp4"]
    _run([_record(files)], _live(), lambda_context)
    assert _keys(bucket) == {other}


def test_a_refused_delete_is_reported_so_sqs_retries_it(bucket, lambda_context):
    from workers.trash_purge import handler as h

    refusing = MagicMock()
    refusing.delete_objects.return_value = {
        "Errors": [{"Key": PREFIX + "proxy.mp4", "Code": "AccessDenied", "Message": "deny"}]
    }
    with patch.object(h, "_s3_client", return_value=refusing):
        result = _run(
            [_record([f"s3://{DERIVED}/{PREFIX}proxy.mp4"], message_id="m-9")],
            _live(),
            lambda_context,
        )
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-9"}]}


def test_a_message_that_is_not_a_removal_is_reported(bucket, lambda_context):
    record = {"eventSource": "aws:sqs", "messageId": "m-x", "body": json.dumps({"detail": {}})}
    assert _run([record], _live(), lambda_context) == {
        "batchItemFailures": [{"itemIdentifier": "m-x"}]
    }


# --- a message is not proof (review round 4, S2) ------------------------------


def test_a_message_for_a_live_representation_deletes_nothing_and_dead_letters(
    bucket, lambda_context
):
    _put(bucket, PREFIX + "proxy.mp4")
    repo = _live()
    repo.get_representation.return_value = {"representation_id": "rep-proxy"}
    result = _run(
        [_record([f"s3://{DERIVED}/{PREFIX}proxy.mp4"], message_id="m-live")], repo, lambda_context
    )
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-live"}]}
    assert _keys(bucket) == {PREFIX + "proxy.mp4"}
    repo.read_asset_partition.assert_not_called()


@pytest.mark.parametrize(
    "prefix",
    [PREFIX, PREFIX + "representations/", f"tenant/{T}/assets/", f"tenant/{T}/"],
    ids=["asset-prefix", "representations-folder", "assets-folder", "tenant-folder"],
)
def test_a_prefix_that_reaches_past_one_representation_deletes_nothing(
    bucket, lambda_context, prefix
):
    _put(bucket, PREFIX + "unregistered.mp4", PREFIX + "representations/r9/v1/x.mp4")
    result = _run(
        [_record([f"s3://{DERIVED}/{prefix}"], message_id="m-wide")], _live(), lambda_context
    )
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-wide"}]}
    assert len(_keys(bucket)) == 2


def test_a_message_without_a_representation_id_dead_letters(bucket, lambda_context):
    _put(bucket, PREFIX + "proxy.mp4")
    record = _record([f"s3://{DERIVED}/{PREFIX}proxy.mp4"], message_id="m-norep")
    body = json.loads(record["body"])
    body["detail"].pop("representation_id")
    record["body"] = json.dumps(body)
    assert _run([record], _live(), lambda_context) == {
        "batchItemFailures": [{"itemIdentifier": "m-norep"}]
    }
    assert _keys(bucket) == {PREFIX + "proxy.mp4"}


def test_a_replay_of_a_real_message_after_the_delete_is_harmless(bucket, lambda_context):
    _put(bucket, PREFIX + "proxy.mp4", PREFIX + "source.mxf")
    message = _record([f"s3://{DERIVED}/{PREFIX}proxy.mp4"])
    live = _live(f"s3://{DERIVED}/{PREFIX}source.mxf")
    assert _run([message], live, lambda_context) == {"batchItemFailures": []}
    live.delete_representation_removal.assert_called_once_with(T, "a1", "rep-proxy", 5)
    live._record = None  # the record went with the first delivery
    assert _run([message], live, lambda_context) == {"batchItemFailures": []}  # the replay
    assert _keys(bucket) == {PREFIX + "source.mxf"}


def test_a_source_original_key_a_live_row_names_is_never_deleted(bucket, lambda_context):
    source = PREFIX + "representations/rep-src/v1/source.mxf"
    _put(bucket, source)
    _run([_record([f"s3://{DERIVED}/{source}"])], _live(f"s3://{DERIVED}/{source}"), lambda_context)
    assert _keys(bucket) == {source}


# --- only what the remove recorded (review round 5, R5-1) ---------------------


@pytest.mark.parametrize(
    "forged",
    [
        f"s3://{DERIVED}/{PREFIX}representations/rep-live/",
        f"s3://{DERIVED}/{PREFIX}representations/rep-live/v1/unregistered.mp4",
        f"s3://{DERIVED}/{PREFIX}source/",
    ],
    ids=["prefix-under-a-live-rep", "exact-unregistered-key", "source-prefix"],
)
def test_an_invented_representation_id_deletes_nothing(bucket, lambda_context, forged):
    unregistered = PREFIX + "representations/rep-live/v1/unregistered.mp4"
    _put(bucket, unregistered, PREFIX + "source/x.mp4")
    record = _record([forged], message_id="m-forged")
    body = json.loads(record["body"])
    body["detail"]["representation_id"] = "nope"
    record["body"] = json.dumps(body)
    repo = _live(record=None)  # no remove ever committed for "nope"
    assert _run([record], repo, lambda_context) == {"batchItemFailures": []}
    assert _keys(bucket) == {unregistered, PREFIX + "source/x.mp4"}
    repo.delete_representation_removal.assert_not_called()


def test_the_message_cannot_widen_the_record(bucket, lambda_context):
    recorded = PREFIX + "representations/rep-proxy/v1/proxy.mp4"
    other = PREFIX + "representations/rep-live/v1/unregistered.mp4"
    _put(bucket, recorded, other)
    message = _record([f"s3://{DERIVED}/{recorded}"])
    # A forged extra list in the message body is ignored: only the record chooses files.
    body = json.loads(message["body"])
    body["detail"]["managed_files"] = [f"s3://{DERIVED}/{other}"]
    message["body"] = json.dumps(body)
    _run([message], _live(), lambda_context)
    assert _keys(bucket) == {other}


def test_a_delete_that_fails_once_keeps_the_record_and_the_retry_finishes(bucket, lambda_context):
    from workers.trash_purge import handler as h

    key = PREFIX + "representations/rep-proxy/v1/proxy.mp4"
    _put(bucket, key)
    message = _record([f"s3://{DERIVED}/{key}"], message_id="m-1")
    repo = _live()
    refusing = MagicMock()
    refusing.delete_objects.return_value = {"Errors": [{"Key": key, "Code": "SlowDown"}]}
    with patch.object(h, "_s3_client", return_value=refusing):
        assert _run([message], repo, lambda_context) == {
            "batchItemFailures": [{"itemIdentifier": "m-1"}]
        }
    repo.delete_representation_removal.assert_not_called()
    assert _run([message], repo, lambda_context) == {"batchItemFailures": []}
    repo.delete_representation_removal.assert_called_once()
    assert _keys(bucket) == set()
