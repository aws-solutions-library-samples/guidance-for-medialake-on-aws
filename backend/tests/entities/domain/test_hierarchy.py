"""Table tests for the ancestry walker.

Pure domain, no AWS: edges + displays ride in-memory fixtures through the
walker's two callables. The nine table cases pinned by the story: straight
chain, depth cap, self-cycle, 2-node cycle, diamond (oldest edge wins),
created_at tie → relationship_id tiebreak, missing parent (tombstone element,
walk continues), no hierarchy types, and multiple independent chains.

Conventions under test: parent edge = FORWARD row whose ``relationship_type``
is a hierarchy type; the TARGET is the parent (edges point up); chains are
parents upward nearest-first; the page entity is never counted.
"""

from __future__ import annotations

from domain.hierarchy import build_ancestry

_PART_OF = "partOf"


def _edge(
    source: str,
    target: str,
    *,
    relationship_type: str = _PART_OF,
    created_at: str = "2026-01-01T00:00:00Z",
    relationship_id: str = "rel-1",
) -> dict:
    return {
        "source_id": source,
        "target_id": target,
        "relationship_type": relationship_type,
        "created_at": created_at,
        "relationship_id": relationship_id,
    }


class _Fixture:
    """In-memory edge store + display store backing the walker callables."""

    def __init__(self, edges: list[dict], displays: dict[str, dict] | None = None):
        self._edges = edges
        self._displays = displays or {}

    def fetch_parent_edges(self, entity_id: str) -> list[dict]:
        return [e for e in self._edges if e["source_id"] == entity_id]

    def fetch_display(self, entity_id: str) -> dict | None:
        return self._displays.get(entity_id)

    def build(self, entity_id: str, hierarchy_types: set[str], **kwargs) -> list[dict]:
        return build_ancestry(
            entity_id,
            hierarchy_types=hierarchy_types,
            fetch_parent_edges=self.fetch_parent_edges,
            fetch_display=self.fetch_display,
            **kwargs,
        )


def _display(title: str, entity_type_id: str = "location", tombstone: bool = False) -> dict:
    return {"title": title, "entity_type_id": entity_type_id, "tombstone": tombstone}


class TestStraightChain:
    def test_parents_upward_nearest_first(self):
        fixture = _Fixture(
            edges=[
                _edge("child", "mid", relationship_id="rel-a"),
                _edge("mid", "top", relationship_id="rel-b"),
            ],
            displays={"mid": _display("Mid"), "top": _display("Top")},
        )

        ancestry = fixture.build("child", {_PART_OF})

        assert len(ancestry) == 1
        chain = ancestry[0]
        assert chain["relationship_type"] == _PART_OF
        assert chain["truncated"] is False
        assert [e["entity_id"] for e in chain["chain"]] == ["mid", "top"]
        assert chain["chain"][0] == {
            "entity_id": "mid",
            "title": "Mid",
            "entity_type_id": "location",
            "tombstone": False,
        }


class TestDepthCap:
    def test_chain_deeper_than_five_truncates_at_five(self):
        # child -> p1 -> p2 -> p3 -> p4 -> p5 -> p6 (7 nodes; 6 parents).
        nodes = ["child", "p1", "p2", "p3", "p4", "p5", "p6"]
        edges = [
            _edge(a, b, relationship_id=f"rel-{i}")
            for i, (a, b) in enumerate(zip(nodes, nodes[1:], strict=False))
        ]
        fixture = _Fixture(edges, {n: _display(n.title()) for n in nodes[1:]})

        ancestry = fixture.build("child", {_PART_OF})

        chain = ancestry[0]
        assert [e["entity_id"] for e in chain["chain"]] == ["p1", "p2", "p3", "p4", "p5"]
        assert chain["truncated"] is True, "depth cap hit with a parent above → truncated"

    def test_exactly_five_parents_is_not_truncated(self):
        nodes = ["child", "p1", "p2", "p3", "p4", "p5"]
        edges = [
            _edge(a, b, relationship_id=f"rel-{i}")
            for i, (a, b) in enumerate(zip(nodes, nodes[1:], strict=False))
        ]
        fixture = _Fixture(edges, {n: _display(n.title()) for n in nodes[1:]})

        ancestry = fixture.build("child", {_PART_OF})

        chain = ancestry[0]
        assert len(chain["chain"]) == 5
        assert chain["truncated"] is False, "cap reached but nothing above → clean stop"


class TestCycles:
    def test_self_cycle_yields_empty_truncated_chain(self):
        """allow_circular edge case: the entity is its own parent. The type HAS
        a parent edge, so a chain entry exists — empty and truncated."""
        fixture = _Fixture([_edge("child", "child")])

        ancestry = fixture.build("child", {_PART_OF})

        assert ancestry == [{"relationship_type": _PART_OF, "truncated": True, "chain": []}]

    def test_two_node_cycle_truncates_before_repeating(self):
        fixture = _Fixture(
            edges=[
                _edge("a", "b", relationship_id="rel-ab"),
                _edge("b", "a", relationship_id="rel-ba"),
            ],
            displays={"a": _display("A"), "b": _display("B")},
        )

        ancestry = fixture.build("a", {_PART_OF})

        chain = ancestry[0]
        assert [e["entity_id"] for e in chain["chain"]] == ["b"]
        assert chain["truncated"] is True


class TestDiamond:
    def test_two_parents_oldest_edge_wins(self):
        fixture = _Fixture(
            edges=[
                _edge("child", "newer", created_at="2026-02-01T00:00:00Z", relationship_id="rel-n"),
                _edge("child", "older", created_at="2026-01-01T00:00:00Z", relationship_id="rel-o"),
            ],
            displays={"newer": _display("Newer"), "older": _display("Older")},
        )

        ancestry = fixture.build("child", {_PART_OF})

        assert [e["entity_id"] for e in ancestry[0]["chain"]] == ["older"]

    def test_created_at_tie_breaks_on_ascending_relationship_id(self):
        """Total determinism: identical created_at → the LOWER relationship_id
        wins, independent of edge list order."""
        same_instant = "2026-01-01T00:00:00Z"
        edges = [
            _edge("child", "via-z", created_at=same_instant, relationship_id="rel-z"),
            _edge("child", "via-a", created_at=same_instant, relationship_id="rel-a"),
        ]
        displays = {"via-a": _display("Via A"), "via-z": _display("Via Z")}

        forward = _Fixture(list(edges), displays).build("child", {_PART_OF})
        reversed_order = _Fixture(list(reversed(edges)), displays).build("child", {_PART_OF})

        assert [e["entity_id"] for e in forward[0]["chain"]] == ["via-a"]
        assert forward == reversed_order

    def test_diamond_into_cycle_truncates_never_falls_back_to_newer_parent(self):
        """Diamond × cycle interaction: the OLDEST edge points back into the
        visited set while a NEWER unvisited parent exists. Selection precedes
        the cycle check — the walk truncates deterministically; it never
        'falls back' to the newer parent."""
        fixture = _Fixture(
            edges=[
                # child -> mid (only parent edge from child)
                _edge("child", "mid", relationship_id="rel-1"),
                # mid's OLDEST edge cycles back to child; a newer edge points
                # to fresh — the oldest must win, then truncate.
                _edge("mid", "child", created_at="2026-01-01T00:00:00Z", relationship_id="rel-2"),
                _edge("mid", "fresh", created_at="2026-02-01T00:00:00Z", relationship_id="rel-3"),
            ],
            displays={"mid": _display("Mid"), "fresh": _display("Fresh")},
        )

        ancestry = fixture.build("child", {_PART_OF})

        chain = ancestry[0]
        # mid entered the chain; the cycle back to child truncated the walk —
        # fresh (the newer parent) is deterministically NOT visited.
        assert [e["entity_id"] for e in chain["chain"]] == ["mid"]
        assert chain["truncated"] is True


class TestTombstones:
    def test_missing_parent_row_is_tombstone_and_walk_continues(self):
        """The edge is truth: a parent with no display row renders as a
        tombstone element (known fields retained) and the walk continues
        THROUGH it to the grandparent."""
        fixture = _Fixture(
            edges=[
                _edge("child", "ghost", relationship_id="rel-1"),
                _edge("ghost", "top", relationship_id="rel-2"),
            ],
            displays={"top": _display("Top")},  # "ghost" has no row
        )

        ancestry = fixture.build("child", {_PART_OF})

        chain = ancestry[0]["chain"]
        assert chain[0] == {
            "entity_id": "ghost",
            "title": None,
            "entity_type_id": None,
            "tombstone": True,
        }
        assert chain[1]["entity_id"] == "top"
        assert chain[1]["tombstone"] is False

    def test_soft_deleted_parent_is_tombstone_with_retained_fields(self):
        fixture = _Fixture(
            edges=[_edge("child", "gone")],
            displays={"gone": _display("Gone", tombstone=True)},
        )

        ancestry = fixture.build("child", {_PART_OF})

        assert ancestry[0]["chain"][0] == {
            "entity_id": "gone",
            "title": "Gone",
            "entity_type_id": "location",
            "tombstone": True,
        }


class TestTypeKeying:
    def test_no_hierarchy_types_yields_empty_ancestry(self):
        fixture = _Fixture([_edge("child", "parent")], {"parent": _display("Parent")})

        assert fixture.build("child", set()) == []

    def test_non_hierarchy_edges_are_invisible(self):
        """Only edges of a hierarchy type are parent edges."""
        fixture = _Fixture(
            [_edge("child", "org", relationship_type="memberOf")],
            {"org": _display("Org", "organization")},
        )

        assert fixture.build("child", {_PART_OF}) == []

    def test_multiple_hierarchy_types_walk_independent_chains(self):
        fixture = _Fixture(
            edges=[
                _edge("child", "place", relationship_type=_PART_OF, relationship_id="rel-1"),
                _edge("child", "org", relationship_type="memberOf", relationship_id="rel-2"),
                _edge("org", "parent-org", relationship_type="memberOf", relationship_id="rel-3"),
            ],
            displays={
                "place": _display("Place"),
                "org": _display("Org", "organization"),
                "parent-org": _display("Parent Org", "organization"),
            },
        )

        ancestry = fixture.build("child", {"memberOf", _PART_OF})

        # Deterministic output order: sorted by relationship type.
        assert [c["relationship_type"] for c in ancestry] == ["memberOf", _PART_OF]
        by_type = {c["relationship_type"]: c for c in ancestry}
        assert [e["entity_id"] for e in by_type["memberOf"]["chain"]] == ["org", "parent-org"]
        assert [e["entity_id"] for e in by_type[_PART_OF]["chain"]] == ["place"]
        # Chains are independent: the partOf chain is not truncated by
        # memberOf's extra depth and vice versa.
        assert by_type[_PART_OF]["truncated"] is False
        assert by_type["memberOf"]["truncated"] is False
