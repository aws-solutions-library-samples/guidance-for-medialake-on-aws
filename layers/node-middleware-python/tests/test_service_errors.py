"""Service errors: each status maps to a contract class, and carries status and code."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.errors import (
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
    classify_error,
)
from medialake_node_core.service_errors import error_for_response


def _response(status: int, body=None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body if body is not None else {}
    return resp


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, NodePermanentError),
        (404, NodePermanentError),
        (409, NodePermanentError),
        (422, NodePermanentError),
        (401, NodeCredentialError),
        (403, NodeCredentialError),
        (429, NodeThrottledError),
        (408, NodeTransientError),
        (500, NodeTransientError),
        (503, NodeTransientError),
    ],
)
def test_a_status_classifies_as_the_runtime_expects(status, expected):
    error = error_for_response(_response(status), service="Asset Service", action="x")
    assert classify_error(error) == (expected, True)
    assert error.status_code == status


def test_the_code_message_and_details_come_from_the_error_body():
    body = {
        "error": {
            "code": "REPRESENTATION_NOT_REMOVABLE",
            "message": "source file",
            "details": {"reason": "source_original"},
        }
    }
    error = error_for_response(_response(409, body), service="Asset Service", action="remove")
    assert error.code == "REPRESENTATION_NOT_REMOVABLE"
    assert error.details == {"reason": "source_original"}
    assert "source file" in str(error)
    assert "HTTP 409" in str(error)


def test_an_unreadable_body_still_gives_the_status():
    resp = MagicMock()
    resp.status_code = 502
    resp.json.side_effect = ValueError("not json")
    error = error_for_response(resp, service="Asset Service", action="x")
    assert (error.status_code, error.code, error.details) == (502, "HTTP_502", {})
