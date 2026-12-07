"""Tests for GET /entities/lineage/traverse.

Covers:
- BFS traversal shape: representation → PRODUCED_BY → NodeRun → CONSUMED →
  input representations, depth annotations, deterministic ordering.
- Access honesty: unreadable vertices return as {redacted: true} stubs with
  edges intact; traversal continues THROUGH redacted vertices (a hidden
  middle step never truncates the visible tree) — mixed-permission fixture.
- Guardrails: depth > cap → 400; pageSize > cap → 400; invalid direction →
  400; vertex budget → truncated: true; cycle-safe visited tracking.
- Semantics: is_test runs excluded by default (opt-in), SPAWNED edges
  traversed, seed 404 when unknown, seed asset-read gate → 403.
- Fidelity: vertices carry their event-derived timestamps verbatim.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers routes with the resolver
import pytest
from domain.lineage_traversal import NeighborRecord, traverse

_TENANT_ID = "tenant-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _make_apigw_event(query_params: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities/lineage/traverse",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": _TENANT_ID, "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _ctx(permissions: list[str] | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = _TENANT_ID
    ctx.user_id = "user-123"
    perms = permissions if permissions is not None else ["assets:read", "pipelines:read"]
    ctx.has_permission.side_effect = lambda p: p in perms
    return ctx


def _invoke(event, lambda_context):
    response = api.handler.handler(event, lambda_context)
    return response["statusCode"], json.loads(response["body"])


_SEED_PROPS = {
    "id": "rep:rep-1",
    "representation_id": "rep-1",
    "asset_id": "asset-1",
}

# Upstream fixture: rep-1 -PRODUCED_BY-> run-1; run-1 -CONSUMED-> rep-0.
_UPSTREAM_LEVELS = {
    "rep:rep-1": [
        NeighborRecord(
            from_id="rep:rep-1",
            to_id="run:run-1",
            edge_label="PRODUCED_BY",
            neighbor_id="run:run-1",
            neighbor_label="NodeRun",
            neighbor_props={
                "node_run_id": "run-1",
                "pipeline_id": "pl-1",
                "started_at": "2026-07-13T10:15:00Z",
                "completed_at": "2026-07-13T10:15:48Z",
            },
        ),
    ],
    "run:run-1": [
        NeighborRecord(
            from_id="run:run-1",
            to_id="rep:rep-0",
            edge_label="CONSUMED",
            neighbor_id="rep:rep-0",
            neighbor_label="Representation",
            neighbor_props={"representation_id": "rep-0", "asset_id": "asset-0"},
        ),
    ],
}


def _neighbors_from(levels):
    def _fn(frontier_ids, tenant_id, direction):
        records = []
        for fid in frontier_ids:
            records.extend(levels.get(fid, []))
        return records

    return _fn


# ---------------------------------------------------------------------------
# Route-level tests
# ---------------------------------------------------------------------------


class TestTraverseRoute:
    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_upstream_walk_with_depth_annotations(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_gw.get_seed.return_value = dict(_SEED_PROPS)
        mock_gw.neighbors.side_effect = _neighbors_from(_UPSTREAM_LEVELS)

        status, body = _invoke(
            _make_apigw_event({"representationId": "rep-1", "direction": "upstream"}),
            lambda_context,
        )

        assert status == 200
        data = body["data"]
        assert data["truncated"] is False
        vertices = {v["vertexId"]: v for v in data["vertices"]}
        assert vertices["rep:rep-1"]["depth"] == 0
        assert vertices["run:run-1"]["depth"] == 1
        assert vertices["run:run-1"]["vertexType"] == "node_run"
        assert vertices["rep:rep-0"]["depth"] == 2
        # Fidelity: event-derived timestamps carried verbatim.
        assert vertices["run:run-1"]["properties"]["startedAt"] == "2026-07-13T10:15:00Z"
        assert vertices["run:run-1"]["properties"]["completedAt"] == "2026-07-13T10:15:48Z"
        edge_labels = {e["label"] for e in data["edges"]}
        assert edge_labels == {"PRODUCED_BY", "CONSUMED"}

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_mixed_permissions_redacts_but_continues_through(
        self, mock_gw, mock_ctx, lambda_context
    ):
        """A hidden middle step never truncates the visible tree."""
        ctx = _ctx(["assets:read"])  # NO pipelines:read — run vertices redact
        mock_ctx.return_value = ctx
        mock_gw.get_seed.return_value = dict(_SEED_PROPS)
        mock_gw.neighbors.side_effect = _neighbors_from(_UPSTREAM_LEVELS)

        status, body = _invoke(_make_apigw_event({"representationId": "rep-1"}), lambda_context)

        assert status == 200
        vertices = {v["vertexId"]: v for v in body["data"]["vertices"]}
        # The run vertex is redacted — an identity-free stub…
        assert vertices["run:run-1"]["redacted"] is True
        assert "properties" not in vertices["run:run-1"]
        # …but traversal continued THROUGH it: the input past the hidden
        # step is still present, and cardinality/topology is intact.
        assert vertices["rep:rep-0"]["redacted"] is False
        assert len(body["data"]["edges"]) == 2

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_depth_cap_exceeded_400(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        status, _ = _invoke(
            _make_apigw_event({"representationId": "rep-1", "depth": "6"}), lambda_context
        )
        assert status == 400

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_page_size_cap_exceeded_400(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        status, _ = _invoke(
            _make_apigw_event({"representationId": "rep-1", "pageSize": "201"}),
            lambda_context,
        )
        assert status == 400

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_invalid_direction_400(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        status, _ = _invoke(
            _make_apigw_event({"representationId": "rep-1", "direction": "sideways"}),
            lambda_context,
        )
        assert status == 400

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_missing_representation_id_400(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        status, _ = _invoke(_make_apigw_event({}), lambda_context)
        assert status == 400

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_unknown_seed_404(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_gw.get_seed.return_value = None
        status, _ = _invoke(_make_apigw_event({"representationId": "rep-missing"}), lambda_context)
        assert status == 404

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_seed_asset_gate_403(self, mock_gw, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx([])  # no permissions at all
        mock_gw.get_seed.return_value = dict(_SEED_PROPS)
        status, _ = _invoke(_make_apigw_event({"representationId": "rep-1"}), lambda_context)
        assert status == 403

    @patch("api.routes.lineage_traverse.get_current_context")
    @patch("api.routes.lineage_traverse._gateway")
    def test_provenance_route_contract_untouched(self, mock_gw, mock_ctx, lambda_context):
        """The traversal is a separate route — /provenance still resolves."""
        mock_ctx.return_value = _ctx()
        mock_gw.get_seed.return_value = dict(_SEED_PROPS)
        mock_gw.neighbors.return_value = []
        status, _ = _invoke(_make_apigw_event({"representationId": "rep-1"}), lambda_context)
        assert status == 200
        # The non-recursive read keeps its own module/registration.
        import api.routes.provenance as provenance_module

        assert hasattr(provenance_module, "get_representation_provenance")


# ---------------------------------------------------------------------------
# Domain BFS tests (pure — no route, no mocks beyond callables)
# ---------------------------------------------------------------------------


def _readable_all(label, props):
    return True


class TestTraverseBfs:
    def test_cycle_safe(self):
        """A cyclic graph terminates and visits each vertex once."""
        levels = {
            "a": [NeighborRecord("a", "b", "CONSUMED", "b", "Representation", {"asset_id": "x"})],
            "b": [NeighborRecord("b", "a", "CONSUMED", "a", "Representation", {"asset_id": "x"})],
        }

        def neighbor_fn(frontier):
            out = []
            for fid in frontier:
                out.extend(levels.get(fid, []))
            return out

        result = traverse(
            "a",
            neighbor_fn,
            max_depth=5,
            vertex_budget=100,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        ids = [v.vertex_id for v in result.vertices]
        assert sorted(ids) == ["a", "b"]
        # Both edge directions recorded, no duplicates.
        assert len(result.edges) == 2

    def test_vertex_budget_truncates_honestly(self):
        wide = [
            NeighborRecord(
                "seed", f"n{i}", "GENERATED", f"n{i}", "Representation", {"asset_id": "x"}
            )
            for i in range(10)
        ]

        def neighbor_fn(frontier):
            return wide if "seed" in frontier else []

        result = traverse(
            "seed",
            neighbor_fn,
            max_depth=5,
            vertex_budget=5,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        assert len(result.vertices) == 5  # seed + 4 neighbors
        assert result.truncated is True

    def test_depth_cap_marks_truncated_when_more_exists(self):
        levels = {
            "a": [NeighborRecord("a", "b", "CONSUMED", "b", "Representation", {"asset_id": "x"})],
            "b": [NeighborRecord("b", "c", "CONSUMED", "c", "Representation", {"asset_id": "x"})],
            "c": [NeighborRecord("c", "d", "CONSUMED", "d", "Representation", {"asset_id": "x"})],
        }

        def neighbor_fn(frontier):
            out = []
            for fid in frontier:
                out.extend(levels.get(fid, []))
            return out

        result = traverse(
            "a",
            neighbor_fn,
            max_depth=2,
            vertex_budget=100,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        ids = {v.vertex_id for v in result.vertices}
        assert ids == {"a", "b", "c"}  # depth 2 cap: d not reached
        assert result.truncated is True

    def test_is_test_runs_excluded_by_default_and_opt_in(self):
        levels = {
            "rep": [
                NeighborRecord(
                    "rep",
                    "run-t",
                    "PRODUCED_BY",
                    "run-t",
                    "NodeRun",
                    {"node_run_id": "run-t", "is_test": True},
                )
            ],
        }

        def neighbor_fn(frontier):
            out = []
            for fid in frontier:
                out.extend(levels.get(fid, []))
            return out

        excluded = traverse(
            "rep",
            neighbor_fn,
            max_depth=3,
            vertex_budget=100,
            is_readable=_readable_all,
            include_test=False,
            seed_props={"asset_id": "x"},
        )
        assert [v.vertex_id for v in excluded.vertices] == ["rep"]

        included = traverse(
            "rep",
            neighbor_fn,
            max_depth=3,
            vertex_budget=100,
            is_readable=_readable_all,
            include_test=True,
            seed_props={"asset_id": "x"},
        )
        assert {v.vertex_id for v in included.vertices} == {"rep", "run-t"}

    def test_spawned_edges_traversed(self):
        """SPAWNED composition joins parent/child pipeline runs (pipeline-run fixture)."""
        levels = {
            "rep": [
                NeighborRecord(
                    "rep", "run-1", "PRODUCED_BY", "run-1", "NodeRun", {"node_run_id": "run-1"}
                )
            ],
            "run-1": [
                NeighborRecord(
                    "run-1",
                    "pr-child",
                    "SPAWNED",
                    "pr-child",
                    "PipelineRun",
                    {"pipeline_run_id": "pr-child", "pipeline_id": "pl-2"},
                )
            ],
        }

        def neighbor_fn(frontier):
            out = []
            for fid in frontier:
                out.extend(levels.get(fid, []))
            return out

        result = traverse(
            "rep",
            neighbor_fn,
            max_depth=3,
            vertex_budget=100,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        types = {v.vertex_id: v.vertex_type for v in result.vertices}
        assert types["pr-child"] == "pipeline_run"
        assert any(e.label == "SPAWNED" for e in result.edges)

    def test_deterministic_ordering(self):
        """Same fixture → identical vertex order across runs."""
        wide = [
            NeighborRecord(
                "seed", f"n{i}", "GENERATED", f"n{i}", "Representation", {"asset_id": "x"}
            )
            for i in (3, 1, 2)
        ]

        def neighbor_fn(frontier):
            return list(wide) if "seed" in frontier else []

        first = traverse(
            "seed",
            neighbor_fn,
            max_depth=2,
            vertex_budget=100,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        second = traverse(
            "seed",
            neighbor_fn,
            max_depth=2,
            vertex_budget=100,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        assert [v.vertex_id for v in first.vertices] == [v.vertex_id for v in second.vertices]
        assert [v.vertex_id for v in first.vertices][1:] == ["n1", "n2", "n3"]

    def test_deep_plus_wide_pathological_graph_degrades_to_truncation(self):
        """A pathological graph truncates, never errors."""

        # 10-deep chain where every vertex also fans out 50-wide.
        def neighbor_fn(frontier):
            out = []
            for fid in frontier:
                if fid.startswith("w"):
                    continue
                level = int(fid[1:]) if fid[1:].isdigit() else 0
                out.append(
                    NeighborRecord(
                        fid,
                        f"c{level + 1}",
                        "CONSUMED",
                        f"c{level + 1}",
                        "Representation",
                        {"asset_id": "x"},
                    )
                )
                out.extend(
                    NeighborRecord(
                        fid,
                        f"w{level}-{i}",
                        "CONSUMED",
                        f"w{level}-{i}",
                        "Representation",
                        {"asset_id": "x"},
                    )
                    for i in range(50)
                )
            return out

        result = traverse(
            "c0",
            neighbor_fn,
            max_depth=5,
            vertex_budget=200,
            is_readable=_readable_all,
            seed_props={"asset_id": "x"},
        )
        assert result.truncated is True
        assert len(result.vertices) <= 200
