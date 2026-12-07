"""Property-based tests for Response Envelope Shape Invariant.

Response Envelope Shape Invariant — for any valid data input
(Pydantic model, dict, or list), calling ``json_response()`` SHALL produce a
response body containing a ``data`` key that is always a JSON object (never a
list) and SHALL NOT contain a ``success`` key. When the input is a list,
``data`` SHALL be ``{"items": <original_list>}``. For any error code and message,
calling ``error_response()`` SHALL produce a response body containing an ``error``
key with ``code`` and ``message`` fields, and SHALL NOT contain a ``success`` key
or a ``data`` key. For any list of items, calling ``paginated_response()`` SHALL
produce a response body where ``data`` contains ``items`` and ``pagination`` keys,
with no top-level ``pagination`` key, and SHALL NOT contain a ``success`` key.

"""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel

from shared_utilities.api_helpers import (
    error_response,
    json_response,
    paginated_response,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Strategy for simple Pydantic models with arbitrary field values
simple_text = st.text(min_size=0, max_size=50, alphabet=st.characters(categories=("L", "N", "Z")))

simple_int = st.integers(min_value=-1000, max_value=1000)
simple_float = st.floats(allow_nan=False, allow_infinity=False, min_value=-1e6, max_value=1e6)

# JSON-safe primitive values
json_primitives = st.one_of(simple_text, simple_int, simple_float, st.booleans(), st.none())

# Arbitrary dicts (flat, JSON-safe)
json_dicts = st.dictionaries(
    keys=st.text(min_size=1, max_size=20, alphabet=st.characters(categories=("L",))),
    values=json_primitives,
    min_size=0,
    max_size=10,
)

# Arbitrary lists (JSON-safe)
json_lists = st.lists(json_primitives, min_size=0, max_size=20)

# Error codes: realistic uppercase error code strings
error_codes = st.from_regex(r"[A-Z][A-Z_]{2,30}", fullmatch=True)

# Error messages: non-empty text
error_messages = st.text(
    min_size=1, max_size=200, alphabet=st.characters(categories=("L", "N", "Z", "P"))
)

# HTTP error status codes
error_status_codes = st.integers(min_value=400, max_value=599)

# Page sizes
page_sizes = st.integers(min_value=1, max_value=100)


# ---------------------------------------------------------------------------
# Dynamic Pydantic model strategy
# ---------------------------------------------------------------------------


class SampleModel(BaseModel):
    """A simple Pydantic model for testing json_response with model inputs."""

    name: str = ""
    value: int = 0
    active: bool = True


sample_models = st.builds(
    SampleModel,
    name=simple_text,
    value=simple_int,
    active=st.booleans(),
)

# Combined data strategy: Pydantic model, dict, or list
data_strategy = st.one_of(sample_models, json_dicts, json_lists)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestResponseEnvelopeShapeInvariant:
    """Response Envelope Shape Invariant."""

    @settings(max_examples=50, deadline=None)
    @given(data=data_strategy)
    def test_json_response_has_data_key_no_success_key(self, data):
        """

        json_response() output always contains ``data`` key and never
        contains ``success`` key. When input is a list, ``data`` is a
        dict with an ``items`` key containing the original list.
        """
        resp = json_response(data)
        body = json.loads(resp.body)

        assert "data" in body, "json_response must contain 'data' key"
        assert "success" not in body, "json_response must NOT contain 'success' key"

        # When input is a list, data must be wrapped as {"items": <list>}
        if isinstance(data, list):
            assert isinstance(body["data"], dict), "data must be a dict when input is a list"
            assert "items" in body["data"], "data must contain 'items' key for list input"
            assert body["data"]["items"] == data, "data['items'] must equal the original list"

    @settings(max_examples=50, deadline=None)
    @given(
        status_code=error_status_codes,
        code=error_codes,
        message=error_messages,
    )
    def test_error_response_has_error_key_no_success_or_data(self, status_code, code, message):
        """

        error_response() output always contains ``error`` key and never
        contains ``success`` or ``data`` keys.
        """
        resp = error_response(status_code, code, message)
        body = json.loads(resp.body)

        assert "error" in body, "error_response must contain 'error' key"
        assert "success" not in body, "error_response must NOT contain 'success' key"
        assert "data" not in body, "error_response must NOT contain 'data' key"

    @settings(max_examples=50, deadline=None)
    @given(
        items=st.lists(json_dicts, min_size=0, max_size=10),
        next_cursor=st.one_of(st.none(), simple_text),
        page_size=page_sizes,
    )
    def test_paginated_response_has_nested_items_and_pagination(
        self, items, next_cursor, page_size
    ):
        """

        paginated_response() output always contains ``data`` with nested
        ``items`` and ``pagination`` keys. There is NO top-level ``pagination``
        key, and no ``success`` key.
        """
        resp = paginated_response(
            items=items,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)

        assert "data" in body, "paginated_response must contain 'data' key"
        assert isinstance(body["data"], dict), "data must be a dict"
        assert "items" in body["data"], "data must contain 'items' key"
        assert "pagination" in body["data"], "data must contain 'pagination' key"
        assert "pagination" not in body, (
            "paginated_response must NOT have top-level 'pagination' key"
        )
        assert "success" not in body, "paginated_response must NOT contain 'success' key"

    @settings(max_examples=50, deadline=None)
    @given(
        status_code=error_status_codes,
        code=error_codes,
        message=error_messages,
    )
    def test_error_response_error_object_has_code_and_message(self, status_code, code, message):
        """

        error_response() ``error`` object always contains ``code`` and
        ``message`` fields.
        """
        resp = error_response(status_code, code, message)
        body = json.loads(resp.body)

        error_obj = body["error"]
        assert "code" in error_obj, "error object must contain 'code' field"
        assert "message" in error_obj, "error object must contain 'message' field"
        assert error_obj["code"] == code
        assert error_obj["message"] == message

    @settings(max_examples=50, deadline=None)
    @given(data=data_strategy)
    def test_json_response_data_is_always_dict_never_list(self, data):
        """

        For all valid input types (list, dict, BaseModel), ``body["data"]``
        is always a JSON object (dict), never a list.
        """
        resp = json_response(data)
        body = json.loads(resp.body)

        assert isinstance(body["data"], dict), (
            f"body['data'] must be a dict, got {type(body['data']).__name__}"
        )
        assert not isinstance(body["data"], list), "body['data'] must never be a list"
