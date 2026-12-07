"""Architecture test: response envelope never emits 'success' key.

json_response(), paginated_response(), error_response() SHALL NOT
include a 'success' key in the response body.
"""

import json
from unittest.mock import MagicMock, patch

from shared_utilities.api_helpers import error_response, json_response, paginated_response


def _parse_body(response) -> dict:
    """Parse the JSON body from a Response object."""
    return json.loads(response.body)


def _mock_request_context():
    """Create a mock RequestContext for _build_meta."""
    ctx = MagicMock()
    ctx.request_id = "req-1"
    ctx.correlation_id = "corr-1"
    return ctx


def test_no_success_in_response_envelope():
    """Verify json_response, paginated_response, error_response never emit 'success'."""
    with patch(
        "shared_utilities.request_context.get_request_context",
        return_value=_mock_request_context(),
    ):
        # json_response with dict
        body = _parse_body(json_response(data={"id": "a-1", "name": "test"}))
        assert "success" not in body, f"json_response(dict) contains 'success': {body}"
        assert "data" in body

        # json_response with list
        body = _parse_body(json_response(data=[1, 2, 3]))
        assert "success" not in body, f"json_response(list) contains 'success': {body}"

        # paginated_response
        body = _parse_body(
            paginated_response(
                items=[{"id": "x"}],
                next_cursor="abc",
                has_more=True,
                page_size=20,
            )
        )
        assert "success" not in body, f"paginated_response contains 'success': {body}"
        assert "data" in body
        assert "pagination" not in body, "pagination must be nested inside data, not top-level"
        assert "pagination" in body["data"], "pagination must be inside data"

        # error_response
        body = _parse_body(
            error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Resource not found",
            )
        )
        assert "success" not in body, f"error_response contains 'success': {body}"
        assert "data" not in body, f"error_response contains 'data': {body}"
        assert "error" in body


def test_paginated_response_serializes_pydantic_items():
    """Pydantic items must serialize via their alias generator, not str().

    Regression: paginated_response passed BaseModel items straight to
    json.dumps, whose str() fallback leaked model reprs like
    "assetId='a-1' name='X' ..." into data.items (bit /me/recent-assets;
    /me/favorites had the same latent bug).
    """
    from datetime import UTC, datetime

    from shared_utilities.models import BaseResponse

    class _Item(BaseResponse):
        assetId: str
        viewedAt: datetime

    with patch(
        "shared_utilities.request_context.get_request_context",
        return_value=_mock_request_context(),
    ):
        response = paginated_response(
            items=[_Item(assetId="a-1", viewedAt=datetime(2026, 1, 2, tzinfo=UTC))],
            next_cursor=None,
            has_more=False,
            page_size=20,
        )

    items = _parse_body(response)["data"]["items"]
    assert items == [{"assetId": "a-1", "viewedAt": "2026-01-02T00:00:00Z"}]
