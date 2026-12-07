"""Tests for correlation path extraction module."""

import base64

from pipelines.workers.async_job_router.correlation import (
    CORRELATION_PATHS,
    FAILURE_VALUES,
    STATUS_PATHS,
    SUCCESS_VALUES,
    TENANT_PARSERS,
    TENANT_PATHS,
    _extract_nested,
    extract_job_id,
    extract_status,
    extract_tenant_id,
    is_failure,
    is_success,
    parse_tenant_from_transcribe_job_name,
)


class TestExtractNested:
    """Tests for _extract_nested helper."""

    def test_single_level(self):
        data = {"detail": "value"}
        assert _extract_nested(data, "detail") == "value"

    def test_two_levels(self):
        data = {"detail": {"jobId": "job-123"}}
        assert _extract_nested(data, "detail.jobId") == "job-123"

    def test_three_levels(self):
        data = {"detail": {"userMetadata": {"tenant_id": "t-abc"}}}
        assert _extract_nested(data, "detail.userMetadata.tenant_id") == "t-abc"

    def test_missing_key_returns_none(self):
        data = {"detail": {"other": "value"}}
        assert _extract_nested(data, "detail.jobId") is None

    def test_missing_intermediate_key_returns_none(self):
        data = {"other": {"jobId": "job-123"}}
        assert _extract_nested(data, "detail.jobId") is None

    def test_non_dict_intermediate_returns_none(self):
        data = {"detail": "not-a-dict"}
        assert _extract_nested(data, "detail.jobId") is None

    def test_empty_dict_returns_none(self):
        assert _extract_nested({}, "detail.jobId") is None

    def test_numeric_value_converted_to_string(self):
        data = {"detail": {"count": 42}}
        assert _extract_nested(data, "detail.count") == "42"


class TestExtractJobId:
    """Tests for extract_job_id across all supported sources."""

    def test_mediaconvert(self):
        event = {
            "source": "aws.mediaconvert",
            "detail": {"jobId": "mc-job-123", "status": "COMPLETE"},
        }
        assert extract_job_id(event) == "mc-job-123"

    def test_transcribe(self):
        event = {
            "source": "aws.transcribe",
            "detail": {"TranscriptionJobName": "transcribe-job-456"},
        }
        assert extract_job_id(event) == "transcribe-job-456"

    def test_rekognition(self):
        event = {
            "source": "aws.rekognition",
            "detail": {"jobId": "rek-job-789"},
        }
        assert extract_job_id(event) == "rek-job-789"

    def test_bedrock(self):
        event = {
            "source": "aws.bedrock",
            "detail": {"jobId": "bedrock-job-101"},
        }
        assert extract_job_id(event) == "bedrock-job-101"

    def test_media_lake_nodes(self):
        event = {
            "source": "media-lake.nodes",
            "detail": {"job_id": "custom-job-202"},
        }
        assert extract_job_id(event) == "custom-job-202"

    def test_unsupported_source_returns_none(self):
        event = {
            "source": "aws.unknown",
            "detail": {"jobId": "some-id"},
        }
        assert extract_job_id(event) is None

    def test_missing_source_returns_none(self):
        event = {"detail": {"jobId": "some-id"}}
        assert extract_job_id(event) is None

    def test_missing_detail_field_returns_none(self):
        event = {
            "source": "aws.mediaconvert",
            "detail": {"otherField": "value"},
        }
        assert extract_job_id(event) is None


class TestExtractStatus:
    """Tests for extract_status across all supported sources."""

    def test_mediaconvert(self):
        event = {
            "source": "aws.mediaconvert",
            "detail": {"status": "COMPLETE", "jobId": "mc-123"},
        }
        assert extract_status(event) == "COMPLETE"

    def test_transcribe(self):
        event = {
            "source": "aws.transcribe",
            "detail": {"TranscriptionJobStatus": "COMPLETED"},
        }
        assert extract_status(event) == "COMPLETED"

    def test_rekognition(self):
        event = {
            "source": "aws.rekognition",
            "detail": {"status": "SUCCEEDED"},
        }
        assert extract_status(event) == "SUCCEEDED"

    def test_bedrock(self):
        event = {
            "source": "aws.bedrock",
            "detail": {"status": "FAILED"},
        }
        assert extract_status(event) == "FAILED"

    def test_media_lake_nodes(self):
        event = {
            "source": "media-lake.nodes",
            "detail": {"status": "completed"},
        }
        assert extract_status(event) == "completed"

    def test_unsupported_source_returns_none(self):
        event = {
            "source": "aws.unknown",
            "detail": {"status": "DONE"},
        }
        assert extract_status(event) is None


class TestExtractTenantId:
    """Tests for extract_tenant_id across all supported sources."""

    def test_mediaconvert(self):
        event = {
            "source": "aws.mediaconvert",
            "detail": {"userMetadata": {"tenant_id": "t-abc123"}},
        }
        assert extract_tenant_id(event) == "t-abc123"

    def test_transcribe_recovers_the_tenant_from_the_job_name(self):
        """Transcribe events carry NO tenant, so it comes out of the job name.

        A ``Transcribe Job State Change`` detail is only
        ``{TranscriptionJobName, TranscriptionJobStatus}`` (plus ``FailureReason``
        on failure) — there is no ``userMetadata``, ``StartTranscriptionJob`` has
        no UserMetadata parameter, and resource tags are not echoed on the event.
        So unlike MediaConvert the job NAME is the only correlation channel, and
        the Models Service encodes the tenant into the name it generates.

        This previously read ``detail.userMetadata.tenant_id``, a path that can
        never exist, so every Transcribe completion was dropped with "Could not
        extract tenant_id" and the paused execution hung until the stale-job
        sweeper failed it at its deadline.
        """
        event = {
            "source": "aws.transcribe",
            # mltx.{base64url("default")}.{uuid4 hex}
            "detail": {
                "TranscriptionJobName": "mltx.ZGVmYXVsdA.0123456789abcdef0123456789abcdef",
                "TranscriptionJobStatus": "COMPLETED",
            },
        }
        assert extract_tenant_id(event) == "default"

    def test_transcribe_job_name_round_trips_an_awkward_tenant_id(self):
        # Transcribe job names allow only [0-9a-zA-Z._-], which is why the tenant
        # segment is base64url rather than the raw id.
        tenant_id = "tenant/with:odd chars"
        encoded = base64.urlsafe_b64encode(tenant_id.encode()).decode().rstrip("=")
        job_name = f"mltx.{encoded}.0123456789abcdef0123456789abcdef"
        event = {
            "source": "aws.transcribe",
            "detail": {"TranscriptionJobName": job_name},
        }
        assert extract_tenant_id(event) == tenant_id

    def test_transcribe_foreign_job_name_returns_none(self):
        """A job this platform did not start must not be attributed to a tenant.

        The EventBridge rule matches every ``aws.transcribe`` event in the
        account, so jobs started by anything else in the account do arrive here.
        """
        for name in (
            "my-first-transcription-job",
            "mltx.ZGVmYXVsdA",  # missing the uuid segment
            "other.ZGVmYXVsdA.0123456789abcdef0123456789abcdef",  # wrong prefix
            "mltx.ZGVmYXVsdA.not-a-uuid",
            "mltx..0123456789abcdef0123456789abcdef",  # empty tenant segment
        ):
            event = {
                "source": "aws.transcribe",
                "detail": {"TranscriptionJobName": name},
            }
            assert extract_tenant_id(event) is None, name

    def test_transcribe_missing_job_name_returns_none(self):
        event = {"source": "aws.transcribe", "detail": {"TranscriptionJobStatus": "COMPLETED"}}
        assert extract_tenant_id(event) is None

    def test_media_lake_nodes_direct_path(self):
        event = {
            "source": "media-lake.nodes",
            "detail": {"tenant_id": "t-ghi789"},
        }
        assert extract_tenant_id(event) == "t-ghi789"

    def test_missing_user_metadata_returns_none(self):
        event = {
            "source": "aws.mediaconvert",
            "detail": {"jobId": "mc-123"},
        }
        assert extract_tenant_id(event) is None

    def test_unsupported_source_returns_none(self):
        event = {
            "source": "aws.unknown",
            "detail": {"tenant_id": "t-123"},
        }
        assert extract_tenant_id(event) is None


class TestTranscribeJobNameGrammar:
    """The job name is a cross-language contract, so pin both halves.

    The Models Service (TypeScript) writes the name; this router (Python) reads
    it. They cannot share code, so the grammar is asserted on both sides and the
    TypeScript source is checked by text. If these drift, every Transcribe
    completion is dropped and executions hang until their deadline — a slow,
    silent failure that no unit test on either side alone would catch.
    """

    def test_rejects_a_name_whose_tenant_segment_is_not_clean_base64url(self):
        # base64 decoding is lenient, so a near-miss must be rejected by requiring
        # a clean round-trip rather than accepted as a mangled tenant id.
        assert (
            parse_tenant_from_transcribe_job_name(
                "mltx.ZGVmYXVsdA=.0123456789abcdef0123456789abcdef"
            )
            is None
        )
        assert (
            parse_tenant_from_transcribe_job_name("mltx.!!!.0123456789abcdef0123456789abcdef")
            is None
        )

    def test_rejects_an_uppercase_uuid_segment(self):
        # The writer lowercases the hex; accepting uppercase would mean accepting
        # names from a writer that is not the one we think it is.
        assert (
            parse_tenant_from_transcribe_job_name(
                "mltx.ZGVmYXVsdA.0123456789ABCDEF0123456789ABCDEF"
            )
            is None
        )

    def test_typescript_writer_uses_the_same_grammar(self):
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[5]
            / "backend"
            / "src"
            / "models"
            / "infra"
            / "transcribe-jobs.ts"
        )
        text = source.read_text(encoding="utf-8")
        assert "const JOB_NAME_PREFIX = 'mltx';" in text, (
            "the TypeScript writer's job-name prefix no longer matches this parser"
        )
        assert "const JOB_NAME_SEP = '.';" in text, (
            "the TypeScript writer's job-name separator no longer matches this parser"
        )

    def test_accepts_a_name_whose_identity_segment_is_a_truncated_digest(self):
        """The writer derives the third segment from a seed, not a uuid.

        The Models Service names a pipeline-submitted job
        ``sha256(f"{executionId}:{instanceId}:{audioS3Uri}")[:32]`` so a retry
        rebuilds the same name and Transcribe rejects the duplicate instead of
        starting a second billable job. A truncated hex digest satisfies this
        parser's ``^[0-9a-f]{32}$`` unchanged — which is exactly why that shape
        was chosen — and this test is what keeps it that way. Widen the digest, or
        switch to base64, and every completion event for our own jobs is dropped
        here as "not ours".
        """
        import hashlib

        identity = hashlib.sha256(
            b"exec-1:inst-1:s3://bucket/proxy.mp3",
        ).hexdigest()[:32]
        tenant_segment = base64.urlsafe_b64encode(b"default").decode("ascii").rstrip("=")
        job_name = f"mltx.{tenant_segment}.{identity}"
        assert parse_tenant_from_transcribe_job_name(job_name) == "default"

    def test_typescript_writer_derives_the_identity_segment_from_a_seed(self):
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[5]
            / "backend"
            / "src"
            / "models"
            / "infra"
            / "transcribe-jobs.ts"
        )
        text = source.read_text(encoding="utf-8")
        # The slice width IS the contract with `_TRANSCRIBE_JOB_UUID_RE`.
        assert "digest('hex').slice(0, 32)" in text, (
            "the TypeScript writer no longer truncates its digest to the 32 hex "
            "characters this parser requires"
        )


class TestIsSuccess:
    def test_mediaconvert_complete(self):
        assert is_success("aws.mediaconvert", "COMPLETE") is True

    def test_mediaconvert_error_not_success(self):
        assert is_success("aws.mediaconvert", "ERROR") is False

    def test_transcribe_completed(self):
        assert is_success("aws.transcribe", "COMPLETED") is True

    def test_rekognition_succeeded(self):
        assert is_success("aws.rekognition", "SUCCEEDED") is True

    def test_bedrock_completed(self):
        assert is_success("aws.bedrock", "COMPLETED") is True

    def test_bedrock_succeeded(self):
        assert is_success("aws.bedrock", "SUCCEEDED") is True

    def test_media_lake_nodes_lowercase(self):
        assert is_success("media-lake.nodes", "completed") is True
        assert is_success("media-lake.nodes", "success") is True

    def test_media_lake_nodes_uppercase(self):
        assert is_success("media-lake.nodes", "COMPLETED") is True
        assert is_success("media-lake.nodes", "SUCCESS") is True

    def test_unknown_source_returns_false(self):
        assert is_success("aws.unknown", "COMPLETE") is False

    def test_progress_status_not_success(self):
        assert is_success("aws.mediaconvert", "PROGRESSING") is False


class TestIsFailure:
    """Tests for is_failure function."""

    def test_mediaconvert_error(self):
        assert is_failure("aws.mediaconvert", "ERROR") is True

    def test_mediaconvert_canceled(self):
        assert is_failure("aws.mediaconvert", "CANCELED") is True

    def test_mediaconvert_complete_not_failure(self):
        assert is_failure("aws.mediaconvert", "COMPLETE") is False

    def test_transcribe_failed(self):
        assert is_failure("aws.transcribe", "FAILED") is True

    def test_rekognition_failed(self):
        assert is_failure("aws.rekognition", "FAILED") is True

    def test_bedrock_failed(self):
        assert is_failure("aws.bedrock", "FAILED") is True

    def test_bedrock_error(self):
        assert is_failure("aws.bedrock", "ERROR") is True

    def test_media_lake_nodes_lowercase(self):
        assert is_failure("media-lake.nodes", "failed") is True
        assert is_failure("media-lake.nodes", "error") is True

    def test_media_lake_nodes_uppercase(self):
        assert is_failure("media-lake.nodes", "FAILED") is True
        assert is_failure("media-lake.nodes", "ERROR") is True

    def test_unknown_source_returns_false(self):
        assert is_failure("aws.unknown", "FAILED") is False

    def test_progress_status_not_failure(self):
        assert is_failure("aws.mediaconvert", "PROGRESSING") is False


class TestDictCompleteness:
    """Tests that all path dicts cover the same set of sources."""

    def test_all_dicts_have_same_keys(self):
        expected_sources = {
            "aws.mediaconvert",
            "aws.transcribe",
            "aws.rekognition",
            "aws.bedrock",
            "media-lake.nodes",
            # Models Service async jobs (embedding, image generation). The
            # Models Service publishes ``ModelJobCompleted`` on a terminal job,
            # which is what resumes an execution paused on wait-for-async-job.
            "media-lake.models",
            # Asset storage retrievals: a parked Retrieve Offline Media node resumes on
            # ArchiveRetrievalCompleted / fails on StorageTierRequestFailed.
            "media-lake.assets",
            # A connector's multipart upload completing or aborting, which resumes
            # every run paused on the asset by wait-for-ingest (fan-out).
            "media-lake.connectors",
        }
        assert set(CORRELATION_PATHS.keys()) == expected_sources
        assert set(STATUS_PATHS.keys()) == expected_sources
        assert set(SUCCESS_VALUES.keys()) == expected_sources
        assert set(FAILURE_VALUES.keys()) == expected_sources
        # Every source must have exactly ONE way to resolve its tenant: a path
        # read for sources that echo it, or a parser for those that do not.
        # Without this, adding a source and forgetting its tenant is a silent
        # drop of every one of its completion events.
        assert set(TENANT_PATHS.keys()) | set(TENANT_PARSERS.keys()) == expected_sources
        assert not (set(TENANT_PATHS.keys()) & set(TENANT_PARSERS.keys()))

    def test_transcribe_tenant_comes_from_a_parser_not_a_path(self):
        """Pinned because the path form is unfixable for this source.

        There is no tenant anywhere in a Transcribe completion event, so any
        dot-path would resolve to None and drop the event.
        """
        assert "aws.transcribe" in TENANT_PARSERS
        assert "aws.transcribe" not in TENANT_PATHS

    def test_models_source_correlates_on_snake_case_detail_keys(self):
        """The Models Service emits snake_case detail keys per the platform
        event convention, so the router's paths must read those spellings.

        A camelCase mismatch here is silent: the router finds no job id, logs a
        skip, and the paused execution waits out its full task timeout on a job
        that already finished.
        """
        assert CORRELATION_PATHS["media-lake.models"] == "detail.job_id"
        assert STATUS_PATHS["media-lake.models"] == "detail.status"
        assert TENANT_PATHS["media-lake.models"] == "detail.tenant_id"

    def test_asset_retrievals_correlate_on_request_id_and_read_the_detail_type_as_status(self):
        """The asset events carry no status field: the detail-type is the outcome."""
        done = {
            "source": "media-lake.assets",
            "detail-type": "ArchiveRetrievalCompleted",
            "detail": {"tenant_id": "t1", "request_id": "tr-9", "asset_id": "a1"},
        }
        assert extract_job_id(done) == "tr-9"
        assert extract_tenant_id(done) == "t1"
        assert extract_status(done) == "ArchiveRetrievalCompleted"
        assert is_success("media-lake.assets", "ArchiveRetrievalCompleted")
        assert is_failure("media-lake.assets", "StorageTierRequestFailed")
        assert not is_success("media-lake.assets", "ArchiveRetrievalStarted")
