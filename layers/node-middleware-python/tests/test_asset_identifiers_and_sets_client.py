"""AssetAccessor: identifier lookups and producer-owned relationship sets.

The wire is ``backend/src/assets/api/routes/manage_identifiers.py`` and
``manage_relationship_sets.py``: a lookup answers every value under its own spelling, and a
failure of either call must surface — "the lookup failed" is not "nothing carries it".
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from node_middleware.assets import AssetAccessor


def _response(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def _accessor(http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=http,
        asset_service_url="https://asset-service.internal/",
    )


def test_a_lookup_maps_each_value_to_its_assets():
    http = MagicMock()
    http.post.return_value = _response(
        200,
        {
            "data": {
                "scope": "clip-name",
                "results": [
                    {"value": "A001C003", "assetIds": ["clip-1"]},
                    {"value": "B002", "assetIds": []},
                ],
            }
        },
    )
    found = _accessor(http).lookup_identifiers("clip-name", ["A001C003", "B002", "A001C003", " "])
    assert found == {"A001C003": ["clip-1"], "B002": []}
    url = http.post.call_args.args[0]
    assert url == "https://asset-service.internal/v1/assets/identifiers/lookup"
    # Distinct and non-blank: the duplicate and the blank never reach the service.
    assert http.post.call_args.kwargs["json"] == {
        "scope": "clip-name",
        "values": ["A001C003", "B002"],
    }


def test_a_lookup_of_more_than_five_hundred_values_is_batched():
    http = MagicMock()
    http.post.side_effect = lambda url, json: _response(
        200, {"data": {"results": [{"value": v, "assetIds": []} for v in json["values"]]}}
    )
    found = _accessor(http).lookup_identifiers("reel", [f"r{i}" for i in range(1201)])
    assert len(found) == 1201
    assert [len(c.kwargs["json"]["values"]) for c in http.post.call_args_list] == [500, 500, 201]


def test_a_value_with_surrounding_space_is_answered_under_the_spelling_given():
    # The service strips request strings (BaseRequest), so it answers " A001 " as
    # "A001" — seen live. The caller still finds its answer by what it sent.
    http = MagicMock()
    http.post.return_value = _response(
        200, {"data": {"results": [{"value": "A001", "assetIds": ["clip-1"]}]}}
    )
    found = _accessor(http).lookup_identifiers("reel", [" A001 ", "A001"])
    assert found == {" A001 ": ["clip-1"], "A001": ["clip-1"]}
    assert http.post.call_args.kwargs["json"]["values"] == ["A001"]


def test_a_failed_lookup_raises_rather_than_answering_nothing():
    http = MagicMock()
    http.post.return_value = _response(403, {"error": {"message": "Access denied"}})
    with pytest.raises(
        RuntimeError, match="lookup_identifiers failed with status 403: Access denied"
    ):
        _accessor(http).lookup_identifiers("reel", ["A001"])


def test_a_relationship_set_is_a_put_of_the_whole_set():
    http = MagicMock()
    http.put.return_value = _response(200, {"data": {"created": 1, "removed": 0}})
    out = _accessor(http).put_relationship_set(
        "cut-1",
        relationship_type="DERIVED_FROM",
        producer="edl:edl-1",
        edges=[{"targetAssetId": "clip-1", "metadata": {}}],
    )
    assert out == {"created": 1, "removed": 0}
    assert http.put.call_args.args[0] == (
        "https://asset-service.internal/v1/assets/cut-1/relationship-sets"
    )
    assert http.put.call_args.kwargs["json"] == {
        "type": "DERIVED_FROM",
        "producer": "edl:edl-1",
        "edges": [{"targetAssetId": "clip-1", "metadata": {}}],
    }


def test_put_identifiers_returns_the_asset_s_identifiers_after():
    http = MagicMock()
    http.put.return_value = _response(200, {"data": {"identifiers": {"reel": ["A001"]}}})
    assert _accessor(http).put_identifiers("clip-1", {"reel": ["A001"]}) == {"reel": ["A001"]}


def test_without_an_http_client_the_call_is_refused():
    accessor = AssetAccessor(content_bucket="b", tenant_id="t", asset_service_url="https://x")
    with pytest.raises(RuntimeError, match="requires an http_client"):
        accessor.lookup_identifiers("reel", ["A001"])
