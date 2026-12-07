"""Route test for the universal mentionable-directory endpoint."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401  (registers routes on the shared app)

from shared_utilities.directory import MentionCandidate


def _event(qs: dict) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/assets/comments/mentionable",
        "headers": {},
        "pathParameters": {},
        "queryStringParameters": qs or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "req",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _ctx():
    return MagicMock(tenant_id="tenant-1", user_id="user-1")


@patch("api.routes.directory.search_mentionable")
@patch("api.routes.directory.get_current_context")
def test_mentionable_returns_candidates(mock_ctx, mock_search, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_search.return_value = [
        MentionCandidate(kind="user", id="u1", display_name="Jane Doe", secondary="jane@x.com"),
    ]

    resp = handler(_event({"q": "jane"}), lambda_context)
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    items = data["items"] if isinstance(data, dict) else data
    assert items == [
        {"kind": "user", "id": "u1", "displayName": "Jane Doe", "secondary": "jane@x.com"}
    ]
    kwargs = mock_search.call_args.kwargs
    assert kwargs["query"] == "jane"
    assert kwargs["kind"] == "all"  # users + teams by default


@patch("api.routes.directory.search_mentionable")
@patch("api.routes.directory.get_current_context")
def test_mentionable_clamps_limit(mock_ctx, mock_search, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_search.return_value = []

    handler(_event({"limit": "999"}), lambda_context)
    assert mock_search.call_args.kwargs["limit"] == 50  # _MAX_LIMIT
