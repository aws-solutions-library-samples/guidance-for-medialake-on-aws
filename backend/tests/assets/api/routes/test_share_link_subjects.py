"""POST /assets/{id}/share-links — the link's subject.

A link shares this asset by default, or an ``asset_segment`` of it. Its subject is stored
in the canonical ref shape with its canonical key, so a segment link names exactly the
moment shared. Another asset, an entity or a malformed ref is refused.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

from shared_utilities.refs import parse_ref, ref_key


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(body):
    return {
        "httpMethod": "POST",
        "path": "/assets/a1/share-links",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"asset_id": "a1"},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


SEGMENT = {
    "kind": "asset_segment",
    "assetId": "a1",
    "extent": {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": 12000, "rate": 1000},
            "duration": {"value": 3500, "rate": 1000},
        },
    },
}


def _post(body, lambda_context):
    from api.handler import handler

    with (
        patch("api.routes.manage_share_links._repository") as repo,
        patch("api.routes.manage_share_links.get_current_context") as ctx,
    ):
        ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", is_admin=True)
        repo.find_meta_core.return_value = {"asset_id": "a1", "status": "active"}
        resp = handler(_event(body), lambda_context)
        return resp, repo


def _stored_link(repo):
    (_, _, update), _ = repo.update_meta_core.call_args
    return update["share_links"][-1]


def test_defaults_to_the_whole_asset(lambda_context):
    resp, repo = _post({}, lambda_context)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["subject"] == {"kind": "asset", "assetId": "a1"}
    assert data["subjectKey"] == "ASSET#a1"
    assert _stored_link(repo)["subject_key"] == "ASSET#a1"


def test_shares_a_segment_of_this_asset(lambda_context):
    resp, repo = _post({"subject": SEGMENT, "allowDownload": False}, lambda_context)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["subject"] == SEGMENT
    assert data["subjectKey"] == ref_key(parse_ref(SEGMENT))
    assert data["allowDownload"] is False
    stored = _stored_link(repo)
    assert stored["subject"] == SEGMENT
    assert stored["subject_key"].startswith("ASEG#a1#T#")


@pytest.mark.parametrize(
    "subject",
    [
        {**SEGMENT, "assetId": "other"},
        {"kind": "asset", "assetId": "other"},
        {"kind": "entity", "entityId": "e1"},
        {"kind": "asset_segment", "assetId": "a1", "extent": {"kind": "page_range"}},
    ],
    ids=["segment-of-another-asset", "another-asset", "entity", "malformed"],
)
def test_refuses_a_subject_that_is_not_this_asset(subject, lambda_context):
    resp, repo = _post({"subject": subject}, lambda_context)
    assert resp["statusCode"] == 400
    repo.update_meta_core.assert_not_called()
