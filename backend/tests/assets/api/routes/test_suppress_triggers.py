"""POST /assets ``suppressTriggers`` — register without starting pipelines.

Load-bearing behaviours:
 - every event a registration publishes carries the opt-out (a pipeline trigger
   may subscribe to any of them), and an event type that cannot carry it fails
   loudly instead of silently triggering;
 - the default registration is unchanged (no flag on its events);
 - the opt-out is its own asset capability: refused without
   ``assets:suppress_triggers`` (``assets:create`` and ``pipelines:update`` are not
   enough), BEFORE anything is written;
 - every event class the route publishes declares the field.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from api.routes import create_asset
from domain import events as asset_events
from domain.register_request import RegisterAssetRequest

from shared_utilities.exceptions import ForbiddenError
from tests.assets.location_helpers import wire_loc


def _req(**overrides) -> RegisterAssetRequest:
    body = {
        "source": "manual",
        "storageLocation": wire_loc("s3://medialake-sample/run/one.jpg"),
        "classification": {"mediaType": "image", "format": "jpg"},
        **overrides,
    }
    return RegisterAssetRequest.model_validate(body)


def test_request_accepts_the_camel_case_wire_name_and_defaults_off():
    assert _req().suppress_triggers is False
    assert _req(suppressTriggers=True).suppress_triggers is True


def test_publish_stamps_the_opt_out_on_every_event():
    sent = []
    with patch.object(create_asset, "publish_event", side_effect=sent.append):
        create_asset._publish(_req(suppressTriggers=True), asset_events.AssetCreated(asset_id="a"))
        create_asset._publish(
            _req(suppressTriggers=True), asset_events.RepresentationRegistered(asset_id="a")
        )
    assert [e.suppress_triggers for e in sent] == [True, True]
    assert dataclasses.asdict(sent[0])["suppress_triggers"] is True


def test_default_registration_publishes_without_the_opt_out():
    sent = []
    with patch.object(create_asset, "publish_event", side_effect=sent.append):
        create_asset._publish(_req(), asset_events.AssetCreated(asset_id="a"))
    assert sent[0].suppress_triggers is False


def test_an_event_that_cannot_carry_the_opt_out_is_refused_loudly():
    @dataclasses.dataclass
    class Unflagged:
        source: str = "media-lake.assets"
        detail_type: str = "Unflagged"

    with patch.object(create_asset, "publish_event") as pub, pytest.raises(TypeError):
        create_asset._publish(_req(suppressTriggers=True), Unflagged())
    pub.assert_not_called()


def test_every_event_class_the_route_publishes_declares_the_field():
    tree = ast.parse(inspect.getsource(create_asset))
    published = {
        call.args[1].func.id
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", None) == "_publish"
        and len(call.args) == 2
        and isinstance(call.args[1], ast.Call)
    }
    # Guard against the walk silently finding nothing.
    assert {"AssetCreated", "RepresentationRegistered", "ComponentLocationAdded"} <= published
    for name in published:
        fields = {f.name for f in dataclasses.fields(getattr(asset_events, name))}
        assert "suppress_triggers" in fields, name
    # And nothing in the route bypasses the helper.
    direct = [
        call
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "publish_event"
    ]
    assert len(direct) == 1  # the one inside _publish itself


def _ctx(*granted: str):
    return SimpleNamespace(
        tenant_id="t-1",
        user_id="u-1",
        correlation_id="c-1",
        is_service=False,
        has_permission=lambda p: p in granted,
    )


@pytest.mark.parametrize("granted", [("assets:create",), ("assets:create", "pipelines:update")])
def test_opt_out_without_the_capability_is_refused_before_any_write(granted):
    with (
        patch.object(create_asset, "get_current_context", return_value=_ctx(*granted)),
        patch.object(create_asset, "parse_request_body", return_value=_req(suppressTriggers=True)),
        patch.object(create_asset, "_repository") as repo,
        patch.object(create_asset, "publish_event") as pub,
    ):
        with pytest.raises(ForbiddenError):
            create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]
        repo.find_by_location.assert_not_called()
        pub.assert_not_called()


def test_opt_out_with_the_capability_proceeds_to_registration():
    with (
        patch.object(
            create_asset,
            "get_current_context",
            return_value=_ctx("assets:create", "assets:suppress_triggers"),
        ),
        patch.object(create_asset, "parse_request_body", return_value=_req(suppressTriggers=True)),
        patch.object(create_asset, "_repository") as repo,
    ):
        repo.find_by_location.side_effect = RuntimeError("reached registration")
        with pytest.raises(RuntimeError, match="reached registration"):
            create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]


def test_the_capability_is_an_asset_action():
    assert create_asset.SUPPRESS_TRIGGERS_PERMISSION == "assets:suppress_triggers"
