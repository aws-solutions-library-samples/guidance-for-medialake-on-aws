"""Config's authoring view of the vector indexes (the Semantic channels picker).

A tenant admin cannot hold the platform-plane ``platform.indexes:read``, so the picker
reads through Config. What these tests pin:

* only what a channel is built from leaves the gateway — no physical index names,
  aliases or error text;
* only ACTIVE indexes are asked for, and pagination is followed;
* a failure RAISES rather than returning ``[]``, so the route can answer 503 and the
  editor can tell "unavailable" from "this tenant has no vector indexes".
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_CONFIG_SRC = str(Path(__file__).resolve().parents[3] / "src" / "config")
_SHADOWING_SRC_DIRS = ("/src/indexes", "/src/tenants", "/src/assets")


def _import_config_indexes_gateway():
    """Import config's ``infra.indexes_gateway`` without leaking path/module surgery.

    Same isolation as ``test_schema_gateway_discovery``: several services expose a
    top-level ``infra`` package, so the swap must not outlive the import.
    """
    saved_path = list(sys.path)
    saved_modules = {
        name: module
        for name, module in sys.modules.items()
        if name == "infra" or name.startswith("infra.")
    }
    sys.path = [p for p in sys.path if not p.endswith(_SHADOWING_SRC_DIRS)]
    sys.path.insert(0, _CONFIG_SRC)
    for name in saved_modules:
        del sys.modules[name]
    try:
        return importlib.import_module("infra.indexes_gateway")
    finally:
        for name in [n for n in sys.modules if n == "infra" or n.startswith("infra.")]:
            del sys.modules[name]
        sys.modules.update(saved_modules)
        sys.path = saved_path


gateway = _import_config_indexes_gateway()

_RECORD = {
    "indexId": "vidx-video-visual-segment-m35",
    "slug": "video-visual-segment-m35",
    "name": "Video · Visual · Segment (Marengo 3.5)",
    "description": "",
    "modality": "video",
    "representation": "visual",
    "granularity": "segment",
    "embeddingSpace": "marengo-3.5",
    "expectedModels": [
        {"modelId": "marengo3.5", "modelVersion": "3.5", "providerId": "twelvelabs"}
    ],
    "geometry": {"dimension": 512, "spaceType": "cosinesimil", "engine": "faiss"},
    "status": "active",
    "concreteIndex": "vec-osm-0011-r001",
    "readAlias": "vec-osm-0011-read",
    "writeAlias": "vec-osm-0011-write",
    "s3IndexName": None,
    "errorMessage": "internal detail",
}


def _response(items, cursor=None, status=200):
    body = {"data": {"items": items, "pagination": {"nextCursor": cursor}}}
    return SimpleNamespace(status_code=status, text=json.dumps(body))


@pytest.fixture(autouse=True)
def _configured():
    with (
        patch.object(gateway, "base_url_configured", return_value=True),
        patch.object(gateway, "get_base_url", return_value="https://api.example/v1"),
    ):
        yield


def test_projects_only_what_a_channel_is_built_from():
    with patch.object(gateway, "signed_request", return_value=_response([_RECORD])) as call:
        items = gateway.authoring_vector_indexes("tnt_1")

    url = call.call_args.args[1]
    assert "/indexes/vector-indexes?" in url and "status=active" in url
    assert call.call_args.kwargs["tenant_id"] == "tnt_1"
    (item,) = items
    assert item["slug"] == "video-visual-segment-m35"
    assert item["name"] == "Video · Visual · Segment (Marengo 3.5)"
    assert item["embeddingSpace"] == "marengo-3.5"
    assert item["geometry"] == {"dimension": 512}
    for leaked in (
        "concreteIndex",
        "readAlias",
        "writeAlias",
        "s3IndexName",
        "errorMessage",
        "indexId",
    ):
        assert leaked not in item


def test_follows_pagination():
    pages = [_response([_RECORD], cursor="c+2"), _response([{**_RECORD, "slug": "b"}])]
    with patch.object(gateway, "signed_request", side_effect=pages) as call:
        items = gateway.authoring_vector_indexes("tnt_1")
    assert [i["slug"] for i in items] == ["video-visual-segment-m35", "b"]
    # Percent-encoded: a `+` in a cursor would otherwise decode as a space.
    assert "cursor=c%2B2" in call.call_args_list[1].args[1]


@pytest.mark.parametrize(
    "behaviour",
    [
        {"return_value": _response([], status=403)},
        {"side_effect": TimeoutError("slow")},
    ],
)
def test_failure_raises_instead_of_reporting_an_empty_tenant(behaviour):
    with patch.object(gateway, "signed_request", **behaviour):
        with pytest.raises(gateway.IndexesUnavailable):
            gateway.authoring_vector_indexes("tnt_1")


def test_unconfigured_service_url_raises():
    with patch.object(gateway, "base_url_configured", return_value=False):
        with pytest.raises(gateway.IndexesUnavailable):
            gateway.authoring_vector_indexes("tnt_1")
