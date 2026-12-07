"""Validation tests for openCypher query helper functions.

Verifies:
- merge_vertex generates idempotent MERGE with composite key (label, id, tenantId)
- merge_edge includes tenant_id on edge
- delete_vertex removes vertex and all connected edges (DETACH DELETE)
- delete_edge includes tenant_id filter
- traverse_neighbors enforces hop limit (max 5) and tenant_id filter
- All helpers include tenantId in WHERE/MERGE clauses
"""

import sys
from pathlib import Path

import pytest

# Add the neptune-client python path for direct import
sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from neptune_client.queries import (
    VALID_EDGE_LABELS,
    VALID_VERTEX_LABELS,
    delete_edge,
    delete_vertex,
    encode_multivalue,
    merge_edge,
    merge_vertex,
    multivalue_token,
    traverse_neighbors,
)


class TestMultivaluedPropertyEncoding:
    """Neptune stores scalar property values only — a list property value is rejected.

    The engine answers ``400 BAD_REQUEST "Unsupported property value provided."``
    for a list-valued property regardless of whether it is empty. The earlier fix
    hardened only the empty case, which made the defect look closed while the
    first entity carrying a real external id failed identically: its vertex was
    never written, and because ``merge_edge`` MATCHes its endpoints, its edges
    then disappeared without a single error line.
    """

    def test_members_are_framed_by_the_delimiter(self):
        """Framing lets a CONTAINS test match a whole member, never a prefix."""
        encoded = encode_multivalue(["abc"])
        assert encoded == "|abc|"
        assert multivalue_token("ab") not in encoded
        assert multivalue_token("abc") in encoded

    def test_encoding_is_canonical_so_replays_are_idempotent(self):
        """Sorted and de-duplicated: a replayed MERGE writes the identical string."""
        assert encode_multivalue(["b", "a", "b"]) == "|a|b|"
        assert encode_multivalue(["a", "b"]) == encode_multivalue(["b", "a"])

    def test_empty_and_none_members_are_dropped(self):
        assert encode_multivalue([]) == ""
        assert encode_multivalue([None, ""]) == ""
        assert encode_multivalue(["a", None, ""]) == "|a|"

    def test_delimiter_inside_a_member_cannot_break_the_framing(self):
        assert encode_multivalue(["a|b"]) == "|a b|"

    def test_merge_vertex_stores_a_list_as_a_delimited_scalar(self):
        query = merge_vertex("Entity", {"id": "e-1", "external_ids": ["src:2", "src:1"]}, "t-001")
        assert "external_ids = '|src:1|src:2|'" in query
        # Never a Cypher list literal, which is what Neptune rejects.
        assert "external_ids = [" not in query

    def test_merge_vertex_omits_an_empty_list_entirely(self):
        query = merge_vertex("Entity", {"id": "e-1", "external_ids": []}, "t-001")
        assert "external_ids" not in query

    def test_mapping_property_value_is_rejected_locally(self):
        """Fail at the seam with a clear message rather than as an opaque Neptune 400."""
        with pytest.raises(ValueError, match="must be scalars"):
            merge_vertex("Entity", {"id": "e-1", "metadata": {"a": 1}}, "t-001")

    def test_merge_edge_returns_the_edge_so_a_no_op_is_detectable(self):
        """Both endpoints are MATCHed, so a missing one yields zero rows and a 200.

        Without a RETURN that is indistinguishable from a successful merge.
        """
        query = merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r-1"}, "t-001")
        assert query.rstrip().endswith("RETURN r.id AS edge_id")


class TestMergeVertex:
    """Tests for merge_vertex()."""

    def test_generates_merge_statement(self):
        """MERGE keyword is present for idempotency."""
        query = merge_vertex("Entity", {"id": "e-123", "name": "Acme"}, "t-001")
        assert "MERGE" in query

    def test_composite_key_match(self):
        """Matches on (label, id, tenantId) composite key."""
        query = merge_vertex("Entity", {"id": "e-123", "name": "Acme"}, "t-001")
        assert "Entity" in query
        assert "e-123" in query
        assert "t-001" in query
        assert "tenantId" in query

    def test_includes_on_create_and_on_match_set(self):
        """Idempotent upsert uses ON CREATE SET and ON MATCH SET."""
        query = merge_vertex("Entity", {"id": "e-123", "name": "Acme"}, "t-001")
        assert "ON CREATE SET" in query
        assert "ON MATCH SET" in query

    def test_all_properties_in_set_clause(self):
        """All provided properties appear in the SET clause."""
        query = merge_vertex(
            "Asset",
            {"id": "a-456", "name": "Photo", "asset_type": "image"},
            "t-002",
        )
        assert "name" in query
        assert "asset_type" in query
        assert "Photo" in query
        assert "image" in query

    def test_tenant_id_always_present(self):
        """tenantId is always included in the query."""
        query = merge_vertex("Entity", {"id": "e-1"}, "tenant-abc")
        assert "tenantId" in query
        assert "tenant-abc" in query

    def test_invalid_label_raises_error(self):
        """Invalid vertex label raises ValueError."""
        with pytest.raises(ValueError, match="Invalid vertex label"):
            merge_vertex("InvalidLabel", {"id": "e-1"}, "t-001")

    def test_missing_id_raises_error(self):
        """Missing 'id' in properties raises ValueError."""
        with pytest.raises(ValueError, match="must contain 'id'"):
            merge_vertex("Entity", {"name": "Acme"}, "t-001")

    def test_empty_tenant_id_raises_error(self):
        """Empty tenant_id raises ValueError."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            merge_vertex("Entity", {"id": "e-1"}, "")

    def test_valid_labels(self):
        """All valid vertex labels are accepted."""
        for label in VALID_VERTEX_LABELS:
            query = merge_vertex(label, {"id": "test-id"}, "t-001")
            assert label in query


class TestMergeEdge:
    """Tests for merge_edge()."""

    def test_generates_merge_statement(self):
        """MERGE keyword is present for idempotent edge creation."""
        query = merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r-1"}, "t-001")
        assert "MERGE" in query

    def test_includes_tenant_id_on_edge(self):
        """tenant_id is included on the edge properties."""
        query = merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r-1"}, "t-001")
        assert "tenantId" in query
        assert "t-001" in query

    def test_matches_source_and_target_with_tenant(self):
        """Source and target vertices are matched with tenant_id filter."""
        query = merge_edge("src-1", "tgt-2", "CONTAINS", {"id": "r-1"}, "t-001")
        assert "src-1" in query
        assert "tgt-2" in query
        # Both MATCH clauses should have tenantId
        assert query.count("tenantId") >= 3  # source, target, and edge

    def test_invalid_edge_label_raises_error(self):
        """Invalid edge label raises ValueError."""
        with pytest.raises(ValueError, match="Invalid edge label"):
            merge_edge("e-1", "e-2", "INVALID_LABEL", {"id": "r-1"}, "t-001")

    def test_empty_from_id_raises_error(self):
        """Empty from_id raises ValueError."""
        with pytest.raises(ValueError, match="from_id is required"):
            merge_edge("", "e-2", "RELATED_TO", {"id": "r-1"}, "t-001")

    def test_empty_to_id_raises_error(self):
        """Empty to_id raises ValueError."""
        with pytest.raises(ValueError, match="to_id is required"):
            merge_edge("e-1", "", "RELATED_TO", {"id": "r-1"}, "t-001")

    def test_empty_tenant_id_raises_error(self):
        """Empty tenant_id raises ValueError."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r-1"}, "")

    def test_valid_edge_labels(self):
        """All valid edge labels are accepted."""
        for label in VALID_EDGE_LABELS:
            query = merge_edge("e-1", "e-2", label, {"id": "r-1"}, "t-001")
            assert label in query

    def test_accepts_camelcase_relationship_label(self):
        """Typed Schema-owned relationship labels (camelCase) are accepted as edge labels."""
        for label in ("memberOf", "appearsIn", "partOfSeries", "aboutTopic"):
            query = merge_edge("e-1", "e-2", label, {"id": "r-1"}, "t-001")
            assert f":{label}]" in query

    def test_accepts_kebab_case_relationship_label_and_quotes_it(self):
        """A hyphenated relationship-type id is accepted, and BACKTICKED in the pattern.

        Relationship-type ids are minted kebab-case by the templates that declare them,
        so this is the normal spelling — but it used to fail the label check, and the
        edge was simply never written. The whole news-persona vocabulary except
        ``mentions`` (the one type with no hyphen) was therefore absent from the graph:
        a person merely NAMED on air had edges and a person actually speaking did not.

        The backticks are the other half. openCypher rejects a hyphen in a bare label,
        so accepting the id without quoting it would trade a refused write for a syntax
        error.
        """
        for label in ("has-participant", "contains-interview", "about-topic", "affiliated-with"):
            query = merge_edge("e-1", "e-2", label, {"id": "r-1"}, "t-001")
            assert f":`{label}`]" in query, query

    def test_leaves_a_bare_label_unquoted(self):
        """A label openCypher accepts bare emits byte-identical output to before.

        The point of quoting selectively: this change can only affect labels that were
        previously impossible to write. Every built-in and camelCase label keeps its
        exact emitted form, which is what several other suites assert on directly.
        """
        for label in ("RELATED_TO", "CONTAINS", "mentions", "memberOf"):
            query = merge_edge("e-1", "e-2", label, {"id": "r-1"}, "t-001")
            assert f":{label}]" in query
            assert "`" not in query

    def test_still_refuses_a_malformed_hyphenated_label(self):
        """Widening to kebab-case is not widening to "anything with a hyphen".

        A trailing or doubled hyphen is not an id anything mints, and a label is the one
        interpolation position no value-escaper can cover — it is an identifier, not a
        literal — so the pattern stays the whole guarantee that a backtick cannot appear
        inside the backticks.
        """
        for label in ("trailing-", "-leading", "double--hyphen", "has participant", "has`tick"):
            with pytest.raises(ValueError, match="Invalid edge label"):
                merge_edge("e-1", "e-2", label, {"id": "r-1"}, "t-001")

    def test_rejects_label_with_injection_chars(self):
        """A label with brackets/spaces (Cypher injection attempt) is rejected."""
        for bad in ("Foo]->(x)//", "has space", "DROP GRAPH", "memberOf;"):
            with pytest.raises(ValueError, match="Invalid edge label"):
                merge_edge("e-1", "e-2", bad, {"id": "r-1"}, "t-001")


class TestDeleteVertex:
    """Tests for delete_vertex()."""

    def test_uses_detach_delete(self):
        """DETACH DELETE removes vertex and all connected edges."""
        query = delete_vertex("e-123", "t-001")
        assert "DETACH DELETE" in query

    def test_includes_tenant_id_filter(self):
        """tenant_id is included in the MATCH clause."""
        query = delete_vertex("e-123", "t-001")
        assert "tenantId" in query
        assert "t-001" in query

    def test_matches_vertex_by_id(self):
        """Vertex is matched by id."""
        query = delete_vertex("e-123", "t-001")
        assert "e-123" in query

    def test_empty_vertex_id_raises_error(self):
        """Empty vertex_id raises ValueError."""
        with pytest.raises(ValueError, match="vertex_id is required"):
            delete_vertex("", "t-001")

    def test_empty_tenant_id_raises_error(self):
        """Empty tenant_id raises ValueError."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            delete_vertex("e-123", "")


class TestDeleteEdge:
    """Tests for delete_edge()."""

    def test_uses_delete(self):
        """DELETE keyword is present."""
        query = delete_edge("r-456", "t-001")
        assert "DELETE" in query

    def test_includes_tenant_id_filter(self):
        """tenant_id is included in the MATCH clause."""
        query = delete_edge("r-456", "t-001")
        assert "tenantId" in query
        assert "t-001" in query

    def test_matches_edge_by_id(self):
        """Edge is matched by id."""
        query = delete_edge("r-456", "t-001")
        assert "r-456" in query

    def test_empty_edge_id_raises_error(self):
        """Empty edge_id raises ValueError."""
        with pytest.raises(ValueError, match="edge_id is required"):
            delete_edge("", "t-001")

    def test_empty_tenant_id_raises_error(self):
        """Empty tenant_id raises ValueError."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            delete_edge("r-456", "")


class TestTraverseNeighbors:
    """Tests for traverse_neighbors()."""

    def test_generates_match_with_variable_hops(self):
        """Query uses variable-length path pattern."""
        query = traverse_neighbors("e-123", 3, "t-001")
        assert "*1..3" in query

    def test_includes_tenant_id_on_start_vertex(self):
        """Starting vertex is matched with tenant_id."""
        query = traverse_neighbors("e-123", 3, "t-001")
        assert "tenantId" in query
        assert "t-001" in query

    def test_includes_tenant_id_filter_on_neighbors(self):
        """Neighbor nodes are filtered by tenant_id."""
        query = traverse_neighbors("e-123", 3, "t-001")
        # Should have WHERE clause filtering neighbor tenantId
        assert "neighbor.tenantId" in query

    def test_stays_label_agnostic_because_Neptune_rejects_the_alternative(self):
        """The walk crosses any vertex, and the READ narrows it afterwards.

        Constraining the traversal needs a predicate over `nodes(path)`, and Neptune
        Analytics answers `UNSUPPORTED_OPERATION: 'all' predicate function is not
        supported` — found by deploying it. A relationship allow-list is no substitute:
        variable-length patterns can only INCLUDE types, and the modelled types are
        tenant-defined while the internal ones are not. So the narrowing lives in
        `graph_contract`, and this test pins the query as the thing that must NOT try.
        """
        query = traverse_neighbors("e-123", 2, "t-001")

        assert "ALL(" not in query
        assert "labels(n)" not in query
        assert "*1..2" in query

    def test_max_hops_is_5(self):
        """Maximum hop count of 5 is accepted."""
        query = traverse_neighbors("e-123", 5, "t-001")
        assert "*1..5" in query

    def test_min_hops_is_1(self):
        """Minimum hop count of 1 is accepted."""
        query = traverse_neighbors("e-123", 1, "t-001")
        assert "*1..1" in query

    def test_hops_exceeding_max_raises_error(self):
        """Hops > 5 raises ValueError."""
        with pytest.raises(ValueError, match="hops must be an integer between 1 and 5"):
            traverse_neighbors("e-123", 6, "t-001")

    def test_hops_below_min_raises_error(self):
        """Hops < 1 raises ValueError."""
        with pytest.raises(ValueError, match="hops must be an integer between 1 and 5"):
            traverse_neighbors("e-123", 0, "t-001")

    def test_non_integer_hops_raises_error(self):
        """Non-integer hops raises ValueError."""
        with pytest.raises(ValueError, match="hops must be an integer"):
            traverse_neighbors("e-123", 3.5, "t-001")  # type: ignore[arg-type]

    def test_empty_vertex_id_raises_error(self):
        """Empty vertex_id raises ValueError."""
        with pytest.raises(ValueError, match="vertex_id is required"):
            traverse_neighbors("", 3, "t-001")

    def test_empty_tenant_id_raises_error(self):
        """Empty tenant_id raises ValueError."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            traverse_neighbors("e-123", 3, "")

    def test_returns_path_nodes_and_edges(self):
        """Query returns path, nodes, and edges."""
        query = traverse_neighbors("e-123", 2, "t-001")
        assert "RETURN" in query
        assert "nodes" in query
        assert "edges" in query


class TestTenantIsolationUniversal:
    """Cross-cutting test: all helpers include tenantId."""

    def test_merge_vertex_has_tenant_id(self):
        query = merge_vertex("Entity", {"id": "e-1", "name": "X"}, "t-abc")
        assert "tenantId" in query

    def test_merge_edge_has_tenant_id(self):
        query = merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r-1"}, "t-abc")
        assert "tenantId" in query

    def test_delete_vertex_has_tenant_id(self):
        query = delete_vertex("e-1", "t-abc")
        assert "tenantId" in query

    def test_delete_edge_has_tenant_id(self):
        query = delete_edge("r-1", "t-abc")
        assert "tenantId" in query

    def test_traverse_neighbors_has_tenant_id(self):
        query = traverse_neighbors("e-1", 2, "t-abc")
        assert "tenantId" in query


class TestMergeEdgeKeyedOnId:
    """A projection of rows must hold one edge per row, addressable by the row's id."""

    def test_default_merges_on_the_endpoint_pair(self):
        query = merge_edge("e-1", "e-2", "has-participant", {"id": "r-1"}, "t-001")
        assert "MERGE (a)-[r:`has-participant`]->(b)" in query

    def test_key_on_id_puts_id_and_tenant_in_the_merge_pattern(self):
        query = merge_edge("e-1", "e-2", "has-participant", {"id": "r-1"}, "t-001", key_on_id=True)
        assert "MERGE (a)-[r:`has-participant` {id: 'r-1', tenantId: 't-001'}]->(b)" in query
        assert query.rstrip().endswith("RETURN r.id AS edge_id")

    def test_key_on_id_requires_an_id(self):
        with pytest.raises(ValueError, match="key_on_id"):
            merge_edge("e-1", "e-2", "RELATED_TO", {}, "t-001", key_on_id=True)

    def test_key_on_id_escapes_the_id(self):
        from neptune_client.queries import _escape

        query = merge_edge("e-1", "e-2", "RELATED_TO", {"id": "r'1"}, "t-001", key_on_id=True)
        escaped = _escape("r'1")
        assert f"{{id: {escaped}, tenantId:" in query
