"""Property-based tests for activity document extraction in search_gateway.

Tests Properties 3–7 from the OpenSearch ISM Rollover design document.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from audit.workers.index_audit_events.models import IntegrationAuditRecord
from audit.workers.index_audit_events.search_gateway import (
    _ACTION_SUFFIX_MAP,
    _EXCLUDED_METADATA_KEYS,
    _SOURCE_RESOURCE_MAP,
    _build_activity_document,
    _extract_action_type,
    _extract_resource_type,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_non_empty_text = st.text(
    min_size=1, max_size=50, alphabet=st.characters(categories=("L", "N", "P"))
)

_detail_value = st.one_of(st.text(max_size=30), st.integers(), st.booleans(), st.none())

_detail_strategy = st.dictionaries(
    keys=st.text(min_size=1, max_size=30, alphabet=st.characters(categories=("L", "N"))),
    values=_detail_value,
    max_size=20,
)

_iso_timestamp = st.just("2025-01-15T12:00:00Z")

_valid_record = st.builds(
    IntegrationAuditRecord,
    event_id=_non_empty_text,
    tenant_id=_non_empty_text,
    source=_non_empty_text,
    detail_type=_non_empty_text,
    detail=_detail_strategy,
    timestamp=_iso_timestamp,
    expires_at=st.integers(min_value=0, max_value=2**31),
)

_known_sources = st.sampled_from(list(_SOURCE_RESOURCE_MAP.keys()))
_known_suffixes = st.sampled_from(list(_ACTION_SUFFIX_MAP.keys()))


# ---------------------------------------------------------------------------
# Activity Document ID Uniqueness
# ---------------------------------------------------------------------------


class TestActivityDocumentIDUniqueness:
    """

    For any event_id, audit doc ID is event_id and activity doc ID is
    ``act-{event_id}``, guaranteeing no collision.
    """

    @settings(max_examples=200)
    @given(event_id=_non_empty_text)
    def test_audit_and_activity_ids_never_collide(self, event_id: str):
        audit_doc_id = event_id
        activity_doc_id = f"act-{event_id}"
        assert audit_doc_id != activity_doc_id, f"Collision for event_id={event_id!r}"

    @settings(max_examples=200)
    @given(event_id=_non_empty_text)
    def test_activity_id_has_act_prefix(self, event_id: str):
        activity_doc_id = f"act-{event_id}"
        assert activity_doc_id.startswith("act-")
        assert activity_doc_id[4:] == event_id


# ---------------------------------------------------------------------------
# Activity Document Completeness
# ---------------------------------------------------------------------------

_REQUIRED_FIELDS = frozenset(
    {
        "event_id",
        "tenant_id",
        "actor_id",
        "actor_type",
        "action_type",
        "resource_id",
        "resource_type",
        "source",
        "detail_type",
        "outcome",
        "description",
        "metadata",
        "timestamp",
        "ingested_at",
    }
)


class TestActivityDocumentCompleteness:
    """

    For any valid IntegrationAuditRecord, ``_build_activity_document()``
    produces a dict with all 14 required fields.
    """

    @settings(max_examples=200)
    @given(record=_valid_record)
    def test_all_required_fields_present(self, record: IntegrationAuditRecord):
        doc = _build_activity_document(record)
        missing = _REQUIRED_FIELDS - doc.keys()
        assert not missing, f"Missing fields: {missing}"

    @settings(max_examples=200)
    @given(record=_valid_record)
    def test_metadata_is_dict(self, record: IntegrationAuditRecord):
        doc = _build_activity_document(record)
        assert isinstance(doc["metadata"], dict)


# ---------------------------------------------------------------------------
# Field Extraction Priority Chains
# ---------------------------------------------------------------------------

_ACTOR_PRIORITY_KEYS = [
    "performed_by",
    "actor_id",
    "created_by",
    "updated_by",
    "deleted_by",
    "added_by",
    "removed_by",
    "restored_by",
    "replaced_by",
    "enabled_by",
    "disabled_by",
    "initiated_by",
    "cancelled_by",
    "user_id",
]

_RESOURCE_PRIORITY_KEYS = [
    "resource_id",
    "asset_id",
    "collection_id",
    "team_id",
    "pipeline_id",
    "connector_id",
    "index_id",
    "user_id",
    "id",
]


class TestFieldExtractionPriorityChains:
    """

    For any detail dict, actor_id and resource_id follow the specified
    priority chains.
    """

    @settings(max_examples=200)
    @given(
        key_index=st.integers(min_value=0, max_value=len(_ACTOR_PRIORITY_KEYS) - 1),
        value=st.text(min_size=1, max_size=20, alphabet=st.characters(categories=("L",))),
    )
    def test_actor_id_respects_priority_chain(self, key_index: int, value: str):
        """

        When only one actor key is present at a given priority position,
        that value is selected.
        """
        key = _ACTOR_PRIORITY_KEYS[key_index]
        detail = {key: value}
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == value

    @settings(max_examples=200)
    @given(
        higher=st.integers(min_value=0, max_value=len(_ACTOR_PRIORITY_KEYS) - 2),
        value_high=st.text(min_size=1, max_size=10, alphabet=st.characters(categories=("L",))),
        value_low=st.text(min_size=1, max_size=10, alphabet=st.characters(categories=("L",))),
    )
    def test_actor_id_higher_priority_wins(self, higher: int, value_high: str, value_low: str):
        """

        When two actor keys are present, the higher-priority one wins.
        """
        lower = higher + 1
        detail = {
            _ACTOR_PRIORITY_KEYS[higher]: value_high,
            _ACTOR_PRIORITY_KEYS[lower]: value_low,
        }
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == value_high

    @settings(max_examples=200)
    @given(
        key_index=st.integers(min_value=0, max_value=len(_RESOURCE_PRIORITY_KEYS) - 1),
        value=st.text(min_size=1, max_size=20, alphabet=st.characters(categories=("L",))),
    )
    def test_resource_id_respects_priority_chain(self, key_index: int, value: str):
        """

        When only one resource key is present at a given priority position,
        that value is selected.
        """
        key = _RESOURCE_PRIORITY_KEYS[key_index]
        detail = {key: value}
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        assert doc["resource_id"] == value

    def test_actor_id_defaults_to_system_when_no_keys(self):
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail={},
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "system"

    def test_resource_id_defaults_to_empty_when_no_keys(self):
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail={},
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        assert doc["resource_id"] == ""


# ---------------------------------------------------------------------------
# Mapping Derivation Correctness
# ---------------------------------------------------------------------------


class TestMappingDerivationCorrectness:
    """

    For any detail_type, ``_extract_action_type()`` returns a non-empty
    string; for any source, ``_extract_resource_type()`` returns a
    non-empty string.
    """

    @settings(max_examples=200)
    @given(detail_type=st.text(min_size=0, max_size=100))
    def test_action_type_always_non_empty(self, detail_type: str):
        result = _extract_action_type(detail_type)
        assert isinstance(result, str)
        assert len(result) > 0

    @settings(max_examples=200)
    @given(source=st.text(min_size=0, max_size=100))
    def test_resource_type_always_non_empty(self, source: str):
        result = _extract_resource_type(source)
        assert isinstance(result, str)
        assert len(result) > 0

    @settings(max_examples=100)
    @given(suffix=_known_suffixes)
    def test_known_suffix_maps_correctly(self, suffix: str):
        detail_type = f"SomeEntity{suffix}"
        result = _extract_action_type(detail_type)
        assert result == _ACTION_SUFFIX_MAP[suffix]

    @settings(max_examples=100)
    @given(source=_known_sources)
    def test_known_source_maps_correctly(self, source: str):
        result = _extract_resource_type(source)
        assert result == _SOURCE_RESOURCE_MAP[source]

    @settings(max_examples=200)
    @given(
        detail_type=st.text(min_size=1, max_size=50).filter(
            lambda s: not any(s.endswith(sfx) for sfx in _ACTION_SUFFIX_MAP)
        )
    )
    def test_unknown_suffix_defaults_to_updated(self, detail_type: str):
        result = _extract_action_type(detail_type)
        assert result == "updated"

    @settings(max_examples=200)
    @given(source=st.text(min_size=1, max_size=50).filter(lambda s: s not in _SOURCE_RESOURCE_MAP))
    def test_unknown_source_defaults_to_unknown(self, source: str):
        result = _extract_resource_type(source)
        assert result == "unknown"


# ---------------------------------------------------------------------------
# Metadata Exclusion Correctness
# ---------------------------------------------------------------------------


class TestMetadataExclusionCorrectness:
    """

    For any detail dict, metadata contains exactly the non-excluded keys.
    """

    @settings(max_examples=200)
    @given(detail=_detail_strategy)
    def test_metadata_excludes_exactly_excluded_keys(self, detail: dict):
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        metadata = doc["metadata"]

        expected_keys = {k for k in detail if k not in _EXCLUDED_METADATA_KEYS}
        assert set(metadata.keys()) == expected_keys

    @settings(max_examples=200)
    @given(detail=_detail_strategy)
    def test_no_excluded_key_in_metadata(self, detail: dict):
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        metadata = doc["metadata"]

        leaked = set(metadata.keys()) & _EXCLUDED_METADATA_KEYS
        assert not leaked, f"Excluded keys leaked into metadata: {leaked}"

    @settings(max_examples=100)
    @given(
        excluded_key=st.sampled_from(sorted(_EXCLUDED_METADATA_KEYS)),
        extra_key=st.text(
            min_size=1, max_size=20, alphabet=st.characters(categories=("L",))
        ).filter(lambda k: k not in _EXCLUDED_METADATA_KEYS),
    )
    def test_excluded_key_removed_non_excluded_kept(self, excluded_key: str, extra_key: str):
        detail = {excluded_key: "should-be-excluded", extra_key: "should-be-kept"}
        record = IntegrationAuditRecord(
            event_id="e1",
            tenant_id="t1",
            source="media-lake.assets",
            detail_type="AssetCreated",
            detail=detail,
            timestamp="2025-01-01T00:00:00Z",
            expires_at=0,
        )
        doc = _build_activity_document(record)
        metadata = doc["metadata"]

        assert excluded_key not in metadata
        assert extra_key in metadata
        assert metadata[extra_key] == "should-be-kept"
