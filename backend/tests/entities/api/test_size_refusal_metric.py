"""``EntitySizeRefusals`` on the single-route path and the counter itself."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers the routes and the observer
import pytest
from domain import write_errors as we


@pytest.fixture()
def api_handler():
    return sys.modules["handler"]


def _call(api_handler, error: Exception):
    path = f"/entities/_test_refusal_{id(error)}"

    @api_handler.app.get(path)
    def _raise():
        raise error

    event = {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "headers": {"content-type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": None,
        "requestContext": {"requestId": "r", "stage": "t", "identity": {"sourceIp": "1.1.1.1"}},
        "body": None,
        "isBase64Encoded": False,
    }
    return api_handler.app.resolve(event, MagicMock())


def _names(fake):
    return [c.kwargs["name"] for c in fake.add_metric.call_args_list]


class TestSingleRoutes:
    def test_a_too_large_write_is_counted_and_still_answers_413(self, api_handler):
        fake = MagicMock()
        with patch.object(api_handler, "metrics", fake):
            response = _call(api_handler, we.EntityWriteError(we.ENTITY_TOO_LARGE, "e1"))
        assert response["statusCode"] == 413
        assert _names(fake) == ["EntitySizeRefusals"]

    def test_another_refusal_is_not_counted(self, api_handler):
        fake = MagicMock()
        with patch.object(api_handler, "metrics", fake):
            response = _call(api_handler, we.EntityWriteError(we.NOT_FOUND, "e1"))
        assert response["statusCode"] == 404
        assert _names(fake) == []

    def test_a_metrics_failure_does_not_change_the_response(self, api_handler):
        broken = MagicMock()
        broken.add_metric.side_effect = RuntimeError("emf down")
        with patch.object(api_handler, "metrics", broken):
            response = _call(api_handler, we.EntityWriteError(we.ENTITY_TOO_LARGE, "e1"))
        assert response["statusCode"] == 413


class TestCounter:
    def test_accepts_an_error_code(self, api_handler):
        fake = MagicMock()
        with patch.object(api_handler, "metrics", fake):
            api_handler.count_size_refusal("ENTITY_TOO_LARGE")
            api_handler.count_size_refusal("BATCH_TOO_LARGE")
        assert _names(fake) == ["EntitySizeRefusals"]
