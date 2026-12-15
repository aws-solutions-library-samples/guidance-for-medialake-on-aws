"""Sync engine — LIST-built Batch Operations manifest + job submission.

The previous inventory flow could never succeed by construction (per-job manifest key,
15-minute poll vs S3's up-to-48h first inventory delivery, config deleted after the run),
so enumeration is a bounded paginated LIST written as a Batch Operations CSV manifest.
"""

from unittest.mock import ANY, MagicMock, patch

import pytest

from connectors.workers.sync.engine import handler as engine


def _page(keys):
    """One ListObjectVersions page: each key's current version (``v-<n>``)."""
    return {
        "Versions": [
            {"Key": k, "VersionId": f"v-{i}", "IsLatest": True} for i, k in enumerate(keys)
        ]
    }


def _written(mock_s3):
    """``{key: body}`` for every object the engine wrote."""
    out = {}
    for call in mock_s3.put_object.call_args_list:
        out[call.kwargs["Key"]] = call.kwargs["Body"].decode("utf-8")
    return out


def _chunk_lines(mock_s3):
    """Every chunk file's lines (``<encoded key>\t<version id>``), in chunk order."""
    written = _written(mock_s3)
    lines = []
    for key in sorted(k for k in written if "/chunks/" in k):
        lines.extend(line for line in written[key].split("\n") if line)
    return lines


class TestGenerateListManifest:
    """S1: the manifest lists CHUNK FILES, about 100 keys each, not one row per object.

    S3 Batch Operations invoked the processor once per manifest row. A 5,088-object
    sync on dev made 5,088 Lambda calls, 498 of them cold starts of about 2 s, and
    698 throttled at the account's concurrency limit. With chunks, one call handles
    a chunk, so the same sync needs about 51.
    """

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "SYNC_CHUNK_SIZE", 100)
    @patch.object(engine, "s3_client")
    def test_writes_chunk_files_and_a_manifest_of_chunks(self, mock_s3):
        keys = [f"media/{i:04d}.png" for i in range(250)]
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(keys[:120]), _page(keys[120:])]
        mock_s3.get_paginator.return_value = paginator
        mock_s3.put_object.return_value = {"ETag": '"abc123"'}

        result = engine._generate_list_manifest("src-bkt", "media/", "job-1", "conn-1")

        assert result["count"] == 250
        assert result["chunks"] == 3
        assert result["chunk_size"] == 100
        assert result["key"] == "connector-sync/sync-manifests/conn-1/job-1/manifest.csv"
        assert result["etag"] == "abc123"
        written = _written(mock_s3)
        chunk_keys = sorted(k for k in written if "/chunks/" in k)
        assert chunk_keys == [
            "connector-sync/sync-manifests/conn-1/job-1/chunks/000000.txt",
            "connector-sync/sync-manifests/conn-1/job-1/chunks/000001.txt",
            "connector-sync/sync-manifests/conn-1/job-1/chunks/000002.txt",
        ]
        sizes = [len([x for x in written[k].split("\n") if x]) for k in chunk_keys]
        assert sizes == [100, 100, 50]
        # The manifest names the chunks, on the reports bucket.
        rows = [r for r in written[result["key"]].split("\n") if r.strip()]
        assert rows == [f"infra-bkt,{k}" for k in chunk_keys]
        # Each chunk line carries the object's current version id after a tab.
        first = written[chunk_keys[0]].split("\n")[0]
        assert first == "media/0000.png\tv-0"
        # Prefix scoping forwarded to the LIST.
        assert paginator.paginate.call_args.kwargs["Prefix"] == "media/"

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "s3_client")
    def test_url_encodes_keys_so_one_bad_filename_cannot_split_a_chunk(self, mock_s3):
        """One key per line, whatever the filename.

        Chunk files are newline-separated (and tab-separated within a line), so a raw
        newline in a key would turn one object into two. Keys are URL-encoded exactly
        as the old CSV manifest rows were (that is what stopped a comma or newline
        voiding the whole manifest), so no raw
        whitespace or control character survives.
        """
        nasty = [
            "images/formats/file,comma.txt.png",
            "images/formats/file\nwithnewline.txt.png",
            "images/formats/file with spaces.txt.png",
            "images/formats/файл-кириллица.txt.png",
            "images/formats/aZ1!-_*'( )?&=+@}{[|^]~<#.png",
        ]
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(nasty)]
        mock_s3.get_paginator.return_value = paginator
        mock_s3.put_object.return_value = {"ETag": '"e"'}

        result = engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")

        assert result["count"] == len(nasty)
        lines = _chunk_lines(mock_s3)
        assert len(lines) == len(nasty), lines
        for line in lines:
            assert " " not in line and "\r" not in line and "," not in line, line
            assert line.count("\t") == 1, line

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "s3_client")
    def test_encoded_keys_round_trip_back_to_the_original(self, mock_s3):
        """Encode/decode must be lossless, or a special-character object would be
        ingested under the wrong name (or 404 on read)."""
        from urllib.parse import unquote

        originals = [
            "audio/speech/Sam_&_Jo_participant.wav",
            "images/formats/file,comma.txt.png",
            "images/formats/file\nwithnewline.txt.png",
            "images/formats/file with spaces.txt.png",
            "images/formats/plus+sign.png",
            "images/formats/☃️snowman.txt.png",
            "images/formats/файл-кириллица.txt.png",
            "images/formats/already%20encoded%20looking.png",
        ]
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(originals)]
        mock_s3.get_paginator.return_value = paginator
        mock_s3.put_object.return_value = {"ETag": '"e"'}

        engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")

        assert [unquote(line.split("\t")[0]) for line in _chunk_lines(mock_s3)] == originals

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "s3_client")
    def test_ordinary_keys_are_left_readable(self, mock_s3):
        """`safe="/"`: path separators must not become %2F, or every chunk becomes
        unreadable during an incident for no benefit."""
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(["media/nested/plain-file.png"])]
        mock_s3.get_paginator.return_value = paginator
        mock_s3.put_object.return_value = {"ETag": '"e"'}

        engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")

        assert _chunk_lines(mock_s3) == ["media/nested/plain-file.png\tv-0"]

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "s3_client")
    def test_skips_folder_placeholders_and_handles_empty_scope(self, mock_s3):
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(["media/", "media/sub/"])]
        mock_s3.get_paginator.return_value = paginator

        result = engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")

        assert (result["key"], result["etag"], result["count"], result["chunks"]) == ("", "", 0, 0)
        mock_s3.put_object.assert_not_called()

    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "LIST_ENUMERATION_MAX_OBJECTS", 1)
    @patch.object(engine, "s3_client")
    def test_cap_exceeded_raises_explicitly(self, mock_s3):
        paginator = MagicMock()
        paginator.paginate.return_value = [_page(["a.png", "b.png"])]
        mock_s3.get_paginator.return_value = paginator

        with pytest.raises(RuntimeError, match="enumeration cap"):
            engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")

    @patch.object(engine, "REPORTS_BUCKET", "")
    def test_missing_reports_bucket_raises(self):
        with pytest.raises(RuntimeError, match="REPORTS_BUCKET"):
            engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")


class TestCreateBatchJob:
    @patch.object(engine, "REPORTS_BUCKET", "infra-bkt")
    @patch.object(engine, "PROCESSOR_LAMBDA_ARN", "arn:aws:lambda:us-east-1:1:function:proc")
    @patch.object(engine, "BATCH_ROLE_ARN", "arn:aws:iam::1:role/batch")
    @patch.object(engine, "ACCOUNT_ID", "111122223333")
    @patch.object(engine, "s3control")
    def test_submits_csv_manifest_with_schema_2_and_user_arguments(self, mock_s3control):
        mock_s3control.create_job.return_value = {"JobId": "batch-1"}

        job_id = engine._create_batch_job(
            manifest={
                "key": "connector-sync/sync-manifests/c/j/manifest.csv",
                "etag": "e1",
                "count": 2,
                "chunks": 1,
                "chunk_size": 100,
            },
            bucket_name="src-bkt",
            connector_id="conn-1",
            tenant_id="tenant-1",
            job_id="job-1",
            target_queue_url="https://sqs/q",
        )

        assert job_id == "batch-1"
        kwargs = mock_s3control.create_job.call_args.kwargs
        op = kwargs["Operation"]["LambdaInvoke"]
        # UserArguments are only delivered with schema 2.0.
        assert op["InvocationSchemaVersion"] == "2.0"
        assert op["UserArguments"]["syncJobId"] == "job-1"
        assert op["UserArguments"]["tenantId"] == "tenant-1"
        spec = kwargs["Manifest"]["Spec"]
        assert spec["Format"] == "S3BatchOperations_CSV_20180820"
        # Rows name chunk files on the reports bucket (version ids are inside).
        assert spec["Fields"] == ["Bucket", "Key"]
        loc = kwargs["Manifest"]["Location"]
        assert (
            loc["ObjectArn"]
            == "arn:aws:s3:::infra-bkt/connector-sync/sync-manifests/c/j/manifest.csv"
        )
        assert loc["ETag"] == "e1"
        # The processor is told each task names a chunk of keys, not one object.
        assert op["UserArguments"]["manifestMode"] == "chunks"
        # UserArguments values must be strings.
        assert all(isinstance(v, str) for v in op["UserArguments"].values())


class TestHandlerRecordsChunkMode:
    def test_job_metadata_names_the_chunk_layout(self):
        """The completion monitor needs the chunk size and mode to turn chunk-level
        Batch results back into object counts."""
        repo = MagicMock()
        manifest = {
            "key": "connector-sync/sync-manifests/conn-1/job-1/manifest.csv",
            "etag": "e",
            "count": 250,
            "chunks": 3,
            "chunk_size": 100,
        }
        with (
            patch.object(engine, "SYNC_MANIFEST_MODE", "chunks"),
            patch.object(engine, "SyncJobRepository", return_value=repo),
            patch.object(engine, "_get_connector", return_value={"sqs_queue_url": "https://q"}),
            patch.object(engine, "_generate_list_manifest", return_value=manifest),
            patch.object(engine, "_create_batch_job", return_value="batch-1"),
        ):
            out = engine.handler(
                {"jobId": "job-1", "connectorId": "conn-1", "tenantId": "t", "bucketName": "b"},
                MagicMock(),
            )

        assert out["status"] == "processing"
        final = repo.update_status.call_args_list[-1].kwargs["metadata"]
        assert final["batch_job_id"] == "batch-1"
        assert final["manifest_mode"] == "chunks"
        assert final["chunk_size"] == 100
        assert final["chunk_count"] == 3


class TestGeneratedManifestMode:
    """S3 Batch builds the object list itself (``ManifestGenerator``) and calls a
    per-sync intake Lambda, created here with reserved concurrency, once per object.

    The engine never lists the bucket, so no enumeration cap or Lambda timeout
    bounds the sync.
    """

    def _run(self, connector, *, kept=None, create_job_error=None, intake_error=None):
        repo = MagicMock()
        with (
            patch.object(engine, "SYNC_MANIFEST_MODE", "generated"),
            patch.object(engine, "REPORTS_BUCKET", "infra-bkt"),
            patch.object(
                engine, "PROCESSOR_LAMBDA_ARN", "arn:aws:lambda:us-east-1:1:function:proc"
            ),
            patch.object(engine, "BATCH_ROLE_ARN", "arn:aws:iam::1:role/batch"),
            patch.object(engine, "ACCOUNT_ID", "111122223333"),
            patch.object(engine, "SyncJobRepository", return_value=repo),
            patch.object(engine, "_get_connector", return_value=connector),
            patch.object(engine, "_intake_settings", return_value="settings"),
            patch.object(engine.sync_intake, "find_kept", return_value=kept),
            patch.object(
                engine.sync_intake,
                "create",
                return_value="arn:aws:lambda:us-east-1:1:function:m2-dev-sync-intake-job1",
                side_effect=intake_error,
            ) as create,
            patch.object(engine.sync_intake, "delete") as delete,
            patch.object(engine, "lambda_client") as lam,
            patch.object(engine, "dynamodb") as ddb,
            patch.object(engine, "s3_client") as s3,
            patch.object(engine, "s3control") as s3control,
        ):
            lam.get_function.return_value = {
                "Configuration": {"FunctionArn": "arn:aws:lambda:us-east-1:1:function:kept"}
            }
            s3control.create_job.return_value = {"JobId": "batch-1"}
            if create_job_error:
                s3control.create_job.side_effect = create_job_error
            out = engine.handler(
                {
                    "jobId": "job-1",
                    "connectorId": "conn-1",
                    "tenantId": "t",
                    "bucketName": "src-bkt",
                },
                MagicMock(),
            )
        return out, repo, s3, s3control, create, delete, ddb

    def test_batch_generates_the_manifest_and_calls_this_syncs_intake_function(self):
        out, repo, s3, s3control, create, _delete, _ddb = self._run(
            {"sqs_queue_url": "https://q", "config": {"prefix": "media/"}}
        )

        assert out["status"] == "processing"
        s3.get_paginator.assert_not_called()
        s3.put_object.assert_not_called()
        create.assert_called_once_with(
            ANY, "settings", job_id="job-1", connector_id="conn-1", tenant_id="t"
        )
        kw = s3control.create_job.call_args.kwargs
        assert "Manifest" not in kw
        op = kw["Operation"]["LambdaInvoke"]
        assert op["FunctionArn"] == "arn:aws:lambda:us-east-1:1:function:m2-dev-sync-intake-job1"
        assert op["InvocationSchemaVersion"] == "2.0"
        assert op["UserArguments"]["manifestMode"] == "generated"
        gen = kw["ManifestGenerator"]["S3JobManifestGenerator"]
        assert gen["SourceBucket"] == "arn:aws:s3:::src-bkt"
        assert gen["Filter"] == {"KeyNameConstraint": {"MatchAnyPrefix": ["media/"]}}
        assert gen["EnableManifestOutput"] is True
        loc = gen["ManifestOutputLocation"]
        assert loc["ManifestPrefix"] == "connector-sync/sync-manifests/conn-1/job-1/generated"
        assert loc["ManifestFormat"] == "S3InventoryReport_CSV_20211130"
        assert kw["ConfirmationRequired"] is False
        final = repo.update_status.call_args_list[-1].kwargs["metadata"]
        assert final["manifest_mode"] == "generated"
        assert final["batch_job_id"] == "batch-1"
        assert final["intake_function"] == "m2-dev-sync-intake-job1"

    def test_no_prefix_means_no_filter(self):
        """A size filter would also drop real zero-byte files, so none is sent."""
        _out, _repo, _s3, s3control, *_ = self._run({"sqs_queue_url": "https://q"})

        gen = s3control.create_job.call_args.kwargs["ManifestGenerator"]["S3JobManifestGenerator"]
        assert "Filter" not in gen

    def test_a_failed_syncs_kept_intake_function_is_reused(self):
        out, repo, _s3, s3control, create, _delete, ddb = self._run(
            {"sqs_queue_url": "https://q"}, kept=("old-job", "m2-dev-sync-intake-old")
        )

        assert out["status"] == "processing"
        create.assert_not_called()
        op = s3control.create_job.call_args.kwargs["Operation"]["LambdaInvoke"]
        assert op["FunctionArn"] == "arn:aws:lambda:us-east-1:1:function:kept"
        assert repo.update_status.call_args_list[-1].kwargs["metadata"]["intake_function"] == (
            "m2-dev-sync-intake-old"
        )
        # The old job no longer owns it, so its expiry cannot delete it mid-sync.
        released = ddb.Table.return_value.update_item.call_args.kwargs
        assert released["Key"] == {"PK": "JOB#old-job", "SK": "INFO"}
        assert "REMOVE metadata.intake_function" in released["UpdateExpression"]

    def test_the_intake_function_is_deleted_if_the_batch_job_cannot_be_created(self):
        out, _repo, _s3, _s3control, _create, delete, _ddb = self._run(
            {"sqs_queue_url": "https://q"}, create_job_error=RuntimeError("AccessDenied")
        )

        assert out["status"] == "failed"
        delete.assert_called_once_with(ANY, "m2-dev-sync-intake-job1")

    def test_no_reservation_fails_the_sync_with_the_reason(self):
        out, repo, _s3, s3control, *_ = self._run(
            {"sqs_queue_url": "https://q"},
            intake_error=engine.sync_intake.IntakeUnavailable("only 80 can be reserved"),
        )

        assert out["status"] == "failed"
        s3control.create_job.assert_not_called()
        failed = [c for c in repo.update_status.call_args_list if c.args[1] == "failed"]
        assert "only 80 can be reserved" in failed[-1].kwargs["status_message"]

    def test_chunk_mode_is_still_selectable(self):
        repo = MagicMock()
        manifest = {"key": "m", "etag": "e", "count": 1, "chunks": 1, "chunk_size": 100}
        with (
            patch.object(engine, "SYNC_MANIFEST_MODE", "chunks"),
            patch.object(engine, "SyncJobRepository", return_value=repo),
            patch.object(engine, "_get_connector", return_value={"sqs_queue_url": "https://q"}),
            patch.object(engine, "_generate_list_manifest", return_value=manifest) as gen,
            patch.object(engine, "_create_batch_job", return_value="batch-1"),
        ):
            engine.handler(
                {"jobId": "job-1", "connectorId": "conn-1", "tenantId": "t", "bucketName": "b"},
                MagicMock(),
            )

        gen.assert_called_once()
        assert repo.update_status.call_args_list[-1].kwargs["metadata"]["manifest_mode"] == "chunks"
