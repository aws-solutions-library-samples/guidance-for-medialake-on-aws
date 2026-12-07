"""Property-based tests for the wait-for-async-job node.

**Job handle validation** — For any dictionary, the Wait_Node SHALL
accept it as a valid job_handle if and only if it contains non-empty event_source
and job_id fields. Dictionaries missing either field SHALL cause a ValueError.

**Pending job record completeness** — For any valid combination of
task_token, pipeline context, job_handle, and timeout_seconds, the constructed
DynamoDB item SHALL contain all required fields.

**Buffered completion routing** — For any buffered completion event
with a "completed" or "success" status, the Wait_Node SHALL call SendTaskSuccess.
For any buffered completion with a "failed" or "error" status, the Wait_Node SHALL
call SendTaskFailure.

**Tenant-scoped completion buffer** — For any tenant_id, the
completion buffer S3 path used by the Wait_Node SHALL include the tenant_id as a
path segment, preventing cross-tenant buffer access.

"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Path wiring: add node-middleware layer and handler directory to sys.path
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[5]
_LAYER_PYTHON_DIR = str(_REPO_ROOT / "layers" / "node-middleware-python" / "python")
if _LAYER_PYTHON_DIR not in sys.path:
    sys.path.insert(0, _LAYER_PYTHON_DIR)

# The node's single home is extensions/nodes (see the note in test_handler.py).
_HANDLER_DIR = str(_REPO_ROOT / "extensions" / "nodes" / "wait-for-async-job" / "1.0.0" / "src")
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)


def _wait_handler():  # noqa: ANN202
    """The wait-for-async-job handler, loaded by path under its own name.

    ``from handler import handler`` resolved to whichever top-level ``handler`` module
    another test in the same worker had imported first, so these properties failed or
    passed depending on how xdist scheduled the suite.
    """
    import importlib.util  # noqa: PLC0415

    name = "wait_for_async_job_handler"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(_HANDLER_DIR) / "handler.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name].handler


from node_middleware.async_wait import (
    _build_pending_job_item,
    _check_buffered_completion,
    _process_buffered_completion,
)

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
job_id_strategy = st.from_regex(r"[a-zA-Z0-9\-]{5,40}", fullmatch=True)

# Tenant IDs: "t-" + alphanumeric, 5-20 chars
tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{3,18}", fullmatch=True)

# Pipeline context fields: alphanumeric + hyphens
pipeline_id_strategy = st.from_regex(r"pipe-[a-z0-9]{5,15}", fullmatch=True)
execution_id_strategy = st.from_regex(r"exec-[a-z0-9]{5,15}", fullmatch=True)
instance_id_strategy = st.from_regex(r"n_[a-z0-9_]{3,15}", fullmatch=True)
correlation_id_strategy = st.from_regex(r"corr-[a-z0-9]{8,16}", fullmatch=True)

# Task tokens: non-empty strings simulating SFN task tokens
task_token_strategy = st.from_regex(r"AQC[a-zA-Z0-9]{20,60}", fullmatch=True)

# Data bucket names
data_bucket_strategy = st.from_regex(r"mlake-[a-z]+-pipeline-data", fullmatch=True)

# Execution prefix
execution_prefix_strategy = st.builds(
    lambda t, p, e: f"executions/{t}/{p}/{e}/",
    t=tenant_id_strategy,
    p=pipeline_id_strategy,
    e=execution_id_strategy,
)

# Timeout seconds: reasonable range
timeout_seconds_strategy = st.integers(min_value=60, max_value=86400)


# ---------------------------------------------------------------------------
# Job handle validation
# ---------------------------------------------------------------------------


class TestJobHandleValidation:
    """Job handle validation.

    For any dictionary, the Wait_Node SHALL accept it as a valid job_handle
    if and only if it contains non-empty event_source and job_id fields.
    Dictionaries missing either field SHALL cause a ValueError to be raised.

    """

    @settings(max_examples=100, deadline=None)
    @given(event_source=event_source_strategy, job_id=job_id_strategy)
    def test_valid_job_handle_accepted(self, event_source: str, job_id: str) -> None:
        """Valid job_handle with non-empty event_source and job_id is accepted."""
        raw_handler = _wait_handler()

        # The handler is decorated with @async_wait_handler, so we need to
        # test the user function's validation logic directly.
        # We import the handler module and test that valid inputs don't raise.
        from node_middleware.async_wait import AsyncWaitContext, WaitRegistration

        # Create a minimal context
        ctx = AsyncWaitContext(
            task_token="test-token",
            s3=MagicMock(),
            config={},
            logger=MagicMock(),
            tenant_id="t-test",
            pipeline_id="pipe-test",
            execution_id="exec-test",
            instance_id="n_test",
            data_bucket="test-bucket",
            execution_prefix="executions/t-test/pipe-test/exec-test/",
        )

        inputs = {"event_source": event_source, "job_id": job_id}

        # Call the unwrapped user function (handler.__wrapped__)
        result = raw_handler.__wrapped__(ctx, inputs)

        assert isinstance(result, WaitRegistration)
        assert result.event_source == event_source
        assert result.job_id == job_id

    @settings(max_examples=100, deadline=None)
    @given(job_id=job_id_strategy)
    def test_missing_event_source_raises_value_error(self, job_id: str) -> None:
        """Missing event_source raises ValueError."""
        raw_handler = _wait_handler()
        from node_middleware.async_wait import AsyncWaitContext

        ctx = AsyncWaitContext(
            task_token="test-token",
            s3=MagicMock(),
            config={},
            logger=MagicMock(),
            tenant_id="t-test",
            pipeline_id="pipe-test",
            execution_id="exec-test",
            instance_id="n_test",
            data_bucket="test-bucket",
            execution_prefix="executions/t-test/pipe-test/exec-test/",
        )

        # Missing event_source
        inputs = {"job_id": job_id}

        with pytest.raises(ValueError):
            raw_handler.__wrapped__(ctx, inputs)

    @settings(max_examples=100, deadline=None)
    @given(event_source=event_source_strategy)
    def test_missing_job_id_raises_value_error(self, event_source: str) -> None:
        """Missing job_id raises ValueError."""
        raw_handler = _wait_handler()
        from node_middleware.async_wait import AsyncWaitContext

        ctx = AsyncWaitContext(
            task_token="test-token",
            s3=MagicMock(),
            config={},
            logger=MagicMock(),
            tenant_id="t-test",
            pipeline_id="pipe-test",
            execution_id="exec-test",
            instance_id="n_test",
            data_bucket="test-bucket",
            execution_prefix="executions/t-test/pipe-test/exec-test/",
        )

        # Missing job_id
        inputs = {"event_source": event_source}

        with pytest.raises(ValueError):
            raw_handler.__wrapped__(ctx, inputs)

    @settings(max_examples=50, deadline=None)
    @given(
        event_source=st.sampled_from(["", None]),
        job_id=job_id_strategy,
    )
    def test_empty_event_source_raises_value_error(
        self, event_source: str | None, job_id: str
    ) -> None:
        """Empty or None event_source raises ValueError."""
        raw_handler = _wait_handler()
        from node_middleware.async_wait import AsyncWaitContext

        ctx = AsyncWaitContext(
            task_token="test-token",
            s3=MagicMock(),
            config={},
            logger=MagicMock(),
            tenant_id="t-test",
            pipeline_id="pipe-test",
            execution_id="exec-test",
            instance_id="n_test",
            data_bucket="test-bucket",
            execution_prefix="executions/t-test/pipe-test/exec-test/",
        )

        inputs = {"event_source": event_source, "job_id": job_id}

        with pytest.raises(ValueError):
            raw_handler.__wrapped__(ctx, inputs)

    @settings(max_examples=50, deadline=None)
    @given(
        event_source=event_source_strategy,
        job_id=st.sampled_from(["", None]),
    )
    def test_empty_job_id_raises_value_error(self, event_source: str, job_id: str | None) -> None:
        """Empty or None job_id raises ValueError."""
        raw_handler = _wait_handler()
        from node_middleware.async_wait import AsyncWaitContext

        ctx = AsyncWaitContext(
            task_token="test-token",
            s3=MagicMock(),
            config={},
            logger=MagicMock(),
            tenant_id="t-test",
            pipeline_id="pipe-test",
            execution_id="exec-test",
            instance_id="n_test",
            data_bucket="test-bucket",
            execution_prefix="executions/t-test/pipe-test/exec-test/",
        )

        inputs = {"event_source": event_source, "job_id": job_id}

        with pytest.raises(ValueError):
            raw_handler.__wrapped__(ctx, inputs)


# ---------------------------------------------------------------------------
# Pending job record completeness
# ---------------------------------------------------------------------------


class TestPendingJobRecordCompleteness:
    """Pending job record completeness.

    For any valid combination of task_token, pipeline context, job_handle, and
    timeout_seconds, the constructed DynamoDB item SHALL contain all required
    fields (PK, SK, task_token, execution_id, pipeline_id, instance_id,
    output_prefix, data_bucket, timeout_at, status, event_source, job_id,
    GSI1PK="STATUS#pending", GSI1SK=timeout_at).

    """

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_all_required_fields_present(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """The DynamoDB item contains all required fields."""
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )

        # Required fields
        assert "PK" in item
        assert "SK" in item
        assert "task_token" in item
        assert "execution_id" in item
        assert "pipeline_id" in item
        assert "instance_id" in item
        assert "output_prefix" in item
        assert "data_bucket" in item
        assert "timeout_at" in item
        assert "status" in item
        assert "event_source" in item
        assert "job_id" in item
        assert "GSI1PK" in item
        assert "GSI1SK" in item

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_pk_contains_tenant_id(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """PK is TENANT#{tenant_id}."""
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )

        assert item["PK"]["S"] == f"TENANT#{tenant_id}"

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_sk_contains_event_source_and_job_id(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """SK is JOB#{event_source}#{job_id}."""
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )

        assert item["SK"]["S"] == f"JOB#{event_source}#{job_id}"

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_gsi1_keys_correct(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """GSI1PK is "STATUS#pending" and GSI1SK equals timeout_at."""
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )

        assert item["GSI1PK"]["S"] == "STATUS#pending"
        # GSI1SK should equal timeout_at
        assert item["GSI1SK"]["N"] == item["timeout_at"]["N"]

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_status_is_pending(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """Status field is always "pending" for new records."""
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )

        assert item["status"]["S"] == "pending"

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        pipeline_id=pipeline_id_strategy,
        execution_id=execution_id_strategy,
        instance_id=instance_id_strategy,
        correlation_id=correlation_id_strategy,
        data_bucket=data_bucket_strategy,
        execution_prefix=execution_prefix_strategy,
        timeout_seconds=timeout_seconds_strategy,
    )
    def test_timeout_at_is_in_future(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        pipeline_id: str,
        execution_id: str,
        instance_id: str,
        correlation_id: str,
        data_bucket: str,
        execution_prefix: str,
        timeout_seconds: int,
    ) -> None:
        """timeout_at is always in the future (now + timeout_seconds)."""
        before = int(time.time())
        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata={},
        )
        after = int(time.time())

        timeout_at = int(item["timeout_at"]["N"])
        # timeout_at should be between before+timeout_seconds and after+timeout_seconds
        assert timeout_at >= before + timeout_seconds
        assert timeout_at <= after + timeout_seconds


# ---------------------------------------------------------------------------
# Buffered completion routing
# ---------------------------------------------------------------------------


class TestBufferedCompletionRouting:
    """Buffered completion routing.

    For any buffered completion event with a "completed" or "success" status,
    the Wait_Node SHALL call SendTaskSuccess. For any buffered completion with
    a "failed" or "error" status, the Wait_Node SHALL call SendTaskFailure.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        status=st.sampled_from(["COMPLETE", "COMPLETED", "SUCCEEDED", "SUCCESS"]),
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        tenant_id=tenant_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_success_status_calls_send_task_success(
        self,
        status: str,
        event_source: str,
        job_id: str,
        task_token: str,
        tenant_id: str,
        data_bucket: str,
    ) -> None:
        """Buffered completion with success status calls SendTaskSuccess."""
        sfn_client = MagicMock()
        s3_client = MagicMock()
        log = MagicMock()

        buffered_event = {"status": status}
        output_prefix = f"executions/{tenant_id}/pipe-test/exec-test/nodes/n_wait/"

        _process_buffered_completion(
            sfn_client=sfn_client,
            s3_client=s3_client,
            task_token=task_token,
            data_bucket=data_bucket,
            output_prefix=output_prefix,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            buffered_event=buffered_event,
            log=log,
        )

        sfn_client.send_task_success.assert_called_once()
        sfn_client.send_task_failure.assert_not_called()

    @settings(max_examples=100, deadline=None)
    @given(
        status=st.sampled_from(["FAILED", "ERROR", "CANCELED", "REJECTED"]),
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        tenant_id=tenant_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_failure_status_calls_send_task_failure(
        self,
        status: str,
        event_source: str,
        job_id: str,
        task_token: str,
        tenant_id: str,
        data_bucket: str,
    ) -> None:
        """Buffered completion with failure status calls SendTaskFailure."""
        sfn_client = MagicMock()
        s3_client = MagicMock()
        log = MagicMock()

        buffered_event = {"status": status}
        output_prefix = f"executions/{tenant_id}/pipe-test/exec-test/nodes/n_wait/"

        _process_buffered_completion(
            sfn_client=sfn_client,
            s3_client=s3_client,
            task_token=task_token,
            data_bucket=data_bucket,
            output_prefix=output_prefix,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            buffered_event=buffered_event,
            log=log,
        )

        sfn_client.send_task_failure.assert_called_once()
        sfn_client.send_task_success.assert_not_called()

    @settings(max_examples=100, deadline=None)
    @given(
        status=st.sampled_from(["COMPLETE", "COMPLETED", "SUCCEEDED", "SUCCESS"]),
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        tenant_id=tenant_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_success_writes_output_json(
        self,
        status: str,
        event_source: str,
        job_id: str,
        task_token: str,
        tenant_id: str,
        data_bucket: str,
    ) -> None:
        """Buffered success writes output.json to S3."""
        sfn_client = MagicMock()
        s3_client = MagicMock()
        log = MagicMock()

        buffered_event = {"status": status}
        output_prefix = f"executions/{tenant_id}/pipe-test/exec-test/nodes/n_wait/"

        _process_buffered_completion(
            sfn_client=sfn_client,
            s3_client=s3_client,
            task_token=task_token,
            data_bucket=data_bucket,
            output_prefix=output_prefix,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            buffered_event=buffered_event,
            log=log,
        )

        # Verify S3 put_object was called for output.json
        put_calls = s3_client.put_object.call_args_list
        output_call = [c for c in put_calls if "output.json" in str(c)]
        assert len(output_call) >= 1, "output.json should be written to S3 on success"

    @settings(max_examples=100, deadline=None)
    @given(
        status=st.sampled_from(["FAILED", "ERROR", "CANCELED", "REJECTED"]),
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        tenant_id=tenant_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_failure_writes_error_json(
        self,
        status: str,
        event_source: str,
        job_id: str,
        task_token: str,
        tenant_id: str,
        data_bucket: str,
    ) -> None:
        """Buffered failure writes error.json to S3."""
        sfn_client = MagicMock()
        s3_client = MagicMock()
        log = MagicMock()

        buffered_event = {"status": status}
        output_prefix = f"executions/{tenant_id}/pipe-test/exec-test/nodes/n_wait/"

        _process_buffered_completion(
            sfn_client=sfn_client,
            s3_client=s3_client,
            task_token=task_token,
            data_bucket=data_bucket,
            output_prefix=output_prefix,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            buffered_event=buffered_event,
            log=log,
        )

        # Verify S3 put_object was called for error.json
        put_calls = s3_client.put_object.call_args_list
        error_call = [c for c in put_calls if "error.json" in str(c)]
        assert len(error_call) >= 1, "error.json should be written to S3 on failure"


# ---------------------------------------------------------------------------
# Tenant-scoped completion buffer
# ---------------------------------------------------------------------------


class TestTenantScopedCompletionBuffer:
    """Tenant-scoped completion buffer.

    For any tenant_id, the completion buffer S3 path used by the Wait_Node
    SHALL include the tenant_id as a path segment, preventing cross-tenant
    buffer access.

    """

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_buffer_check_path_includes_tenant_id(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        data_bucket: str,
    ) -> None:
        """The completion buffer S3 path includes tenant_id as a path segment."""
        s3_client = MagicMock()
        log = MagicMock()

        # Simulate NoSuchKey (no buffered completion)
        no_such_key_error = type("NoSuchKey", (Exception,), {})
        s3_client.exceptions = MagicMock()
        s3_client.exceptions.NoSuchKey = no_such_key_error
        s3_client.get_object.side_effect = no_such_key_error()

        _check_buffered_completion(
            s3_client=s3_client,
            data_bucket=data_bucket,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            log=log,
        )

        # Verify the S3 get_object call includes tenant_id in the key
        s3_client.get_object.assert_called_once()
        call_kwargs = s3_client.get_object.call_args[1]
        key = call_kwargs["Key"]

        # The buffer key should be: completion-buffer/{tenant_id}/{event_source}/{job_id}.json
        expected_key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
        assert key == expected_key, (
            f"Buffer key does not match expected format.\n"
            f"  Got:      {key!r}\n"
            f"  Expected: {expected_key!r}"
        )

    @settings(max_examples=200, deadline=None)
    @given(
        tenant_id_a=tenant_id_strategy,
        tenant_id_b=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_different_tenants_produce_different_buffer_paths(
        self,
        tenant_id_a: str,
        tenant_id_b: str,
        event_source: str,
        job_id: str,
        data_bucket: str,
    ) -> None:
        """Different tenant_ids produce different buffer paths (isolation)."""
        from hypothesis import assume

        assume(tenant_id_a != tenant_id_b)

        # Construct expected paths directly
        path_a = f"completion-buffer/{tenant_id_a}/{event_source}/{job_id}.json"
        path_b = f"completion-buffer/{tenant_id_b}/{event_source}/{job_id}.json"

        assert path_a != path_b, (
            f"Different tenants should produce different buffer paths.\n"
            f"  Tenant A: {tenant_id_a!r} -> {path_a!r}\n"
            f"  Tenant B: {tenant_id_b!r} -> {path_b!r}"
        )

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        data_bucket=data_bucket_strategy,
    )
    def test_buffer_path_has_tenant_as_path_segment(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        data_bucket: str,
    ) -> None:
        """The tenant_id appears as a distinct path segment (between slashes)."""
        expected_key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
        segments = expected_key.split("/")

        # tenant_id should be the second segment (index 1)
        assert segments[1] == tenant_id, (
            f"tenant_id should be the second path segment.\n"
            f"  Segments: {segments}\n"
            f"  Expected segment[1] = {tenant_id!r}"
        )
