"""Tests for models module — BaseRequest/BaseResponse, mixins, PaginatedResponse."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from shared_utilities.models import (
    AuditMixin,
    BaseRequest,
    BaseResponse,
    ErrorDetail,
    ErrorResponse,
    PaginatedRequest,
    PaginatedResponse,
    TenantMixin,
    TimestampMixin,
)


class TestBaseRequest:
    """Test BaseRequest model."""

    def test_forbids_extra_fields(self):
        class MyReq(BaseRequest):
            name: str

        with pytest.raises(ValidationError):
            MyReq(name="ok", extra_field="bad")

    def test_strips_whitespace(self):
        class MyReq(BaseRequest):
            name: str

        req = MyReq(name="  hello  ")
        assert req.name == "hello"

    def test_camel_case_alias(self):
        class MyReq(BaseRequest):
            user_name: str

        req = MyReq(**{"userName": "alice"})
        assert req.user_name == "alice"

    def test_populate_by_name(self):
        class MyReq(BaseRequest):
            user_name: str

        req = MyReq(user_name="alice")
        assert req.user_name == "alice"


class TestBaseResponse:
    """Test BaseResponse model."""

    def test_camel_case_serialization(self):
        class MyResp(BaseResponse):
            user_name: str

        resp = MyResp(user_name="alice")
        data = resp.model_dump(by_alias=True)
        assert "userName" in data

    def test_from_attributes(self):
        class MyResp(BaseResponse):
            name: str

        class Obj:
            name = "test"

        resp = MyResp.model_validate(Obj(), from_attributes=True)
        assert resp.name == "test"


class TestTimestampMixin:
    """Test TimestampMixin auto-timestamps."""

    def test_auto_creates_timestamps(self):
        class MyModel(TimestampMixin):
            pass

        m = MyModel()
        assert isinstance(m.created_at, datetime)
        assert isinstance(m.updated_at, datetime)
        assert m.created_at.tzinfo is not None


class TestAuditMixin:
    """Test AuditMixin optional fields."""

    def test_defaults_to_none(self):
        class MyModel(AuditMixin):
            pass

        m = MyModel()
        assert m.created_by is None
        assert m.updated_by is None

    def test_accepts_values(self):
        class MyModel(AuditMixin):
            pass

        m = MyModel(created_by="user-1", updated_by="user-2")
        assert m.created_by == "user-1"


class TestTenantMixin:
    """Test TenantMixin validation."""

    def test_valid_tenant_id(self):
        class MyModel(TenantMixin):
            pass

        m = MyModel(tenant_id="t-123")
        assert m.tenant_id == "t-123"

    def test_empty_tenant_id_raises(self):
        class MyModel(TenantMixin):
            pass

        with pytest.raises(ValidationError):
            MyModel(tenant_id="")

    def test_whitespace_tenant_id_raises(self):
        class MyModel(TenantMixin):
            pass

        with pytest.raises(ValidationError):
            MyModel(tenant_id="   ")

    def test_strips_whitespace(self):
        class MyModel(TenantMixin):
            pass

        m = MyModel(tenant_id="  t-1  ")
        assert m.tenant_id == "t-1"


class TestErrorDetail:
    """Test ErrorDetail model."""

    def test_required_fields(self):
        e = ErrorDetail(code="NOT_FOUND", message="Item not found")
        assert e.code == "NOT_FOUND"
        assert e.field is None

    def test_optional_fields(self):
        e = ErrorDetail(code="VALIDATION_ERROR", message="Bad", field="name", details={"x": 1})
        assert e.field == "name"
        assert e.details == {"x": 1}


class TestPaginatedRequest:
    """Test PaginatedRequest validation."""

    def test_defaults(self):
        req = PaginatedRequest()
        assert req.page_size == 20
        assert req.cursor is None
        assert req.offset is None

    def test_page_size_bounds(self):
        with pytest.raises(ValidationError):
            PaginatedRequest(page_size=0)
        with pytest.raises(ValidationError):
            PaginatedRequest(page_size=101)

    def test_cursor_and_offset_mutually_exclusive(self):
        with pytest.raises(ValidationError, match="Cannot use both"):
            PaginatedRequest(cursor="abc", offset=10)


class TestPaginatedResponse:
    """Test PaginatedResponse model."""

    def test_empty_response(self):
        resp = PaginatedResponse[str](items=[])
        assert resp.items == []
        assert resp.has_more is False

    def test_has_more_auto_set(self):
        resp = PaginatedResponse[str](items=["a"], next_cursor="abc")
        assert resp.has_more is True

    def test_generic_type(self):
        resp = PaginatedResponse[int](items=[1, 2, 3], next_cursor="x")
        assert len(resp.items) == 3


class TestPaginatedResponseEnvelope:
    """Test that paginated_response() produces the new nested envelope."""

    def test_pagination_nested_inside_data(self):
        """pagination lives inside data, not at the top level."""
        from shared_utilities.api_helpers import paginated_response

        resp = paginated_response(items=["a", "b"], next_cursor="cur", page_size=10)
        body = json.loads(resp.body)

        # pagination is nested inside data
        assert "pagination" in body["data"]
        assert body["data"]["items"] == ["a", "b"]
        assert body["data"]["pagination"]["nextCursor"] == "cur"
        assert body["data"]["pagination"]["hasMore"] is True
        assert body["data"]["pagination"]["pageSize"] == 10

        # no top-level pagination key
        assert "pagination" not in body

    def test_empty_paginated_response_nested(self):
        """Empty items still produce the nested structure."""
        from shared_utilities.api_helpers import paginated_response

        resp = paginated_response(items=[], page_size=20)
        body = json.loads(resp.body)

        assert body["data"]["items"] == []
        assert body["data"]["pagination"]["hasMore"] is False
        assert body["data"]["pagination"]["nextCursor"] is None
        assert "pagination" not in body


class TestErrorResponse:
    """Test ErrorResponse wrapper."""

    def test_serialization(self):
        resp = ErrorResponse(error=ErrorDetail(code="ERR", message="fail"))
        data = resp.model_dump(by_alias=True)
        assert data["error"]["code"] == "ERR"


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestModelProperties:
    """Property-based tests for models."""

    @settings(max_examples=100)
    @given(page_size=st.integers(min_value=1, max_value=100))
    def test_paginated_request_accepts_valid_sizes(self, page_size: int):
        """Any page_size in [1, 100] is accepted."""
        req = PaginatedRequest(page_size=page_size)
        assert req.page_size == page_size

    @settings(max_examples=100)
    @given(
        items=st.lists(st.text(min_size=1, max_size=10), max_size=20),
        has_cursor=st.booleans(),
    )
    def test_paginated_response_has_more_matches_cursor(self, items: list[str], has_cursor: bool):
        """has_more is True iff next_cursor is not None."""
        cursor = "abc" if has_cursor else None
        resp = PaginatedResponse[str](items=items, next_cursor=cursor)
        assert resp.has_more == has_cursor
