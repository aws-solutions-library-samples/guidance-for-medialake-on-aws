"""``?owner=platform`` on satellite routes."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, ForbiddenError

_api = str(Path(__file__).resolve().parents[2] / "src" / "config" / "api")
if _api not in sys.path:
    sys.path.insert(0, _api)

from satellite_owner import PLATFORM_TENANT, satellite_owner  # noqa: E402


def _ctx(*perms: str) -> SimpleNamespace:
    return SimpleNamespace(tenant_id="t-1", has_permission=lambda p: p in perms)


def _app(**query: str) -> SimpleNamespace:
    return SimpleNamespace(current_event=SimpleNamespace(query_string_parameters=query or None))


def test_default_is_the_callers_tenant() -> None:
    assert satellite_owner(_ctx(), _app()) == "t-1"
    assert satellite_owner(_ctx(), _app(owner="tenant")) == "t-1"


def test_platform_needs_the_locations_permission() -> None:
    with pytest.raises(ForbiddenError):
        satellite_owner(_ctx("config:update"), _app(owner="platform"))
    assert (
        satellite_owner(_ctx("platform.locations:manage"), _app(owner="Platform"))
        == PLATFORM_TENANT
    )


def test_an_unknown_owner_is_refused() -> None:
    with pytest.raises(BadRequestError):
        satellite_owner(_ctx("platform.locations:manage"), _app(owner="SYSTEM"))


def test_every_satellite_route_resolves_its_tenant_through_the_helper() -> None:
    routes = Path(_api) / "routes"
    for name in (
        "register_satellite",
        "generate_template",
        "validate_trust",
        "list_regions",
        "get_region",
        "get_registration",
        "decommission_satellite",
        "satellite_health",
        "sync_satellite",
        "update_satellite",
        "update_template",
    ):
        text = (routes / f"{name}.py").read_text()
        assert "ctx.tenant_id" not in text, name
        assert text.count("satellite_owner(ctx, app)") == text.count("get_current_context()"), name
