"""``GET /entities?q=`` carries a live-built interview's ``analysisStatus``.

Search-mode rows are entities-index documents. They carry the projected
``analysis_status`` keyword but no ``metadata``, so the browse page's badge (which
reads ``metadata.analysisStatus``) was missing on every ``?q=`` row.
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
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")


def _event(query: dict) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], (raw.get("data") if isinstance(raw, dict) else raw) or {}


@patch("routes.list_entities.get_current_context")
@patch("routes.list_entities._repository")
@patch("routes.list_entities.search_entities")
@patch("routes.thumbnail_resolution.asset_link_art", return_value={})
class TestSearchRowsCarryAnalysisStatus:
    def _wire(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get_entity_types.return_value = []
        mock_repo.list_entity_types.return_value = []

    def test_index_status_lands_in_metadata(self, _links, mock_search, mock_repo, mock_ctx):
        self._wire(mock_ctx, mock_repo)
        mock_search.return_value = [
            {
                "entity_id": "iv-1",
                "entity_type_id": "interview",
                "name": "Chip outlook",
                "status": "active",
                "analysis_status": "live",
            },
            {"entity_id": "p-1", "entity_type_id": "person", "name": "A", "status": "active"},
        ]

        status, data = _call(_event({"q": "chip"}))

        assert status == 200, data
        interview, person = data["items"]
        assert interview["metadata"] == {"analysisStatus": "live"}
        assert "analysisStatus" not in person["metadata"]
        assert "analysisStatus" not in interview

    def test_a_browse_row_carries_the_index_status_too(
        self, _links, mock_search, mock_repo, mock_ctx
    ):
        """Browse reads the search projection as well (newest first, OpenSearch-paged),
        so its rows are index documents and the badge comes from the same keyword."""
        self._wire(mock_ctx, mock_repo)
        row = {
            "entity_id": "iv-1",
            "entity_type_id": "interview",
            "name": "Chip outlook",
            "status": "active",
            "analysis_status": "final",
        }
        with patch("routes.list_entities.browse_entities", return_value=([row], None)) as browse:
            status, data = _call(_event({"type": "interview"}))

        assert status == 200, data
        browse.assert_called_once()
        assert data["items"][0]["metadata"] == {"analysisStatus": "final"}
        mock_search.assert_not_called()
