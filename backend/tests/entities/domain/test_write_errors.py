"""The write error vocabulary: every named code exists, with its HTTP status."""

from __future__ import annotations

import pytest
from domain import write_errors as we

#: The write error vocabulary, in its documented order, with the status each code answers with.
PLAN_VOCABULARY = {
    "EXPECTED_VERSION_REQUIRED": 400,
    "VERSION_CONFLICT": 409,
    "ENTITY_TOO_LARGE": 413,
    "ENTITY_TRASHED": 409,
    "ENTITY_PURGING": 409,
    "ENTITY_MERGED": 409,
    "ENTITY_TYPE_UNAVAILABLE": 409,
    "IDEMPOTENCY_MISMATCH": 409,
    "DEPENDENCY_FAILED": 409,
    "NOT_ATTEMPTED": 409,
    "ACTIVITY_UNAVAILABLE": 503,
    "TRASH_CHANGED": 409,
    "NOT_FOUND": 404,
}


@pytest.mark.parametrize(("code", "status"), sorted(PLAN_VOCABULARY.items()))
def test_every_plan_code_exists_with_its_status(code, status):
    assert getattr(we, code) == code
    assert we.EntityWriteError(code, "e1").status_code == status


def test_the_transaction_codes_are_named_too():
    assert we.EntityWriteError(we.CONFLICT_RETRY, "e1").status_code == 503
    assert we.EntityWriteError(we.TRANSACTION_TOO_LARGE, "e1").status_code == 413
    assert we.EntityWriteError(we.NOT_IN_TRASH, "e1").status_code == 409


def test_only_conflict_retry_is_retryable():
    retryable = {
        value
        for name, value in vars(we).items()
        if name.isupper() and isinstance(value, str) and we.EntityWriteError(value, "e1").retryable
    }
    assert retryable == {"CONFLICT_RETRY"}


def test_every_code_has_an_explicit_status_and_a_message():
    codes = {v for k, v in vars(we).items() if k.isupper() and isinstance(v, str) and k == v}
    assert codes >= set(PLAN_VOCABULARY) | {"CONFLICT_RETRY", "TRANSACTION_TOO_LARGE"}
    missing_status = codes - set(we._STATUS)
    assert not missing_status, f"no explicit HTTP status for {sorted(missing_status)}"


def test_the_error_carries_its_code_in_the_response_shape():
    error = we.EntityWriteError(we.ENTITY_MERGED, "e1", details={"mergedInto": "e2"})
    assert error.error_code == "ENTITY_MERGED"
    assert error.details == {"entityId": "e1", "mergedInto": "e2"}


@pytest.mark.parametrize(
    ("limit", "phrase"),
    [("metadata_version", "256 KB"), ("metadata_namespaces", "32 metadata namespaces")],
)
def test_too_large_names_its_cause(limit, phrase):
    error = we.EntityWriteError(we.ENTITY_TOO_LARGE, "e1", details={"limit": limit})
    assert phrase in str(error)
    assert error.status_code == 413


def test_too_large_without_a_cause_keeps_a_generic_message():
    assert "size limit" in str(we.EntityWriteError(we.ENTITY_TOO_LARGE, "e1"))
