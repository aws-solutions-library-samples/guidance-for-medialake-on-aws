"""``GET /entities/{id}`` carries the edge behind the primary asset — ``primaryAssetEdge``.

The Interview Entity Page cues its feature video to the interview's start. That start
lives on the asset -> interview ``contains-interview`` EDGE (the pipeline writes
``startTime`` / ``endTime`` there), not on the entity, and the detail header must
learn it without a fourth page-open read — the page's read set is pinned exactly.
So the detail route resolves it: one bounded ``RELIN#`` prefix query on the entity's
own incoming rows, never the asset's list.

Interview page
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(entity_id: str) -> dict:
    return {
        "httpMethod": "GET",
        "path": f"/entities/{entity_id}",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _entity(entity_id: str = "iv-1", **overrides) -> dict:
    item = {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "interview",
        "name": "Budget interview",
        "status": "active",
        "primary_asset_id": "asset-1",
    }
    item.update(overrides)
    return item


def _edge(rel_id: str, source_id: str, rel_type: str = "contains-interview", **metadata) -> dict:
    return {
        "relationship_id": rel_id,
        "relationship_type": rel_type,
        "source_id": source_id,
        "target_id": "iv-1",
        "metadata": metadata,
        "created_at": "2026-01-01T00:00:00Z",
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


@patch("routes.get_entity.resolve_entity_art", return_value={})
@patch("routes.get_entity._repository")
@patch("routes.get_entity.get_current_context")
class TestPrimaryAssetEdge:
    def test_the_edge_from_the_primary_asset_rides_the_detail(self, mock_ctx, mock_repo, _art):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.return_value = [
            # Another asset's edge — not the primary, must be ignored.
            _edge("r-other", "asset-9", startTime=Decimal("5")),
            _edge("r-1", "asset-1", startTime=Decimal("1832.5"), endTime=Decimal("2410")),
        ]

        status, body = _call(_event("iv-1"))

        assert status == 200
        assert body["primaryAssetId"] == "asset-1"
        assert body["primaryAssetEdge"] == {
            "relationshipId": "r-1",
            "relationshipType": "contains-interview",
            # Decimal in, float out — JSON has no Decimal and the client parses seconds.
            "startTime": 1832.5,
            "endTime": 2410.0,
        }
        # ONE bounded query on the entity's own incoming rows — never the asset's list.
        mock_repo.list_incoming_relationships.assert_called_once_with("tenant-1", "iv-1")

    def test_the_earliest_timed_edge_wins_among_several(self, mock_ctx, mock_repo, _art):
        """A person who speaks eleven times is eleven edges from the same asset; the
        header cues to the FIRST appearance and the asset section lists the rest."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity(entity_type_id="person")
        mock_repo.list_incoming_relationships.return_value = [
            _edge("r-untimed", "asset-1", "has-participant"),
            _edge("r-late", "asset-1", "has-participant", startTime="900"),
            _edge("r-early", "asset-1", "has-participant", startTime=Decimal("120")),
        ]

        _status, body = _call(_event("iv-1"))

        assert body["primaryAssetEdge"]["relationshipId"] == "r-early"
        assert body["primaryAssetEdge"]["startTime"] == 120.0

    def test_an_untimed_edge_still_names_the_relationship(self, mock_ctx, mock_repo, _art):
        """The header then plays from 0 — what it did before — but the caller can see
        the primary IS linked and by what type."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.return_value = [_edge("r-1", "asset-1")]

        _status, body = _call(_event("iv-1"))

        # The envelope serialises with exclude_none, so the two null times are absent
        # keys rather than nulls — same as every other optional field on this response.
        assert body["primaryAssetEdge"] == {
            "relationshipId": "r-1",
            "relationshipType": "contains-interview",
        }

    def test_the_guest_start_and_parts_ride_the_detail(self, mock_ctx, mock_repo, _art):
        """The interview page opens "From the guest" and draws the interview's parts."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.return_value = [
            _edge(
                "r-1",
                "asset-1",
                startTime="00:02:42.000",
                endTime="00:05:51.000",
                guestStartTime="00:03:05.120",
                parts=[
                    {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
                    {"startTime": Decimal("270"), "endTime": Decimal("351")},
                    {"startTime": "not a time", "endTime": "00:06:00.000"},
                ],
            )
        ]

        _status, body = _call(_event("iv-1"))

        edge = body["primaryAssetEdge"]
        assert edge["guestStartTime"] == "00:03:05.120"
        # An unreadable part is dropped; DynamoDB numbers come back as floats.
        assert edge["parts"] == [
            {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
            {"startTime": 270.0, "endTime": 351.0},
        ]

    def test_parts_are_capped_at_sixteen(self, mock_ctx, mock_repo, _art):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.return_value = [
            _edge(
                "r-1",
                "asset-1",
                startTime=Decimal("0"),
                parts=[{"startTime": i * 10, "endTime": i * 10 + 5} for i in range(20)],
            )
        ]

        _status, body = _call(_event("iv-1"))

        assert len(body["primaryAssetEdge"]["parts"]) == 16

    def test_no_primary_asset_means_no_query_and_null(self, mock_ctx, mock_repo, _art):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity(primary_asset_id=None)

        _status, body = _call(_event("iv-1"))

        assert body.get("primaryAssetEdge") is None
        mock_repo.list_incoming_relationships.assert_not_called()

    def test_a_primary_with_no_edge_from_it_is_null(self, mock_ctx, mock_repo, _art):
        """A human-overridden primary need not be linked at all."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.return_value = [_edge("r-x", "asset-9")]

        _status, body = _call(_event("iv-1"))

        assert body.get("primaryAssetEdge") is None

    def test_a_failing_edge_read_degrades_rather_than_failing_the_detail(
        self, mock_ctx, mock_repo, _art
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_incoming_relationships.side_effect = RuntimeError("dynamo down")

        status, body = _call(_event("iv-1"))

        assert status == 200
        assert body["entityId"] == "iv-1"
        assert body.get("primaryAssetEdge") is None
