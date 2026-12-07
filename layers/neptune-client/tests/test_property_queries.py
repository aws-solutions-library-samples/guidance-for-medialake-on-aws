"""Property-based tests for neptune-client query builders.

Uses Hypothesis to verify universal correctness properties across all valid inputs.

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from neptune_client.queries import (
    VALID_EDGE_LABELS,
    VALID_VERTEX_LABELS,
    delete_edge,
    delete_vertex,
    merge_edge,
    merge_vertex,
    traverse_neighbors,
)

# --- Strategies ---

# Non-empty strings suitable for IDs and tenant IDs
_id_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd")),
    min_size=1,
    max_size=30,
)

_tenant_id_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Pd")),
    min_size=1,
    max_size=30,
)

_vertex_label_strategy = st.sampled_from(sorted(VALID_VERTEX_LABELS))
_edge_label_strategy = st.sampled_from(sorted(VALID_EDGE_LABELS))

# Property values: strings, ints, floats, booleans, or lists of strings
_property_value_strategy = st.one_of(
    st.text(min_size=0, max_size=50),
    st.integers(min_value=-1000, max_value=1000),
    st.floats(min_value=-1000, max_value=1000, allow_nan=False, allow_infinity=False),
    st.booleans(),
    st.lists(st.text(min_size=0, max_size=20), max_size=5),
)

# Properties dict that always contains an "id" key (required by merge_vertex)
_properties_with_id_strategy = st.fixed_dictionaries(
    {"id": _id_strategy},
    optional=st.dictionaries(
        keys=st.text(
            alphabet=st.characters(whitelist_categories=("L",)),
            min_size=1,
            max_size=15,
        ),
        values=_property_value_strategy,
        max_size=5,
    ),
).map(lambda d: {**d.get("", {}), **{"id": d["id"]}} if "" in d else d)

# Simpler: just build a dict with "id" plus optional extra keys
_vertex_properties_strategy = st.builds(
    lambda id_val, extras: {"id": id_val, **extras},
    id_val=_id_strategy,
    extras=st.dictionaries(
        keys=st.from_regex(r"[a-z][a-zA-Z]{0,10}", fullmatch=True).filter(
            lambda k: k not in ("id", "tenantId")
        ),
        values=_property_value_strategy,
        max_size=5,
    ),
)

_hops_strategy = st.integers(min_value=1, max_value=5)


# --- Tenant Isolation ---
# For all generated queries, verify tenantId filter is always present in the query string.


class TestTenantIsolation:
    """Tenant Isolation — For all generated queries, verify tenantId
    filter is always present in the query string.
    """

    @given(
        label=_vertex_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_vertex_contains_tenant_id(
        self, label: str, properties: dict, tenant_id: str
    ) -> None:
        """merge_vertex output always contains tenantId reference."""
        query = merge_vertex(label, properties, tenant_id)
        assert "tenantId" in query, f"tenantId not found in merge_vertex output: {query}"

    @given(
        from_id=_id_strategy,
        to_id=_id_strategy,
        label=_edge_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_edge_contains_tenant_id(
        self,
        from_id: str,
        to_id: str,
        label: str,
        properties: dict,
        tenant_id: str,
    ) -> None:
        """merge_edge output always contains tenantId reference."""
        query = merge_edge(from_id, to_id, label, properties, tenant_id)
        assert "tenantId" in query, f"tenantId not found in merge_edge output: {query}"

    @given(vertex_id=_id_strategy, tenant_id=_tenant_id_strategy)
    @settings(max_examples=200)
    def test_delete_vertex_contains_tenant_id(self, vertex_id: str, tenant_id: str) -> None:
        """delete_vertex output always contains tenantId reference."""
        query = delete_vertex(vertex_id, tenant_id)
        assert "tenantId" in query, f"tenantId not found in delete_vertex output: {query}"

    @given(edge_id=_id_strategy, tenant_id=_tenant_id_strategy)
    @settings(max_examples=200)
    def test_delete_edge_contains_tenant_id(self, edge_id: str, tenant_id: str) -> None:
        """delete_edge output always contains tenantId reference."""
        query = delete_edge(edge_id, tenant_id)
        assert "tenantId" in query, f"tenantId not found in delete_edge output: {query}"

    @given(
        vertex_id=_id_strategy,
        hops=_hops_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_traverse_neighbors_contains_tenant_id(
        self, vertex_id: str, hops: int, tenant_id: str
    ) -> None:
        """traverse_neighbors output always contains tenantId reference."""
        query = traverse_neighbors(vertex_id, hops, tenant_id)
        assert "tenantId" in query, f"tenantId not found in traverse_neighbors output: {query}"


# --- MERGE Idempotency ---
# For any valid properties dict, merge_vertex produces valid openCypher
# containing MERGE keyword and tenant_id parameter.


class TestMergeIdempotency:
    """MERGE Idempotency — For any valid properties dict,
    `merge_vertex` produces valid openCypher containing MERGE keyword
    and tenant_id parameter.
    """

    @given(
        label=_vertex_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_vertex_contains_merge_keyword(
        self, label: str, properties: dict, tenant_id: str
    ) -> None:
        """merge_vertex output always contains the MERGE keyword."""
        query = merge_vertex(label, properties, tenant_id)
        assert "MERGE" in query, f"MERGE keyword not found in merge_vertex output: {query}"

    @given(
        label=_vertex_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_vertex_contains_tenant_id_value(
        self, label: str, properties: dict, tenant_id: str
    ) -> None:
        """merge_vertex output always contains the actual tenant_id value."""
        query = merge_vertex(label, properties, tenant_id)
        # The tenant_id value should appear in the query (escaped with quotes)
        assert tenant_id in query or tenant_id.replace("'", "\\'") in query, (
            f"tenant_id value '{tenant_id}' not found in merge_vertex output: {query}"
        )

    @given(
        label=_vertex_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_vertex_is_idempotent_structure(
        self, label: str, properties: dict, tenant_id: str
    ) -> None:
        """merge_vertex called twice with same inputs produces identical output.

        This verifies the function is deterministic — a prerequisite for
        idempotent graph mutations (running N times = running once).
        """
        query_1 = merge_vertex(label, properties, tenant_id)
        query_2 = merge_vertex(label, properties, tenant_id)
        assert query_1 == query_2, (
            f"merge_vertex is not deterministic:\n  First:  {query_1}\n  Second: {query_2}"
        )

    @given(
        label=_vertex_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_vertex_uses_on_create_and_on_match(
        self, label: str, properties: dict, tenant_id: str
    ) -> None:
        """merge_vertex uses ON CREATE SET and ON MATCH SET for idempotent upsert."""
        query = merge_vertex(label, properties, tenant_id)
        assert "ON CREATE SET" in query, f"ON CREATE SET not found in merge_vertex output: {query}"
        assert "ON MATCH SET" in query, f"ON MATCH SET not found in merge_vertex output: {query}"

    @given(
        from_id=_id_strategy,
        to_id=_id_strategy,
        label=_edge_label_strategy,
        properties=_vertex_properties_strategy,
        tenant_id=_tenant_id_strategy,
    )
    @settings(max_examples=200)
    def test_merge_edge_contains_merge_keyword(
        self,
        from_id: str,
        to_id: str,
        label: str,
        properties: dict,
        tenant_id: str,
    ) -> None:
        """merge_edge output always contains the MERGE keyword."""
        query = merge_edge(from_id, to_id, label, properties, tenant_id)
        assert "MERGE" in query, f"MERGE keyword not found in merge_edge output: {query}"


class TestDecodeMultivalue:
    """The inverse the encoder shipped without.

    Its absence was silent: the provenance read did ``list("|source/original|")``,
    which iterates the STRING and reported sixteen single-character purposes. A
    list of characters is still a list, so nothing failed.
    """

    def test_a_framed_encoding_round_trips(self):
        from neptune_client.queries import decode_multivalue, encode_multivalue

        assert decode_multivalue(encode_multivalue(["source/original"])) == ["source/original"]

    def test_several_members_round_trip(self):
        from neptune_client.queries import decode_multivalue, encode_multivalue

        # The encoder sorts and de-duplicates, so the decoded order is canonical.
        assert decode_multivalue(encode_multivalue(["proxy/viewing", "master"])) == [
            "master",
            "proxy/viewing",
        ]

    def test_a_member_is_never_split_into_characters(self):
        # The bug this exists to prevent.
        from neptune_client.queries import decode_multivalue

        assert decode_multivalue("|source/original|") == ["source/original"]

    def test_an_unframed_scalar_is_one_member(self):
        # Tolerant of a property written before the framing convention.
        from neptune_client.queries import decode_multivalue

        assert decode_multivalue("master") == ["master"]

    def test_a_genuine_list_passes_through(self):
        # A test fixture, or a future Neptune that supports list properties.
        from neptune_client.queries import decode_multivalue

        assert decode_multivalue(["a", "b"]) == ["a", "b"]

    def test_nothing_decodes_to_nothing(self):
        from neptune_client.queries import decode_multivalue

        assert decode_multivalue(None) == []
        assert decode_multivalue("") == []
        assert decode_multivalue([]) == []
