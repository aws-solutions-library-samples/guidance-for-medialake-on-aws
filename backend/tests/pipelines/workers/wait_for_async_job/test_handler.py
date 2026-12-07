"""Unit tests for the wait-for-async-job handler.

Tests the handler's user function logic by calling ``handler.__wrapped__()``
directly with a mock ``AsyncWaitContext`` and inputs dict.

Test scenarios:
1. Valid job_handle: Handler extracts event_source and job_id correctly
2. Missing event_source: Raises ValueError
3. Missing job_id: Raises ValueError
4. Empty event_source: Raises ValueError
5. Empty job_id: Raises ValueError
6. dry_run mode: Returns WaitRegistration with dry_run metadata
7. Metadata extraction: Optional metadata dict is passed through
8. Non-dict metadata: Defaults to empty dict

Requirements validated: 3.1–3.6, 4.1–4.4
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Path wiring: add node-middleware layer and handler directory to sys.path
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[5]
_LAYER_PYTHON_DIR = str(_REPO_ROOT / "layers" / "node-middleware-python" / "python")
if _LAYER_PYTHON_DIR not in sys.path:
    sys.path.insert(0, _LAYER_PYTHON_DIR)

# The node's single home is extensions/nodes — it is a pipeline NODE built and
# published by the node build system, not a CDK-deployed worker. A duplicate
# under backend/src/pipelines/workers/ used to shadow it here; that copy also
# put a bare ``handler`` module on sys.path in a way that collided with other
# suites, so it was deleted.
_HANDLER_DIR = str(_REPO_ROOT / "extensions" / "nodes" / "wait-for-async-job" / "1.0.0" / "src")
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)

from handler import handler as raw_handler
from node_middleware.async_wait import AsyncWaitContext, WaitRegistration

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_ctx() -> AsyncWaitContext:
    """Create a minimal AsyncWaitContext for testing the user function."""
    return AsyncWaitContext(
        task_token="AQC-test-task-token-abc123",
        s3=MagicMock(),
        config={},
        logger=MagicMock(),
        correlation_id="corr-test-12345",
        tenant_id="t-tenant123",
        pipeline_id="pipe-abc123",
        execution_id="exec-def456",
        instance_id="n_wait_mc",
        data_bucket="mlake-dev-pipeline-data",
        execution_prefix="executions/t-tenant123/pipe-abc123/exec-def456/",
    )


@pytest.fixture()
def dry_run_ctx() -> AsyncWaitContext:
    """Create an AsyncWaitContext with dry_run enabled in config."""
    return AsyncWaitContext(
        task_token="AQC-test-task-token-dry-run",
        s3=MagicMock(),
        config={"dry_run": True},
        logger=MagicMock(),
        correlation_id="corr-dry-run-001",
        tenant_id="t-dryrun",
        pipeline_id="pipe-dryrun",
        execution_id="exec-dryrun",
        instance_id="n_wait_dry",
        data_bucket="mlake-dev-pipeline-data",
        execution_prefix="executions/t-dryrun/pipe-dryrun/exec-dryrun/",
    )


# ---------------------------------------------------------------------------
# Test: Valid job_handle extraction
# ---------------------------------------------------------------------------


class TestValidJobHandle:
    """Test that valid job_handle inputs are correctly extracted."""

    def test_extracts_event_source_and_job_id(self, mock_ctx: AsyncWaitContext) -> None:
        """Handler extracts event_source and job_id from inputs correctly."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "1234567890123-abc123",
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert isinstance(result, WaitRegistration)
        assert result.event_source == "aws.mediaconvert"
        assert result.job_id == "1234567890123-abc123"

    def test_returns_wait_registration_type(self, mock_ctx: AsyncWaitContext) -> None:
        """Handler returns a WaitRegistration instance."""
        inputs = {
            "event_source": "aws.transcribe",
            "job_id": "transcribe-job-xyz",
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert isinstance(result, WaitRegistration)

    def test_various_event_sources(self, mock_ctx: AsyncWaitContext) -> None:
        """Handler accepts all supported event sources."""
        sources = [
            "aws.mediaconvert",
            "aws.transcribe",
            "aws.rekognition",
            "aws.bedrock",
            "media-lake.nodes",
        ]

        for source in sources:
            inputs = {"event_source": source, "job_id": f"job-{source}"}
            result = raw_handler.__wrapped__(mock_ctx, inputs)
            assert result.event_source == source


# ---------------------------------------------------------------------------
# Test: Missing event_source raises ValueError
# ---------------------------------------------------------------------------


class TestMissingEventSource:
    """Test that missing event_source raises ValueError."""

    def test_missing_event_source_key(self, mock_ctx: AsyncWaitContext) -> None:
        """Missing event_source key raises ValueError."""
        inputs = {"job_id": "some-job-id"}

        with pytest.raises(ValueError, match="event_source"):
            raw_handler.__wrapped__(mock_ctx, inputs)

    def test_none_event_source(self, mock_ctx: AsyncWaitContext) -> None:
        """None event_source raises ValueError."""
        inputs = {"event_source": None, "job_id": "some-job-id"}

        with pytest.raises(ValueError, match="event_source"):
            raw_handler.__wrapped__(mock_ctx, inputs)


# ---------------------------------------------------------------------------
# Test: Missing job_id raises ValueError
# ---------------------------------------------------------------------------


class TestMissingJobId:
    """Test that missing job_id raises ValueError."""

    def test_missing_job_id_key(self, mock_ctx: AsyncWaitContext) -> None:
        """Missing job_id key raises ValueError."""
        inputs = {"event_source": "aws.mediaconvert"}

        with pytest.raises(ValueError, match="job_id"):
            raw_handler.__wrapped__(mock_ctx, inputs)

    def test_none_job_id(self, mock_ctx: AsyncWaitContext) -> None:
        """None job_id raises ValueError."""
        inputs = {"event_source": "aws.mediaconvert", "job_id": None}

        with pytest.raises(ValueError, match="job_id"):
            raw_handler.__wrapped__(mock_ctx, inputs)


# ---------------------------------------------------------------------------
# Test: Empty event_source raises ValueError
# ---------------------------------------------------------------------------


class TestEmptyEventSource:
    """Test that empty event_source raises ValueError."""

    def test_empty_string_event_source(self, mock_ctx: AsyncWaitContext) -> None:
        """Empty string event_source raises ValueError."""
        inputs = {"event_source": "", "job_id": "some-job-id"}

        with pytest.raises(ValueError, match="event_source"):
            raw_handler.__wrapped__(mock_ctx, inputs)


# ---------------------------------------------------------------------------
# Test: Empty job_id raises ValueError
# ---------------------------------------------------------------------------


class TestEmptyJobId:
    """Test that empty job_id raises ValueError."""

    def test_empty_string_job_id(self, mock_ctx: AsyncWaitContext) -> None:
        """Empty string job_id raises ValueError."""
        inputs = {"event_source": "aws.mediaconvert", "job_id": ""}

        with pytest.raises(ValueError, match="job_id"):
            raw_handler.__wrapped__(mock_ctx, inputs)


# ---------------------------------------------------------------------------
# Test: dry_run mode
# ---------------------------------------------------------------------------


class TestDryRunMode:
    """Test dry_run mode returns WaitRegistration with dry_run metadata."""

    def test_dry_run_returns_wait_registration(self, dry_run_ctx: AsyncWaitContext) -> None:
        """dry_run mode returns a valid WaitRegistration."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "dry-run-job-123",
        }

        result = raw_handler.__wrapped__(dry_run_ctx, inputs)

        assert isinstance(result, WaitRegistration)
        assert result.event_source == "aws.mediaconvert"
        assert result.job_id == "dry-run-job-123"

    def test_dry_run_includes_dry_run_metadata(self, dry_run_ctx: AsyncWaitContext) -> None:
        """dry_run mode includes dry_run=True in metadata."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "dry-run-job-456",
        }

        result = raw_handler.__wrapped__(dry_run_ctx, inputs)

        assert result.metadata == {"dry_run": True}

    def test_dry_run_validates_job_handle_structure(self, dry_run_ctx: AsyncWaitContext) -> None:
        """dry_run mode still validates job_handle structure."""
        # Missing event_source should still raise in dry_run
        inputs = {"job_id": "dry-run-job-789"}

        with pytest.raises(ValueError, match="event_source"):
            raw_handler.__wrapped__(dry_run_ctx, inputs)

    def test_dry_run_rejects_empty_job_id(self, dry_run_ctx: AsyncWaitContext) -> None:
        """dry_run mode rejects empty job_id."""
        inputs = {"event_source": "aws.mediaconvert", "job_id": ""}

        with pytest.raises(ValueError, match="job_id"):
            raw_handler.__wrapped__(dry_run_ctx, inputs)

    def test_dry_run_logs_info_message(self, dry_run_ctx: AsyncWaitContext) -> None:
        """dry_run mode logs an info message about validation."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "dry-run-job-log",
        }

        raw_handler.__wrapped__(dry_run_ctx, inputs)

        dry_run_ctx.logger.info.assert_called_once()
        call_args = dry_run_ctx.logger.info.call_args
        assert "dry_run" in call_args[0][0].lower()


# ---------------------------------------------------------------------------
# Test: Metadata extraction
# ---------------------------------------------------------------------------


class TestMetadataExtraction:
    """Test that optional metadata dict is passed through correctly."""

    def test_metadata_dict_passed_through(self, mock_ctx: AsyncWaitContext) -> None:
        """Metadata dict from inputs is included in WaitRegistration."""
        metadata = {
            "job_arn": "arn:aws:mediaconvert:us-east-1:123456789012:jobs/abc",
            "output_bucket": "mlake-dev-media-assets",
        }
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-with-metadata",
            "metadata": metadata,
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert result.metadata == metadata

    def test_missing_metadata_defaults_to_empty_dict(self, mock_ctx: AsyncWaitContext) -> None:
        """Missing metadata key defaults to empty dict."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-no-metadata",
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert result.metadata == {}

    def test_non_dict_metadata_defaults_to_empty_dict(self, mock_ctx: AsyncWaitContext) -> None:
        """Non-dict metadata value defaults to empty dict."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-bad-metadata",
            "metadata": "not-a-dict",
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert result.metadata == {}

    def test_list_metadata_defaults_to_empty_dict(self, mock_ctx: AsyncWaitContext) -> None:
        """List metadata value defaults to empty dict."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-list-metadata",
            "metadata": ["item1", "item2"],
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        assert result.metadata == {}

    def test_none_metadata_defaults_to_empty_dict(self, mock_ctx: AsyncWaitContext) -> None:
        """None metadata value defaults to empty dict."""
        inputs = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-none-metadata",
            "metadata": None,
        }

        result = raw_handler.__wrapped__(mock_ctx, inputs)

        # None is falsy, so `metadata if isinstance(metadata, dict) else {}`
        # will produce {} since None is not a dict
        assert result.metadata == {}
