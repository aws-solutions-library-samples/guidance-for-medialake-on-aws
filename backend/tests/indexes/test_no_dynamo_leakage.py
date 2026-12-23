"""Integration tests for Indexes service — DynamoDB key leakage prevention.

Tests the full strip_dynamo_keys → model_validate → response model chain
to verify no internal keys appear in the final serialized output.

"""

from __future__ import annotations

import sys
from pathlib import Path

_indexes_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "indexes")
if _indexes_src not in sys.path:
    sys.path.insert(0, _indexes_src)

from api.models import SearchIndexResponse, SearchIndexSummary  # noqa: E402
from domain.models import SearchIndex  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# Snake_case storage-only keys stripped before hydration. The full set of
# "must not leak" keys used in response assertions is the union of the
# structural DynamoDB keys and these extras.
_INDEX_EXTRA_KEYS = frozenset({"tenant_id", "entity_type", "ttl"})
_ALL_INTERNAL_KEYS = _DYNAMO_INTERNAL_KEYS | _INDEX_EXTRA_KEYS


def _raw_dynamo_item() -> dict:
    """Raw DynamoDB item with ALL internal keys present, snake_case business attrs."""
    return {
        "PK": "TENANT#t-123#SYSTEM_SETTINGS",
        "SK": "SEARCH_INDEX#sidx-abc",
        "GSI1PK": "TENANT#t-123#INDEX_TYPE#keyword",
        "GSI1SK": "STATUS#active#sidx-abc",
        "GSI2PK": "TENANT#t-123#STORAGE#opensearch",
        "GSI2SK": "CREATED#2024-01-01",
        "GSI3PK": "TENANT#t-123#PROVISIONING#admin",
        "GSI3SK": "NAME#my-index",
        "GSI4PK": "TENANT#t-123#DEFAULT",
        "GSI4SK": "INDEX#sidx-abc",
        "GSI5PK": "TENANT#t-123#SYSTEM",
        "GSI5SK": "INDEX#sidx-abc",
        "entity_type": "SEARCH_INDEX",
        "tenant_id": "t-123",
        "ttl": 9999999,
        "id": "sidx-abc",
        "name": "My Index",
        "description": "A test index",
        "index_type": "keyword",
        "storage_backend": "opensearch",
        "provisioning_mode": "admin",
        "status": "active",
        "is_system": False,
        "is_default": False,
        "version": 3,
        "created_at": "2024-01-01T00:00:00Z",
        "created_by": "user-1",
        "updated_at": "2024-06-01T00:00:00Z",
        "updated_by": "user-2",
    }


class TestIndexesNoDynamoLeakage:
    """Full chain integration test: raw DynamoDB → strip → domain → response."""

    def test_get_index_chain_no_leakage(self):
        """GET /indexes/search-indexes/{id} chain produces no internal keys."""
        raw = _raw_dynamo_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_INDEX_EXTRA_KEYS)
        domain = SearchIndex.model_validate(cleaned)
        response = SearchIndexResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into response"

        assert output["id"] == "sidx-abc"
        assert output["name"] == "My Index"
        assert output["indexType"] == "keyword"

    def test_list_indexes_chain_no_leakage(self):
        """GET /indexes/search-indexes chain produces no internal keys in summaries."""
        raw = _raw_dynamo_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_INDEX_EXTRA_KEYS)
        domain = SearchIndex.model_validate(cleaned)
        response = SearchIndexSummary.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into summary"

        assert output["id"] == "sidx-abc"
        assert output["name"] == "My Index"

    def test_update_index_all_new_chain_no_leakage(self):
        """UPDATE chain (ALL_NEW attributes) produces no internal keys."""
        # Simulate ALL_NEW response — includes all attributes including PK/SK/GSI
        all_new = _raw_dynamo_item()
        all_new["version"] = 4
        all_new["updated_at"] = "2024-07-01T00:00:00Z"

        cleaned = strip_dynamo_keys(all_new, extra_keys=_INDEX_EXTRA_KEYS)
        domain = SearchIndex.model_validate(cleaned)
        response = SearchIndexResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked in update response"

        assert output["version"] == 4

    def test_domain_model_ignores_dynamo_internal_keys(self):
        """model_validate does not set any DynamoDB internal key as an attribute."""
        # Raw item WITHOUT stripping: extra="ignore" on InternalModel handles it.
        model = SearchIndex.model_validate(_raw_dynamo_item())

        assert not hasattr(model, "PK")
        assert not hasattr(model, "SK")
        assert not hasattr(model, "GSI1PK")
        assert not hasattr(model, "entity_type")

    def test_response_model_drops_internal_keys_passed_directly(self):
        """BaseResponse extra=ignore drops PK/SK if somehow present."""
        response = SearchIndexResponse(
            id="sidx-1",
            name="Test",
            index_type="keyword",
            storage_backend="opensearch",
            provisioning_mode="admin",
            status="active",
            is_system=False,
            is_default=False,
            version=1,
            created_at="2024-01-01T00:00:00Z",
            created_by="user-1",
            updated_at="2024-01-01T00:00:00Z",
            PK="should-be-dropped",
            SK="should-be-dropped",
            entity_type="should-be-dropped",
        )
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entity_type" not in dumped
        assert "entityType" not in dumped
