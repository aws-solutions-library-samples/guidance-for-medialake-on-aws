"""``GET /entities`` carries the cue for every card on the page.

An entity card whose art is a playable primary asset arms an inline player, and the
player has to open where that entity actually SITS inside the asset — an interview's card
on the interview, not on the programme's first frame. The detail route resolved that edge
from DynamoDB; the LIST did not carry it at all, so every card on the entities page
started at 0 while the same entity's detail header started in the right place.

The list resolves it through the art batch (``asset_link_art``), which already reads the
projection document that holds the link's type and metadata. That is the property these
rows exist to hold: the cue must arrive for a whole page in the SAME query the art does,
because a per-row lookup would be one request per card.

Interview page
"""

from __future__ import annotations

import json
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


def _event(query: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _row(entity_id: str, primary: str | None = "asset-1") -> dict:
    return {
        "entity_id": entity_id,
        "entity_type_id": "interview",
        "name": "IRONWOOD FOUNDRY results beat and chip sector outlook",
        "status": "active",
        "primary_asset_id": primary,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], (raw.get("data") if isinstance(raw, dict) else raw) or {}


@patch("routes.list_entities.get_current_context")
@patch("routes.list_entities._repository")
@patch("routes.thumbnail_resolution.asset_link_art")
class TestListCarriesTheCue:
    @pytest.fixture(autouse=True)
    def _browse(self):
        with patch("routes.list_entities.browse_entities") as browse:
            self.browse = browse
            yield

    def _wire(self, mock_ctx, mock_repo, rows):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        self.browse.return_value = (rows, None)
        mock_repo.get_entity_types.return_value = []
        mock_repo.list_entity_types.return_value = []

    def test_a_playable_primary_with_a_timed_edge_cues_the_card(
        self, mock_links, mock_repo, mock_ctx
    ):
        self._wire(mock_ctx, mock_repo, [_row("iv-1")])
        mock_links.return_value = {
            "iv-1": {
                "thumbnail": "/media/thumb/t/asset-1/320.webp",
                "asset_type": "video",
                "relationship_id": "rel-9",
                "relationship_type": "contains-interview",
                # VERBATIM producer timecode — the client parses it.
                "start_time": "00:09:29.219",
                "end_time": "00:10:22.679",
            }
        }

        status, data = _call(_event({"type": "interview"}))

        assert status == 200, data
        item = data["items"][0]
        assert item["thumbnailAssetType"] == "video"
        assert item["primaryAssetEdge"] == {
            "relationshipId": "rel-9",
            "relationshipType": "contains-interview",
            "startTime": "00:09:29.219",
            "endTime": "00:10:22.679",
            "guestStartTime": None,
            "parts": None,
        }

    def test_the_guest_start_and_parts_ride_the_cue(self, mock_links, mock_repo, mock_ctx):
        """An interview card opens at the guest's first turn and draws its parts."""
        self._wire(mock_ctx, mock_repo, [_row("iv-1")])
        mock_links.return_value = {
            "iv-1": {
                "thumbnail": "/t.webp",
                "asset_type": "video",
                "relationship_id": "rel-9",
                "relationship_type": "contains-interview",
                "start_time": "00:02:42.000",
                "end_time": "00:05:51.000",
                "guest_start_time": "00:03:05.120",
                "parts": [
                    {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
                    {"startTime": "00:04:30.000", "endTime": "00:05:51.000"},
                ],
            }
        }

        _status, data = _call(_event({"type": "interview"}))

        edge = data["items"][0]["primaryAssetEdge"]
        assert edge["guestStartTime"] == "00:03:05.120"
        assert edge["parts"] == [
            {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
            {"startTime": "00:04:30.000", "endTime": "00:05:51.000"},
        ]

    def test_no_edge_means_no_cue_rather_than_a_fabricated_one(
        self, mock_links, mock_repo, mock_ctx
    ):
        """A primary asset reached without a link (a human override) has no position to
        report, and the card must play from the top rather than from an invented offset."""
        self._wire(mock_ctx, mock_repo, [_row("iv-1")])
        mock_links.return_value = {
            "iv-1": {"thumbnail": "/t.webp", "asset_type": "video", "relationship_id": None}
        }

        _status, data = _call(_event({"type": "interview"}))

        assert data["items"][0].get("primaryAssetEdge") is None

    def test_an_entity_with_no_primary_asset_carries_no_cue(self, mock_links, mock_repo, mock_ctx):
        self._wire(mock_ctx, mock_repo, [_row("iv-1", primary=None)])
        mock_links.return_value = {}

        _status, data = _call(_event({"type": "interview"}))

        assert data["items"][0].get("primaryAssetEdge") is None

    def test_the_whole_page_is_resolved_in_ONE_batch(self, mock_links, mock_repo, mock_ctx):
        """The cue rides the art batch. A per-row lookup would be one request per card,
        which is the reason this is resolved here at all."""
        rows = [_row(f"iv-{i}", primary=f"asset-{i}") for i in range(25)]
        self._wire(mock_ctx, mock_repo, rows)
        mock_links.return_value = {
            f"iv-{i}": {
                "thumbnail": None,
                "asset_type": "video",
                "relationship_id": f"rel-{i}",
                "relationship_type": "contains-interview",
                "start_time": i * 10,
                "end_time": None,
            }
            for i in range(25)
        }

        _status, data = _call(_event({"type": "interview"}))

        assert mock_links.call_count == 1
        assert len(mock_links.call_args.args[1]) == 25
        cues = [item["primaryAssetEdge"]["startTime"] for item in data["items"]]
        assert cues == [i * 10 for i in range(25)]


class TestListCarriesMetadata:
    """List rows come from the search projection, which has no metadata; the route
    reads it back so cards show their columns (test deployment: a location's "Location type —")."""

    def test_rows_get_their_production_metadata(self):
        from routes import list_entities

        repo = MagicMock()
        repo.metadata_many.return_value = {"e1": {"ns": {"country": "France"}}}
        with patch.object(list_entities, "_repository", repo):
            out = list_entities._with_metadata("t1", [{"entity_id": "e1"}, {"entity_id": "e2"}])
        assert out[0]["metadata"] == {"ns": {"country": "France"}}
        assert "metadata" not in out[1]
        repo.metadata_many.assert_called_once_with("t1", ["e1", "e2"])

    def test_a_failed_read_leaves_the_page_unchanged(self):
        from routes import list_entities

        repo = MagicMock()
        repo.metadata_many.side_effect = RuntimeError("dynamodb down")
        items = [{"entity_id": "e1"}]
        with patch.object(list_entities, "_repository", repo):
            assert list_entities._with_metadata("t1", items) == items
