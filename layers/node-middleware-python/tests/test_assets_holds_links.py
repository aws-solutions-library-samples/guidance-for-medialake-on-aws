"""AssetAccessor holds, share links and relationship removal (phase 3 layer clients)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from medialake_node_core.assets import AssetAccessor, ShareLinkCreation
from medialake_node_core.errors import NodePermanentError
from medialake_node_core.service_errors import (
    ServiceDeniedError,
    ServiceFailedError,
    ServiceRefusedError,
)

BASE = "https://asset-service.internal/v1"


def _resp(status: int, body=None) -> MagicMock:
    return MagicMock(status_code=status, json=MagicMock(return_value=body))


def _err(status: int, code: str) -> MagicMock:
    return _resp(status, {"error": {"code": code, "message": f"{code} said"}})


def _accessor(http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=http,
        asset_service_url="https://asset-service.internal/",
    )


# ---- holds -------------------------------------------------------------------


def test_list_holds_returns_the_rev_and_holds():
    http = MagicMock()
    data = {"assetId": "a1", "rev": 7, "holds": [{"holdId": "h1", "kind": "retention"}]}
    http.get.return_value = _resp(200, {"data": data})
    assert _accessor(http).list_holds("a1") == data
    http.get.assert_called_once_with(f"{BASE}/assets/a1/holds")


def test_place_hold_sends_the_route_body():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": {"assetId": "a1", "changed": True, "rev": 8}})
    out = _accessor(http).place_hold(
        "a1",
        hold_id="h1",
        kind="retention",
        reason="keep for audit",
        expected_rev=7,
        reference="https://ui.example.com/pipelines/p/executions/e",
    )
    assert out["changed"] is True
    http.post.assert_called_once_with(
        f"{BASE}/assets/a1/holds",
        json={
            "holdId": "h1",
            "kind": "retention",
            "reason": "keep for audit",
            "expectedRev": 7,
            "reference": "https://ui.example.com/pipelines/p/executions/e",
        },
    )


def test_place_hold_accepts_a_512_character_reference_and_omits_an_empty_one():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": {"changed": False}})
    accessor = _accessor(http)
    accessor.place_hold(
        "a1", hold_id="h1", kind="retention", reason="r", expected_rev=1, reference="x" * 512
    )
    assert len(http.post.call_args.kwargs["json"]["reference"]) == 512
    accessor.place_hold("a1", hold_id="h1", kind="retention", reason="r", expected_rev=1)
    assert "reference" not in http.post.call_args.kwargs["json"]


def test_a_stale_rev_twice_is_a_refusal_carrying_its_code():
    http = MagicMock()
    http.post.return_value = _err(409, "REVISION_CONFLICT")
    http.get.return_value = _resp(200, {"data": {"assetId": "a1", "rev": 9, "holds": []}})
    with pytest.raises(ServiceRefusedError) as excinfo:
        _accessor(http).place_hold("a1", hold_id="h1", kind="retention", reason="r", expected_rev=1)
    assert excinfo.value.code == "REVISION_CONFLICT"
    assert http.post.call_count == 2


def test_a_stale_rev_rereads_the_rev_and_retries_once():
    http = MagicMock()
    http.post.side_effect = [
        _err(409, "REVISION_CONFLICT"),
        _resp(200, {"data": {"assetId": "a1", "changed": True, "rev": 10}}),
    ]
    http.get.return_value = _resp(200, {"data": {"assetId": "a1", "rev": 9, "holds": []}})
    out = _accessor(http).place_hold(
        "a1", hold_id="h1", kind="retention", reason="r", expected_rev=1
    )
    assert out["changed"] is True
    http.get.assert_called_once_with(f"{BASE}/assets/a1/holds")
    sent = [c.kwargs["json"]["expectedRev"] for c in http.post.call_args_list]
    assert sent == [1, 9]


def test_another_hold_refusal_is_not_retried():
    http = MagicMock()
    http.post.return_value = _err(409, "CONFLICT")
    with pytest.raises(ServiceRefusedError):
        _accessor(http).place_hold("a1", hold_id="h1", kind="retention", reason="r", expected_rev=1)
    assert http.post.call_count == 1
    http.get.assert_not_called()


# ---- share links ---------------------------------------------------------------

_LINK = {
    "linkId": "l1",
    "assetId": "a1",
    "subject": {"kind": "asset", "assetId": "a1"},
    "subjectKey": "asset:a1",
    "expiresAt": 1_900_000_000,
    "allowDownload": False,
    "active": True,
    "pipelineId": "p-1",
}


def test_list_share_links_returns_the_list():
    http = MagicMock()
    http.get.return_value = _resp(200, {"data": {"items": [_LINK, "junk"]}})
    assert _accessor(http).list_share_links("a1") == [_LINK]
    http.get.assert_called_once_with(f"{BASE}/assets/a1/share-links")


def test_list_share_links_reads_the_body_the_real_route_helper_builds():
    # The route answers with shared_utilities.json_response, which wraps a list as
    # {"items": [...]}. Build the body with the real helper so the shape cannot drift.
    shared_src = Path(__file__).resolve().parents[2] / "shared-utilities" / "python"
    if str(shared_src) not in sys.path:
        sys.path.append(str(shared_src))
    from shared_utilities.api_helpers import json_response

    route_rows = [{"link_id": "l1", "asset_id": "a1", "active": True, "pipeline_id": "p-1"}]
    body = json.loads(json_response(data=route_rows, include_meta=False).body)
    http = MagicMock()
    http.get.return_value = _resp(200, body)
    assert _accessor(http).list_share_links("a1") == [
        {"linkId": "l1", "assetId": "a1", "active": True, "pipelineId": "p-1"}
    ]


def test_create_share_link_sends_key_pipeline_and_download_off_by_default():
    http = MagicMock()
    http.post.return_value = _resp(201, {"data": _LINK})
    out = _accessor(http).create_share_link(
        "a1", expires_in_hours=24, idempotency_key="k-1", pipeline_id="p-1"
    )
    assert out == ShareLinkCreation(link=_LINK, created=True)
    http.post.assert_called_once_with(
        f"{BASE}/assets/a1/share-links",
        json={
            "expiresInHours": 24,
            "allowDownload": False,
            "idempotencyKey": "k-1",
            "pipelineId": "p-1",
        },
    )


def test_create_share_link_replay_by_key_is_200_not_created():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": _LINK})
    out = _accessor(http).create_share_link(
        "a1",
        expires_in_hours=24,
        idempotency_key="k-1",
        pipeline_id="p-1",
        allow_download=True,
        subject={"kind": "asset_segment", "assetId": "a1"},
    )
    assert out.created is False
    body = http.post.call_args.kwargs["json"]
    assert body["allowDownload"] is True
    assert body["subject"] == {"kind": "asset_segment", "assetId": "a1"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expires_in_hours": 0, "idempotency_key": "k", "pipeline_id": "p"},
        {"expires_in_hours": None, "idempotency_key": "k", "pipeline_id": "p"},
        {"expires_in_hours": True, "idempotency_key": "k", "pipeline_id": "p"},
        {"expires_in_hours": 1, "idempotency_key": "", "pipeline_id": "p"},
        {"expires_in_hours": 1, "idempotency_key": "k" * 129, "pipeline_id": "p"},
        {"expires_in_hours": 1, "idempotency_key": "k", "pipeline_id": ""},
    ],
)
def test_create_share_link_refuses_a_bad_request_before_any_call(kwargs):
    http = MagicMock()
    with pytest.raises(NodePermanentError):
        _accessor(http).create_share_link("a1", **kwargs)
    http.post.assert_not_called()


def test_create_share_link_refusal_carries_its_code():
    http = MagicMock()
    http.post.return_value = _err(400, "SHARE_LINK_EXPIRY_REQUIRED")
    with pytest.raises(ServiceRefusedError) as excinfo:
        _accessor(http).create_share_link(
            "a1", expires_in_hours=1, idempotency_key="k", pipeline_id="p"
        )
    assert excinfo.value.code == "SHARE_LINK_EXPIRY_REQUIRED"


def test_create_share_link_retries_once_more_on_a_lost_write_race():
    http = MagicMock()
    http.post.side_effect = [_err(409, "CONFLICT"), _resp(201, {"data": _LINK})]
    out = _accessor(http).create_share_link(
        "a1", expires_in_hours=24, idempotency_key="k-1", pipeline_id="p-1"
    )
    assert out == ShareLinkCreation(link=_LINK, created=True)
    assert http.post.call_count == 2
    assert http.post.call_args_list[0] == http.post.call_args_list[1]


def test_create_share_link_lost_race_twice_raises():
    http = MagicMock()
    http.post.return_value = _err(409, "CONFLICT")
    with pytest.raises(ServiceRefusedError) as excinfo:
        _accessor(http).create_share_link(
            "a1", expires_in_hours=24, idempotency_key="k-1", pipeline_id="p-1"
        )
    assert excinfo.value.code == "CONFLICT"
    assert http.post.call_count == 2


def test_create_share_link_other_refusal_is_not_retried():
    http = MagicMock()
    http.post.return_value = _err(400, "SHARE_LINK_EXPIRY_REQUIRED")
    with pytest.raises(ServiceRefusedError):
        _accessor(http).create_share_link(
            "a1", expires_in_hours=24, idempotency_key="k-1", pipeline_id="p-1"
        )
    assert http.post.call_count == 1


def test_revoke_share_link_retries_once_more_on_a_lost_write_race():
    http = MagicMock()
    http.delete.side_effect = [_err(409, "CONFLICT"), _resp(200, {"data": {"linkId": "l1"}})]
    assert _accessor(http).revoke_share_link("a1", "l1") is True
    assert http.delete.call_count == 2


def test_revoke_share_link_lost_race_twice_raises():
    http = MagicMock()
    http.delete.return_value = _err(409, "CONFLICT")
    with pytest.raises(ServiceRefusedError):
        _accessor(http).revoke_share_link("a1", "l1")
    assert http.delete.call_count == 2


def test_revoke_share_link_true_on_success_false_when_gone():
    http = MagicMock()
    http.delete.return_value = _resp(200, {"data": {"linkId": "l1"}})
    accessor = _accessor(http)
    assert accessor.revoke_share_link("a1", "l1") is True
    http.delete.assert_called_once_with(f"{BASE}/assets/a1/share-links/l1")
    http.delete.return_value = _err(404, "NOT_FOUND")
    assert accessor.revoke_share_link("a1", "l1") is False


def test_revoke_share_link_other_errors_raise():
    http = MagicMock()
    http.delete.return_value = _err(403, "FORBIDDEN")
    with pytest.raises(ServiceDeniedError):
        _accessor(http).revoke_share_link("a1", "l1")


# ---- relationships -------------------------------------------------------------

_EDGES = [
    {"relationshipId": "r1", "targetAssetId": "b1", "type": "derived_from"},
    {"relationshipId": "r2", "targetAssetId": "b2", "type": "uses", "producer": "edl:e1"},
]


def test_list_relationships_returns_outgoing_edges_with_their_producer():
    http = MagicMock()
    http.get.return_value = _resp(200, {"data": {"relationships": _EDGES}})
    assert _accessor(http).list_relationships("a1") == _EDGES
    http.get.assert_called_once_with(f"{BASE}/assets/a1/relationships")


def test_list_relationships_by_type():
    http = MagicMock()
    http.get.return_value = _resp(200, {"data": {"relationships": _EDGES[1:]}})
    _accessor(http).list_relationships("a1", relationship_type="uses")
    http.get.assert_called_once_with(f"{BASE}/assets/a1/relationships", params={"type": "uses"})


def test_remove_relationship_sends_type_and_id():
    http = MagicMock()
    removed = {"sourceAssetId": "a1", "targetAssetId": "b2", "relationshipId": "r2"}
    http.delete.return_value = _resp(200, {"data": removed})
    out = _accessor(http).remove_relationship(
        "a1", "b2", relationship_type="uses", relationship_id="r2"
    )
    assert out == removed
    http.delete.assert_called_once_with(
        f"{BASE}/assets/a1/relationships/b2", params={"type": "uses", "relationshipId": "r2"}
    )


def test_remove_relationship_missing_edge_is_none():
    http = MagicMock()
    http.delete.return_value = _err(404, "NOT_FOUND")
    assert _accessor(http).remove_relationship("a1", "b2", relationship_type="uses") is None
    assert http.delete.call_args.kwargs["params"] == {"type": "uses"}


def test_remove_relationship_needs_a_type():
    http = MagicMock()
    with pytest.raises(NodePermanentError):
        _accessor(http).remove_relationship("a1", "b2", relationship_type="")
    http.delete.assert_not_called()


def test_remove_relationship_server_failure_raises():
    http = MagicMock()
    http.delete.return_value = _resp(500, {})
    with pytest.raises(ServiceFailedError):
        _accessor(http).remove_relationship("a1", "b2", relationship_type="uses")
