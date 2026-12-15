"""GET /search/rule-fields — the catalog a collection rule is authored against."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.search.api.routes.test_content_search_route import _api_event

_AUTHORIZER_ROOT = Path(__file__).resolve().parents[4] / "src" / "auth" / "custom_authorizer"


def _get(query: dict | None):
    from handler import app

    return app.resolve(_api_event("GET", "/search/rule-fields", query=query), None)


@pytest.mark.parametrize("target", ["asset", "entity"])
def test_returns_the_catalog_for_the_target(target):
    resp = _get({"target": target})
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["target"] == target
    assert data["schemaVersion"] == 1
    assert data["limits"] == {"maxDepth": 5, "maxLeafClauses": 20}
    ids = [f["fieldId"] for f in data["fields"]]
    assert ids == sorted(ids) and ids
    first = data["fields"][0]
    assert set(first) == {"fieldId", "type", "operators"}


def test_asset_fields_carry_types_and_operators():
    fields = {
        f["fieldId"]: f for f in json.loads(_get({"target": "asset"})["body"])["data"]["fields"]
    }
    assert fields["created_at"] == {
        "fieldId": "created_at",
        "type": "date",
        "operators": ["exists", "range"],
    }
    assert fields["tags"]["operators"] == ["exists", "in"]
    assert "representations" not in fields and "access.collection_ids" not in fields


@pytest.mark.parametrize(
    "query", [None, {}, {"target": ""}, {"target": "segment"}, {"target": "Asset"}]
)
def test_a_missing_or_unknown_target_is_a_validation_error(query):
    resp = _get(query)
    assert resp["statusCode"] == 400
    assert "target" in resp["body"]


def test_the_route_requires_the_search_read_permission():
    sys.path.insert(0, str(_AUTHORIZER_ROOT))
    try:
        from route_permissions import get_required_permission

        assert get_required_permission("GET", "search/rule-fields") == "search:read"
    finally:
        sys.path.remove(str(_AUTHORIZER_ROOT))
