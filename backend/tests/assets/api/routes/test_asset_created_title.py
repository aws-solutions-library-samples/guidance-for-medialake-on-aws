"""AssetCreated carries the same display title the asset record stores.

Connector intake sends no ``title``; the record falls back to the object's
filename. The event used to re-derive from ``req.title`` alone and carried "",
so the graph's Asset vertex got ``name: ""`` and the graph modal rendered every
connector-ingested asset as "Untitled" while the asset list showed the filename.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from api.routes import create_asset
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset

from tests.assets.location_helpers import resolve_synthetic, wire_loc


def _req(**overrides) -> RegisterAssetRequest:
    body = {
        "source": "connector",
        "storageLocation": wire_loc("s3://qa-bucket/qa-neptune/gradient-1.png"),
        "classification": {"mediaType": "image", "format": "png", "grouping": "standalone"},
        "connectorId": "conn-1",
        **overrides,
    }
    req = RegisterAssetRequest.model_validate(body)
    resolve_synthetic(req.storage_location, "t-1")
    return req


def _ctx():
    return SimpleNamespace(
        tenant_id="t-1",
        user_id="u-1",
        correlation_id="c-1",
        is_service=True,
        has_permission=lambda _p: True,
    )


def _asset_created_details(req: RegisterAssetRequest) -> list[dict]:
    sent: list = []
    with (
        patch.object(create_asset, "_repository", MagicMock()),
        patch.object(create_asset, "publish_event", side_effect=sent.append),
    ):
        create_asset._mint_and_emit(_ctx(), req)
    return [e for e in sent if getattr(e, "detail_type", None) == "AssetCreated"]


def test_untitled_connector_asset_event_carries_the_filename():
    (event,) = _asset_created_details(_req())
    assert event.title == "gradient-1.png"


def test_explicit_title_still_wins_on_the_event():
    (event,) = _asset_created_details(_req(title="Sunset over London"))
    assert event.title == "Sunset over London"


def test_registration_returns_the_title_it_persisted():
    repo = MagicMock()
    result = register_new_asset(repo, tenant_id="t-1", req=_req(), user_id="u-1")
    assert result["title"] == "gradient-1.png"
