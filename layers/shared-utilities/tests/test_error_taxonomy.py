"""Tests for the platform-wide retryable/terminal error taxonomy.

Moved here with the module itself when the failed-message inbox stopped being a
connectors-only concern. The behaviour these tests pin is unchanged; only the
import path moved.
"""

from __future__ import annotations

import pytest
from shared_utilities.error_taxonomy import (
    TAXONOMY_VERSION,
    FailureClass,
    Retryability,
    Severity,
    classify,
    failure_class,
    is_retryable,
    severity,
)


class TestRetryability:
    @pytest.mark.parametrize(
        "code",
        [
            "THROTTLED",
            "TOO_MANY_REQUESTS",
            "QUOTA_EXCEEDED",
            "TIMEOUT",
            "ASSET_SERVICE_ERROR",
            "INTERNAL_ERROR",
            "ASSET_SERVICE_UNAVAILABLE",
        ],
    )
    def test_transient_errors_are_retryable(self, code):
        assert is_retryable(code) is True
        assert classify(code).retryability is Retryability.RETRYABLE

    @pytest.mark.parametrize(
        "code",
        [
            "ACCESS_DENIED",
            "BUCKET_ACCESS_DENIED",
            "INVALID_CONFIGURATION",
            "VALIDATION_ERROR",
            "UNRESOLVABLE_CLASSIFICATION",
        ],
    )
    def test_permanent_errors_are_terminal(self, code):
        assert is_retryable(code) is False
        assert classify(code).retryability is Retryability.TERMINAL


class TestUnknownCode:
    def test_unknown_code_is_retryable_never_dropped(self):
        # An unknown code retries (through DLQ/redrive → Human Review on exhaustion),
        # never a first-strike escalation and never dropped.
        c = classify("SOMETHING_NEW")
        assert c.retryability is Retryability.RETRYABLE
        assert c.failure_class is FailureClass.PROCESSING

    @pytest.mark.parametrize("code", [None, "", "   "])
    def test_empty_code_defaults_safely(self, code):
        c = classify(code)
        assert c.retryability is Retryability.RETRYABLE
        assert c.code == "UNKNOWN"


class TestFailureClass:
    def test_classification_failures_are_classification_class(self):
        assert failure_class("UNRESOLVABLE_CLASSIFICATION") == "classification"
        assert failure_class("CLASSIFICATION_FAILED") == "classification"

    def test_access_denied_is_delivery_class(self):
        assert failure_class("BUCKET_ACCESS_DENIED") == "delivery"

    def test_asset_service_error_is_processing_class(self):
        assert failure_class("ASSET_SERVICE_ERROR") == "processing"


class TestSeverityAndVersion:
    def test_severity_strings(self):
        assert severity("BUCKET_ACCESS_DENIED") == Severity.CRITICAL.value
        assert severity("ASSET_SERVICE_ERROR") == Severity.HIGH.value
        assert severity("VALIDATION_ERROR") == Severity.MEDIUM.value

    def test_case_insensitive_normalization(self):
        assert classify("access_denied").retryability is Retryability.TERMINAL

    def test_taxonomy_version_stamped(self):
        assert classify("TIMEOUT").taxonomy_version == TAXONOMY_VERSION
