"""``GET /entities`` refuses a query parameter it does not implement.

This route already refuses to guess for an unknown ``relationshipType``, on the grounds that
"a broken constraint that returns everything is the worst outcome for a picker". An
unrecognised KEY is the same failure one level up, and it was found live: during a
cross-deployment comparison, ``GET /entities?assetId=<real id>`` returned the tenant's entire
entity list — and so did ``?assetId=does-not-exist``. Both read as a per-asset answer at the
call site and neither was one, which is how an environment-wide count of 1000 entities got
mistaken for one programme's 45.

There is no per-asset entity filter on this endpoint. Refusing says so; ignoring does not.

The frontend's ``entityListParams`` sends exactly ``type`` / ``q`` / ``identityKind`` /
``verificationState`` / ``lifecycleState`` plus paging, so nothing it sends is refused — the
tests below pin that, because it is the compatibility question this change turns on.

Cross-deployment parity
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


def _browse_cursor() -> str:
    """A valid signed cursor for the unfiltered browse this test sends."""
    from routes.browse_cursor import browse_binding, encode_browse_cursor
    from routes.list_entities import _BROWSE_ORDER

    # The browse order is part of the binding, so a cursor minted under another order
    # (the old name-sorted one) is refused.
    return encode_browse_cursor(
        ["2026-11-17T00:00:00.000000Z", "e1"],
        binding=browse_binding("tenant-1", "user-1", {"_order": _BROWSE_ORDER}),
    )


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


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], raw


@patch("routes.list_entities.get_current_context")
@patch("routes.list_entities._repository")
@patch("routes.thumbnail_resolution.asset_link_art")
class TestUnknownQueryParametersAreRefused:
    @pytest.fixture(autouse=True)
    def _browse(self):
        with patch("routes.list_entities.browse_entities") as browse:
            self.browse = browse
            yield

    def _wire(self, mock_ctx, mock_repo, mock_links):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        self.browse.return_value = ([], None)
        mock_repo.get_entity_types.return_value = []
        mock_repo.list_entity_types.return_value = []
        mock_links.return_value = {}

    def test_the_assetid_that_looked_like_a_filter_is_now_a_400(
        self, mock_links, mock_repo, mock_ctx
    ):
        self._wire(mock_ctx, mock_repo, mock_links)

        status, body = _call(_event({"assetId": "01a0c49402f9_9e274bfde583"}))

        assert status == 400, body
        assert "assetId" in json.dumps(body)

    def test_the_refusal_names_what_is_accepted(self, mock_links, mock_repo, mock_ctx):
        """So the caller can fix it without reading the source."""
        self._wire(mock_ctx, mock_repo, mock_links)

        _, body = _call(_event({"assetId": "x"}))

        text = json.dumps(body)
        for accepted in ("lifecycleState", "identityKind", "verificationState", "type"):
            assert accepted in text

    def test_it_does_not_quietly_return_the_whole_tenant(self, mock_links, mock_repo, mock_ctx):
        """The measured failure: a bogus filter returned the same rows as no filter."""
        self._wire(mock_ctx, mock_repo, mock_links)

        _call(_event({"assetId": "does-not-exist"}))

        self.browse.assert_not_called()

    def test_several_unknown_keys_are_all_named(self, mock_links, mock_repo, mock_ctx):
        self._wire(mock_ctx, mock_repo, mock_links)

        _, body = _call(_event({"assetId": "x", "nonsense": "y"}))

        text = json.dumps(body)
        assert "assetId" in text and "nonsense" in text


@patch("routes.list_entities.get_current_context")
@patch("routes.list_entities._repository")
@patch("routes.thumbnail_resolution.asset_link_art")
class TestEveryParameterTheFrontendSendsIsStillAccepted:
    @pytest.fixture(autouse=True)
    def _browse(self):
        with patch("routes.list_entities.browse_entities") as browse:
            self.browse = browse
            yield

    """The compatibility half. If any of these regressed to a 400 the entities grid would
    break, so they are pinned rather than assumed."""

    def _wire(self, mock_ctx, mock_repo, mock_links):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        self.browse.return_value = ([], None)
        mock_repo.get_entity_types.return_value = []
        mock_repo.list_entity_types.return_value = []
        mock_links.return_value = {}

    @pytest.mark.parametrize(
        "query",
        [
            {},
            {"pageSize": "100"},
            {"cursor": "__SIGNED__"},
            {"type": "interview"},
            {"status": "active"},
            {"identityKind": "real"},
            {"verificationState": "verified"},
            {"lifecycleState": "draft"},
            # exactly what entityListParams builds, all at once
            {
                "type": "person",
                "identityKind": "real",
                "verificationState": "verified",
                "lifecycleState": "active",
                "pageSize": "100",
            },
        ],
    )
    def test_accepted(self, mock_links, mock_repo, mock_ctx, query):
        self._wire(mock_ctx, mock_repo, mock_links)
        if query.get("cursor") == "__SIGNED__":
            query = {"cursor": _browse_cursor()}

        status, body = _call(_event(query))

        assert status == 200, body
