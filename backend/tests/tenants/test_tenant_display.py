"""Tests for GET /tenants/{id}/display.

This route exists so another domain never reads this domain's table. Its whole value
is in what it does NOT return: it is reachable with a display-only capability
(``tenants.display:read``), so if it ever served status, limits or feature flags, that
capability would silently become a platform-plane read.

So the assertions are mostly negative, and the important one is
``test_it_cannot_leak_a_field_the_record_gains_later`` — the failure mode is not a
wrong value today, it is a future field appearing in the payload because someone
reached for ``model_dump()``.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# The tenants route modules use bare-name imports like ``from handler import app``
# (matching the Lambda runtime where the handler root IS backend/src/tenants/api).
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
if _tenants_api not in sys.path:
    sys.path.insert(0, _tenants_api)

# Pre-import so patch("tenants.api.routes.get_tenant_display.X") resolves.
importlib.import_module("tenants.api.routes.get_tenant_display")


def _fake_tenant(**overrides):
    """A Tenant-shaped object; attribute access is all the route uses."""
    branding = MagicMock()
    branding.logo_url = overrides.pop("logo_url", "https://cdn.example.com/acme.png")
    branding.primary_color = overrides.pop("primary_color", "#ff0000")
    branding.app_name = overrides.pop("app_name", "Acme Media")

    tenant = MagicMock()
    tenant.tenant_id = overrides.pop("tenant_id", "acme")
    tenant.name = overrides.pop("name", "Acme Broadcasting")
    tenant.is_default = overrides.pop("is_default", False)
    tenant.status = overrides.pop("status", "active")
    tenant.branding = branding
    for key, value in overrides.items():
        setattr(tenant, key, value)
    return tenant


def _call(tenant=None, tenant_id="acme"):
    """Invoke the route with its repository patched, returning the response body."""
    repo = MagicMock()
    repo.get_tenant.return_value = tenant

    from tenants.api.routes import get_tenant_display as module

    with (
        patch.object(module, "repository", repo),
        patch.object(module, "json_response", lambda data, **kw: data),
    ):
        return module.get_tenant_display(tenant_id), repo


class TestItServesTheDisplayFields:
    def test_it_returns_the_name(self):
        body, _ = _call(_fake_tenant())
        assert body["name"] == "Acme Broadcasting"

    def test_it_returns_the_tenant_id_and_default_flag(self):
        body, _ = _call(_fake_tenant(is_default=True))
        assert body["tenantId"] == "acme"
        assert body["isDefault"] is True

    def test_it_returns_branding_in_the_wire_casing(self):
        # The frontend reads logoUrl / primaryColor / appName; the record stores
        # snake_case. The mapping is this route's job — the Me service passes it
        # through unchanged.
        body, _ = _call(_fake_tenant())
        assert body["branding"] == {
            "logoUrl": "https://cdn.example.com/acme.png",
            "primaryColor": "#ff0000",
            "appName": "Acme Media",
        }

    def test_absent_branding_is_null_not_missing(self):
        # useTenantBranding checks for a value; a missing KEY and a null value must not
        # be different cases for the client to handle.
        body, _ = _call(_fake_tenant(logo_url=None, primary_color=None, app_name=None))
        assert body["branding"] == {"logoUrl": None, "primaryColor": None, "appName": None}

    def test_it_reads_the_tenant_it_was_asked_for(self):
        _, repo = _call(_fake_tenant(), tenant_id="globex")
        repo.get_tenant.assert_called_once_with("globex")


class TestItServesNothingElse:
    def test_it_cannot_leak_a_field_the_record_gains_later(self):
        # The point of the route. A `model_dump()` here would serve every future
        # attribute of Tenant to every holder of a display-only capability, and no test
        # would fail to say so. This tenant carries plausible future fields plus a
        # deliberately alarming one.
        tenant = _fake_tenant(
            status="suspended",
            limits={"max_assets": 10},
            feature_flags={"beta": True},
            billing_account_id="acct-42",
            api_key="super-secret",
        )
        body, _ = _call(tenant)

        assert set(body) == {"tenantId", "name", "isDefault", "branding", "available"}, (
            f"the display payload carries {sorted(set(body))}. It is reachable with "
            "tenants.display:read — a display-only capability — so anything beyond the "
            "presentational fields and the availability flag is a platform-plane read granted by accident."
        )

    def test_the_status_is_not_served(self):
        # Named separately from the set assertion above because this is the field most
        # likely to be added "just for the switcher" — a suspended tenant's status is
        # operational information, not decoration.
        body, _ = _call(_fake_tenant(status="suspended"))
        assert "status" not in body


class TestAnUnknownTenant:
    def test_it_is_a_404_not_an_empty_record(self):
        # Returning `{"name": ""}` would render an empty chip, which reads as a broken
        # tenant rather than a missing one. The client turns a non-200 into the id.
        from aws_lambda_powertools.event_handler.exceptions import NotFoundError

        with pytest.raises(NotFoundError):
            _call(None)


def _call_batch(ids_param, tenants_by_id):
    """Invoke the batch route with a query string and a stubbed repository."""
    repo = MagicMock()
    repo.get_tenant.side_effect = lambda tid: tenants_by_id.get(tid)

    from tenants.api.routes import get_tenant_display as module

    event = MagicMock()
    event.get_query_string_value.side_effect = lambda name, default_value="": (
        ids_param if name == "ids" else default_value
    )

    with (
        patch.object(module, "repository", repo),
        patch.object(module, "json_response", lambda data, **kw: data),
        patch.object(module.app, "current_event", event, create=True),
    ):
        return module.list_tenant_displays(), repo


class TestTheBatchRouteIsOneRoundTripForManyTenants:
    """The switcher renders a row per membership; a per-id route made that N signed
    requests. These pin the batch contract the client depends on."""

    def test_it_resolves_every_requested_id(self):
        body, _ = _call_batch(
            "a,b,c",
            {tid: _fake_tenant(tenant_id=tid, name=f"Name of {tid}") for tid in ("a", "b", "c")},
        )
        assert [item["tenantId"] for item in body["items"]] == ["a", "b", "c"]
        assert [item["name"] for item in body["items"]] == ["Name of a", "Name of b", "Name of c"]

    def test_items_carry_the_same_projection_as_the_single_route(self):
        body, _ = _call_batch("a", {"a": _fake_tenant(tenant_id="a")})
        assert set(body["items"][0]) == {"tenantId", "name", "isDefault", "branding", "available"}

    def test_an_unknown_id_is_omitted_not_an_error(self):
        # A membership pointing at a deleted tenant must not fail the whole switcher.
        body, _ = _call_batch("a,ghost", {"a": _fake_tenant(tenant_id="a")})
        assert [item["tenantId"] for item in body["items"]] == ["a"]

    def test_a_repeated_id_is_read_once(self):
        _, repo = _call_batch("a,a,a", {"a": _fake_tenant(tenant_id="a")})
        assert repo.get_tenant.call_count == 1

    def test_no_ids_reads_nothing(self):
        body, repo = _call_batch("", {})
        assert body == {"items": []}
        assert repo.get_tenant.call_count == 0

    def test_whitespace_and_empty_entries_are_ignored(self):
        body, repo = _call_batch(" a , , b ", {t: _fake_tenant(tenant_id=t) for t in ("a", "b")})
        assert [item["tenantId"] for item in body["items"]] == ["a", "b"]
        assert repo.get_tenant.call_count == 2

    def test_an_oversized_batch_is_refused(self):
        # Bounds the fan-out: one request must not become an unbounded number of
        # GetItems, and the query string must stay inside URL length limits.
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        from tenants.api.routes import get_tenant_display as module

        too_many = ",".join(f"t{i}" for i in range(module.MAX_BATCH_IDS + 1))
        with pytest.raises(BadRequestError):
            _call_batch(too_many, {})

    def test_the_cap_matches_what_the_client_chunks_to(self):
        # The client chunks at 50; a route cap below that would make every full chunk a
        # 400 and silently disable priming.
        from tenants.api.routes import get_tenant_display as module

        assert module.MAX_BATCH_IDS >= 50

    def test_the_batch_serves_nothing_beyond_the_display_fields(self):
        # Same leak guard as the single route — the batch is a second door to the same
        # data and must not be the one that forgets.
        tenant = _fake_tenant(
            tenant_id="a", status="suspended", limits={"max_assets": 1}, api_key="secret"
        )
        body, _ = _call_batch("a", {"a": tenant})
        assert set(body["items"][0]) == {"tenantId", "name", "isDefault", "branding", "available"}


class TestAvailability:
    """Members see whether they can enter a tenant, never its status."""

    @pytest.mark.parametrize(
        ("status", "available"),
        [("active", True), ("suspended", False), ("inactive", False), ("deleted", False)],
    )
    def test_only_an_active_tenant_is_available(self, status, available):
        body, _ = _call(_fake_tenant(status=status))
        assert body["available"] is available
        assert "status" not in body
