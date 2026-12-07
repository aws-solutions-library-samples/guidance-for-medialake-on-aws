"""GET /entities/<entity_id>/graph — the request surface and the wire contract.

The graph work turned a thin unbounded pass-through into the pinned graph contract, so
this file covers the ROUTE's obligations: typed-400-before-IO validation, the
existence gate, registry validation of the relationship filter, the private
caching header, and conformance of a live response to the bundled schema.

The shaping policy itself (id remapping, leak closure, referential integrity, the
node cap, per-node edge paging) is pure domain and is pinned in
``tests/entities/domain/test_graph_contract.py`` — asserting it again through the
route would duplicate 31 rows behind a Lambda event.

Rows preserved from the pre-2.1 suite, because they still describe required
behaviour: the ``hops`` bounds, the default, the path parameter, tenant
forwarding, and "an entity absent from the graph is 200-with-nothing, never 404".

"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers routes with the resolver
import pytest

# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Ensure required env vars are set before each test."""
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _make_apigw_event(
    entity_id: str,
    query_params: dict | None = None,
    *,
    tenant_id: str = "tenant-1",
    user_id: str = "user-123",
) -> dict:
    return {
        "httpMethod": "GET",
        "path": f"/entities/{entity_id}/graph",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"entity_id": entity_id},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {
                "claims": {
                    "custom:tenant_id": tenant_id,
                    "sub": user_id,
                }
            },
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _make_graph_result(nodes: list[dict] | None = None, edges: list[dict] | None = None):
    """Build a GraphResult domain model populated with the given nodes/edges."""
    from domain.graph_models import GraphEdge, GraphNode, GraphResult

    return GraphResult(
        nodes=[GraphNode(**n) for n in (nodes or [])],
        edges=[GraphEdge(**e) for e in (edges or [])],
    )


def _entity_node(internal_id: str, domain_id: str, **props) -> dict:
    """A gateway-shaped node: internal id on ``id``, domain id in properties."""
    return {
        "id": internal_id,
        "label": "Entity",
        "properties": {
            "id": domain_id,
            "entity_type_id": "person",
            "name": "Somebody",
            "tenantId": "tenant-1",
            **props,
        },
    }


#: Distinguishes "caller did not override" from "caller asked for None", which
#: matters because ``entity=None`` IS the missing-entity case a 404 row needs.
_UNSET = object()


class _Harness:
    """The three patch targets every row needs, applied together."""

    def __init__(self, *, graph=None, entity=_UNSET, rel_types=None):
        self.graph = graph if graph is not None else _make_graph_result()
        self.entity = {"status": "active"} if entity is _UNSET else entity
        self.rel_types = rel_types if rel_types is not None else []

    def __enter__(self):
        self._patches = [
            patch("api.routes.get_entity_graph._gateway"),
            patch("api.routes.get_entity_graph._repository"),
            patch("api.routes.get_entity_graph.get_current_context"),
        ]
        self.gateway, self.repository, self.ctx = (p.start() for p in self._patches)
        self.gateway.get_entity_graph.return_value = self.graph
        self.repository.get.return_value = self.entity
        self.repository.list_relationship_types.return_value = self.rel_types
        self.ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        return False

    def call(self, query: dict | None = None, entity_id: str = "ent-1"):
        from api.handler import handler

        return handler(_make_apigw_event(entity_id, query), MagicMock())


def _body(response: dict) -> dict:
    return json.loads(response["body"])


def _headers(response) -> dict:
    """Powertools may emit a header in either map — read both (1.6's helper)."""
    headers = dict(response.get("headers") or {})
    for key, values in (response.get("multiValueHeaders") or {}).items():
        if key not in headers and values:
            headers[key] = values[0] if isinstance(values, list) else values
    return headers


# ===========================================================================
# Validation: typed 400 BEFORE any IO
# ===========================================================================


class TestDepthValidation:
    """The depth ceiling holds regardless of client parameters."""

    @pytest.mark.parametrize("value", ["abc", "", "1.5", "null"])
    def test_non_integer_depth_is_400_and_never_reaches_the_gateway(self, value):
        with _Harness() as h:
            response = h.call({"depth": value})
        # An empty string falls through to the default rather than being a 400 —
        # it is an absent parameter spelled differently.
        if value == "":
            assert response["statusCode"] == 200
        else:
            assert response["statusCode"] == 400
            h.gateway.get_entity_graph.assert_not_called()

    @pytest.mark.parametrize("value", ["0", "-1", "6", "10", "100"])
    def test_out_of_range_depth_is_400_never_a_silent_clamp(self, value):
        with _Harness() as h:
            response = h.call({"depth": value})
        assert response["statusCode"] == 400
        h.gateway.get_entity_graph.assert_not_called()

    @pytest.mark.parametrize("value", ["1", "3", "5"])
    def test_in_range_depth_is_accepted_and_forwarded(self, value):
        with _Harness() as h:
            response = h.call({"depth": value})
            assert response["statusCode"] == 200
            assert h.gateway.get_entity_graph.call_args.kwargs["hops"] == int(value)

    def test_legacy_hops_is_still_honoured(self):
        """The pre-2.1 spelling. Silently ignoring a parameter a caller sent is
        worse than either accepting or rejecting it."""
        with _Harness() as h:
            h.call({"hops": "4"})
            assert h.gateway.get_entity_graph.call_args.kwargs["hops"] == 4

    @pytest.mark.parametrize("value", ["0", "6"])
    def test_legacy_hops_is_bounded_too(self, value):
        with _Harness() as h:
            assert h.call({"hops": value})["statusCode"] == 400

    def test_depth_wins_over_hops_when_both_are_present(self):
        """The canonical name beats the legacy one, so a client migrating one
        parameter at a time never lands in a 400."""
        with _Harness() as h:
            h.call({"depth": "2", "hops": "5"})
            assert h.gateway.get_entity_graph.call_args.kwargs["hops"] == 2

    def test_the_default_depth_is_preserved_at_3(self):
        with _Harness() as h:
            h.call()
            assert h.gateway.get_entity_graph.call_args.kwargs["hops"] == 3


class TestRelationshipTypeValidation:
    """The filter validates against the merged registry."""

    @staticmethod
    def _rows(*ids: str) -> list[dict]:
        return [{"relationship_type_id": rel_id, "status": "active"} for rel_id in ids]

    def test_a_published_type_is_accepted(self):
        with _Harness(rel_types=self._rows("shotAt", "mentions")) as h:
            assert h.call({"relationshipTypes": "shotAt"})["statusCode"] == 200
            # The filter narrows the walk, so a filtered page holds only matching edges.
            assert h.gateway.get_entity_graph.call_args.kwargs["relationship_types"] == ["shotAt"]

    def test_an_unknown_type_is_400_and_names_it(self):
        """A graph filter that silently matches nothing is indistinguishable from
        an entity with no neighborhood, and the modal renders those differently.
        """
        with _Harness(rel_types=self._rows("shotAt")) as h:
            response = h.call({"relationshipTypes": "shotAt,nope"})
        assert response["statusCode"] == 400
        assert "nope" in response["body"]
        h.gateway.get_entity_graph.assert_not_called()

    def test_a_present_but_empty_list_is_400_not_a_silent_unfiltered_query(self):
        with _Harness(rel_types=self._rows("shotAt")) as h:
            assert h.call({"relationshipTypes": ",,"})["statusCode"] == 400

    def test_an_absent_filter_skips_the_registry_read_entirely(self):
        with _Harness() as h:
            assert h.call()["statusCode"] == 200
            h.repository.list_relationship_types.assert_not_called()

    def test_an_over_long_list_is_400(self):
        with _Harness() as h:
            ids = ",".join(f"type{i}" for i in range(51))
            assert h.call({"relationshipTypes": ids})["statusCode"] == 400
            h.repository.list_relationship_types.assert_not_called()

    def test_an_inactive_type_is_not_published(self):
        rows = [{"relationship_type_id": "retired", "status": "archived"}]
        with _Harness(rel_types=rows) as h:
            assert h.call({"relationshipTypes": "retired"})["statusCode"] == 400


# ===========================================================================
# The existence gate
# ===========================================================================


class TestExistenceGate:
    """The context_summary precedent: deleted pages don't open."""

    def test_a_missing_entity_is_404(self):
        with _Harness(entity=None) as h:
            assert h.call()["statusCode"] == 404
            h.gateway.get_entity_graph.assert_not_called()

    def test_a_soft_deleted_entity_is_404(self):
        with _Harness(entity={"status": "deleted"}) as h:
            assert h.call()["statusCode"] == 404
            h.gateway.get_entity_graph.assert_not_called()

    def test_validation_runs_BEFORE_the_existence_read(self):
        """Typed-400-first: a malformed request is a 400 even for a missing
        entity, so a client is told what it got wrong rather than where."""
        with _Harness(entity=None) as h:
            assert h.call({"depth": "99"})["statusCode"] == 400
            h.repository.get.assert_not_called()


# ===========================================================================
# The wire contract
# ===========================================================================


class TestWireContract:
    def test_an_entity_absent_from_the_graph_is_200_with_nothing(self):
        """Preserved from the pre-2.1 suite — never a 404 for an un-projected
        entity, because that is the modal's empty-neighborhood state."""
        with _Harness() as h:
            response = h.call()
        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["nodes"] == []
        assert data["edges"] == []
        assert data["focus"]["present"] is False

    def test_a_neighborhood_is_shaped_onto_domain_ids(self):
        graph = _make_graph_result(
            nodes=[_entity_node("~v1", "ent-1"), _entity_node("~v2", "ent-2")],
            edges=[
                {
                    "id": "rel-1",
                    "source": "~v1",
                    "target": "~v2",
                    "label": "shotAt",
                    "properties": {},
                }
            ],
        )
        with _Harness(graph=graph) as h:
            data = _body(h.call())["data"]
        assert {n["id"] for n in data["nodes"]} == {"ent-1", "ent-2"}
        assert data["edges"][0]["source"] == "ent-1"
        assert data["edges"][0]["target"] == "ent-2"

    def test_no_raw_vertex_property_bag_reaches_the_wire(self):
        """The pre-2.1 route forwarded `properties` verbatim, tenantId included."""
        graph = _make_graph_result(nodes=[_entity_node("~v1", "ent-1")])
        with _Harness(graph=graph) as h:
            raw = h.call()["body"]
        assert "tenantId" not in raw
        assert '"properties"' not in raw

    def test_the_truncation_block_is_always_present(self):
        with _Harness() as h:
            data = _body(h.call())["data"]
        counts = data["truncation"]["nodes"]
        assert counts == {"loaded": 0, "total": 0, "cap": 500, "truncated": False}
        assert data["truncation"]["edgePageSize"] == 25

    def test_server_policy_is_echoed_not_client_settable(self):
        """There is no parameter for the cap or the edge page, and the
        response states the values in force so the client need not assume them."""
        with _Harness() as h:
            data = _body(h.call({"cap": "10", "pageSize": "5", "edgePageSize": "5"}))["data"]
        assert data["truncation"]["nodes"]["cap"] == 500
        assert data["truncation"]["edgePageSize"] == 25

    def test_the_response_is_private_cached(self):
        """Per-principal payload: tenant-filtered nodes must not be shared-cached."""
        with _Harness() as h:
            response = h.call()
        assert _headers(response).get("Cache-Control") == "private"


class TestPathAndTenantForwarding:
    def test_the_path_entity_id_is_used(self):
        with _Harness() as h:
            h.call(entity_id="ent-xyz")
            assert h.gateway.get_entity_graph.call_args.kwargs["entity_id"] == "ent-xyz"

    def test_the_tenant_comes_from_the_request_context(self):
        with _Harness() as h:
            h.call()
            assert h.gateway.get_entity_graph.call_args.kwargs["tenant_id"] == "tenant-1"

    def test_the_server_policy_bounds_the_walk_itself(self):
        """The cap and the page bound the Neptune read, not just the response."""
        with _Harness() as h:
            h.call()
            kwargs = h.gateway.get_entity_graph.call_args.kwargs
            assert (kwargs["edge_page_size"], kwargs["max_nodes"]) == (25, 500)
            assert kwargs["relationship_types"] is None

    def test_exactly_one_gateway_read_per_request(self):
        with _Harness() as h:
            h.call()
            assert h.gateway.get_entity_graph.call_count == 1


# ===========================================================================
# Schema conformance + bundled parity
# ===========================================================================

#: backend/tests/entities/api/routes/<this file> → five parents is `backend/`,
#: so the repo root is the sixth.
_REPO = Path(__file__).resolve().parents[5]
_CONTRACT = _REPO / "contracts" / "entity-graph" / "graph.schema.json"
_BUNDLED = _REPO / "backend" / "src" / "entities" / "domain" / "graph_schema.json"


class TestSchemaConformance:
    def test_a_live_response_validates_against_the_bundled_schema(self):
        from jsonschema import Draft202012Validator

        graph = _make_graph_result(
            nodes=[
                _entity_node("~v1", "ent-1"),
                _entity_node("~v2", "ent-2", status="deleted"),
                {
                    "id": "~a1",
                    "label": "Asset",
                    "properties": {"id": "019ff", "asset_type": "image", "name": "x.jpg"},
                },
            ],
            edges=[
                {
                    "id": "rel-1",
                    "source": "~v1",
                    "target": "~v2",
                    "label": "shotAt",
                    "properties": {"start_date": "2024-03-04", "end_date": "2024-07-19"},
                },
                {
                    "id": "rel-2",
                    "source": "~a1",
                    "target": "~v1",
                    "label": "mentions",
                    "properties": {},
                },
            ],
        )
        with _Harness(graph=graph) as h:
            data = _body(h.call())["data"]

        validator = Draft202012Validator(json.loads(_BUNDLED.read_text()))
        errors = sorted(validator.iter_errors(data), key=str)
        assert errors == [], [error.message for error in errors]
        # And the payload is actually populated — a schema pass over an empty
        # body would prove nothing about the fields the renderer reads.
        assert len(data["nodes"]) == 3
        assert len(data["edges"]) == 2

    def test_bundled_schema_matches_contract(self):
        contract = _CONTRACT.read_bytes()
        bundled = _BUNDLED.read_bytes()
        assert contract == bundled, (
            "backend/src/entities/domain/graph_schema.json has drifted from "
            "contracts/entity-graph/graph.schema.json — edit the contract first, "
            "then copy it over."
        )
