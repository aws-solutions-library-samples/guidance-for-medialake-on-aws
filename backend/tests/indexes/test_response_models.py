"""Tests for Indexes service response model remediation.

Validates that:
- SearchIndex.model_validate performs whitelist extraction (via InternalModel.extra="ignore")
- SearchIndexResponse.from_domain produces camelCase output
- SearchIndexResponse ignores extra fields (PK/SK)
- SearchIndexSummary has fewer fields than full response
- Domain model whitelist extraction ignores extra keys

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/indexes
# ---------------------------------------------------------------------------
_indexes_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "indexes")
if _indexes_src not in sys.path:
    sys.path.insert(0, _indexes_src)

# Import response models — need shared_utilities on path
from api.models import SearchIndexResponse, SearchIndexSummary  # noqa: E402
from domain.models import SearchIndex  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# Snake_case storage-only keys stripped before hydration.
_INDEX_EXTRA_KEYS = frozenset({"tenant_id", "entity_type", "ttl"})

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _raw_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB item with snake_case business attributes."""
    base = {
        "PK": "TENANT#t-123#SYSTEM_SETTINGS",
        "SK": "SEARCH_INDEX#sidx-abc",
        "GSI1PK": "TENANT#t-123#INDEX_TYPE#keyword",
        "GSI1SK": "STATUS#active#sidx-abc",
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
    base.update(overrides)
    return base


def _make_domain_model(**overrides) -> SearchIndex:
    """Create a SearchIndex domain model with sensible defaults."""
    defaults = {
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
    defaults.update(overrides)
    return SearchIndex(**defaults)


# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------


class TestSearchIndexFromDynamoItem:
    """Test SearchIndex hydration from DynamoDB items via model_validate."""

    def test_extracts_business_fields(self):
        """model_validate picks only declared business fields."""
        cleaned = strip_dynamo_keys(_raw_dynamo_item(), extra_keys=_INDEX_EXTRA_KEYS)
        model = SearchIndex.model_validate(cleaned)

        assert model.id == "sidx-abc"
        assert model.name == "My Index"
        assert model.description == "A test index"
        assert model.index_type == "keyword"
        assert model.storage_backend == "opensearch"
        assert model.status == "active"
        assert model.version == 3
        assert model.created_by == "user-1"
        assert model.updated_by == "user-2"

    def test_ignores_dynamo_internal_keys(self):
        """model_validate does not set any DynamoDB internal key as an attribute."""
        # Pass raw item WITHOUT stripping — extra="ignore" on InternalModel handles it
        raw = _raw_dynamo_item()
        model = SearchIndex.model_validate(raw)

        # The model should not have PK, SK, GSI, entity_type as attributes
        assert not hasattr(model, "PK")
        assert not hasattr(model, "SK")
        assert not hasattr(model, "GSI1PK")
        assert not hasattr(model, "entity_type")

    def test_defaults_for_missing_fields(self):
        """Missing optional fields use defaults."""
        model = SearchIndex.model_validate({"id": "x", "name": "Minimal"})

        assert model.description == ""
        assert model.index_type == "keyword"
        assert model.status == "pending"
        assert model.is_system is False
        assert model.version == 1
        assert model.keyword_config is None


class TestSearchIndexResponse:
    """Test SearchIndexResponse.from_domain and serialization."""

    def test_from_domain_produces_camel_case(self):
        """from_domain + model_dump produces camelCase keys."""
        model = _make_domain_model()
        response = SearchIndexResponse.from_domain(model)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "indexType" in dumped
        assert "storageBackend" in dumped
        assert "isSystem" in dumped
        assert "createdAt" in dumped
        assert "updatedBy" in dumped
        # snake_case keys should NOT appear
        assert "index_type" not in dumped
        assert "storage_backend" not in dumped
        assert "created_at" not in dumped

    def test_ignores_extra_fields(self):
        """BaseResponse extra=ignore drops PK/SK if somehow present."""
        # Construct directly with extra fields — they should be silently dropped
        data = {
            "id": "sidx-1",
            "name": "Test",
            "index_type": "keyword",
            "storage_backend": "opensearch",
            "provisioning_mode": "admin",
            "status": "active",
            "is_system": False,
            "is_default": False,
            "version": 1,
            "created_at": "2024-01-01T00:00:00Z",
            "created_by": "user-1",
            "updated_at": "2024-01-01T00:00:00Z",
            "PK": "should-be-dropped",
            "SK": "should-be-dropped",
            "entity_type": "should-be-dropped",
        }
        response = SearchIndexResponse(**data)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entity_type" not in dumped
        assert "entityType" not in dumped

    def test_contains_all_business_fields(self):
        """Full response contains all expected business fields."""
        model = _make_domain_model()
        response = SearchIndexResponse.from_domain(model)
        dumped = response.model_dump(mode="json", by_alias=True)

        expected_keys = {
            "id",
            "name",
            "description",
            "indexType",
            "storageBackend",
            "provisioningMode",
            "status",
            "isSystem",
            "isDefault",
            "version",
            "createdAt",
            "createdBy",
            "updatedAt",
            "updatedBy",
            "keywordConfig",
            "vectorConfig",
        }
        assert expected_keys.issubset(set(dumped.keys()))


class TestSearchIndexSummary:
    """Test SearchIndexSummary has fewer fields than full response."""

    def test_summary_has_fewer_fields(self):
        """Summary response has fewer fields than full response."""
        model = _make_domain_model()
        full = SearchIndexResponse.from_domain(model).model_dump(mode="json", by_alias=True)
        summary = SearchIndexSummary.from_domain(model).model_dump(mode="json", by_alias=True)

        assert len(summary) < len(full)

    def test_summary_contains_core_fields(self):
        """Summary contains id, name, indexType, status, version, createdAt."""
        model = _make_domain_model()
        summary = SearchIndexSummary.from_domain(model).model_dump(mode="json", by_alias=True)

        assert summary["id"] == "sidx-abc"
        assert summary["name"] == "My Index"
        assert summary["indexType"] == "keyword"
        assert summary["status"] == "active"
        assert summary["version"] == 3
        assert summary["createdAt"] == "2024-01-01T00:00:00Z"

    def test_summary_excludes_the_config_bodies_not_the_list_scalars(self):
        """ "Compact" means it drops the CONFIG, not every field a list has to render.

        ``description``, ``storageBackend``, ``isSystem`` and ``updatedAt`` are now present,
        and each is asserted individually rather than as a group: they were added for four
        separate reasons (identifying the row at all, a filter on this endpoint, whether
        delete is offered, and "did my change land"), so losing one should name which one.

        ``keywordConfig`` and ``vectorConfig`` stay out. Those are the large fields — a
        mapping body per row, on a page that renders none of it.
        """
        model = _make_domain_model()
        summary = SearchIndexSummary.from_domain(model).model_dump(mode="json", by_alias=True)

        assert summary["description"] == "A test index", "identifies the row"
        assert summary["storageBackend"] == "opensearch", "filterable on this endpoint"
        assert summary["isSystem"] is False, "decides whether delete is offered"
        assert summary["updatedAt"] == "2024-06-01T00:00:00Z", "'did my change land'"

        assert "keywordConfig" not in summary
        assert "vectorConfig" not in summary


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------

# Strategy: generate arbitrary extra keys that are NOT domain model fields
_domain_field_names = {
    "id",
    "name",
    "description",
    "index_type",
    "storage_backend",
    "provisioning_mode",
    "status",
    "is_system",
    "is_default",
    "keyword_config",
    "vector_config",
    "version",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
    "physical_index_name",
    "schema_version",
}

_extra_key_st = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_"),
).filter(
    lambda k: k not in _domain_field_names and k not in _DYNAMO_INTERNAL_KEYS and k[0].isalpha()
)

_value_st = st.one_of(st.text(max_size=20), st.integers(-100, 100), st.booleans())


class TestSearchIndexWhitelistProperty:
    """Domain model whitelist extraction ignores extra keys."""

    # `deadline=None` because this property is about whitelist behaviour, not speed.
    # Hypothesis' default 200ms-per-example deadline is tuned for interactive use; the
    # indexes suite runs single-process under `-n auto`, so per-example latency tracks
    # worker contention rather than anything this test controls. It flaked exactly that
    # way (1 run in 5) once the suite grew past ~600 tests.
    @settings(max_examples=100, deadline=None)
    @given(
        extra_entries=st.dictionaries(_extra_key_st, _value_st, min_size=1, max_size=10),
    )
    def test_property_7_whitelist_ignores_extra_keys(self, extra_entries):
        """Domain model whitelist extraction ignores extra keys.

        For any dict containing keys beyond the domain model's declared fields,
        ``SearchIndex.model_validate()`` produces a model with no attribute
        corresponding to the extra keys.

        """
        # Build an item with required fields + arbitrary extra keys
        item = {
            "id": "sidx-test",
            "name": "Test Index",
            "status": "active",
            "index_type": "keyword",
            "storage_backend": "opensearch",
            "version": 1,
            "created_at": "2024-01-01T00:00:00Z",
            "created_by": "user-1",
            "updated_at": "2024-01-01T00:00:00Z",
            **extra_entries,
        }

        model = SearchIndex.model_validate(item)

        # Verify no extra key leaked onto the model
        model_attrs = set(model.model_dump().keys())
        for extra_key in extra_entries:
            # The extra key should not appear as an attribute
            assert extra_key not in model_attrs
