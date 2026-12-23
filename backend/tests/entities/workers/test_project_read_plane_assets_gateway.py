"""The read plane's assets API client: the snapshot an asset-sourced edge carries.

Pinned: the request (path, ``fields``, the signed service headers), that a gone asset is
``None`` (the edge shows a tombstone), and that every other failure raises
``AssetSnapshotUnavailable`` so the message is retried instead of projected with an empty
snapshot.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from workers.project_read_plane import assets_gateway as gw

from shared_utilities import service_urls

_TENANT = "tnt_0123456789abcdef"
_BASE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", _BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _response(status: int, body: object = None) -> MagicMock:
    response = MagicMock()
    response.status_code = status
    if isinstance(body, Exception):
        response.json.side_effect = body
    else:
        response.json.return_value = body
    return response


def _snapshot_body() -> dict:
    return {
        "data": {
            "display": {"title": "Shot", "type": "video", "tombstone": False, "status": "active"},
            "predicates": {"tags": ["a"]},
        }
    }


def test_the_request_names_the_asset_the_fields_and_the_caller():
    with patch("infra.sigv4.signed_request", return_value=_response(200, _snapshot_body())) as req:
        snapshot = gw.fetch_link_snapshot(_TENANT, "a/1", ["tags", "title", "tags"])

    assert snapshot == {
        "display": {"title": "Shot", "type": "video", "tombstone": False, "status": "active"},
        "predicates": {"tags": ["a"]},
    }
    method, url = req.call_args.args
    assert method == "GET"
    # The id is path-escaped, and the fields are de-duplicated in order.
    # The comma is encoded: a bare one broke the SigV4 signature on a private API.
    assert url == f"{_BASE}/assets/a%2F1/link-snapshot?fields=tags%2Ctitle"
    assert req.call_args.kwargs["headers"] == {
        "X-Tenant-ID": _TENANT,
        "X-Source-Service": "entity-service",
    }


def test_no_fields_sends_no_fields_parameter():
    with patch("infra.sigv4.signed_request", return_value=_response(200, _snapshot_body())) as req:
        gw.fetch_link_snapshot(_TENANT, "a-1", [])

    assert req.call_args.args[1] == f"{_BASE}/assets/a-1/link-snapshot"


def test_a_gone_asset_is_none():
    with patch("infra.sigv4.signed_request", return_value=_response(404)):
        assert gw.fetch_link_snapshot(_TENANT, "a-1", []) is None


@pytest.mark.parametrize(
    "response",
    [
        _response(403),
        _response(500),
        _response(200, ValueError("not json")),
        _response(200, {"data": None}),
        _response(200, {"data": {"predicates": {}}}),
    ],
    ids=["forbidden", "server-error", "not-json", "no-data", "no-display"],
)
def test_any_other_answer_is_unavailable(response):
    with (
        patch("infra.sigv4.signed_request", return_value=response),
        pytest.raises(gw.AssetSnapshotUnavailable),
    ):
        gw.fetch_link_snapshot(_TENANT, "a-1", [])


def test_a_transport_failure_is_unavailable():
    with (
        patch("infra.sigv4.signed_request", side_effect=ConnectionError("refused")),
        pytest.raises(gw.AssetSnapshotUnavailable, match="unreachable"),
    ):
        gw.fetch_link_snapshot(_TENANT, "a-1", [])


def test_the_tombstone_display_has_the_endpoint_shape():
    assert gw.tombstone_display() == {
        "title": "",
        "subtitle": None,
        "thumbnail": None,
        "type": "",
        "tombstone": True,
        "status": "gone",
    }
