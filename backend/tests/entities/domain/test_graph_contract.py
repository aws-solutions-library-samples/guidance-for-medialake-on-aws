"""The graph wire contract's shaping policy.

Pure-domain rows: no Neptune, no route, no request. Everything the graph contract makes
server policy is decided in ``shape_graph``, so this is where it is pinned.

Each class maps to one acceptance clause, and several rows exist specifically to
fail if a defect in the PRE-2.1 route is reintroduced:

* ``TestNoPropertyLeak`` — the old route forwarded Neptune's ``properties``
  verbatim, putting ``tenantId`` on the wire.
* ``TestReferentialIntegrity`` — the gateway drops cross-tenant NODES but never
  the edges pointing at them, so the old payload could carry edges referencing
  ids absent from ``nodes``.
* ``TestNavigableIds`` — the old ``id`` was the Neptune-INTERNAL vertex id, so
  nothing on the wire could be navigated to.

"""

from __future__ import annotations

import pytest
from domain.graph_contract import GraphShapeLimits, shape_graph
from domain.graph_models import GraphEdge, GraphNode, GraphResult

LIMITS = GraphShapeLimits(max_nodes=500, edge_page_size=25)


def node(
    internal_id: str,
    domain_id: str,
    *,
    label: str = "Entity",
    entity_type: str = "person",
    title: str = "Somebody",
    extra: dict | None = None,
) -> GraphNode:
    """A gateway-shaped node: internal id on ``id``, domain id in properties."""
    props = {
        "id": domain_id,
        "entity_type_id": entity_type,
        "name": title,
        # Every real Neptune vertex carries this. Its presence here is the point
        # of TestNoPropertyLeak.
        "tenantId": "tenant-1",
    }
    props.update(extra or {})
    return GraphNode(id=internal_id, label=label, properties=props)


def edge(
    edge_id: str,
    source_internal: str,
    target_internal: str,
    *,
    rel_type: str = "shotAt",
    props: dict | None = None,
) -> GraphEdge:
    return GraphEdge(
        id=edge_id,
        source=source_internal,
        target=target_internal,
        label=rel_type,
        properties=props or {},
    )


def shape(result: GraphResult, *, focus: str = "ent-1", **kwargs) -> dict:
    return shape_graph(result, focus_entity_id=focus, limits=LIMITS, **kwargs)


class TestNavigableIds:
    """One shape feeds both renderings, so every id must be navigable."""

    def test_node_id_is_the_domain_id_not_the_neptune_internal_id(self):
        result = GraphResult(nodes=[node("~v1", "ent-1")])
        payload = shape(result)
        assert [n["id"] for n in payload["nodes"]] == ["ent-1"]

    def test_edge_endpoints_are_rewritten_to_domain_ids(self):
        result = GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-2")],
            edges=[edge("rel-1", "~v1", "~v2")],
        )
        payload = shape(result)
        assert payload["edges"][0]["source"] == "ent-1"
        assert payload["edges"][0]["target"] == "ent-2"

    def test_an_edge_already_carrying_domain_ids_still_resolves(self):
        """A plain-key Neptune response references domain ids directly."""
        result = GraphResult(
            nodes=[node("ent-1", "ent-1"), node("ent-2", "ent-2")],
            edges=[edge("rel-1", "ent-1", "ent-2")],
        )
        payload = shape(result)
        assert len(payload["edges"]) == 1

    def test_a_vertex_with_no_domain_id_is_dropped(self):
        """Not representable: nothing to navigate to, no endpoint to rewrite onto."""
        orphan = GraphNode(id="~v9", label="Entity", properties={"name": "No id"})
        result = GraphResult(nodes=[node("~v1", "ent-1"), orphan])
        payload = shape(result)
        assert [n["id"] for n in payload["nodes"]] == ["ent-1"]


class TestNoPropertyLeak:
    """A restricted node leaks neither existence nor titles.

    Enforced structurally: there is no property bag on the contract at all, so
    there is nothing for a leak to travel through.
    """

    def test_nodes_carry_exactly_the_contract_fields(self):
        payload = shape(GraphResult(nodes=[node("~v1", "ent-1")]))
        assert set(payload["nodes"][0]) == {
            "id",
            "kind",
            "subtype",
            "title",
            "tombstone",
            "undisplayedEdgeCount",
        }

    def test_tenant_id_never_reaches_the_wire(self):
        """The pre-2.1 route forwarded `properties` verbatim, tenantId included."""
        payload = shape(GraphResult(nodes=[node("~v1", "ent-1")]))
        assert "tenantId" not in payload["nodes"][0]
        assert "properties" not in payload["nodes"][0]

    def test_edges_carry_exactly_the_contract_fields(self):
        result = GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-2")],
            edges=[edge("rel-1", "~v1", "~v2", props={"secret": "x"})],
        )
        payload = shape(result)
        assert set(payload["edges"][0]) == {
            "id",
            "source",
            "target",
            "relationshipType",
            "startDate",
            "endDate",
        }


class TestReferentialIntegrity:
    """AC3/rule 5 — never an edge referencing an id absent from `nodes`."""

    def test_edge_to_a_dropped_node_is_pruned(self):
        """The gateway's tenant filter removes the node; the edge must follow."""
        result = GraphResult(
            nodes=[node("~v1", "ent-1")],  # ~v2 was filtered out upstream
            edges=[edge("rel-1", "~v1", "~v2")],
        )
        payload = shape(result)
        assert payload["edges"] == []

    def test_every_edge_endpoint_is_present_in_nodes(self):
        result = GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-2")],
            edges=[edge("rel-1", "~v1", "~v2"), edge("rel-2", "~v1", "~vGone")],
        )
        payload = shape(result)
        ids = {n["id"] for n in payload["nodes"]}
        for e in payload["edges"]:
            assert e["source"] in ids
            assert e["target"] in ids


class TestNodeCap:
    """The cap is server policy, and the focus is never evicted."""

    @staticmethod
    def _many(count: int) -> GraphResult:
        """A star: focus plus ``count`` leaves, each attached by its own edge.

        The edges are load-bearing, not decoration — a node arrives with the edge
        that reached it, so an unattached fixture would be dropped as unreachable
        and would test nothing about the cap.
        """
        nodes = [node("~v1", "ent-1")]
        edges = []
        for i in range(count):
            nodes.append(node(f"~n{i}", f"ent-n{i:04d}"))
            edges.append(edge(f"rel-{i:04d}", "~v1", f"~n{i}"))
        return GraphResult(nodes=nodes, edges=edges)

    def test_loaded_is_capped_and_total_reports_the_truth(self):
        limits = GraphShapeLimits(max_nodes=10, edge_page_size=25)
        payload = shape_graph(self._many(40), focus_entity_id="ent-1", limits=limits)
        counts = payload["truncation"]["nodes"]
        assert counts["loaded"] == 10
        assert counts["total"] == 41
        assert counts["cap"] == 10
        assert counts["truncated"] is True

    def test_the_focus_survives_the_cap(self):
        """A neighborhood whose centre was capped away is not a neighborhood."""
        limits = GraphShapeLimits(max_nodes=3, edge_page_size=25)
        payload = shape_graph(self._many(40), focus_entity_id="ent-1", limits=limits)
        assert "ent-1" in {n["id"] for n in payload["nodes"]}
        assert payload["focus"]["present"] is True

    def test_under_cap_reports_untruncated(self):
        payload = shape(self._many(3))
        counts = payload["truncation"]["nodes"]
        assert counts["loaded"] == counts["total"] == 4
        assert counts["truncated"] is False

    def test_the_cap_is_deterministic_across_input_orderings(self):
        """Which nodes survive must not depend on Neptune's return order.

        BOTH lists are reversed: reversing only ``nodes`` would leave the result
        edgeless, and an edgeless graph is trivially just the focus — which would
        pass while proving nothing about ordering.
        """
        limits = GraphShapeLimits(max_nodes=5, edge_page_size=25)
        forward = self._many(20)
        backward = GraphResult(
            nodes=list(reversed(forward.nodes)),
            edges=list(reversed(forward.edges)),
        )
        a = shape_graph(forward, focus_entity_id="ent-1", limits=limits)
        b = shape_graph(backward, focus_entity_id="ent-1", limits=limits)
        assert [n["id"] for n in a["nodes"]] == [n["id"] for n in b["nodes"]]
        assert [e["id"] for e in a["edges"]] == [e["id"] for e in b["edges"]]
        # And it is a real graph, not the degenerate focus-only case.
        assert len(a["nodes"]) == 5

    def test_an_edge_the_cap_blocks_is_withheld_not_shipped_dangling(self):
        """When the cap stops a node entering, its edge must not ship either —
        otherwise the payload carries an edge pointing at an absent id, which is
        exactly the dangling-edge defect the pre-2.1 route had.
        """
        limits = GraphShapeLimits(max_nodes=1, edge_page_size=25)
        result = GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-zzz")],
            edges=[edge("rel-1", "~v1", "~v2")],
        )
        payload = shape_graph(result, focus_entity_id="ent-1", limits=limits)
        assert [n["id"] for n in payload["nodes"]] == ["ent-1"]
        assert payload["edges"] == []
        # And it is reported rather than silently gone.
        assert payload["nodes"][0]["undisplayedEdgeCount"] == 1


class TestEdgePaging:
    """25 per node, and the remainder is REPORTED, not dropped silently."""

    @staticmethod
    def _hub(edge_count: int) -> GraphResult:
        nodes = [node("~v1", "ent-1")]
        edges = []
        for i in range(edge_count):
            nodes.append(node(f"~n{i}", f"ent-n{i:04d}"))
            edges.append(edge(f"rel-{i:04d}", "~v1", f"~n{i}"))
        return GraphResult(nodes=nodes, edges=edges)

    def test_a_hub_node_keeps_one_page_and_reports_the_rest(self):
        limits = GraphShapeLimits(max_nodes=500, edge_page_size=25)
        payload = shape_graph(self._hub(40), focus_entity_id="ent-1", limits=limits)
        focus = next(n for n in payload["nodes"] if n["id"] == "ent-1")
        assert focus["undisplayedEdgeCount"] == 15
        assert len(payload["edges"]) == 25

    def test_the_count_agrees_with_the_payload_it_travels_in(self):
        """The union-of-pages bug: a hub reported 15 withheld while all 40 edges
        were on the wire, because each leaf contributed the edge the hub had
        withheld. A count that contradicts its own payload is worse than none.
        """
        limits = GraphShapeLimits(max_nodes=500, edge_page_size=25)
        payload = shape_graph(self._hub(40), focus_entity_id="ent-1", limits=limits)
        for shaped in payload["nodes"]:
            present = sum(1 for e in payload["edges"] if shaped["id"] in (e["source"], e["target"]))
            assert present <= limits.edge_page_size
            if shaped["id"] == "ent-1":
                assert present == 25
                assert shaped["undisplayedEdgeCount"] == 15

    def test_a_paged_read_reports_the_true_degree_of_a_hub(self):
        """The gateway ships one page of a hub's edges and its degree. The count is the
        degree less what is shipped, not the shipped edges less what is shipped."""
        result = self._hub(25)
        result.degrees = {"ent-1": 1000}
        payload = shape(result)
        focus = next(n for n in payload["nodes"] if n["id"] == "ent-1")
        assert focus["undisplayedEdgeCount"] == 975
        assert len(payload["edges"]) == 25

    def test_a_degree_never_lowers_the_count_below_the_shipped_edges(self):
        result = self._hub(40)
        result.degrees = {"ent-1": 3}  # stale or partial: the payload still wins
        focus = next(n for n in shape(result)["nodes"] if n["id"] == "ent-1")
        assert focus["undisplayedEdgeCount"] == 15

    def test_a_node_within_the_page_reports_zero(self):
        payload = shape(self._hub(3))
        focus = next(n for n in payload["nodes"] if n["id"] == "ent-1")
        assert focus["undisplayedEdgeCount"] == 0

    def test_the_count_is_always_present_never_omitted(self):
        """An absent count reads as the CLAIM 'none undisplayed', not as a gap."""
        payload = shape(GraphResult(nodes=[node("~v1", "ent-1")]))
        assert payload["nodes"][0]["undisplayedEdgeCount"] == 0

    def test_page_size_is_echoed_so_the_client_can_do_the_arithmetic(self):
        payload = shape(self._hub(1))
        assert payload["truncation"]["edgePageSize"] == 25

    def test_a_node_reachable_only_through_a_withheld_edge_is_not_shipped(self):
        """The graph footer's arithmetic is "new nodes <= edges", so a node
        arrives WITH the edge that reached it. Shipping a node whose only
        connection was withheld would render it floating and would make loading
        the next page add edges without adding nodes.
        """
        limits = GraphShapeLimits(max_nodes=500, edge_page_size=2)
        payload = shape_graph(self._hub(5), focus_entity_id="ent-1", limits=limits)

        assert len(payload["edges"]) == 2
        # focus + exactly the two leaves its page reached.
        assert len(payload["nodes"]) == 3
        focus = next(n for n in payload["nodes"] if n["id"] == "ent-1")
        assert focus["undisplayedEdgeCount"] == 3

        # Every shipped node is attached to something, and the withheld leaves
        # are reported as truncation rather than shipped floating.
        ids = {n["id"] for n in payload["nodes"]}
        attached = {e["source"] for e in payload["edges"]} | {e["target"] for e in payload["edges"]}
        assert ids == attached
        counts = payload["truncation"]["nodes"]
        assert counts["loaded"] == 3
        assert counts["total"] == 6
        assert counts["truncated"] is True


class TestRelationshipTypeFilter:
    """presentation half — the allow-list is applied to the shaped edges."""

    @staticmethod
    def _mixed() -> GraphResult:
        return GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-2"), node("~v3", "ent-3")],
            edges=[
                edge("rel-1", "~v1", "~v2", rel_type="shotAt"),
                edge("rel-2", "~v1", "~v3", rel_type="mentions"),
            ],
        )

    def test_no_filter_keeps_every_edge(self):
        payload = shape(self._mixed())
        assert len(payload["edges"]) == 2

    def test_the_allow_list_narrows_edges(self):
        payload = shape(self._mixed(), relationship_types=["shotAt"])
        assert [e["relationshipType"] for e in payload["edges"]] == ["shotAt"]

    def test_filtering_edges_does_not_change_the_node_cap_arithmetic(self):
        """The filter is presentation; the cap counted what the traversal found."""
        payload = shape(self._mixed(), relationship_types=["shotAt"])
        assert payload["truncation"]["nodes"]["total"] == 3

    def test_the_relationship_type_prefers_the_property_over_the_edge_label(self):
        result = GraphResult(
            nodes=[node("~v1", "ent-1"), node("~v2", "ent-2")],
            edges=[
                edge(
                    "rel-1",
                    "~v1",
                    "~v2",
                    rel_type="SHOT_AT",
                    props={"relationship_type": "shotAt"},
                )
            ],
        )
        payload = shape(result)
        assert payload["edges"][0]["relationshipType"] == "shotAt"


class TestKindAndTombstones:
    """Asset nodes deep-link elsewhere; tombstones render, never vanish."""

    def test_an_asset_vertex_is_marked_as_an_asset(self):
        asset = node("~a1", "019ff", label="Asset", entity_type="image", title="x.jpg")
        payload = shape(
            GraphResult(
                nodes=[node("~v1", "ent-1"), asset],
                # Attached, or the asset is unreachable and correctly dropped.
                edges=[edge("rel-1", "~a1", "~v1", rel_type="mentions")],
            )
        )
        kinds = {n["id"]: n["kind"] for n in payload["nodes"]}
        assert kinds["019ff"] == "asset"
        assert kinds["ent-1"] == "entity"

    @pytest.mark.parametrize("extra", [{"tombstone": True}, {"status": "deleted"}])
    def test_a_tombstoned_node_is_retained_and_flagged(self, extra):
        payload = shape(GraphResult(nodes=[node("~v1", "ent-1", extra=extra)]))
        assert payload["nodes"][0]["tombstone"] is True

    def test_a_live_node_is_not_flagged(self):
        payload = shape(GraphResult(nodes=[node("~v1", "ent-1")]))
        assert payload["nodes"][0]["tombstone"] is False


class TestFocusEcho:
    """The renderer sizes focus differently; an absent focus is honest, not fake."""

    def test_focus_carries_the_type_and_title_from_the_traversal(self):
        payload = shape(
            GraphResult(nodes=[node("~v1", "ent-1", entity_type="person", title="Ana")])
        )
        assert payload["focus"] == {
            "entityId": "ent-1",
            "subtype": "person",
            "title": "Ana",
            "present": True,
        }

    def test_an_entity_absent_from_the_graph_reports_present_false(self):
        """Never a fabricated focus node — this is the empty-neighborhood state."""
        payload = shape(GraphResult())
        assert payload["focus"]["present"] is False
        assert payload["focus"]["subtype"] is None
        assert payload["nodes"] == []
        assert payload["edges"] == []


class TestDeterministicOrdering:
    """Rule 8 — ordering is explicit, because the cap makes it load-bearing."""

    def test_nodes_and_edges_are_sorted_by_id(self):
        result = GraphResult(
            nodes=[node("~v2", "ent-b"), node("~v1", "ent-a"), node("~v3", "ent-c")],
            edges=[edge("rel-b", "~v1", "~v3"), edge("rel-a", "~v1", "~v2")],
        )
        payload = shape_graph(result, focus_entity_id="ent-a", limits=LIMITS)
        assert [n["id"] for n in payload["nodes"]] == ["ent-a", "ent-b", "ent-c"]
        assert [e["id"] for e in payload["edges"]] == ["rel-a", "rel-b"]


class TestOnlyTheModelledGraph:
    """Storage internals are not neighbours — see `_MODELLED_LABELS`."""

    def test_drops_representation_vertices_and_the_edges_that_reach_them(self):
        """The dev environment symptom, pinned.

        A production's two-hop neighbourhood held 44 nodes, 14 of them `rep:rep-…`
        `Representation` vertices reached by `HAS_REPRESENTATION`. They drew as untitled,
        untyped circles and put an internal edge label in the relationship filter beside
        modelled types. A rendition is a fact ABOUT an asset, not something it relates to.
        """
        result = GraphResult(
            nodes=[
                node("~v1", "ent-focus", label="Entity"),
                node("~v2", "asset-1", label="Asset", entity_type="video", title="take.mp4"),
                GraphNode(
                    id="~v3",
                    label="Representation",
                    properties={"id": "rep:rep-1bcaf4a0"},
                ),
            ],
            edges=[
                GraphEdge(
                    id="~e1",
                    label="depicts",
                    source="~v2",
                    target="~v1",
                    properties={"relationship_type": "depicts"},
                ),
                GraphEdge(
                    id="~e2",
                    label="HAS_REPRESENTATION",
                    source="~v2",
                    target="~v3",
                    properties={},
                ),
            ],
        )

        shaped = shape_graph(result, focus_entity_id="ent-focus", limits=LIMITS)

        ids = {n["id"] for n in shaped["nodes"]}
        assert ids == {"ent-focus", "asset-1"}
        assert not any(i.startswith("rep:") for i in ids)
        # The internal edge goes with it rather than dangling.
        assert [e["relationshipType"] for e in shaped["edges"]] == ["depicts"]

    def test_the_dropped_vertices_do_not_count_against_the_node_cap(self):
        """`truncation.nodes.total` describes the neighbourhood, not the storage layer.

        Counting renditions would make a reader believe the graph is withholding domain
        nodes it never had.
        """
        result = GraphResult(
            nodes=[node("~v1", "ent-focus", label="Entity")]
            + [
                GraphNode(id=f"~r{i}", label="Representation", properties={"id": f"rep:r{i}"})
                for i in range(14)
            ],
            edges=[],
        )

        shaped = shape_graph(result, focus_entity_id="ent-focus", limits=LIMITS)

        assert shaped["truncation"]["nodes"]["total"] == 1
        assert shaped["truncation"]["nodes"]["loaded"] == 1

    def test_keeps_a_vertex_with_NO_label_at_all(self):
        """Silence is not evidence of internality.

        Plain-key Neptune responses and hand-built fixtures carry no label, and this
        filter exists to exclude labels it RECOGNISES as internal — not to require one it
        cannot always see.
        """
        result = GraphResult(
            nodes=[
                node("~v1", "ent-focus", label="Entity"),
                GraphNode(id="~v2", label="", properties={"id": "ent-other", "name": "Other"}),
            ],
            edges=[
                GraphEdge(
                    id="~e1",
                    label="knows",
                    source="~v1",
                    target="~v2",
                    properties={"relationship_type": "knows"},
                )
            ],
        )

        shaped = shape_graph(result, focus_entity_id="ent-focus", limits=LIMITS)

        assert {n["id"] for n in shaped["nodes"]} == {"ent-focus", "ent-other"}
