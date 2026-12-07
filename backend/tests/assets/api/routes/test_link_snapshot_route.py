"""GET /assets/{asset_id}/link-snapshot: the asset as an entity relationship shows it.

The entities read plane calls this (signed, ``assets:read``) for the display and the
predicate values of an asset-sourced relationship. Pinned: the snapshot is built from
the asset's own records, predicate keys are returned exactly as requested (no case
conversion), a gone asset is 404, and a malformed ``fields`` is 400.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

_TENANT = "tnt_0123456789abcdef"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(asset_id: str, fields: str | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": f"/assets/{asset_id}/link-snapshot",
        "headers": {},
        "pathParameters": {},
        "queryStringParameters": {"fields": fields} if fields is not None else {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": _TENANT, "sub": "svc"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }


@pytest.fixture
def repo():
    with (
        patch("api.routes.link_snapshot._repository") as repository,
        patch(
            "api.routes.link_snapshot.get_current_context",
            return_value=MagicMock(tenant_id=_TENANT, user_id="svc"),
        ),
    ):
        yield repository


def _call(event, lambda_context) -> tuple[int, dict]:
    from api.handler import handler

    response = handler(event, lambda_context)
    return response["statusCode"], json.loads(response["body"])


def test_returns_the_snapshot_with_predicate_keys_untouched(repo, lambda_context):
    rows = [{"SK": "ASSET", "title": "Sunset", "asset_type": "image", "status": "active"}]
    repo.get_asset_tree.return_value = rows
    snapshot = {"display": {"title": "Sunset"}, "predicates": {"contentDate": "2026-01-01"}}
    with (
        patch("api.routes.link_snapshot.assemble_tree", return_value={"title": "Sunset"}),
        patch("api.routes.link_snapshot.build_link_snapshot", return_value=snapshot) as build,
    ):
        status, body = _call(_event("a-1", "contentDate,title"), lambda_context)

    assert status == 200
    assert body["data"] == snapshot
    repo.get_asset_tree.assert_called_once_with(_TENANT, "a-1")
    assert build.call_args.args == ({"title": "Sunset"}, rows, ["contentDate", "title"])


def test_a_gone_asset_is_404(repo, lambda_context):
    repo.get_asset_tree.return_value = []
    status, _ = _call(_event("a-1"), lambda_context)
    assert status == 404


def test_a_malformed_field_name_is_400(repo, lambda_context):
    status, _ = _call(_event("a-1", "ok,bad name"), lambda_context)
    assert status == 400
    repo.get_asset_tree.assert_not_called()
