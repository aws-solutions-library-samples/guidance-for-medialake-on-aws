"""Tests for the sync processor's asset-lookup contract (four-axis by-location)."""

import json
from unittest.mock import MagicMock, patch


class TestProcessObject:
    """_process_object routes on the four-axis by-location {assetId,...} response."""

    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_existing_location_is_skipped(self, mock_lookup, mock_relay):
        from connectors.workers.sync.processor.handler import _process_object

        # by-location 200 with the id-tuple -> already known -> skip, no relay.
        mock_lookup.return_value = (200, {"assetId": "ast-1", "locationId": "loc-1"})

        result = _process_object({"key": "dir/x.mp4"}, "conn-1", "job-1", "bucket-1", "queue-url")

        assert result == "skipped"
        mock_relay.assert_not_called()
        # By the connector's root and the key, not the bucket.
        mock_lookup.assert_called_once_with("conn-1", "dir/x.mp4", "")

    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_not_found_is_relayed(self, mock_lookup, mock_relay):
        from connectors.workers.sync.processor.handler import _process_object

        mock_lookup.return_value = (404, {})

        result = _process_object({"key": "dir/new.mp4"}, "conn-1", "job-1", "bucket-1", "queue-url")

        assert result == "new"
        mock_relay.assert_called_once()

    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_service_unavailable_is_relayed(self, mock_lookup, mock_relay):
        from connectors.workers.sync.processor.handler import _process_object

        mock_lookup.return_value = (0, {})

        result = _process_object({"key": "k"}, "conn-1", "job-1", "bucket-1", "queue-url")

        assert result == "new"
        mock_relay.assert_called_once()


class TestAssetLookup:
    """_asset_lookup queries by-location with the canonical storageUri and unwraps data."""

    @patch("connectors.workers.sync.processor.handler.urllib.request.urlopen")
    def test_builds_storage_uri_query_and_unwraps_data(self, mock_urlopen):
        import connectors.workers.sync.processor.handler as h

        class _Resp:
            status = 200

            def read(self):
                return b'{"data": {"assetId": "ast-9", "locationId": "loc-9"}}'

        mock_urlopen.return_value = _Resp()

        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(
                h, "service_url", return_value="https://assets.example/assets/by-location"
            ),
        ):
            status, data = h._asset_lookup("conn-1", "a/b c.mp4")

        assert status == 200
        assert data == {"assetId": "ast-9", "locationId": "loc-9"}
        # The connector's storage root and the URL-encoded key; no bucket or URI.
        called_url = mock_urlopen.call_args[0][0].full_url
        assert "/assets/by-location?rootId=conn-1&key=a%2Fb%20c.mp4" in called_url
        assert "storageUri" not in called_url and "bucket=" not in called_url


class TestBatchOperationsContract:
    """The handler speaks the real S3 Batch LambdaInvoke contract.

    Payload: {invocationSchemaVersion, invocationId, job: {id, userArguments}, tasks:
    [{taskId, s3Key, s3BucketArn}]}. Response MUST carry per-task results with
    resultCode Succeeded/TemporaryFailure/PermanentFailure — the previous handler read a
    {objects: [...]} shape S3 Batch never sends, so every task failed.
    """

    def _event(self, tasks):
        return {
            "invocationSchemaVersion": "2.0",
            "invocationId": "inv-1",
            "job": {
                "id": "batch-1",
                "userArguments": {
                    "connectorId": "conn-1",
                    "tenantId": "tenant-1",
                    "syncJobId": "job-1",
                    "bucketName": "fallback-bkt",
                    "targetQueueUrl": "https://sqs/q",
                },
            },
            "tasks": tasks,
        }

    @patch("connectors.workers.sync.processor.handler._update_job_stats")
    @patch("connectors.workers.sync.processor.handler._process_object")
    def test_tasks_processed_and_results_returned(self, mock_process, mock_stats):
        from connectors.workers.sync.processor.handler import handler

        mock_process.side_effect = ["skipped", "new"]
        event = self._event(
            [
                {"taskId": "t1", "s3Key": "media/a.png", "s3BucketArn": "arn:aws:s3:::src-bkt"},
                {"taskId": "t2", "s3Key": "media/b+c.png", "s3BucketArn": "arn:aws:s3:::src-bkt"},
            ]
        )

        resp = handler(event, MagicMock())

        # Must ECHO the request's schema version — S3 Batch fails every task on a
        # mismatch even when the per-task results say Succeeded.
        assert resp["invocationSchemaVersion"] == "2.0"
        assert resp["invocationId"] == "inv-1"
        assert [r["resultCode"] for r in resp["results"]] == ["Succeeded", "Succeeded"]
        # Bucket resolved from the task ARN; key url-decoded (+ -> space).
        first_call = mock_process.call_args_list[0].args
        assert first_call[0] == {"key": "media/a.png"}
        assert first_call[3] == "src-bkt"
        second_key = mock_process.call_args_list[1].args[0]["key"]
        assert second_key == "media/b c.png"
        # Skipped objects count toward total_objects_processed (completion accounting).
        assert mock_stats.call_args.kwargs["skipped"] == 1

    @patch("connectors.workers.sync.processor.handler._update_job_stats")
    @patch("connectors.workers.sync.processor.handler._process_object")
    def test_task_exception_is_a_temporary_failure_not_a_crash(self, mock_process, mock_stats):
        from connectors.workers.sync.processor.handler import handler

        mock_process.side_effect = RuntimeError("boom")
        event = self._event(
            [{"taskId": "t1", "s3Key": "k.png", "s3BucketArn": "arn:aws:s3:::src-bkt"}]
        )

        resp = handler(event, MagicMock())

        assert resp["results"][0]["resultCode"] == "TemporaryFailure"
        assert mock_stats.call_args.kwargs["errors"] == 1

    @patch("connectors.workers.sync.processor.handler._update_job_stats")
    def test_empty_tasks_returns_valid_shape_without_stats_write(self, mock_stats):
        from connectors.workers.sync.processor.handler import handler

        resp = handler(self._event([]), MagicMock())

        assert resp["results"] == []
        mock_stats.assert_not_called()

    @patch("connectors.workers.sync.processor.handler._update_job_stats")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    def test_tenant_id_threads_from_user_arguments_to_lookup(
        self, mock_relay, mock_lookup, mock_stats
    ):
        """The by-location lookup must be tenant-scoped: the service principal defaults
        to tenant 'system' otherwise, the LOCPTR lookup misses, and every registered
        object relays as 'new' (every object counted as created on a re-sync)."""
        from connectors.workers.sync.processor.handler import handler

        mock_lookup.return_value = (200, {"assetId": "a-1", "locationId": "l-1"})
        event = self._event(
            [{"taskId": "t1", "s3Key": "media/a.png", "s3BucketArn": "arn:aws:s3:::src-bkt"}]
        )

        resp = handler(event, MagicMock())

        assert resp["results"][0]["resultString"] == "skipped"
        assert mock_lookup.call_args.args == ("conn-1", "media/a.png", "tenant-1")
        mock_relay.assert_not_called()

    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_pending_review_candidate_is_skipped_not_relayed(self, mock_lookup, mock_relay):
        """A pending duplicate-review candidate holds the uri — re-relaying would only
        no_op against the held pointer, so sync counts it as already accounted for."""
        from connectors.workers.sync.processor.handler import _process_object

        mock_lookup.return_value = (
            200,
            {"assetId": None, "pendingReview": True, "decision": "duplicate_review"},
        )

        result = _process_object({"key": "dup.png"}, "conn-1", "job-1", "bkt", "q")

        assert result == "skipped"
        mock_relay.assert_not_called()


# ---------------------------------------------------------------------------
# S1: chunked manifests. One S3 Batch task names a chunk file of ~100 keys.
# ---------------------------------------------------------------------------

import io  # noqa: E402

import pytest  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402

CHUNK_KEY = "connector-sync/sync-manifests/conn-1/job-1/chunks/000000.txt"


def _chunk_event(s3_key=CHUNK_KEY, bucket="infra-bkt"):
    """A schema 2.0 S3 Batch event: the task names its bucket as ``s3Bucket``.

    (Schema 1.0 sent ``s3BucketArn``. A 5,088-object sync on dev showed the 2.0
    field: every chunk was refused because the processor read the 1.0 one.)
    """
    return {
        "invocationSchemaVersion": "2.0",
        "invocationId": "inv-1",
        "job": {
            "id": "batch-1",
            "userArguments": {
                "connectorId": "conn-1",
                "syncJobId": "job-1",
                "bucketName": "src-bkt",
                "targetQueueUrl": "https://sqs/q",
                "tenantId": "default",
                "manifestMode": "chunks",
            },
        },
        "tasks": [{"taskId": "t0", "s3Bucket": bucket, "s3Key": s3_key, "s3VersionId": None}],
    }


def _body(text):
    return {"Body": io.BytesIO(text.encode("utf-8"))}


class TestChunkTasks:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        import connectors.workers.sync.processor.handler as h

        monkeypatch.setattr(h, "REPORTS_BUCKET", "infra-bkt")
        self.h = h

    def test_every_key_in_the_chunk_is_processed_and_stats_written_once(self):
        h = self.h
        seen = []

        def _proc(obj, *a, **k):
            seen.append(obj["key"])
            return "skipped" if obj["key"].endswith("b.png") else "new"

        with (
            patch.object(h, "s3_client") as s3,
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats") as stats,
        ):
            s3.get_object.return_value = _body("media/a.png\nmedia/b.png\nmedia/c%20d.png\n")
            out = h.handler(_chunk_event(), MagicMock())

        s3.get_object.assert_called_once_with(Bucket="infra-bkt", Key=CHUNK_KEY)
        assert sorted(seen) == ["media/a.png", "media/b.png", "media/c d.png"]
        assert out["results"] == [
            {"taskId": "t0", "resultCode": "Succeeded", "resultString": "new=2 skipped=1"}
        ]
        assert out["invocationSchemaVersion"] == "2.0"
        stats.assert_called_once()
        kw = stats.call_args.kwargs
        assert (kw["new"], kw["skipped"], kw["errors"], kw["error_chunks"]) == (2, 1, 0, 0)

    @pytest.mark.parametrize(
        ("s3_key", "bucket"),
        [
            ("connector-sync/sync-manifests/other-conn/job-1/chunks/000000.txt", "infra-bkt"),
            ("connector-sync/sync-manifests/conn-1/other-job/chunks/000000.txt", "infra-bkt"),
            (CHUNK_KEY, "someone-elses-bucket"),
        ],
    )
    def test_a_chunk_outside_this_jobs_prefix_is_refused_without_reading(self, s3_key, bucket):
        h = self.h
        with patch.object(h, "s3_client") as s3, patch.object(h, "_update_job_stats"):
            out = h.handler(_chunk_event(s3_key, bucket), MagicMock())

        s3.get_object.assert_not_called()
        assert out["results"][0]["resultCode"] == "PermanentFailure"

    def test_a_missing_chunk_fails_permanently(self):
        h = self.h
        err = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        with patch.object(h, "s3_client") as s3, patch.object(h, "_update_job_stats"):
            s3.get_object.side_effect = err
            out = h.handler(_chunk_event(), MagicMock())

        assert out["results"][0]["resultCode"] == "PermanentFailure"

    def test_an_unreadable_chunk_is_retried_by_batch(self):
        """Nothing in the chunk has run yet, so S3 Batch may safely retry it."""
        h = self.h
        err = ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
        with patch.object(h, "s3_client") as s3, patch.object(h, "_update_job_stats") as stats:
            s3.get_object.side_effect = err
            out = h.handler(_chunk_event(), MagicMock())

        assert out["results"][0]["resultCode"] == "TemporaryFailure"
        stats.assert_not_called()

    def test_object_errors_fail_the_chunk_permanently_and_are_counted(self):
        """A chunk with object errors must NOT go back to S3 Batch as a temporary
        failure: a retry would re-run the whole chunk and relay its new objects a
        second time. The errors are counted per object, and the chunk is reported
        failed (so it appears in the failed-tasks report) without a retry."""
        h = self.h

        def _proc(obj, *a, **k):
            return "error" if obj["key"] == "media/bad.png" else "new"

        with (
            patch.object(h, "s3_client") as s3,
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats") as stats,
        ):
            s3.get_object.return_value = _body("media/a.png\nmedia/bad.png\n")
            out = h.handler(_chunk_event(), MagicMock())

        result = out["results"][0]
        assert result["resultCode"] == "PermanentFailure"
        assert "media/bad.png" in result["resultString"]
        kw = stats.call_args.kwargs
        assert (kw["new"], kw["errors"], kw["error_chunks"]) == (1, 1, 1)

    def test_an_exception_on_one_object_does_not_lose_the_others(self):
        h = self.h

        def _proc(obj, *a, **k):
            if obj["key"] == "media/boom.png":
                raise RuntimeError("relay send failed")
            return "new"

        with (
            patch.object(h, "s3_client") as s3,
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats") as stats,
        ):
            s3.get_object.return_value = _body("media/a.png\nmedia/boom.png\nmedia/c.png\n")
            out = h.handler(_chunk_event(), MagicMock())

        assert out["results"][0]["resultCode"] == "PermanentFailure"
        kw = stats.call_args.kwargs
        assert (kw["new"], kw["errors"]) == (2, 1)

    def test_tasks_without_chunk_mode_are_still_one_object_each(self):
        """A batch job created before this change still invokes the new processor."""
        h = self.h
        event = _chunk_event(s3_key="media/x%20y.png", bucket="src-bkt")
        del event["job"]["userArguments"]["manifestMode"]
        with (
            patch.object(h, "s3_client") as s3,
            patch.object(h, "_process_object", return_value="new") as proc,
            patch.object(h, "_update_job_stats"),
        ):
            out = h.handler(event, MagicMock())

        s3.get_object.assert_not_called()
        assert proc.call_args.args[0] == {"key": "media/x y.png"}
        assert out["results"][0]["resultCode"] == "Succeeded"


class TestLookupRetry:
    """The asset lookup is retried in-process on 429 and 5xx (the 5k run saw 134 503s
    while the account sat at its Lambda limit), so a transient refusal neither
    relays nor fails the object."""

    @patch("connectors.workers.sync.processor.handler.time.sleep")
    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_a_transient_503_is_retried(self, mock_lookup, mock_relay, _sleep):
        from connectors.workers.sync.processor.handler import _process_object

        mock_lookup.side_effect = [(503, {}), (429, {}), (200, {"assetId": "ast-1"})]

        assert _process_object({"key": "k"}, "conn-1", "job-1", "b", "q") == "skipped"
        assert mock_lookup.call_count == 3
        mock_relay.assert_not_called()

    @patch("connectors.workers.sync.processor.handler.time.sleep")
    @patch("connectors.workers.sync.processor.handler._send_to_relay")
    @patch("connectors.workers.sync.processor.handler._asset_lookup")
    def test_gives_up_after_four_attempts(self, mock_lookup, mock_relay, _sleep):
        from connectors.workers.sync.processor.handler import _process_object

        mock_lookup.return_value = (503, {})

        assert _process_object({"key": "k"}, "conn-1", "job-1", "b", "q") == "error"
        assert mock_lookup.call_count == 4
        mock_relay.assert_not_called()


class TestTaskBucket:
    def test_schema_1_tasks_still_name_the_bucket_by_arn(self):
        from connectors.workers.sync.processor.handler import _task_bucket

        assert _task_bucket({"s3BucketArn": "arn:aws:s3:::b1"}) == "b1"
        assert _task_bucket({"s3Bucket": "b2"}) == "b2"
        assert _task_bucket({}) == ""


class TestGeneratedManifestTasks:
    """Generated-manifest tasks name one object each, in the CONNECTOR's bucket,
    with the key URL-encoded the way S3 Inventory encodes it (``+`` for a space)."""

    def _event(self, s3_key, bucket="src-bkt"):
        event = _chunk_event(s3_key=s3_key, bucket=bucket)
        event["job"]["userArguments"]["manifestMode"] = "generated"
        return event

    def test_a_task_is_queued_with_its_key_decoded_as_inventory_encodes_it(self):
        """Batch only queues the object; the queue's consumer does the lookup, at the
        concurrency the queue's event source allows."""
        import json as _json

        import connectors.workers.sync.processor.handler as h

        # Seen on dev for "file  with   multiple    spaces.txt.png" and "e+f.txt.png".
        cases = {
            "images/formats/file++with+++multiple++++spaces.txt.png": (
                "images/formats/file  with   multiple    spaces.txt.png"
            ),
            "images/formats/e%2Bf.txt.png": "images/formats/e+f.txt.png",
        }
        for encoded, original in cases.items():
            with (
                patch.object(h, "SYNC_WORK_QUEUE_URL", "https://sqs/work"),
                patch.object(h, "sqs") as sqs,
                patch.object(h, "_process_object") as proc,
                patch.object(h, "_update_job_stats") as stats,
            ):
                out = h.handler(self._event(encoded), MagicMock())
            proc.assert_not_called()
            stats.assert_not_called()
            kw = sqs.send_message.call_args.kwargs
            assert kw["QueueUrl"] == "https://sqs/work"
            body = _json.loads(kw["MessageBody"])
            assert body["key"] == original
            assert body["bucketName"] == "src-bkt"
            assert (body["connectorId"], body["syncJobId"], body["tenantId"]) == (
                "conn-1",
                "job-1",
                "default",
            )
            assert body["targetQueueUrl"] == "https://sqs/q"
            assert out["results"][0]["resultCode"] == "Succeeded"

    def test_a_failed_enqueue_is_retried_by_batch(self):
        import connectors.workers.sync.processor.handler as h

        with (
            patch.object(h, "SYNC_WORK_QUEUE_URL", "https://sqs/work"),
            patch.object(h, "sqs") as sqs,
            patch.object(h, "_update_job_stats") as stats,
        ):
            sqs.send_message.side_effect = RuntimeError("throttled")
            out = h.handler(self._event("media/a.png"), MagicMock())

        assert out["results"][0]["resultCode"] == "TemporaryFailure"
        stats.assert_not_called()

    def test_a_folder_placeholder_is_skipped_without_a_lookup(self):
        """The engine's own listing dropped keys ending in '/'; a generated manifest
        includes them, and registering one would make an asset out of a folder."""
        import connectors.workers.sync.processor.handler as h

        with (
            patch.object(h, "_process_object") as proc,
            patch.object(h, "_update_job_stats") as stats,
        ):
            out = h.handler(self._event("media/sub/"), MagicMock())

        proc.assert_not_called()
        assert out["results"][0]["resultCode"] == "Succeeded"
        assert stats.call_args.kwargs["skipped"] == 1


def _work_record(key, job="job-1", message_id=None):
    import json as _json

    return {
        "messageId": message_id or f"m-{key}",
        "body": _json.dumps(
            {
                "connectorId": "conn-1",
                "tenantId": "default",
                "syncJobId": job,
                "bucketName": "src-bkt",
                "targetQueueUrl": "https://sqs/q",
                "key": key,
            }
        ),
    }


class TestWorkQueueConsumer:
    """The sync work queue's consumer looks objects up; its event source's
    MaximumConcurrency is the sync's concurrency limit, with nothing reserved."""

    def test_every_queued_object_is_processed_and_stats_written_once_per_job(self):
        import connectors.workers.sync.processor.handler as h

        def _proc(obj, *a, **k):
            return {"a.png": "new", "b.png": "skipped", "c.png": "error"}[obj["key"]]

        event = {"Records": [_work_record(k) for k in ("a.png", "b.png", "c.png")]}
        with (
            patch.object(h, "_process_object", side_effect=_proc) as proc,
            patch.object(h, "_update_job_stats") as stats,
        ):
            out = h.handler(event, MagicMock())

        assert sorted(c.args[0]["key"] for c in proc.call_args_list) == ["a.png", "b.png", "c.png"]
        assert proc.call_args_list[0].args[1:4] == ("conn-1", "job-1", "src-bkt")
        stats.assert_called_once()
        kw = stats.call_args.kwargs
        assert (kw["new"], kw["skipped"], kw["errors"]) == (1, 1, 1)
        # The lookup was already retried in-process. A failed object is counted and
        # done, so the sync's processed count can reach its total and complete.
        assert kw["errors_processed"] is True
        assert out == {"batchItemFailures": []}

    def test_objects_from_two_syncs_update_each_syncs_stats(self):
        import connectors.workers.sync.processor.handler as h

        event = {"Records": [_work_record("a.png", "job-1"), _work_record("b.png", "job-2")]}
        with (
            patch.object(h, "_process_object", return_value="new"),
            patch.object(h, "_update_job_stats") as stats,
        ):
            h.handler(event, MagicMock())

        assert sorted(c.args[0] for c in stats.call_args_list) == ["job-1", "job-2"]

    def test_an_unreadable_message_goes_back_to_the_queue(self):
        import connectors.workers.sync.processor.handler as h

        event = {"Records": [{"messageId": "bad", "body": "not json"}, _work_record("a.png")]}
        with (
            patch.object(h, "_process_object", return_value="new"),
            patch.object(h, "_update_job_stats"),
        ):
            out = h.handler(event, MagicMock())

        assert out == {"batchItemFailures": [{"itemIdentifier": "bad"}]}


class TestStatsCountingErrors:
    def test_errors_count_as_processed_when_asked(self):
        import connectors.workers.sync.processor.handler as h

        table = MagicMock()
        with (
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h.dynamodb, "Table", return_value=table),
        ):
            h._update_job_stats(
                "job-1", processed=3, new=1, modified=0, skipped=1, errors=1, errors_processed=True
            )

        values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
        # Skipped objects and (here) failed ones; the relay counts new objects.
        assert values[":done"] == 2

    def test_by_default_only_skipped_objects_count(self):
        import connectors.workers.sync.processor.handler as h

        table = MagicMock()
        with (
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h.dynamodb, "Table", return_value=table),
        ):
            h._update_job_stats("job-1", processed=3, new=1, modified=0, skipped=1, errors=1)

        assert table.update_item.call_args.kwargs["ExpressionAttributeValues"][":done"] == 1


class TestWorkQueueLogging:
    def test_each_batch_logs_a_summary_per_job(self):
        import connectors.workers.sync.processor.handler as h

        event = {"Records": [_work_record("a.png"), _work_record("b.png")]}
        with (
            patch.object(h, "_process_object", side_effect=["new", "error"]),
            patch.object(h, "_update_job_stats"),
            patch.object(h, "logger") as log,
        ):
            h.handler(event, MagicMock())

        calls = [c for c in log.info.call_args_list if c.args and c.args[0] == "Sync work batch"]
        assert len(calls) == 1
        extra = calls[0].kwargs["extra"]
        assert extra["job_id"] == "job-1"
        assert (extra["new"], extra["error"], extra["objects"]) == (1, 1, 2)


def _retry_record(key, job="job-1"):
    rec = _work_record(key, job)
    body = json.loads(rec["body"])
    body["retry"] = True
    rec["body"] = json.dumps(body)
    return rec


class TestFailedObjectsAreRecorded:
    def test_a_failed_object_is_recorded_with_its_reason(self):
        import connectors.workers.sync.processor.handler as h

        def _proc(obj, *a, reasons=None, **k):
            if obj["key"] == "bad.png":
                reasons[obj["key"]] = "asset lookup returned 503"
                return "error"
            return "new"

        event = {"Records": [_work_record("a.png"), _work_record("bad.png")]}
        with (
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats"),
            patch.object(h, "sync_failures") as sf,
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h, "dynamodb"),
        ):
            h.handler(event, MagicMock())

        assert sf.record.call_args.args[1:] == ("job-1", {"bad.png": "asset lookup returned 503"})

    def test_an_exception_is_recorded_as_the_reason(self):
        import connectors.workers.sync.processor.handler as h

        with (
            patch.object(h, "_process_object", side_effect=RuntimeError("relay send failed")),
            patch.object(h, "_update_job_stats"),
            patch.object(h, "sync_failures") as sf,
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h, "dynamodb"),
        ):
            h.handler({"Records": [_work_record("x.png")]}, MagicMock())

        assert sf.record.call_args.args[2] == {"x.png": "RuntimeError: relay send failed"}

    def test_the_lookup_status_is_the_reason(self):
        import connectors.workers.sync.processor.handler as h

        reasons = {}
        with (
            patch.object(h, "_asset_lookup", return_value=(403, {})),
            patch.object(h, "time"),
        ):
            out = h._process_object({"key": "k"}, "conn-1", "job-1", "b", "q", "", reasons=reasons)
        assert out == "error"
        assert reasons == {"k": "asset lookup returned 403"}


class TestRetriedObjects:
    def test_a_recovered_object_clears_its_row_and_moves_it_out_of_errors(self):
        import connectors.workers.sync.processor.handler as h

        event = {"Records": [_retry_record("a.png"), _retry_record("b.png")]}
        with (
            patch.object(h, "_process_object", side_effect=["new", "skipped"]) as proc,
            patch.object(h, "_update_job_stats") as stats,
            patch.object(h, "_update_retry_stats") as retry_stats,
            patch.object(h, "sync_failures") as sf,
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h, "dynamodb"),
        ):
            h.handler(event, MagicMock())

        stats.assert_not_called()
        retry_stats.assert_called_once_with("job-1", new=1, skipped=1, recovered=2)
        assert sorted(sf.clear.call_args.args[2]) == ["a.png", "b.png"]
        # The relay must not count a retried new object as processed a second time.
        assert all(c.kwargs.get("retry") is True for c in proc.call_args_list)

    def test_a_retry_that_fails_again_updates_its_row_and_changes_no_counts(self):
        import connectors.workers.sync.processor.handler as h

        def _proc(obj, *a, reasons=None, **k):
            reasons[obj["key"]] = "asset lookup returned 500"
            return "error"

        with (
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats") as stats,
            patch.object(h, "_update_retry_stats") as retry_stats,
            patch.object(h, "sync_failures") as sf,
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h, "dynamodb"),
        ):
            h.handler({"Records": [_retry_record("a.png")]}, MagicMock())

        stats.assert_not_called()
        retry_stats.assert_called_once_with("job-1", new=0, skipped=0, recovered=0)
        sf.record_retry_failure.assert_called_once()
        assert sf.record_retry_failure.call_args.args[2:4] == ("a.png", "asset lookup returned 500")
        sf.record.assert_not_called()


class TestRetryStats:
    def test_recovered_objects_leave_errors_and_join_their_outcome(self):
        import connectors.workers.sync.processor.handler as h

        table = MagicMock()
        with (
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h.dynamodb, "Table", return_value=table),
        ):
            h._update_retry_stats("job-1", new=2, skipped=1, recovered=3)

        kw = table.update_item.call_args.kwargs
        values = kw["ExpressionAttributeValues"]
        assert (values[":new"], values[":skipped"], values[":recovered"]) == (2, 1, 3)
        assert "stats.#errs = stats.#errs - :recovered" in kw["UpdateExpression"]
        assert "total_objects_processed" not in kw["UpdateExpression"]


class TestRelayFlag:
    @patch("connectors.workers.sync.processor.handler.sqs")
    def test_a_retried_object_is_relayed_with_the_retry_flag(self, sqs):
        import connectors.workers.sync.processor.handler as h

        with patch.object(h, "RELAY_QUEUE_URL", "https://relay"):
            h._send_to_relay({"key": "a.png"}, "conn-1", "job-1", "b", "q", retry=True)

        assert json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["retry"] is True


class TestChunkFailuresRecorded:
    def test_a_chunks_failed_objects_are_recorded(self):
        import connectors.workers.sync.processor.handler as h

        def _proc(obj, *a, reasons=None, **k):
            if obj["key"] == "media/bad.png":
                reasons[obj["key"]] = "asset lookup returned 503"
                return "error"
            return "new"

        with (
            patch.object(h, "REPORTS_BUCKET", "infra-bkt"),
            patch.object(h, "s3_client") as s3,
            patch.object(h, "_process_object", side_effect=_proc),
            patch.object(h, "_update_job_stats"),
            patch.object(h, "sync_failures") as sf,
            patch.object(h, "SYNC_JOB_TABLE", "jobs"),
            patch.object(h, "dynamodb"),
        ):
            s3.get_object.return_value = _body("media/a.png\nmedia/bad.png\n")
            h.handler(_chunk_event(), MagicMock())

        assert sf.record.call_args.args[2] == {"media/bad.png": "asset lookup returned 503"}
