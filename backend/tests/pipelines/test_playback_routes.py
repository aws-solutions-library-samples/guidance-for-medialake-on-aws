"""Playback query surface tests (pinned sort)."""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock, patch

import pytest

TENANT_ID = "tenant-test"
EXEC = "pipe-abc-0001"


def _set_context():
    from shared_utilities.request_context import RequestContext, set_request_context

    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id="user-test"))


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _make_event(path: str, query_params: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": {"executionId": EXEC},
        "queryStringParameters": query_params,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "GET",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture()
def app():
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    from pipelines.api.routes.playback import register_playback_routes
    from shared_utilities import register_exception_handlers

    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    register_playback_routes(resolver)
    _set_context()
    yield resolver
    _clear_context()


def _resolve(resolver, event) -> dict:
    response = resolver.resolve(event, {})
    body = response.get("body", "")
    parsed = json.loads(body) if body else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


class TestPlaybackReadGateway:
    """infra/playback_read — tenant guard, pinned sort, cursor semantics."""

    def test_timeline_sort_is_pinned_per_spec(self):
        from infra.playback_read import TIMELINE_SORT

        assert TIMELINE_SORT[0] == {"@timestamp": {"order": "asc"}}
        # Missing execution_sequence sorts FIRST (G7): non-SFN lifecycle
        # events precede same-timestamp SFN events.
        assert TIMELINE_SORT[1]["execution_sequence"]["missing"] == "_first"
        assert TIMELINE_SORT[2] == {"event_id": {"order": "asc"}}

    def test_search_events_is_tenant_and_execution_guarded(self):
        from infra.playback_read import search_events

        client = MagicMock()
        client.search.return_value = {"hits": {"hits": []}}
        with patch("infra.playback_read._get_client", return_value=client):
            events, cursor = search_events(TENANT_ID, EXEC)
        assert events == []
        assert cursor is None
        must = client.search.call_args.kwargs["body"]["query"]["bool"]["must"]
        assert {"term": {"tenant_id": TENANT_ID}} in must
        assert {"term": {"execution_id": EXEC}} in must
        assert client.search.call_args.kwargs["index"] == ("ml-pipeline-execution-events-read")

    def test_cursor_round_trip_only_on_full_pages(self):
        from infra.playback_read import search_events

        client = MagicMock()
        hits = [
            {"_source": {"event_id": f"e{i}"}, "sort": ["2026-08-08", i, f"e{i}"]} for i in range(2)
        ]
        client.search.return_value = {"hits": {"hits": hits}}
        with patch("infra.playback_read._get_client", return_value=client):
            _events, cursor = search_events(TENANT_ID, EXEC, limit=2)
        assert cursor is not None
        assert json.loads(base64.b64decode(cursor)) == ["2026-08-08", 1, "e1"]
        # Partial page → no next cursor.
        with patch("infra.playback_read._get_client", return_value=client):
            _events, cursor = search_events(TENANT_ID, EXEC, limit=5)
        assert cursor is None

    def test_state_read_is_tenant_guarded(self):
        from infra.playback_read import get_state_document

        client = MagicMock()
        client.search.return_value = {"hits": {"hits": []}}
        with patch("infra.playback_read._get_client", return_value=client):
            assert get_state_document(TENANT_ID, EXEC) is None
        must = client.search.call_args.kwargs["body"]["query"]["bool"]["must"]
        assert {"term": {"tenant_id": TENANT_ID}} in must


class TestPlaybackStateRoute:
    def test_returns_state_document(self, app):
        state_doc = {
            "tenant_id": TENANT_ID,
            "execution_id": EXEC,
            "status": "running",
            "status_category": "active",
            "playback": {"coverage": "none"},
        }
        with patch("pipelines.api.routes.playback.get_state_document", return_value=state_doc):
            result = _resolve(app, _make_event(f"/pipelines/executions/{EXEC}/playback/state"))
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["executionId"] == EXEC
        assert data["statusCategory"] == "active"
        assert data["playback"]["coverage"] == "none"

    def test_absent_state_is_404(self, app):
        with patch("pipelines.api.routes.playback.get_state_document", return_value=None):
            result = _resolve(app, _make_event(f"/pipelines/executions/{EXEC}/playback/state"))
        assert result["statusCode"] == 404

    def test_search_unavailable_is_503(self, app):
        from infra.search_client import SearchUnavailableError

        with patch(
            "pipelines.api.routes.playback.get_state_document",
            side_effect=SearchUnavailableError(),
        ):
            result = _resolve(app, _make_event(f"/pipelines/executions/{EXEC}/playback/state"))
        assert result["statusCode"] == 503


class TestPlaybackEventsRoute:
    def test_returns_paginated_timeline(self, app):
        events = [{"event_id": "e1", "event_type": "step.started"}]
        with patch(
            "pipelines.api.routes.playback.search_events", return_value=(events, "cursor-1")
        ) as mock_search:
            result = _resolve(
                app,
                _make_event(
                    f"/pipelines/executions/{EXEC}/playback/events",
                    query_params={"pageSize": "50"},
                ),
            )
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["items"][0]["eventType"] == "step.started"
        assert data["pagination"]["nextCursor"] == "cursor-1"
        assert data["pagination"]["hasMore"] is True
        assert mock_search.call_args.kwargs["limit"] == 50

    def test_empty_timeline_is_a_page_not_an_error(self, app):
        """State-without-events tolerance — an empty page, never 404."""
        with patch("pipelines.api.routes.playback.search_events", return_value=([], None)):
            result = _resolve(app, _make_event(f"/pipelines/executions/{EXEC}/playback/events"))
        assert result["statusCode"] == 200
        assert result["body"]["data"]["items"] == []
        assert result["body"]["data"]["pagination"]["hasMore"] is False

    def test_filters_flow_through(self, app):
        with patch(
            "pipelines.api.routes.playback.search_events", return_value=([], None)
        ) as mock_search:
            _resolve(
                app,
                _make_event(
                    f"/pipelines/executions/{EXEC}/playback/events",
                    query_params={
                        "eventTypes": "step.failed,execution.failed",
                        "redriveEpoch": "1",
                    },
                ),
            )
        kwargs = mock_search.call_args.kwargs
        assert kwargs["event_types"] == ["step.failed", "execution.failed"]
        assert kwargs["redrive_epoch"] == 1

    def test_page_size_is_clamped(self, app):
        with patch(
            "pipelines.api.routes.playback.search_events", return_value=([], None)
        ) as mock_search:
            _resolve(
                app,
                _make_event(
                    f"/pipelines/executions/{EXEC}/playback/events",
                    query_params={"pageSize": "999999"},
                ),
            )
        assert mock_search.call_args.kwargs["limit"] == 1000
