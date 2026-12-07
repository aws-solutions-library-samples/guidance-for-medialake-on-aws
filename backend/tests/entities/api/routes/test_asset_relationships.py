"""Route tests for POST /entities/assets/{assetId}/relationships.

Asset-sourced typed links: explicit contract opt-in (SCHEMA-023), cardinality
(SCHEMA-024), 404s, the source-bump-skipped persistence call, and the
AssetRelationshipCreated wire contract the built GraphSync handler reads.

"""

import json
from unittest.mock import ANY, MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

from tests._support.activity import committing


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _reltype_row(rel_id="partOfEpisode", source_types=None, cardinality="many_to_one"):
    return {
        "relationship_type_id": rel_id,
        "display_name": "Part Of Episode",
        "reverse_label": "hasPart",
        "source_types": source_types if source_types is not None else ["asset"],
        "target_types": ["episode"],
        "cardinality": cardinality,
        "allow_circular": False,
        "origin": "tenant",
        "status": "active",
        "source_schema_id": "sch-partOfEpisode",
    }


def _body(rel_type="partOfEpisode", target="e-ep1", metadata=None):
    payload = {"relationshipType": rel_type, "targetEntityId": target}
    if metadata is not None:
        payload["metadata"] = metadata
    return payload


class TestCreateAssetRelationship:
    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_post_creates_asset_link_201_and_lights_graph_event(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.return_value = {
            "entity_id": "e-ep1",
            "entity_type_id": "episode",
            "status": "active",
        }
        mock_repo.count_relationships_of_type.return_value = 0
        mock_repo.create_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "relationship_type": "partOfEpisode",
                "source_id": "asset-1",
                "target_id": "e-ep1",
                "direction": "outgoing",
            },
        )

        response = handler(
            _event(
                "POST",
                "/entities/assets/asset-1/relationships",
                body=_body(metadata={"confidence": 0.9}),
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201
        data = json.loads(response["body"])["data"]
        assert data["relationshipId"] == "rel-1"

        # Persistence: the asset is the SOURCE. Skipping its counter bump is the
        # repository's job, derived from source_type — the route used to also pass
        # bump_source_count=False, a second predicate for the same fact that a
        # caller could get wrong. Assert the type it sends, not a flag it no longer
        # owns.
        kwargs = mock_repo.create_relationship.call_args.kwargs
        assert kwargs["source_id"] == "asset-1"
        assert kwargs["source_type"] == "asset"
        assert "bump_source_count" not in kwargs

        # the wire contract the BUILT graph handler reads
        evt = mock_publish.call_args.args[0]
        assert evt.detail_type == "AssetRelationshipCreated"
        assert evt.asset_id == "asset-1"
        assert evt.entity_id == "e-ep1"
        assert evt.relationship_type == "partOfEpisode"
        assert evt.confidence == 0.9

        # First-link-wins: the conditional auto-assign fires after the link
        # commits (a no-op when a primary already exists — the repository's
        # attribute_not_exists condition owns that).
        mock_repo.set_primary_asset_if_absent.assert_called_once_with(
            "tenant-1", "e-ep1", "asset-1", ctx=ANY
        )

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_primary_assign_failure_never_fails_the_link(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        """The link is committed; primary bookkeeping is best-effort (201 anyway)."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.return_value = {
            "entity_id": "e-ep1",
            "entity_type_id": "episode",
            "status": "active",
        }
        mock_repo.count_relationships_of_type.return_value = 0
        mock_repo.create_relationship.side_effect = committing(
            mock_publish,
            lambda *_a, **_k: {
                "relationship_id": "rel-1",
                "relationship_type": "partOfEpisode",
                "source_id": "asset-1",
                "target_id": "e-ep1",
                "direction": "outgoing",
            },
        )
        mock_repo.set_primary_asset_if_absent.side_effect = RuntimeError("dynamo hiccup")

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 201

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_contract_without_asset_optin_422_schema_023(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(source_types=["person"])] if t == "tenant-1" else []
        )

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "SCHEMA-023"
        mock_repo.create_relationship.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_unconstrained_contract_still_rejects_assets(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        """Empty source_types means 'any ENTITY type' — never the asset plane."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(source_types=[])] if t == "tenant-1" else []
        )

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 422
        mock_repo.create_relationship.assert_not_called()

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_cardinality_violation_422_schema_024(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(cardinality="many_to_one")] if t == "tenant-1" else []
        )
        mock_link_repo.get.return_value = {
            "entity_id": "e-ep1",
            "entity_type_id": "episode",
            "status": "active",
        }
        mock_repo.count_relationships_of_type.return_value = 1  # asset already linked

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "SCHEMA-024"
        mock_repo.create_relationship.assert_not_called()

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_missing_target_404(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.return_value = None

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 404
        mock_publish.assert_not_called()

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_unknown_relationship_type_404(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_link_repo.list_relationship_types.return_value = []

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body("ghostType")),
            lambda_context,
        )

        assert response["statusCode"] == 404
        mock_repo.create_relationship.assert_not_called()


def _link_row(rel_id, rel_type, target, created_at="2026-07-15T00:00:00Z", metadata=None):
    return {
        "relationship_id": rel_id,
        "relationship_type": rel_type,
        "source_id": "asset-1",
        "source_type": "asset",
        "target_id": target,
        "direction": "outgoing",
        "metadata": metadata or {},
        "created_at": created_at,
        "created_by": "user-1",
    }


class TestGetAssetEntities:
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_grouped_read_with_summaries_and_verbatim_attributes(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_repo.list_asset_relationships.return_value = [
            _link_row("rel-2", "partOfEpisode", "e-ep1"),
            _link_row("rel-1", "aboutTopic", "e-t1", metadata={"relevance_score": 0.83}),
            _link_row("rel-3", "aboutTopic", "e-t2", metadata={"relevance_score": 0.5}),
        ]
        mock_link_repo.get.side_effect = lambda t, eid: {
            "e-ep1": {
                "entity_id": "e-ep1",
                "entity_type_id": "episode",
                "name": "Ep 1",
                "status": "active",
            },
            "e-t1": {
                "entity_id": "e-t1",
                "entity_type_id": "topic",
                "name": "Topic A",
                "status": "active",
            },
            "e-t2": {
                "entity_id": "e-t2",
                "entity_type_id": "topic",
                "name": "Topic B",
                "status": "active",
            },
        }.get(eid)

        response = handler(_event("GET", "/entities/assets/asset-1/relationships"), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["assetId"] == "asset-1"
        assert [g["relationshipType"] for g in data["groups"]] == ["aboutTopic", "partOfEpisode"]
        topic_group = data["groups"][0]
        assert topic_group["count"] == 2
        first = topic_group["links"][0]
        assert first["entityId"] == "e-t1"
        assert first["name"] == "Topic A"
        assert first["entityType"] == "topic"
        # user edge metadata keys round-trip verbatim (never camelCased)
        assert first["attributes"] == {"relevance_score": 0.83}
        assert data["pagination"]["hasMore"] is False

    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_deleted_target_degrades_honestly_never_drops(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_repo.list_asset_relationships.return_value = [
            _link_row("rel-1", "aboutTopic", "e-gone")
        ]
        mock_link_repo.get.return_value = None  # target deleted

        response = handler(_event("GET", "/entities/assets/asset-1/relationships"), lambda_context)

        data = json.loads(response["body"])["data"]
        (link,) = data["groups"][0]["links"]
        assert link["entityId"] == "e-gone"  # the edge is SoR truth
        assert link["entityType"] is None
        assert link["name"] is None

    @pytest.mark.parametrize(
        ("item", "expected_status", "expected_name"),
        [
            (
                {"entity_id": "e-1", "name": "Live", "entity_type_id": "topic", "status": "active"},
                "active",
                "Live",
            ),
            (
                {
                    "entity_id": "e-1",
                    "name": "Binned",
                    "entity_type_id": "topic",
                    "status": "deleted",
                },
                "trashed",
                None,
            ),
            (
                {
                    "entity_id": "e-1",
                    "name": "Going",
                    "entity_type_id": "topic",
                    "status": "purging",
                },
                "gone",
                "Going",
            ),
            (None, "gone", None),
        ],
    )
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_entity_status_tells_trash_from_gone(
        self,
        mock_ctx,
        mock_link_repo,
        mock_repo,
        lambda_context,
        item,
        expected_status,
        expected_name,
    ):
        """The Entities tab shows "In trash" for a trashed target, not a purged one."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.list_asset_relationships.return_value = [_link_row("rel-1", "aboutTopic", "e-1")]
        mock_link_repo.get.return_value = item

        response = handler(_event("GET", "/entities/assets/asset-1/relationships"), lambda_context)

        (link,) = json.loads(response["body"])["data"]["groups"][0]["links"]
        assert link["entityStatus"] == expected_status
        assert link["name"] == expected_name

    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_no_links_returns_structural_empty(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_repo.list_asset_relationships.return_value = []

        response = handler(_event("GET", "/entities/assets/asset-1/relationships"), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["groups"] == []
        assert data["pagination"]["hasMore"] is False

    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_cursor_pages_deterministically(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_asset_relationship.return_value = None
        mock_repo.list_asset_relationships.return_value = [
            _link_row("rel-b", "aboutTopic", "e-2"),
            _link_row("rel-a", "aboutTopic", "e-1"),
            _link_row("rel-c", "partOfEpisode", "e-3"),
        ]
        mock_link_repo.get.return_value = None

        def _get(path, query=None):
            event = _event("GET", path)
            event["queryStringParameters"] = query or {}
            return handler(event, lambda_context)

        page1 = json.loads(_get("/entities/assets/asset-1/relationships", {"limit": "2"})["body"])[
            "data"
        ]
        ids1 = [link["relationshipId"] for g in page1["groups"] for link in g["links"]]
        assert ids1 == ["rel-a", "rel-b"]  # sorted (type, created_at, id)
        assert page1["pagination"]["hasMore"] is True

        page2 = json.loads(
            _get(
                "/entities/assets/asset-1/relationships",
                {"limit": "2", "cursor": page1["pagination"]["nextCursor"]},
            )["body"]
        )["data"]
        ids2 = [link["relationshipId"] for g in page2["groups"] for link in g["links"]]
        assert ids2 == ["rel-c"]
        assert page2["pagination"]["hasMore"] is False


class TestGetAssetGraph:
    """The ⊞ modal feed — typed nodes, labeled edges, kinds filter."""

    def _graph_result(self):
        from domain.graph_models import GraphEdge, GraphNode, GraphResult

        return GraphResult(
            nodes=[
                GraphNode(id="asset-1", label="Asset", properties={"title": "Master.mov"}),
                GraphNode(id="e-t1", label="Entity", properties={"name": "Topic A"}),
                GraphNode(id="seg-1", label="Segment", properties={"name": "Shot 4"}),
                GraphNode(id="col-1", label="Collection", properties={"name": "Drop"}),
            ],
            edges=[
                GraphEdge(
                    id="edge-1",
                    source="asset-1",
                    target="e-t1",
                    label="aboutTopic",
                    properties={"confidence": 0.83},
                ),
                GraphEdge(
                    id="edge-2",
                    source="asset-1",
                    target="seg-1",
                    label="HAS_SEGMENT",
                    properties={"start": 12.0, "end": 18.5, "confidence": 0.9},
                ),
                GraphEdge(
                    id="edge-3",
                    source="asset-1",
                    target="col-1",
                    label="CONTAINS",
                    properties={},
                ),
            ],
        )

    @patch("routes.asset_relationships._get_graph_gateway")
    @patch("routes.asset_relationships.get_current_context")
    def test_typed_nodes_labeled_edges_time_anchoring(
        self, mock_ctx, mock_gateway_factory, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        gateway = MagicMock()
        gateway.get_asset_graph.return_value = self._graph_result()
        mock_gateway_factory.return_value = gateway

        response = handler(_event("GET", "/entities/assets/asset-1/graph"), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        kinds = {n["id"]: n["kind"] for n in data["nodes"]}
        # collection vertex dropped — the modal renders exactly three kinds
        assert kinds == {"asset-1": "asset", "e-t1": "entity", "seg-1": "segment"}
        names = {n["id"]: n["name"] for n in data["nodes"]}
        assert names["asset-1"] == "Master.mov"  # title fallback
        assert names["e-t1"] == "Topic A"

        edges = {e["id"]: e for e in data["edges"]}
        assert set(edges) == {"edge-1", "edge-2"}  # edge-3 pruned with its node
        assert edges["edge-1"]["label"] == "aboutTopic"
        assert edges["edge-1"]["timeAnchored"] is False
        assert edges["edge-2"]["timeAnchored"] is True
        assert edges["edge-2"]["range"] == {"start": 12.0, "end": 18.5}
        assert edges["edge-2"]["confidence"] == 0.9
        gateway.get_asset_graph.assert_called_once_with(
            asset_id="asset-1", tenant_id="tenant-1", depth=1
        )

    @patch("routes.asset_relationships._get_graph_gateway")
    @patch("routes.asset_relationships.get_current_context")
    def test_kinds_filter_prunes_nodes_and_edges(
        self, mock_ctx, mock_gateway_factory, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        gateway = MagicMock()
        gateway.get_asset_graph.return_value = self._graph_result()
        mock_gateway_factory.return_value = gateway

        event = _event("GET", "/entities/assets/asset-1/graph")
        event["queryStringParameters"] = {"kinds": "asset,entity"}
        response = handler(event, lambda_context)

        data = json.loads(response["body"])["data"]
        assert {n["kind"] for n in data["nodes"]} == {"asset", "entity"}
        assert [e["id"] for e in data["edges"]] == ["edge-1"]  # segment edge pruned

    @patch("routes.asset_relationships._get_graph_gateway")
    @patch("routes.asset_relationships.get_current_context")
    def test_unknown_kind_400(self, mock_ctx, mock_gateway_factory, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")

        event = _event("GET", "/entities/assets/asset-1/graph")
        event["queryStringParameters"] = {"kinds": "asset,banana"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 400
        mock_gateway_factory.return_value.get_asset_graph.assert_not_called()

    @patch("routes.asset_relationships._get_graph_gateway")
    @patch("routes.asset_relationships.get_current_context")
    def test_depth_out_of_bounds_400(self, mock_ctx, mock_gateway_factory, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")

        event = _event("GET", "/entities/assets/asset-1/graph")
        event["queryStringParameters"] = {"depth": "5"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 400

    @patch("routes.asset_relationships._get_graph_gateway")
    @patch("routes.asset_relationships.get_current_context")
    def test_empty_graph_returns_empty_arrays(self, mock_ctx, mock_gateway_factory, lambda_context):
        from api.handler import handler
        from domain.graph_models import GraphResult

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        gateway = MagicMock()
        gateway.get_asset_graph.return_value = GraphResult()
        mock_gateway_factory.return_value = gateway

        response = handler(_event("GET", "/entities/assets/asset-1/graph"), lambda_context)

        data = json.loads(response["body"])["data"]
        assert data["nodes"] == [] and data["edges"] == []


class TestAssetLinkIdempotency:
    """One asset->entity link per (type, target, time anchor), however often it is written.

    A per-interview materialiser wrote one asset->person row per person per interview
    (11 for each host of one programme) and every redrive added another full set,
    because each POST minted a fresh id and nothing checked for the link.
    """

    _EXISTING = {
        "relationship_id": "rel-existing",
        "relationship_type": "partOfEpisode",
        "source_id": "asset-1",
        "target_id": "e-ep1",
        "direction": "outgoing",
    }

    def _wire(self, mock_ctx, mock_link_repo):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row()] if t == "tenant-1" else []
        )
        mock_link_repo.get.return_value = {
            "entity_id": "e-ep1",
            "entity_type_id": "episode",
            "status": "active",
        }

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_the_id_is_derived_and_the_write_conditional(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler
        from domain.relationship_identity import relationship_id_for

        self._wire(mock_ctx, mock_link_repo)
        mock_repo.get_asset_relationship.return_value = None
        mock_repo.count_relationships_of_type.return_value = 0
        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: dict(self._EXISTING)
        )

        handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        kwargs = mock_repo.create_relationship.call_args.kwargs
        assert kwargs["if_absent"] is True
        assert kwargs["relationship_id"] == relationship_id_for(
            tenant_id="tenant-1",
            relationship_type="partOfEpisode",
            source_id="asset-1",
            target_id="e-ep1",
        )
        assert mock_publish.call_args.args[0].relationship_id == kwargs["relationship_id"]

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_a_replay_returns_200_with_the_link_and_writes_nothing(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        """Including for a constrained cardinality, where re-validating would count the
        existing link itself and refuse an idempotent retry with SCHEMA-024."""
        from api.handler import handler

        self._wire(mock_ctx, mock_link_repo)
        mock_repo.get_asset_relationship.return_value = dict(self._EXISTING)
        mock_repo.count_relationships_of_type.return_value = 1  # would trip many_to_one

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["relationshipId"] == "rel-existing"
        mock_repo.create_relationship.assert_not_called()
        mock_publish.assert_not_called()
        mock_repo.set_primary_asset_if_absent.assert_not_called()

    @patch("routes.asset_relationships.publish_event", create=True)
    @patch("routes.asset_relationships._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.asset_relationships.get_current_context")
    def test_losing_a_concurrent_race_converges_without_an_event(
        self, mock_ctx, mock_link_repo, mock_repo, mock_publish, lambda_context
    ):
        """Both writers read 'absent'; DynamoDB lets one put through. The loser answers
        with the winner's row and emits nothing, so the graph sees one creation."""
        from api.handler import handler

        self._wire(mock_ctx, mock_link_repo)
        mock_repo.get_asset_relationship.side_effect = [None, dict(self._EXISTING)]
        mock_repo.count_relationships_of_type.return_value = 0
        mock_repo.create_relationship.side_effect = committing(
            mock_publish, lambda *_a, **_k: None
        )  # condition lost

        response = handler(
            _event("POST", "/entities/assets/asset-1/relationships", body=_body()),
            lambda_context,
        )

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["relationshipId"] == "rel-existing"
        mock_publish.assert_not_called()
        mock_repo.set_primary_asset_if_absent.assert_not_called()
