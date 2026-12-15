"""Sync over a versioned bucket.

* Manifest rows name each object's CURRENT S3 version (``Bucket,Key,VersionId``,
  from ``list_object_versions``); a key whose latest version is a delete marker is
  not a row; an unversioned bucket's version is ``null``.
* The processor compares ``(uri, versionId)``: a known location at another S3 version
  is re-ingested ("modified"), not skipped.
* History import (``importHistory``) lists a NEW object's older versions in the
  processor, capped by retention, oldest first, and sends them with the current one;
  the Asset Service records them behind it when it mints the asset.
* The processor and relay forward the version id; the relay forwards the history.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from datetime import UTC as _UTC
from datetime import datetime as _dt
from unittest.mock import MagicMock, patch

from connectors.workers.sync.engine import handler as engine

_T2 = _dt(2026, 1, 2, tzinfo=_UTC)
_T3 = _dt(2026, 1, 3, tzinfo=_UTC)
_T4 = _dt(2026, 1, 4, tzinfo=_UTC)


def _versions_page():
    return {
        "Versions": [
            {"Key": "media/a.png", "VersionId": "v-3", "IsLatest": True, "LastModified": 3},
            {"Key": "media/a.png", "VersionId": "v-2", "IsLatest": False, "LastModified": 2},
            {"Key": "media/a.png", "VersionId": "v-1", "IsLatest": False, "LastModified": 1},
            {"Key": "media/b.png", "VersionId": "v-9", "IsLatest": True, "LastModified": 4},
            {"Key": "media/u.png", "VersionId": "null", "IsLatest": True, "LastModified": 5},
            {"Key": "media/c.png", "VersionId": "c-1", "IsLatest": False, "LastModified": 1},
        ],
        "DeleteMarkers": [
            {"Key": "media/c.png", "VersionId": "dm-1", "IsLatest": True, "LastModified": 6}
        ],
    }


@patch.object(engine, "REPORTS_BUCKET", "infra")
@patch.object(engine, "s3_client")
def test_the_manifest_names_each_current_version(mock_s3):
    paginator = MagicMock()
    paginator.paginate.return_value = [_versions_page()]
    mock_s3.get_paginator.return_value = paginator
    mock_s3.put_object.return_value = {"ETag": '"e"'}

    result = engine._generate_list_manifest("src", "media/", "job-1", "conn-1")

    assert mock_s3.get_paginator.call_args.args[0] == "list_object_versions"
    # Chunk mode: one line per object, ``<encoded key>\t<current version id>``.
    written = {
        c.kwargs["Key"]: c.kwargs["Body"].decode() for c in mock_s3.put_object.call_args_list
    }
    lines = [ln for k in sorted(written) if "/chunks/" in k for ln in written[k].splitlines()]
    assert sorted(lines) == [
        "media/a.png\tv-3",
        "media/b.png\tv-9",
        "media/u.png\tnull",
    ]
    assert result["count"] == 3


@patch.object(engine, "ACCOUNT_ID", "111")
@patch.object(engine, "BATCH_ROLE_ARN", "arn:role")
@patch.object(engine, "PROCESSOR_LAMBDA_ARN", "arn:fn")
@patch.object(engine, "REPORTS_BUCKET", "infra")
@patch.object(engine, "s3control")
def test_the_batch_job_reads_the_version_column_and_the_history_option(mock_control):
    mock_control.create_job.return_value = {"JobId": "j"}
    engine._create_batch_job(
        manifest={"key": "k", "etag": "e", "count": 1},
        bucket_name="src",
        connector_id="c",
        tenant_id="t",
        job_id="job",
        target_queue_url="q",
        import_history=True,
        max_versions=5,
    )
    kwargs = mock_control.create_job.call_args.kwargs
    # Rows name chunk files; version ids are inside the chunks.
    assert kwargs["Manifest"]["Spec"]["Fields"] == ["Bucket", "Key"]
    args = kwargs["Operation"]["LambdaInvoke"]["UserArguments"]
    assert (args["importHistory"], args["maxVersions"]) == ("true", "5")


def _lookup(**data):
    return (200, {"assetId": "a-1", "locationId": "l-1", **data})


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup")
def test_known_location_with_a_new_current_version_is_relayed(mock_lookup, mock_relay):
    from connectors.workers.sync.processor.handler import _process_object

    mock_lookup.return_value = _lookup(objectVersionId="v-2", knownObjectVersionIds=["v-1", "v-2"])
    outcome = _process_object(
        {"key": "media/a.png", "versionId": "v-3"}, "conn-1", "job-1", "src", "q"
    )
    assert outcome == "modified"
    mock_relay.assert_called_once()


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup")
def test_known_location_at_a_known_version_is_skipped(mock_lookup, mock_relay):
    from connectors.workers.sync.processor.handler import _process_object

    mock_lookup.return_value = _lookup(objectVersionId="v-3", knownObjectVersionIds=["v-2", "v-3"])
    for version in ("v-3", "v-2"):
        outcome = _process_object(
            {"key": "media/a.png", "versionId": version}, "conn-1", "job-1", "src", "q"
        )
        assert outcome == "skipped"
    mock_relay.assert_not_called()


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup")
def test_a_location_registered_without_versions_is_skipped_as_before(mock_lookup, mock_relay):
    from connectors.workers.sync.processor.handler import _process_object

    mock_lookup.return_value = _lookup()
    outcome = _process_object(
        {"key": "media/a.png", "versionId": "v-3"}, "conn-1", "job-1", "src", "q"
    )
    assert outcome == "skipped"
    mock_relay.assert_not_called()


def _history_s3():
    s3 = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Versions": [
                {
                    "Key": "media/a.png",
                    "VersionId": "v-4",
                    "IsLatest": True,
                    "LastModified": datetime(2026, 4, 1, tzinfo=UTC),
                    "Size": 4,
                },
                {
                    "Key": "media/a.png",
                    "VersionId": "v-3",
                    "IsLatest": False,
                    "LastModified": datetime(2026, 3, 1, tzinfo=UTC),
                    "Size": 3,
                    "ETag": '"e3"',
                },
                {
                    "Key": "media/a.png",
                    "VersionId": "v-2",
                    "IsLatest": False,
                    "LastModified": datetime(2026, 2, 1, tzinfo=UTC),
                    "Size": 2,
                },
                {
                    "Key": "media/a.png",
                    "VersionId": "v-1",
                    "IsLatest": False,
                    "LastModified": datetime(2026, 1, 1, tzinfo=UTC),
                    "Size": 1,
                },
                {
                    "Key": "media/a.png.bak",
                    "VersionId": "x",
                    "IsLatest": True,
                    "LastModified": datetime(2026, 1, 1, tzinfo=UTC),
                    "Size": 9,
                },
            ]
        }
    ]
    s3.get_paginator.return_value = paginator
    return s3


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup", return_value=(404, {}))
def test_history_import_sends_the_newest_older_versions_oldest_first(_lookup_mock, mock_relay):
    import connectors.workers.sync.processor.handler as h

    with patch.object(h, "s3_client", _history_s3()):
        outcome = h._process_object(
            {"key": "media/a.png", "versionId": "v-4"},
            "conn-1",
            "job-1",
            "src",
            "q",
            import_history=True,
            max_versions=3,
        )
    assert outcome == "new"
    history = mock_relay.call_args.args[0]["history"]
    assert [v["versionId"] for v in history] == ["v-2", "v-3"]
    assert history[1] == {
        "versionId": "v-3",
        "size": 3,
        "eTag": "e3",
        "lastModified": "2026-03-01T00:00:00+00:00",
    }


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup", return_value=(404, {}))
def test_without_history_import_only_the_current_version_is_sent(_lookup_mock, mock_relay):
    import connectors.workers.sync.processor.handler as h

    with patch.object(h, "s3_client") as s3:
        h._process_object({"key": "media/a.png", "versionId": "v-4"}, "c", "j", "src", "q")
        # The only listing is the size lookup for the job's bytes_processed.
        s3.get_paginator.return_value.paginate.assert_called_once_with(
            Bucket="src", Prefix="media/a.png"
        )
    assert "history" not in mock_relay.call_args.args[0]


def test_processor_forwards_the_task_version_id():
    import connectors.workers.sync.processor.handler as h

    seen = []

    def _capture(obj, *a, **k):
        seen.append((obj, k))
        return "new"

    event = {
        "invocationSchemaVersion": "2.0",
        "invocationId": "i",
        "job": {
            "id": "j",
            "userArguments": {"bucketName": "src", "importHistory": "true", "maxVersions": "4"},
        },
        "tasks": [
            {
                "taskId": "t1",
                "s3Key": "media/a.png",
                "s3VersionId": "v-3",
                "s3BucketArn": "arn:aws:s3:::src",
            },
            {
                "taskId": "t2",
                "s3Key": "media/u.png",
                "s3VersionId": "null",
                "s3BucketArn": "arn:aws:s3:::src",
            },
        ],
    }
    with patch.object(h, "_process_object", side_effect=_capture):
        h.handler.__wrapped__.__wrapped__.__wrapped__(event, MagicMock())  # type: ignore[attr-defined]
    (first, kwargs), (second, _k) = seen
    assert first["versionId"] == "v-3"
    assert (kwargs["import_history"], kwargs["max_versions"]) == (True, 4)
    assert "versionId" not in second


def test_relay_forwards_version_id_and_history_to_the_worker():
    import connectors.workers.sync.relay.handler as relay

    history = [{"versionId": "v-1", "size": 1}]
    record = MagicMock()
    record.body = json.dumps(
        {
            "connectorId": "c",
            "jobId": "j",
            "bucketName": "src",
            "targetQueueUrl": "https://q",
            "object": {"key": "media/a.png", "versionId": "v-3", "history": history},
        }
    )
    with patch.object(relay, "sqs") as sqs, patch.object(relay, "SYNC_JOB_TABLE", ""):
        relay.record_handler.__wrapped__(record)  # type: ignore[attr-defined]
    body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
    assert body["detail"]["object"]["version-id"] == "v-3"
    assert body["_history"] == history


# ---------------------------------------------------------------------------
# A sync re-reads the retention in force, and a change is audited
# ---------------------------------------------------------------------------

_MATCH_S3 = {
    "connector_id": "conn-1",
    "tenant_id": "t1",
    "bucket_region": "us-east-1",
    "lambda_function_name": "ml-dev-connector-conn-1-ingest",
    "version_retention": {"mode": "match_s3"},
    "effective_version_retention": {
        "mode": "match_s3",
        "max_versions": 10,
        "source": "s3_days_fallback",
    },
}


class _LifecycleS3:
    def get_bucket_versioning(self, **_kw):
        return {"Status": "Enabled"}

    def get_bucket_lifecycle_configuration(self, **_kw):
        return {
            "Rules": [
                {
                    "ID": "keep-3",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "NoncurrentVersionExpiration": {"NewerNoncurrentVersions": 2},
                }
            ]
        }


def test_a_sync_stores_pushes_and_audits_a_changed_retention():
    table = MagicMock()
    published: list[tuple] = []
    with (
        patch.object(engine.boto3, "client", return_value=_LifecycleS3()),
        patch.object(engine.dynamodb, "Table", return_value=table),
        patch.object(engine, "_push_worker_retention") as push,
        patch(
            "shared_utilities.events.publish_detail",
            side_effect=lambda *a, **kw: published.append((a, kw)),
        ),
    ):
        policy = engine._refresh_retention_for_sync(dict(_MATCH_S3))
    assert (policy["max_versions"], policy["source"]) == (3, "s3_lifecycle")
    assert table.update_item.call_args.kwargs["ExpressionAttributeValues"][":p"] == policy
    push.assert_called_once_with("ml-dev-connector-conn-1-ingest", policy)
    ((args, _kw),) = published
    assert args[1] == "ConnectorVersionRetentionChanged"
    assert args[2]["trigger"] == "sync"
    assert args[2]["previous"]["max_versions"] == 10


def test_an_unchanged_retention_writes_and_publishes_nothing():
    current = {"mode": "fixed", "max_versions": 4, "source": "connector"}
    connector = {
        "connector_id": "conn-1",
        "tenant_id": "t1",
        "version_retention": {"mode": "fixed", "max_versions": 4},
        "effective_version_retention": current,
    }
    table = MagicMock()
    with (
        patch.object(engine.dynamodb, "Table", return_value=table),
        patch("shared_utilities.events.publish_detail") as publish,
    ):
        assert engine._refresh_retention_for_sync(connector) == current
    table.update_item.assert_not_called()
    publish.assert_not_called()


def test_an_unreadable_bucket_keeps_the_stored_retention():
    with patch.object(engine.boto3, "client", side_effect=RuntimeError("no creds")):
        assert (
            engine._refresh_retention_for_sync(dict(_MATCH_S3))
            == _MATCH_S3["effective_version_retention"]
        )


# ---------------------------------------------------------------------------
# Job stats for history import
# ---------------------------------------------------------------------------


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup", return_value=(404, {}))
def test_history_import_counts_imported_and_beyond_retention(_lookup_mock, _relay):
    import connectors.workers.sync.processor.handler as h

    stats: dict[str, int] = {}
    with patch.object(h, "s3_client", _history_s3()):
        h._process_object(
            {"key": "media/a.png", "versionId": "v-4"},
            "conn-1",
            "job-1",
            "src",
            "q",
            import_history=True,
            max_versions=3,
            version_stats=stats,
        )
    # v-1, v-2, v-3 are older; keeping 3 (current included) imports v-2 and v-3.
    assert stats == {
        "versions_imported": 2,
        "versions_beyond_retention": 1,
        "bytes_processed": 4,
    }


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch("connectors.workers.sync.processor.handler._asset_lookup", return_value=(404, {}))
def test_keeping_only_the_current_version_counts_every_older_one_beyond(_lookup_mock, relay):
    import connectors.workers.sync.processor.handler as h

    stats: dict[str, int] = {}
    with patch.object(h, "s3_client", _history_s3()):
        h._process_object(
            {"key": "media/a.png", "versionId": "v-4"},
            "c",
            "j",
            "src",
            "q",
            import_history=True,
            max_versions=1,
            version_stats=stats,
        )
    assert stats == {
        "versions_imported": 0,
        "versions_beyond_retention": 3,
        "bytes_processed": 4,
    }
    assert "history" not in relay.call_args.args[0]


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch(
    "connectors.workers.sync.processor.handler._asset_lookup",
    return_value=(
        200,
        {"assetId": "a-1", "objectVersionId": "v-4", "knownObjectVersionIds": ["v-4"]},
    ),
)
def test_an_object_already_in_the_catalog_gets_its_older_versions_imported(_lookup_mock, relay):
    """History import is not only for a minted asset. Older versions the
    catalog has not recorded are relayed with the known object; a version already
    recorded counts as skipped."""
    import connectors.workers.sync.processor.handler as h

    stats: dict[str, int] = {}
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Versions": [
                {"Key": "media/a.png", "VersionId": "v-4", "IsLatest": True, "LastModified": _T4},
                {"Key": "media/a.png", "VersionId": "v-3", "LastModified": _T3},
                {"Key": "media/a.png", "VersionId": "v-2", "LastModified": _T2},
            ]
        }
    ]
    with patch.object(h, "s3_client") as s3:
        s3.get_paginator.return_value = paginator
        outcome = h._process_object(
            {"key": "media/a.png", "versionId": "v-4"},
            "c",
            "j",
            "src",
            "q",
            import_history=True,
            max_versions=3,
            version_stats=stats,
        )
    assert outcome == "history"
    sent = relay.call_args.args[0]
    assert [h_["versionId"] for h_ in sent["history"]] == ["v-2", "v-3"]
    assert stats == {"versions_imported": 2, "versions_skipped": 0, "versions_beyond_retention": 0}


@patch("connectors.workers.sync.processor.handler._send_to_relay")
@patch(
    "connectors.workers.sync.processor.handler._asset_lookup",
    return_value=(
        200,
        {
            "assetId": "a-1",
            "objectVersionId": "v-4",
            "knownObjectVersionIds": ["v-2", "v-3", "v-4"],
        },
    ),
)
def test_a_known_object_whose_versions_are_all_recorded_is_skipped(_lookup_mock, relay):
    import connectors.workers.sync.processor.handler as h

    stats: dict[str, int] = {}
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Versions": [
                {"Key": "media/a.png", "VersionId": "v-4", "IsLatest": True, "LastModified": _T4},
                {"Key": "media/a.png", "VersionId": "v-3", "LastModified": _T3},
            ]
        }
    ]
    with patch.object(h, "s3_client") as s3:
        s3.get_paginator.return_value = paginator
        outcome = h._process_object(
            {"key": "media/a.png", "versionId": "v-4"},
            "c",
            "j",
            "src",
            "q",
            import_history=True,
            max_versions=3,
            version_stats=stats,
        )
    assert outcome == "skipped"
    relay.assert_not_called()
    assert stats["versions_skipped"] == 1 and stats["versions_imported"] == 0


def test_the_job_stats_write_adds_the_version_counts():
    import connectors.workers.sync.processor.handler as h

    table = MagicMock()
    with (
        patch.object(h, "SYNC_JOB_TABLE", "jobs"),
        patch.object(h.dynamodb, "Table", return_value=table),
    ):
        h._update_job_stats(
            "job-1", 3, 1, 0, 2, 0, versions={"versions_imported": 2, "versions_skipped": 2}
        )
    kwargs = table.update_item.call_args.kwargs
    for name in h.VERSION_STATS:
        assert (
            f"stats.{name} = if_not_exists(stats.{name}, :zero) + :{name}"
            in kwargs["UpdateExpression"]
        )
    values = kwargs["ExpressionAttributeValues"]
    assert (
        values[":versions_imported"],
        values[":versions_skipped"],
        values[":versions_beyond_retention"],
    ) == (2, 2, 0)


def test_a_chunk_line_hands_its_version_id_to_the_processor():
    """Chunk mode (sync S1) and versions (V3) meet here: each chunk line is
    ``<encoded key>\\t<version id>``, and the processor must compare that version,
    so a changed object is re-ingested rather than skipped."""
    import io

    from connectors.workers.sync.processor import handler as processor

    body = "media/a.png\tv-3\nmedia/u.png\tnull\nmedia/old%20chunk.png\n"
    seen: list[dict] = []

    def _capture(obj, *args, **kwargs):
        seen.append(dict(obj))
        assert kwargs["import_history"] is True and kwargs["max_versions"] == 5
        return "new"

    event = {
        "invocationSchemaVersion": "2.0",
        "invocationId": "i",
        "job": {
            "id": "b",
            "userArguments": {
                "connectorId": "c",
                "syncJobId": "j",
                "bucketName": "src",
                "targetQueueUrl": "q",
                "manifestMode": "chunks",
                "importHistory": "true",
                "maxVersions": "5",
            },
        },
        "tasks": [
            {
                "taskId": "t0",
                "s3Bucket": "infra",
                "s3Key": "connector-sync/sync-manifests/c/j/chunks/000000.txt",
            }
        ],
    }
    with (
        patch.object(processor, "REPORTS_BUCKET", "infra"),
        patch.object(processor, "s3_client") as s3,
        patch.object(processor, "_process_object", side_effect=_capture),
        patch.object(processor, "_update_job_stats"),
    ):
        s3.get_object.return_value = {"Body": io.BytesIO(body.encode())}
        response = processor.handler(event, MagicMock())
    assert sorted(seen, key=lambda o: o["key"]) == [
        {"key": "media/a.png", "versionId": "v-3"},
        {"key": "media/old chunk.png"},
        {"key": "media/u.png"},
    ]
    assert response["results"][0]["resultCode"] == "Succeeded"


class TestGeneratedModeCarriesVersions:
    """Generated mode (Batch lists the bucket): a generated manifest on a versioned
    bucket names each object's CURRENT version (checked on dev: noncurrent versions
    and delete-marked keys are not listed). The version id and the history options
    must reach the consumer, as they reach the processor in chunk mode, or a changed
    object is skipped and history is never imported."""

    def test_the_generated_batch_job_passes_the_history_options(self):
        with (
            patch.object(engine, "ACCOUNT_ID", "111"),
            patch.object(engine, "BATCH_ROLE_ARN", "arn:role"),
            patch.object(engine, "REPORTS_BUCKET", "infra"),
            patch.object(engine, "s3control") as control,
        ):
            control.create_job.return_value = {"JobId": "j"}
            engine._create_generated_batch_job(
                bucket_name="src",
                prefix=None,
                connector_id="c",
                tenant_id="t",
                job_id="job",
                target_queue_url="q",
                function_arn="arn:fn",
                import_history=True,
                max_versions=5,
            )
        args = control.create_job.call_args.kwargs["Operation"]["LambdaInvoke"]["UserArguments"]
        assert (args["importHistory"], args["maxVersions"]) == ("true", "5")

    def test_the_intake_queues_the_version_id_and_history_options(self):
        from connectors.workers.sync.intake import handler as intake

        event = {
            "invocationSchemaVersion": "2.0",
            "invocationId": "i",
            "job": {
                "id": "b",
                "userArguments": {
                    "connectorId": "c",
                    "syncJobId": "j",
                    "bucketName": "src",
                    "targetQueueUrl": "q",
                    "manifestMode": "generated",
                    "importHistory": "true",
                    "maxVersions": "5",
                },
            },
            "tasks": [
                {"taskId": "t0", "s3Bucket": "src", "s3Key": "a.png", "s3VersionId": "v-3"},
                {"taskId": "t1", "s3Bucket": "src", "s3Key": "u.png", "s3VersionId": "null"},
                {"taskId": "t2", "s3Bucket": "src", "s3Key": "n.png", "s3VersionId": None},
            ],
        }
        with (
            patch.object(intake, "SYNC_WORK_QUEUE_URL", "https://sqs/work"),
            patch.object(intake, "SYNC_JOB_TABLE", "jobs"),
            patch.object(intake, "sqs") as sqs,
            patch.object(intake, "dynamodb"),
        ):
            intake.handler(event, MagicMock())
        bodies = [json.loads(c.kwargs["MessageBody"]) for c in sqs.send_message.call_args_list]
        assert bodies[0]["versionId"] == "v-3"
        assert "versionId" not in bodies[1] and "versionId" not in bodies[2]
        assert all(b["importHistory"] is True and b["maxVersions"] == 5 for b in bodies)

    def test_the_consumer_compares_the_version_and_imports_history(self):
        import connectors.workers.sync.processor.handler as h

        def _record(key, version=None):
            body = {
                "connectorId": "c",
                "tenantId": "t",
                "syncJobId": "j",
                "bucketName": "src",
                "targetQueueUrl": "q",
                "key": key,
                "importHistory": True,
                "maxVersions": 5,
                **({"versionId": version} if version else {}),
            }
            return {"messageId": f"m-{key}", "body": json.dumps(body)}

        seen: list[tuple[dict, dict]] = []

        def _proc(obj, *args, **kwargs):
            seen.append((dict(obj), kwargs))
            kwargs["version_stats"]["versions_imported"] = (
                kwargs["version_stats"].get("versions_imported", 0) + 2
            )
            return "modified" if obj.get("versionId") else "skipped"

        event = {"Records": [_record("a.png", "v-3"), _record("b.png")]}
        with (
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats") as stats,
        ):
            h.handler(event, MagicMock())
        objs = sorted((o for o, _ in seen), key=lambda o: o["key"])
        assert objs == [{"key": "a.png", "versionId": "v-3"}, {"key": "b.png"}]
        assert all(k["import_history"] is True and k["max_versions"] == 5 for _, k in seen)
        kw = stats.call_args.kwargs
        assert kw["modified"] == 1 and kw["skipped"] == 1
        assert kw["versions"] == {"versions_imported": 4}
