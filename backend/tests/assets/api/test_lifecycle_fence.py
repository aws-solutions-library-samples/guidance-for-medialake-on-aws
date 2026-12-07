"""The lifecycle fence: which writes each lifecycle state allows."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.lifecycle import LifecycleState
from domain.lifecycle_fence import fenced_states

from tests.assets.api.test_handler import _event

A, NA = LifecycleState.ACTIVE, LifecycleState.ARCHIVED
T, P = LifecycleState.TRASHED, LifecycleState.PURGING


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("PATCH", "/assets/a1/metadata", {A}),
        ("POST", "/assets/a1/metadata/dc/versions/3/promote", {A}),
        ("POST", "/assets/a1/representations", {A}),
        ("DELETE", "/assets/a1/representations/r1/components/c1", {A}),
        ("POST", "/assets/a1/relationships", {A}),
        ("POST", "/assets/a1/share-links", {A}),
        ("PUT", "/assets/a1/thumbnail-crop", {A}),
        ("POST", "/assets/a1/segments", {A}),
        ("POST", "/assets/a1/segments/commit", {A}),
        ("POST", "/assets/a1/comments", {A}),
        ("POST", "/assets/a1/link-as-version", {A}),
        ("PATCH", "/assets/a1/classification", {A}),
        ("PATCH", "/assets/a1/locations/l1", {A, NA, T}),
        ("POST", "/assets/a1/segments/redact", {A, NA, T}),
    ],
)
def test_fenced_routes(method, path, allowed):
    asset_id, states = fenced_states(method, path)
    assert asset_id == "a1"
    assert set(states) == allowed
    assert P not in states


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/assets/a1"),
        ("GET", "/assets/a1/metadata"),
        ("POST", "/assets/a1/trash"),
        ("POST", "/assets/a1/restore"),
        ("POST", "/assets/a1/holds"),
        ("PATCH", "/assets/a1"),  # rename validates its own state
        ("POST", "/assets/bulk/trash"),
        ("POST", "/assets/resolve"),
        ("POST", "/assets/comments"),
        ("DELETE", "/assets/a1/share-links/l1"),  # revoking a link is always allowed
    ],
)
def test_unfenced_routes(method, path):
    assert fenced_states(method, path) is None


@pytest.mark.lifecycle_fence
@pytest.mark.parametrize("state", ["archived", "trashed", "purging"])
def test_a_hidden_asset_refuses_an_edit_before_the_route_runs(state, lambda_context, monkeypatch):
    import api.handler as handler_module
    from api.handler import handler

    monkeypatch.setattr(
        handler_module, "fence_core_reader", lambda _t, a: {"asset_id": a, "status": state}
    )
    route_repo = MagicMock()
    ctx = MagicMock(tenant_id="tenant-1", user_id="u1", principal_type="user")
    with (
        patch("routes.manage_relationships._repository", route_repo),
        patch("shared_utilities.get_current_context", return_value=ctx),
    ):
        resp = handler(
            _event(
                "POST",
                "/assets/a1/relationships",
                body={"targetAssetId": "a2", "relationshipType": "derived_from"},
                path_params={"asset_id": "a1"},
            ),
            lambda_context,
        )
    assert resp["statusCode"] == 409
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "INVALID_STATE"
    assert error["details"]["state"] == state
    route_repo.assert_not_called()
    assert not route_repo.method_calls


@pytest.mark.lifecycle_fence
def test_a_trashed_asset_still_takes_a_storage_fact(lambda_context, monkeypatch):
    """The connector must record that a trashed asset's bytes moved or vanished."""
    import api.handler as handler_module
    from api.handler import handler

    monkeypatch.setattr(
        handler_module, "fence_core_reader", lambda _t, a: {"asset_id": a, "status": "trashed"}
    )
    with patch("routes.update_location._repository") as repo:
        repo.find_location_in_asset.return_value = None
        resp = handler(
            _event(
                "PATCH",
                "/assets/a1/locations/l1",
                body={"change": "mark-deleted"},
                path_params={"asset_id": "a1", "location_id": "l1"},
            ),
            lambda_context,
        )
    # Past the fence: the route itself answered (404 for the missing location).
    assert resp["statusCode"] != 409


@pytest.mark.lifecycle_fence
def test_the_fence_runs_without_an_api_package(lambda_context, monkeypatch):
    """Lambda unpacks the handler at /var/task as the top-level module ``handler``.

    There is no ``api`` package there, so the fence must not reach its own module
    through ``import api.handler``: that raised ModuleNotFoundError on every fenced
    write in a deployed stack, while this suite (which aliases ``api.handler``) passed.
    """
    import sys

    import handler as handler_module

    # Make `api` unimportable, as it is in Lambda.
    monkeypatch.setitem(sys.modules, "api", None)
    monkeypatch.delitem(sys.modules, "api.handler", raising=False)
    monkeypatch.setattr(
        handler_module, "fence_core_reader", lambda _t, a: {"asset_id": a, "status": "trashed"}
    )
    route_repo = MagicMock()
    ctx = MagicMock(tenant_id="tenant-1", user_id="u1", principal_type="user")
    with (
        patch("routes.manage_relationships._repository", route_repo),
        patch("shared_utilities.get_current_context", return_value=ctx),
    ):
        resp = handler_module.handler(
            _event(
                "POST",
                "/assets/a1/relationships",
                body={"targetAssetId": "a2", "relationshipType": "derived_from"},
                path_params={"asset_id": "a1"},
            ),
            lambda_context,
        )
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "INVALID_STATE"
    route_repo.assert_not_called()
