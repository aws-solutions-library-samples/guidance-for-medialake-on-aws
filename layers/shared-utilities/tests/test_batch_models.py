"""Tests for batch_models module — BatchRequest, BatchResultItem, BatchResponse."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from shared_utilities.batch_models import BatchRequest, BatchResponse, BatchResultItem


class TestBatchRequest:
    """Test BatchRequest validation."""

    def test_valid_request(self):
        req = BatchRequest(ids=["id-1", "id-2"])
        assert len(req.ids) == 2

    def test_empty_ids_raises(self):
        with pytest.raises(ValidationError):
            BatchRequest(ids=[])

    def test_max_100_ids(self):
        req = BatchRequest(ids=[f"id-{i}" for i in range(100)])
        assert len(req.ids) == 100

    def test_over_100_ids_raises(self):
        with pytest.raises(ValidationError):
            BatchRequest(ids=[f"id-{i}" for i in range(101)])


class TestBatchResultItem:
    """Test BatchResultItem model."""

    def test_success_item(self):
        item = BatchResultItem(id="id-1", status="success")
        assert item.error is None

    def test_error_item(self):
        item = BatchResultItem(id="id-2", status="error", error={"code": "NOT_FOUND"})
        assert item.error is not None


class TestBatchResponse:
    """Test BatchResponse model."""

    def test_empty_response(self):
        resp = BatchResponse(total=0, succeeded=0, failed=0)
        assert resp.results == []

    def test_with_results(self):
        results = [
            BatchResultItem(id="1", status="success"),
            BatchResultItem(id="2", status="error", error={"code": "ERR"}),
        ]
        resp = BatchResponse(total=2, succeeded=1, failed=1, results=results)
        assert len(resp.results) == 2

    def test_camel_case_serialization(self):
        resp = BatchResponse(total=1, succeeded=1, failed=0)
        data = resp.model_dump(by_alias=True)
        assert "total" in data or "Total" in data  # BaseResponse uses camelCase
