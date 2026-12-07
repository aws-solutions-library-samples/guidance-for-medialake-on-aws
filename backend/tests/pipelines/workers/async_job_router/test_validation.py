"""Unit tests for correlation validation in the AsyncJobCompletionRouter."""

import time

from pipelines.workers.async_job_router.validation import (
    ValidationResult,
    validate_callback_correlation,
)


class TestValidateCallbackCorrelation:
    """Tests for validate_callback_correlation()."""

    def _make_pending_job(
        self,
        tenant_id: str = "t-abc123",
        status: str = "pending",
        timeout_at: int | None = None,
    ) -> dict:
        """Create a minimal pending_job record for testing."""
        if timeout_at is None:
            timeout_at = int(time.time()) + 3600  # 1 hour from now
        return {
            "PK": f"TENANT#{tenant_id}",
            "SK": "JOB#aws.mediaconvert#job-123",
            "tenant_id": tenant_id,
            "status": status,
            "timeout_at": timeout_at,
            "task_token": "token-abc",
            "event_source": "aws.mediaconvert",
            "job_id": "job-123",
        }

    def test_valid_correlation_with_matching_tenant(self):
        """All checks pass when tenant matches, status is pending, and not expired."""
        pending_job = self._make_pending_job(tenant_id="t-abc123")
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is True
        assert result.reason == ""

    def test_valid_correlation_with_none_tenant(self):
        """Passes when event_tenant_id is None (tenant can't be extracted from event)."""
        pending_job = self._make_pending_job()
        result = validate_callback_correlation(
            event_tenant_id=None,
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is True
        assert result.reason == ""

    def test_invalid_tenant_mismatch(self):
        """Fails when event tenant_id doesn't match pending_job tenant_id."""
        pending_job = self._make_pending_job(tenant_id="t-abc123")
        result = validate_callback_correlation(
            event_tenant_id="t-different",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "tenant_id mismatch"

    def test_invalid_status_completed(self):
        """Fails when pending_job status is 'completed' (already processed)."""
        pending_job = self._make_pending_job(status="completed")
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "job already processed (status: completed)"

    def test_invalid_status_failed(self):
        """Fails when pending_job status is 'failed'."""
        pending_job = self._make_pending_job(status="failed")
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "job already processed (status: failed)"

    def test_invalid_status_timed_out(self):
        """Fails when pending_job status is 'timed_out'."""
        pending_job = self._make_pending_job(status="timed_out")
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "job already processed (status: timed_out)"

    def test_invalid_job_expired(self):
        """Fails when timeout_at is in the past."""
        past_time = int(time.time()) - 3600  # 1 hour ago
        pending_job = self._make_pending_job(timeout_at=past_time)
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "job already expired"

    def test_invalid_job_expired_at_exact_time(self):
        """Fails when timeout_at equals current_time (boundary: expired)."""
        now = int(time.time())
        pending_job = self._make_pending_job(timeout_at=now)
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=now,
        )
        assert result.is_valid is False
        assert result.reason == "job already expired"

    def test_valid_job_not_expired_by_one_second(self):
        """Passes when timeout_at is one second after current_time (boundary: valid)."""
        now = int(time.time())
        pending_job = self._make_pending_job(timeout_at=now + 1)
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=now,
        )
        assert result.is_valid is True

    def test_tenant_check_takes_priority_over_status(self):
        """Tenant mismatch is reported even if status is also invalid."""
        pending_job = self._make_pending_job(tenant_id="t-abc123", status="completed")
        result = validate_callback_correlation(
            event_tenant_id="t-different",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "tenant_id mismatch"

    def test_status_check_takes_priority_over_expiry(self):
        """Status check is reported even if job is also expired."""
        past_time = int(time.time()) - 3600
        pending_job = self._make_pending_job(status="completed", timeout_at=past_time)
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
            current_time=int(time.time()),
        )
        assert result.is_valid is False
        assert result.reason == "job already processed (status: completed)"

    def test_defaults_current_time_when_not_provided(self):
        """Uses time.time() when current_time is not provided."""
        future_timeout = int(time.time()) + 7200
        pending_job = self._make_pending_job(timeout_at=future_timeout)
        result = validate_callback_correlation(
            event_tenant_id="t-abc123",
            pending_job=pending_job,
        )
        assert result.is_valid is True

    def test_validation_result_dataclass(self):
        """ValidationResult dataclass works correctly."""
        valid = ValidationResult(is_valid=True)
        assert valid.is_valid is True
        assert valid.reason == ""

        invalid = ValidationResult(is_valid=False, reason="some reason")
        assert invalid.is_valid is False
        assert invalid.reason == "some reason"
