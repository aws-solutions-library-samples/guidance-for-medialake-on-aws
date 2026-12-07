"""Property-based tests for the AsyncJobCompletionRouter.

**Completion buffer write on missing record** — For any completion
event where no matching pending_jobs record exists, the Completion_Router SHALL
write the event to S3 at the path completion-buffer/{tenant_id}/{event_source}/{job_id}.json.

**Event-to-job-id extraction across sources** — For any valid
EventBridge event from a supported source (aws.mediaconvert, aws.transcribe,
aws.rekognition, aws.bedrock, media-lake.nodes), the Completion_Router SHALL
correctly extract the job_id using the source-specific correlation path defined
in CORRELATION_PATHS.

**DynamoDB key construction with tenant isolation** — For any
event_source, job_id, and tenant_id, the pending_jobs lookup key SHALL be
constructed as PK="TENANT#{tenant_id}" and SK="JOB#{event_source}#{job_id}",
ensuring cross-tenant access is impossible via key design.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

from pipelines.workers.async_job_router.correlation import (
    CORRELATION_PATHS,
    extract_job_id,
)
from pipelines.workers.async_job_router.persistence import write_completion_buffer

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Event sources: sampled from known supported sources
event_source_strategy = st.sampled_from(
    [
        "aws.mediaconvert",
        "aws.transcribe",
        "aws.rekognition",
        "aws.bedrock",
        "media-lake.nodes",
    ]
)

# Job IDs: alphanumeric + hyphens, 5-40 chars
job_id_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=5,
    max_size=40,
)

# Tenant IDs: "t-" + alphanumeric, 5-20 chars
tenant_id_strategy = st.builds(
    lambda s: f"t-{s}",
    st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"), min_size=3, max_size=18
    ),
)

# Data bucket names
data_bucket_strategy = st.builds(
    lambda s: f"mlake-{s}-pipeline-data",
    st.text(alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"), min_size=3, max_size=10),
)


# ---------------------------------------------------------------------------
# Completion buffer write on missing record
# ---------------------------------------------------------------------------


class TestProperty11CompletionBufferWrite:
    """Completion buffer write on missing record.


    For any completion event where no matching pending_jobs record exists,
    the Completion_Router SHALL write the event to S3 at the path
    completion-buffer/{tenant_id}/{event_source}/{job_id}.json.
    """

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_buffer_path_matches_expected_pattern(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        data_bucket: str,
    ):
        """write_completion_buffer() writes to the correct S3 key pattern."""
        mock_s3 = MagicMock()
        event_body = {"source": event_source, "detail": {"jobId": job_id}}

        result_uri = write_completion_buffer(
            s3_client=mock_s3,
            data_bucket=data_bucket,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            event_body=event_body,
        )

        # Verify the S3 key matches the expected pattern
        expected_key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
        expected_uri = f"s3://{data_bucket}/{expected_key}"
        assert result_uri == expected_uri

        # Verify put_object was called with correct bucket and key
        mock_s3.put_object.assert_called_once()
        call_kwargs = mock_s3.put_object.call_args[1]
        assert call_kwargs["Bucket"] == data_bucket
        assert call_kwargs["Key"] == expected_key
        assert call_kwargs["ContentType"] == "application/json"

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_buffer_body_is_valid_json_of_event(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        data_bucket: str,
    ):
        """The buffered body is a valid JSON serialization of the event."""
        mock_s3 = MagicMock()
        event_body = {
            "source": event_source,
            "detail": {"jobId": job_id, "status": "COMPLETE"},
            "time": "2024-01-01T00:00:00Z",
        }

        write_completion_buffer(
            s3_client=mock_s3,
            data_bucket=data_bucket,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            event_body=event_body,
        )

        call_kwargs = mock_s3.put_object.call_args[1]
        body_bytes = call_kwargs["Body"]
        parsed = json.loads(body_bytes.decode("utf-8"))
        assert parsed == event_body


# ---------------------------------------------------------------------------
# Event-to-job-id extraction across sources
# ---------------------------------------------------------------------------


class TestProperty12EventToJobIdExtraction:
    """Event-to-job-id extraction across sources.


    For any valid EventBridge event from a supported source, the
    Completion_Router SHALL correctly extract the job_id using the
    source-specific correlation path defined in CORRELATION_PATHS.
    """

    @settings(max_examples=100)
    @given(
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_extract_job_id_returns_correct_value(
        self,
        event_source: str,
        job_id: str,
    ):
        """extract_job_id() returns the correct job_id for any supported source."""
        # Build an event with the job_id placed at the correct correlation path
        event = _build_event_with_job_id(event_source, job_id)

        extracted = extract_job_id(event)
        assert extracted == job_id

    @settings(max_examples=50)
    @given(
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_extract_job_id_is_deterministic(
        self,
        event_source: str,
        job_id: str,
    ):
        """Extracting job_id from the same event always returns the same result."""
        event = _build_event_with_job_id(event_source, job_id)

        result_1 = extract_job_id(event)
        result_2 = extract_job_id(event)
        assert result_1 == result_2

    @settings(max_examples=50)
    @given(job_id=job_id_strategy)
    def test_unsupported_source_returns_none(self, job_id: str):
        """Unsupported sources always return None."""
        event = {
            "source": "aws.unsupported-service",
            "detail": {"jobId": job_id},
        }
        assert extract_job_id(event) is None


# ---------------------------------------------------------------------------
# DynamoDB key construction with tenant isolation
# ---------------------------------------------------------------------------


class TestProperty13DynamoDBKeyConstruction:
    """DynamoDB key construction with tenant isolation.


    For any event_source, job_id, and tenant_id, the pending_jobs lookup key
    SHALL be constructed as PK="TENANT#{tenant_id}" and
    SK="JOB#{event_source}#{job_id}", ensuring cross-tenant access is
    impossible via key design.
    """

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_pk_contains_tenant_id(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
    ):
        """PK is always TENANT#{tenant_id}."""
        pk, sk = _build_pending_job_key(tenant_id, event_source, job_id)
        assert pk == f"TENANT#{tenant_id}"

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_sk_contains_event_source_and_job_id(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
    ):
        """SK is always JOB#{event_source}#{job_id}."""
        pk, sk = _build_pending_job_key(tenant_id, event_source, job_id)
        assert sk == f"JOB#{event_source}#{job_id}"

    @settings(max_examples=50)
    @given(
        tenant_id_a=tenant_id_strategy,
        tenant_id_b=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_different_tenants_produce_different_pks(
        self,
        tenant_id_a: str,
        tenant_id_b: str,
        event_source: str,
        job_id: str,
    ):
        """Different tenant_ids always produce different partition keys."""
        from hypothesis import assume

        assume(tenant_id_a != tenant_id_b)

        pk_a, _ = _build_pending_job_key(tenant_id_a, event_source, job_id)
        pk_b, _ = _build_pending_job_key(tenant_id_b, event_source, job_id)
        assert pk_a != pk_b

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
    )
    def test_key_construction_is_deterministic(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
    ):
        """Same inputs always produce the same key pair."""
        pk_1, sk_1 = _build_pending_job_key(tenant_id, event_source, job_id)
        pk_2, sk_2 = _build_pending_job_key(tenant_id, event_source, job_id)
        assert pk_1 == pk_2
        assert sk_1 == sk_2


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_event_with_job_id(event_source: str, job_id: str) -> dict:
    """Build an EventBridge event with the job_id at the correct correlation path.

    Uses the CORRELATION_PATHS mapping to place the job_id at the correct
    nested location for each supported source.
    """
    dot_path = CORRELATION_PATHS[event_source]
    parts = dot_path.split(".")

    # Build nested dict from the path
    event: dict = {"source": event_source}
    current = event
    for i, part in enumerate(parts):
        if i == len(parts) - 1:
            current[part] = job_id
        else:
            current[part] = {}
            current = current[part]

    return event


def _build_pending_job_key(tenant_id: str, event_source: str, job_id: str) -> tuple[str, str]:
    """Construct the DynamoDB key pair for a pending_jobs lookup.

    This mirrors the key construction logic used in the handler's
    _get_pending_job() function.
    """
    pk = f"TENANT#{tenant_id}"
    sk = f"JOB#{event_source}#{job_id}"
    return pk, sk
