"""Defense-in-depth property tests.

Validates that each layer of the three-layer defense independently prevents
DynamoDB internal key leakage, even when upstream layers are skipped.

Layer 2 (from_dynamo_item) independently prevents leakage
Layer 3 (BaseResponse extra=ignore) independently prevents leakage

"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS
from shared_utilities.models import BaseResponse

# ---------------------------------------------------------------------------
# Import domain models from services for Layer 2 testing
# ---------------------------------------------------------------------------
_indexes_src = str(Path(__file__).resolve().parent.parent.parent / "backend" / "src" / "indexes")
if _indexes_src not in sys.path:
    sys.path.insert(0, _indexes_src)

from domain.models import SearchIndex  # noqa: E402

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_internal_key_st = st.sampled_from(sorted(_DYNAMO_INTERNAL_KEYS))
_value_st = st.one_of(st.text(max_size=30), st.integers(-100, 100), st.booleans())


# A concrete BaseResponse subclass for Layer 3 testing
class SampleEntityResponse(BaseResponse):
    """Minimal response model for testing Layer 3 independence."""

    id: str
    name: str
    status: str = "active"
    version: int = 1


# A simple dataclass for Layer 2 testing
@dataclass
class SimpleEntity:
    """Minimal domain model for testing Layer 2 independence."""

    id: str
    name: str
    status: str = "active"

    @classmethod
    def from_dynamo_item(cls, item: dict[str, Any]) -> SimpleEntity:
        """Whitelist extraction — only picks explicitly named fields."""
        return cls(
            id=item.get("id", ""),
            name=item.get("name", ""),
            status=item.get("status", "active"),
        )


# ---------------------------------------------------------------------------
# Layer 2 independently prevents leakage
# ---------------------------------------------------------------------------


class TestLayer2IndependentlyPreventsLeakage:
    """Layer 2 (from_dynamo_item) independently prevents leakage.

    Call from_dynamo_item directly with raw DynamoDB item (skip Layer 1),
    verify no internal keys on model.

    """

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=1, max_size=13),
    )
    def test_property_11_simple_entity_layer2_blocks_leakage(self, internal_entries):
        """from_dynamo_item on SimpleEntity ignores internal keys."""
        # Build raw item WITH internal keys (Layer 1 skipped)
        raw_item = {
            "id": "test-id",
            "name": "Test Entity",
            "status": "active",
            **internal_entries,
        }

        model = SimpleEntity.from_dynamo_item(raw_item)

        # Verify no internal key appears as an attribute
        model_attrs = set(vars(model).keys())
        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in model_attrs, (
                f"Layer 2 failed: internal key '{key}' leaked onto SimpleEntity"
            )

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=1, max_size=13),
    )
    def test_property_11_search_index_layer2_blocks_leakage(self, internal_entries):
        """hydrating SearchIndex from a raw item ignores internal keys.

        Through ``model_validate``, which is what Layer 2 IS for this model — its
        own docstring says so: "Hydrated via ``SearchIndex.model_validate(item)``
        ... ``InternalModel.extra="ignore"`` drops structural keys (PK/SK/GSI*)
        and storage-only attributes automatically."

        This called ``SearchIndex.from_dynamo_item`` for as long as the file has
        existed. No such classmethod is defined on ``SearchIndex`` or anywhere
        else in the repo — the call was copied from the ``SimpleEntity`` stub
        above, which defines its own. So the one property covering the REAL
        model raised ``AttributeError: from_dynamo_item`` on the first example
        and had never once verified anything, in a file whose subject is tenant
        key leakage. Nothing noticed because no CI job ran ``layers/tests`` at
        all.

        The fixture keys were wrong too, and in the same copied-from-elsewhere
        way: ``indexType``/``storageBackend``/``createdAt`` in camelCase, against
        a model that declares snake_case and a docstring that says the item's
        business keys are "already snake_case". Under ``extra="ignore"`` those
        camelCase keys are silently dropped, so even a working call would have
        validated a model built almost entirely from defaults.

        """
        raw_item = {
            "id": "sidx-test",
            "name": "Test Index",
            "index_type": "keyword",
            "storage_backend": "opensearch",
            "status": "active",
            "version": 1,
            "created_at": "2024-01-01T00:00:00Z",
            "created_by": "user-1",
            "updated_at": "2024-01-01T00:00:00Z",
            **internal_entries,
        }

        model = SearchIndex.model_validate(raw_item)

        # The business fields really did land — otherwise this passes by
        # validating a model made of defaults, which is what the camelCase
        # fixture would have done.
        assert model.id == "sidx-test"
        assert model.index_type == "keyword"
        assert model.storage_backend == "opensearch"

        # Asserted on the surfaces a Pydantic v2 model can actually leak
        # through, NOT on `vars(model)`. Extras never reach `__dict__` — they go
        # to `__pydantic_extra__` — so a `vars()` check passes even with
        # `extra="allow"`, which is to say it passes whether the protection is
        # there or not. `model_extra` is where a permitted extra lands, and
        # `model_dump()` is what a response or an index write actually carries.
        leaked_extra = set(model.model_extra or {}) & _DYNAMO_INTERNAL_KEYS
        assert not leaked_extra, (
            f"Layer 2 failed: internal key(s) {sorted(leaked_extra)} were retained "
            "on SearchIndex as model extras"
        )
        leaked_dump = set(model.model_dump()) & _DYNAMO_INTERNAL_KEYS
        assert not leaked_dump, (
            f"Layer 2 failed: internal key(s) {sorted(leaked_dump)} appear in "
            "SearchIndex.model_dump() and would reach a response or an index write"
        )


# ---------------------------------------------------------------------------
# Layer 3 independently prevents leakage
# ---------------------------------------------------------------------------


class TestLayer3IndependentlyPreventsLeakage:
    """Layer 3 (BaseResponse extra=ignore) independently prevents leakage.

    Construct BaseResponse subclass from dict with internal keys
    (skip Layers 1+2), verify model_dump() excludes them.

    """

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=1, max_size=13),
    )
    def test_property_12_base_response_blocks_leakage(self, internal_entries):
        """BaseResponse subclass drops internal keys from model_dump()."""
        # Construct response model directly with internal keys (Layers 1+2 skipped)
        response = SampleEntityResponse(
            id="test-id",
            name="Test Entity",
            status="active",
            version=1,
            **internal_entries,
        )

        dumped = response.model_dump(mode="json", by_alias=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, (
                f"Layer 3 failed: internal key '{key}' leaked into model_dump() output"
            )

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=1, max_size=13),
    )
    def test_property_12_preserves_business_fields(self, internal_entries):
        """BaseResponse preserves declared business fields while dropping internal keys."""
        response = SampleEntityResponse(
            id="test-id",
            name="Test Entity",
            status="active",
            version=42,
            **internal_entries,
        )

        dumped = response.model_dump(mode="json", by_alias=True)

        # Business fields preserved
        assert dumped["id"] == "test-id"
        assert dumped["name"] == "Test Entity"
        assert dumped["status"] == "active"
        assert dumped["version"] == 42

        # Internal keys excluded
        for key in internal_entries:
            assert key not in dumped


class TestLayerIndependence:
    """Verify the three layers operate independently."""

    def test_each_layer_provides_complete_protection(self):
        """Each layer independently prevents all internal keys from leaking."""
        raw_item = {
            "PK": "TENANT#t-1",
            "SK": "ENTITY#e-1",
            "GSI1PK": "STATUS#active",
            "GSI1SK": "ENTITY#e-1",
            "GSI2PK": "TYPE#test",
            "GSI2SK": "ENTITY#e-1",
            "GSI3PK": "OWNER#user-1",
            "GSI3SK": "ENTITY#e-1",
            "GSI4PK": "REGION#us-east-1",
            "GSI4SK": "ENTITY#e-1",
            "GSI5PK": "CATEGORY#general",
            "GSI5SK": "ENTITY#e-1",
            "entityType": "TEST_ENTITY",
            "id": "e-1",
            "name": "Test",
            "status": "active",
        }

        # Layer 2 alone (skip Layer 1)
        model = SimpleEntity.from_dynamo_item(raw_item)
        model_attrs = set(vars(model).keys())
        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in model_attrs, f"Layer 2 alone failed for '{key}'"

        # Layer 3 alone (skip Layers 1+2)
        response = SampleEntityResponse(
            id="e-1",
            name="Test",
            status="active",
            version=1,
            **{k: v for k, v in raw_item.items() if k not in {"id", "name", "status"}},
        )
        dumped = response.model_dump(mode="json", by_alias=True)
        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, f"Layer 3 alone failed for '{key}'"
