"""POST /assets/previews: cards for the show_assets tool, posters for MCP clients only."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(body, family="claude"):
    headers = {"content-type": "application/json"}
    if family is not None:
        headers["X-MCP-Client"] = family
    return {
        "httpMethod": "POST",
        "path": "/assets/previews",
        "headers": headers,
        "pathParameters": {},
        "queryStringParameters": None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "r",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


_REPS = {
    "a1": [
        {"representation_id": "p1", "purposes": ["proxy/viewing"], "status": "active"},
        {"representation_id": "t1", "purposes": ["still/thumbnail"]},
    ],
    "a2": [{"representation_id": "t2", "purposes": ["still/thumbnail"]}],
}
_LOCS = {
    "t1": [
        {
            "entity_type": "location",
            "origin": "managed",
            "uri": "s3://d/tenant/tenant-1/a1/poster.jpg",
        }
    ],
    "t2": [
        {"entity_type": "location", "origin": "managed", "uri": "s3://d/tenant/OTHER/a2/poster.jpg"}
    ],
}


def _repo(repo):
    repo.find_meta_core.side_effect = lambda t, a: (
        {"asset_id": a, "title": a.upper()} if a in _REPS else None
    )
    repo.list_representations.side_effect = lambda t, a: _REPS[a]
    repo.get_representation_subtree.side_effect = lambda t, a, r: _LOCS.get(r, [])


def _signing():
    s = MagicMock(media_domain="m.example", key_pair_id="K1", private_key=object())
    return s


@patch(
    "shared_utilities.cloudfront_signer.signed_url",
    side_effect=lambda url, **kw: url + "?Signature=x",
)
@patch("api.routes.asset_previews.get_embed_signing")
@patch("api.routes.asset_previews._repository")
def test_cards_in_order_missing_listed_posters_only_for_this_tenant(
    repo, signing, _sign, lambda_context
):
    from api.handler import handler

    _repo(repo)
    signing.return_value = _signing()
    r = handler(_event({"assetIds": ["a2", "nope", "a1", "a1"]}), lambda_context)
    assert r["statusCode"] == 200
    data = json.loads(r["body"])["data"]
    assert [i["assetId"] for i in data["items"]] == ["a2", "a1"]  # order kept, duplicate dropped
    assert data["missing"] == ["nope"]
    assert data["items"][1]["status"] == "ready" and data["items"][0]["status"] == "unavailable"
    # a2's poster sits under another tenant's prefix: refused, the card still shows.
    assert data["embed"]["posters"] == [
        {
            "assetId": "a1",
            "url": "https://m.example/media/thumb/tenant/tenant-1/a1/poster.jpg?Signature=x",
        }
    ]
    assert "videoUrl" not in json.dumps(data)


@patch("api.routes.asset_previews.get_embed_signing")
@patch("api.routes.asset_previews._repository")
def test_no_posters_without_an_mcp_client(repo, signing, lambda_context):
    from api.handler import handler

    _repo(repo)
    signing.return_value = _signing()
    data = json.loads(handler(_event({"assetIds": ["a1"]}, family=None), lambda_context)["body"])[
        "data"
    ]
    assert "embed" not in data and signing.call_count == 0


@patch("api.routes.asset_previews.get_embed_signing", side_effect=RuntimeError("ssm down"))
@patch("api.routes.asset_previews._repository")
def test_a_failing_signer_still_returns_the_cards(repo, _signing_fn, lambda_context):
    from api.handler import handler

    _repo(repo)
    r = handler(_event({"assetIds": ["a1"]}), lambda_context)
    assert r["statusCode"] == 200 and "embed" not in json.loads(r["body"])["data"]


@pytest.mark.parametrize("ids", [[], [f"a{i}" for i in range(13)]])
def test_one_to_twelve_ids(ids, lambda_context):
    from api.handler import handler

    assert handler(_event({"assetIds": ids}), lambda_context)["statusCode"] in (400, 422)


def test_posters_expire_in_fifteen_minutes_and_never_reach_traces():
    import inspect

    from api.routes import asset_previews as route
    from domain.playback_embed import POSTER_TTL_SECONDS

    assert POSTER_TTL_SECONDS == 15 * 60
    assert "@tracer.capture_method(capture_response=False)" in inspect.getsource(route)


@patch(
    "shared_utilities.cloudfront_signer.signed_url",
    side_effect=lambda url, **kw: url + "?Signature=x",
)
@patch("api.routes.asset_previews.get_embed_signing")
@patch("api.routes.asset_previews._repository")
def test_asset_ids_survive_the_envelope_exactly(repo, signing, _sign, lambda_context):
    """Through the real handler and envelope: an id with underscores must come back as
    it went in, in the cards and in the posters (a dict keyed by id was camel-cased)."""
    from api.handler import handler

    aid = "01a14710d08d_664621bc4863"
    repo.find_meta_core.side_effect = lambda t, a: {"asset_id": a, "title": "T"}
    repo.list_representations.side_effect = lambda t, a: [
        {"representation_id": "t1", "purposes": ["still/thumbnail"]}
    ]
    repo.get_representation_subtree.side_effect = lambda t, a, r: [
        {
            "entity_type": "location",
            "origin": "managed",
            "uri": f"s3://d/tenant/tenant-1/{a}/poster.jpg",
        }
    ]
    signing.return_value = _signing()
    data = json.loads(handler(_event({"assetIds": [aid]}), lambda_context)["body"])["data"]
    assert data["items"][0]["assetId"] == aid
    assert data["embed"]["posters"][0]["assetId"] == aid


@patch("api.routes.asset_previews.get_embed_signing")
@patch("api.routes.asset_previews._repository")
def test_a_title_is_echoed_trimmed_and_absent_when_blank(repo, signing, lambda_context):
    """show_assets can head the grid with a collection's name; it is text only."""
    from api.handler import handler

    _repo(repo)
    signing.return_value = _signing()
    body = {"assetIds": ["a1"], "title": "  Launch picks  "}
    data = json.loads(handler(_event(body, family=None), lambda_context)["body"])["data"]
    assert data["title"] == "Launch picks"
    data = json.loads(
        handler(_event({"assetIds": ["a1"], "title": " "}, family=None), lambda_context)["body"]
    )["data"]
    assert "title" not in data
    bad = handler(_event({"assetIds": ["a1"], "title": "x" * 201}, family=None), lambda_context)
    assert bad["statusCode"] in (400, 422)
