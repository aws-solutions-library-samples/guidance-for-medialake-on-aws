"""Preset API routes — every route, every error code, and the platform carve-out.

``routes/presets.py`` is ~1000 lines, 13 ``PRESET_0xx`` codes and 14 routes, and
before this file the ONLY route-level coverage was two tests asserting deprecated
presets are hidden from a picker. Nothing asserted that
``_PLATFORM_PRESET_SCOPES`` actually gates anything — which is the entire AR-P2-7
carve-out: a tenant ``*:*`` must never be able to publish a cross-tenant preset.

Three things here are regression guards for defects that were live in the tree:

* ``preserve_keys`` — the response serializer camelCases dict keys recursively, which
  renamed a preset's snake_case ``configuration`` keys and made the builder report
  "1 validation error(s)". The wrappers exist because of that; nothing pinned them.
* soft delete — a tombstone must be invisible to every list and visible to a
  read-by-id, so a provenance chip can still name the preset.
* the search fallback — losing OpenSearch must degrade the library, never report it
  as empty.

"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.presets import NodePreset, NodePresetVersion, PresetOrigin  # noqa: E402

# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _api_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    query: dict | None = None,
    path_params: dict | None = None,
) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": query or {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _body(resp: dict) -> dict:
    return json.loads(resp["body"])


def _code(resp: dict) -> str:
    """The machine-readable error code from an error envelope."""
    parsed = _body(resp)
    return parsed.get("error", {}).get("code") or parsed.get("code", "")


def _ctx(tenant_id: str = "tenant-a", platform_admin: bool = False) -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.user_id = "user-1"
    ctx.is_admin = False
    # `_is_platform_admin()` is `ctx.has_any_permission(*_PLATFORM_PRESET_SCOPES)`.
    ctx.has_any_permission.return_value = platform_admin
    return ctx


def _resolve(method: str, path: str, **kwargs):
    from nodes.api.routes.presets import app

    return app.resolve(_api_event(method, path, **kwargs), None)


def _search_unavailable():
    """The exact ``PresetSearchUnavailableError`` class the route module catches.

    ``routes/presets.py`` imports it as ``from infra.preset_search_gateway import ...``
    (the flat shape a Lambda unpacks at /var/task), while a test importing
    ``nodes.infra.preset_search_gateway`` gets a SEPARATE module object with a
    separate class of the same name — so ``except`` would not match and the route's
    fallback would never run. Reading it off the route module is the only way to
    raise the class it is guarding against.
    """
    import nodes.api.routes.presets as routes

    return routes.PresetSearchUnavailableError


def _preset(**overrides) -> NodePreset:
    defaults = {
        "preset_id": "web-proxy",
        "node_id": "mediaconvert-submit",
        "node_version_range": "^2.0.0",
        "target_node_version": "2.0.0",
        "name": "Web Proxy",
        "origin": PresetOrigin.TENANT,
        "owner_tenant_id": "tenant-a",
        # Deliberately snake_case with an underscore key — this is the shape the
        # `preserve_keys` wrappers exist to protect.
        "configuration": {"source_mode": "upstream", "max_height": 720},
    }
    defaults.update(overrides)
    return NodePreset(**defaults)


def _version(**overrides) -> NodePresetVersion:
    defaults = {
        "preset_id": "web-proxy",
        "node_id": "mediaconvert-submit",
        "version": "1.0.0",
        "origin": PresetOrigin.PLATFORM,
        "configuration": {"source_mode": "upstream"},
    }
    defaults.update(overrides)
    return NodePresetVersion(**defaults)


@pytest.fixture
def node_version():
    """A node version whose configSchema accepts anything (validation is separate)."""
    version = MagicMock()
    version.config_schema = {"type": "object", "properties": {}}
    return version


# ---------------------------------------------------------------------------
# The regression the preserve_keys wrappers exist for
# ---------------------------------------------------------------------------


class TestConfigurationKeysSurviveSerialization:
    """A preset's ``configuration`` must reach the client VERBATIM.

    The shared response serializer camelCases dict keys recursively. Applied to a
    preset body it renamed the target node's manifest field names — ``source_mode``
    became ``sourceMode`` — so the builder rejected its own preset with
    "1 validation error(s)". The local ``json_response``/``paginated_response``
    wrappers force ``preserve_keys={"configuration"}``; this pins them.
    """

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_read_by_id_preserves_snake_case_config_keys(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset()

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        config = _body(resp)["data"]["configuration"]
        assert "source_mode" in config, "configuration keys were camelCased"
        assert "max_height" in config
        # The preset's OWN metadata is still camelCased — only the opaque body is
        # preserved, so this is not just "conversion is off".
        assert "presetId" in _body(resp)["data"]

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_per_node_list_preserves_them_too(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.list_presets_for_node.return_value = [_preset()]

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
        )
        item = _body(resp)["data"]["items"][0]
        assert "source_mode" in item["configuration"]


# ---------------------------------------------------------------------------
# The library: search-backed, with a fallback
# ---------------------------------------------------------------------------


class TestPresetLibrary:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_search_and_sort_params_reach_the_gateway(self, gateway, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([_preset()], None)

        _resolve(
            "GET",
            "/nodes/presets",
            query={
                "search": "proxy",
                "scope": "all",
                "origin": "system,tenant",
                "nodeId": "mediaconvert-submit,audio-proxy",
                "tags": "web,proxy",
                "sort_by": "updated_at",
                "sort_order": "desc",
                "page_size": "25",
            },
        )
        kwargs = gateway.return_value.search_presets.call_args.kwargs
        assert kwargs["search"] == "proxy"
        assert kwargs["scope"] == "all"
        assert kwargs["origin"] == ["system", "tenant"]
        assert kwargs["node_id"] == ["mediaconvert-submit", "audio-proxy"]
        assert kwargs["tags"] == ["web", "proxy"]
        assert kwargs["sort_by"] == "updated_at"
        assert kwargs["sort_order"] == "desc"
        assert kwargs["page_size"] == 25
        # The caller's tenant is never taken from a parameter.
        assert kwargs["tenant_id"] == "tenant-a"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_a_single_node_id_still_works(self, gateway, ctx):
        """``nodeId`` was a scalar param before the axis became a real multi-select;
        one value must keep working for any caller (and any bookmarked URL) that
        sends it unchanged."""
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([], None)

        _resolve("GET", "/nodes/presets", query={"nodeId": "mediaconvert-submit"})
        assert gateway.return_value.search_presets.call_args.kwargs["node_id"] == [
            "mediaconvert-submit"
        ]

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_a_blank_node_id_is_no_filter(self, gateway, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([], None)

        _resolve("GET", "/nodes/presets", query={"nodeId": " , "})
        assert gateway.return_value.search_presets.call_args.kwargs["node_id"] is None

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_an_unknown_scope_collapses_to_the_default_not_the_widest(self, gateway, ctx):
        """A malformed scope must not mean "show the most".

        The gateway's ``_scope_filter`` treats an unrecognised scope as the
        ``mine ∪ shared`` UNION, so without normalisation at the route a typo returns
        MORE than was asked for — which reads as a server bug rather than a client
        one. Includes the three origin names, which are a plausible thing to send by
        mistake given ``origin`` is a separate filter on the same endpoint.
        """
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([], None)

        for bogus in ("", "   ", "everything", "ALL", "mine,shared", "tenant", "system"):
            _resolve("GET", "/nodes/presets", query={"scope": bogus})
            assert gateway.return_value.search_presets.call_args.kwargs["scope"] == "mine"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_facets_normalizes_scope_the_same_way(self, gateway, ctx):
        """The facet axes must describe the same slice the list will return.

        A facet computed over a wider scope than the list would offer filter values
        that match nothing.
        """
        ctx.return_value = _ctx()
        gateway.return_value.preset_facets.return_value = {
            "nodes": [],
            "origins": [],
            "tags": [],
        }

        for requested, expected in (
            ("mine", "mine"),
            ("shared", "shared"),
            ("all", "all"),
            # Same fail-narrow rule as the list: a malformed scope must not widen the
            # axes past the rows they are meant to filter.
            ("bogus", "mine"),
            ("tenant", "mine"),
            ("", "mine"),
        ):
            _resolve("GET", "/nodes/presets/facets", query={"scope": requested})
            assert gateway.return_value.preset_facets.call_args.kwargs["scope"] == expected

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_api_wide_cursor_and_page_size_names_are_read(self, gateway, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([], None)
        _resolve("GET", "/nodes/presets", query={"cursor": "abc", "pageSize": "25"})
        kwargs = gateway.return_value.search_presets.call_args.kwargs
        assert kwargs["next_cursor"] == "abc"
        assert kwargs["page_size"] == 25

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_page_size_is_clamped(self, gateway, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.return_value = ([], None)

        for requested, expected in (("0", 1), ("9999", 100), ("50", 50)):
            _resolve("GET", "/nodes/presets", query={"page_size": requested})
            assert gateway.return_value.search_presets.call_args.kwargs["page_size"] == expected

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_a_non_admin_may_browse_the_shared_catalog(self, gateway, ctx):
        """system/platform presets are visible to every tenant by design.

        The old single-partition read gated `scope` on platform admin because the
        shared partition was the platform library. With the search predicate, asking
        for `shared` is asking for presets the caller may already read.
        """
        ctx.return_value = _ctx(platform_admin=False)
        gateway.return_value.search_presets.return_value = ([], None)

        resp = _resolve("GET", "/nodes/presets", query={"scope": "shared"})
        assert resp["statusCode"] == 200
        assert gateway.return_value.search_presets.call_args.kwargs["scope"] == "shared"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_a_search_outage_degrades_the_listing_rather_than_emptying_it(self, gateway, repo, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.side_effect = _search_unavailable()()
        repo.list_library.return_value = ([_preset()], None)

        resp = _resolve("GET", "/nodes/presets")

        assert resp["statusCode"] == 200
        parsed = _body(resp)
        assert len(parsed["data"]["items"]) == 1
        # And it SAYS it is degraded — silently serving a narrower list is how an
        # outage gets mistaken for missing data.
        assert parsed["meta"]["summary"]["degraded"] is True
        assert parsed["meta"]["summary"]["reason"] == "SEARCH_UNAVAILABLE"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_the_fallback_rejects_a_malformed_cursor(self, gateway, repo, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.search_presets.side_effect = _search_unavailable()()

        resp = _resolve("GET", "/nodes/presets", query={"next_cursor": "!!not-base64!!"})
        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_004_INVALID_CURSOR"


class TestPresetFacets:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_returns_the_three_axes(self, gateway, ctx):
        ctx.return_value = _ctx()
        gateway.return_value.preset_facets.return_value = {
            "nodes": [{"value": "mediaconvert-submit", "count": 4}],
            "origins": [{"value": "system", "count": 4}],
            "tags": [],
        }

        resp = _resolve("GET", "/nodes/presets/facets")
        data = _body(resp)["data"]
        assert data["nodes"][0]["value"] == "mediaconvert-submit"
        assert gateway.return_value.preset_facets.call_args.kwargs["tenant_id"] == "tenant-a"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_search_gateway")
    def test_an_outage_yields_empty_axes_not_a_failed_page(self, gateway, ctx):
        """Failing this would take the whole page down for a filter affordance."""
        ctx.return_value = _ctx()
        gateway.return_value.preset_facets.side_effect = _search_unavailable()()

        resp = _resolve("GET", "/nodes/presets/facets")
        assert resp["statusCode"] == 200
        assert _body(resp)["data"] == {"nodes": [], "origins": [], "tags": []}


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_missing_preset_is_404(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = None

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets/nope",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "nope"},
        )
        assert resp["statusCode"] == 404
        assert _code(resp) == "PRESET_002_NOT_FOUND"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_read_by_id_surfaces_a_tombstone_so_provenance_can_name_it(self, repo, ctx):
        """The one read where "deleted" beats "not found".

        The caller named a specific id; "it existed and was removed" lets an
        instance's chip say "Web Proxy (deleted)" instead of "source no longer
        available", which is the whole reason delete became a tombstone.
        """
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(deleted=True, deleted_at="2026-01-01T00:00:00Z")

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 200
        assert _body(resp)["data"]["deleted"] is True
        # And it asked for them explicitly — the default read hides tombstones.
        assert repo.get_preset.call_args.kwargs["include_deleted"] is True

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_tenant_presets_have_no_version_history(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_005_NOT_VERSIONED"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_missing_version_is_its_own_code(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_version.return_value = None

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions/9.9.9",
            path_params={
                "node_id": "mediaconvert-submit",
                "preset_id": "web-proxy",
                "version": "9.9.9",
            },
        )
        assert resp["statusCode"] == 404
        assert _code(resp) == "PRESET_006_VERSION_NOT_FOUND"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_the_version_scoped_list_prepends_the_synthesized_default(self, repo, node_repo, ctx):
        """One uniform "pick a starting point" path.

        The Default is assembled from the node version's ``default_values`` at read
        time, never persisted, and must lead the list.
        """
        ctx.return_value = _ctx()
        repo.list_presets_for_node.return_value = [_preset()]
        version = MagicMock()
        version.default_values = {"source_mode": "upstream"}
        node_repo.return_value.get_version.return_value = version

        resp = _resolve(
            "GET",
            "/nodes/mediaconvert-submit/versions/2.0.0/presets",
            path_params={"node_id": "mediaconvert-submit", "version": "2.0.0"},
        )
        items = _body(resp)["data"]["items"]
        assert items[0]["presetId"] == "__default__"
        assert items[0]["origin"] == "system"


# ---------------------------------------------------------------------------
# The platform carve-out (AR-P2-7) — the reason this file matters most
# ---------------------------------------------------------------------------


class TestPlatformCarveOut:
    """A tenant ``*:*`` must NEVER satisfy the platform-plane capability.

    ``_PLATFORM_PRESET_SCOPES`` is checked in-handler precisely because the edge
    cannot see a record's origin. Nothing asserted it worked.
    """

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_admin_cannot_create_a_platform_preset(
        self, repo, node_repo, ctx, node_version
    ):
        ctx.return_value = _ctx(platform_admin=False)
        node_repo.return_value.get_version.return_value = node_version

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Shared Proxy",
                "target_node_version": "2.0.0",
                "configuration": {},
                "scope": "platform",
            },
        )
        assert resp["statusCode"] == 403
        assert _code(resp) == "PRESET_001_PLATFORM_ADMIN_REQUIRED"
        repo.create_tenant_preset.assert_not_called()
        repo.publish_version.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_admin_cannot_publish_a_version(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=False)

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"version": "1.1.0", "configuration": {}},
        )
        assert resp["statusCode"] == 403
        assert _code(resp) == "PRESET_001_PLATFORM_ADMIN_REQUIRED"
        # Gated BEFORE the body is even parsed, so nothing is validated or written.
        repo.publish_version.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_admin_cannot_deprecate_a_system_preset(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=False)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"deprecated": True},
        )
        assert resp["statusCode"] == 403
        repo.set_deprecated.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_platform_admin_CAN_deprecate_a_system_preset(self, repo, ctx):
        """The positive case, so the gate is not just "everything is 403"."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)
        repo.set_deprecated.return_value = _preset(
            origin=PresetOrigin.SYSTEM, owner_tenant_id=None, deprecated=True
        )

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"deprecated": True},
        )
        assert resp["statusCode"] == 200
        repo.set_deprecated.assert_called_once()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_system_preset_rejects_a_config_edit_even_from_a_platform_admin(self, repo, ctx):
        """Seeding is a system preset's only writer."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"configuration": {"source_mode": "asset_service"}},
        )
        assert resp["statusCode"] == 403
        assert _code(resp) == "PRESET_010_SYSTEM_READ_ONLY"

    def test_scope_system_is_rejected_by_the_request_model(self):
        """Not a route check — the model refuses to represent it at all."""
        from pydantic import ValidationError

        from nodes.domain.presets import CreatePresetRequest

        with pytest.raises(ValidationError):
            CreatePresetRequest(name="x", target_node_version="2.0.0", scope=PresetOrigin.SYSTEM)


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


class TestCreate:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_creates_a_tenant_preset_with_a_derived_range(self, repo, node_repo, ctx, node_version):
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.create_tenant_preset.side_effect = lambda p, **_: p

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={"name": "Mine", "target_node_version": "2.0.0", "configuration": {}},
        )
        assert resp["statusCode"] == 201
        created = repo.create_tenant_preset.call_args[0][0]
        # Defaults to compatible-with-this-MAJOR rather than pinning one version.
        #
        # This is a REGRESSION GUARD: `CreatePresetRequest.node_version_range` used to
        # default to `"*"`, which made the route's `or f"^{target}"` fallback dead
        # code. Every API-created preset then claimed validity for every node
        # version — including a future MAJOR whose configSchema it was never
        # validated against — so the builder would offer it for an incompatible
        # version and the applied config would fail at deploy.
        assert created.node_version_range == "^2.0.0"
        assert created.origin == PresetOrigin.TENANT

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_an_explicit_range_is_honoured_including_a_wildcard(
        self, repo, node_repo, ctx, node_version
    ):
        """The default is derived, but "all versions" stays expressible on purpose."""
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.create_tenant_preset.side_effect = lambda p, **_: p

        for requested in ("*", ">=2.0.0 <4.0.0", "2.0.0"):
            _resolve(
                "POST",
                "/nodes/mediaconvert-submit/presets",
                path_params={"node_id": "mediaconvert-submit"},
                body={
                    "name": "Mine",
                    "target_node_version": "2.0.0",
                    "configuration": {},
                    "node_version_range": requested,
                },
            )
            assert repo.create_tenant_preset.call_args[0][0].node_version_range == requested

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    def test_an_unknown_node_version_is_404_not_a_write(self, node_repo, ctx):
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = None

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={"name": "Mine", "target_node_version": "9.9.9", "configuration": {}},
        )
        assert resp["statusCode"] == 404
        assert _code(resp) == "NODE_002_VERSION_NOT_FOUND"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_an_invalid_configuration_is_422_and_persists_NOTHING(self, repo, node_repo, ctx):
        ctx.return_value = _ctx()
        version = MagicMock()
        version.config_schema = {
            "type": "object",
            "properties": {"quality": {"type": "integer", "maximum": 10}},
            "required": ["quality"],
        }
        node_repo.return_value.get_version.return_value = version

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Bad",
                "target_node_version": "2.0.0",
                "configuration": {"quality": 99},
            },
        )
        assert resp["statusCode"] == 422
        assert _code(resp) == "PRESET_003_INVALID_CONFIGURATION"
        repo.create_tenant_preset.assert_not_called()
        # Field-level detail, so the dialog can point at the offending input.
        assert _body(resp)["error"]["details"]

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_duplicate_is_409(self, repo, node_repo, ctx, node_version):
        from nodes.api.routes.presets import PresetConflictError

        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.create_tenant_preset.side_effect = PresetConflictError("exists")

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={"name": "Mine", "target_node_version": "2.0.0", "configuration": {}},
        )
        assert resp["statusCode"] == 409
        assert _code(resp) == "PRESET_007_ALREADY_EXISTS"


class TestSaveAsPreset:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_save_over_forwards_the_optimistic_lock(self, repo, node_repo, ctx, node_version):
        """Without it, two editors silently clobber each other."""
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)
        repo.update_tenant_preset.return_value = _preset(revision=4)

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/from-instance",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Mine",
                "target_node_version": "2.0.0",
                "configuration": {},
                "overwrite_preset_id": "web-proxy",
                "expected_revision": 3,
            },
        )
        assert resp["statusCode"] == 200
        assert repo.update_tenant_preset.call_args.kwargs["expected_revision"] == 3

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_stale_revision_is_409(self, repo, node_repo, ctx, node_version):
        from nodes.api.routes.presets import PresetConflictError

        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)
        repo.update_tenant_preset.side_effect = PresetConflictError("stale")

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/from-instance",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Mine",
                "target_node_version": "2.0.0",
                "configuration": {},
                "overwrite_preset_id": "web-proxy",
                "expected_revision": 1,
            },
        )
        assert resp["statusCode"] == 409
        assert _code(resp) == "PRESET_008_REVISION_CONFLICT"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_save_over_a_preset_that_vanished_is_404_not_500(
        self, repo, node_repo, ctx, node_version
    ):
        """`_serialize(None)` used to raise AttributeError here → 500."""
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)
        repo.update_tenant_preset.return_value = None

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/from-instance",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Mine",
                "target_node_version": "2.0.0",
                "configuration": {},
                "overwrite_preset_id": "web-proxy",
            },
        )
        assert resp["statusCode"] == 404
        assert _code(resp) == "PRESET_002_NOT_FOUND"


class TestCopy:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_records_copied_from_provenance(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(
            origin=PresetOrigin.SYSTEM, owner_tenant_id=None, latest_version="1.2.0"
        )
        repo.create_tenant_preset.side_effect = lambda p, **_: p

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/copy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={},
        )
        assert resp["statusCode"] == 201
        created = repo.create_tenant_preset.call_args[0][0]
        assert created.origin == PresetOrigin.TENANT
        assert created.copied_from == {
            "origin": "system",
            "preset_id": "web-proxy",
            "version": "1.2.0",
        }

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_preset_is_not_copyable(self, repo, ctx):
        """Copy exists to customize a SHARED preset; duplicating your own is a create."""
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/copy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={},
        )
        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_009_NOT_COPYABLE"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_the_synthesized_default_is_not_copyable(self, repo, ctx):
        """It has no persisted identity to copy from."""
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(
            preset_id="__default__", origin=PresetOrigin.SYSTEM, owner_tenant_id=None
        )

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/__default__/copy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "__default__"},
            body={},
        )
        assert resp["statusCode"] == 404

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_copy_collision_is_409_not_500(self, repo, ctx):
        """Copy was the one write path that did not handle this."""
        from nodes.api.routes.presets import PresetConflictError

        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)
        repo.create_tenant_preset.side_effect = PresetConflictError("exists")

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/copy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={},
        )
        assert resp["statusCode"] == 409
        assert _code(resp) == "PRESET_007_ALREADY_EXISTS"


class TestUpdate:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_vanished_pointer_is_404_not_500(self, repo, ctx):
        """`set_deprecated` returns None; it used to reach `_serialize(None)`."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)
        repo.set_deprecated.return_value = None

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"deprecated": True},
        )
        assert resp["statusCode"] == 404
        assert _code(resp) == "PRESET_002_NOT_FOUND"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_platform_preset_config_is_immutable(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"configuration": {"source_mode": "upstream"}},
        )
        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_011_IMMUTABLE_CONFIGURATION"


class TestPublishVersion:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_duplicate_version_is_409(self, repo, node_repo, ctx, node_version):
        from nodes.api.routes.presets import PresetConflictError

        ctx.return_value = _ctx(platform_admin=True)
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)
        repo.publish_version.side_effect = PresetConflictError("immutable")

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"version": "1.0.0", "configuration": {}},
        )
        assert resp["statusCode"] == 409
        assert _code(resp) == "PRESET_012_VERSION_EXISTS"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_preset_cannot_be_versioned(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"version": "1.1.0", "configuration": {}},
        )
        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_005_NOT_VERSIONED"


class TestDeleteAndRestore:
    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_delete_soft_deletes_a_tenant_preset(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)
        repo.delete_tenant_preset.return_value = True

        resp = _resolve(
            "DELETE",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 200
        assert _body(resp)["data"]["deleted"] is True
        repo.delete_tenant_preset.assert_called_once()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_shared_presets_are_deprecated_not_deleted(self, repo, ctx):
        for origin in (PresetOrigin.SYSTEM, PresetOrigin.PLATFORM):
            repo.reset_mock()
            ctx.return_value = _ctx(platform_admin=True)
            repo.get_preset.return_value = _preset(origin=origin, owner_tenant_id=None)

            resp = _resolve(
                "DELETE",
                "/nodes/mediaconvert-submit/presets/web-proxy",
                path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            )
            assert resp["statusCode"] == 403
            assert _code(resp) == "PRESET_013_NOT_DELETABLE"
            repo.delete_tenant_preset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_preset_owned_by_another_tenant_is_not_deletable(self, repo, ctx):
        """Layer two of decision 3a: origin AND ownership, checked on the record."""
        ctx.return_value = _ctx(tenant_id="tenant-a")
        repo.get_preset.return_value = _preset(
            origin=PresetOrigin.TENANT, owner_tenant_id="tenant-b"
        )

        resp = _resolve(
            "DELETE",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 403
        repo.delete_tenant_preset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_restore_clears_a_tombstone(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.side_effect = [
            _preset(origin=PresetOrigin.TENANT, deleted=True),
            _preset(origin=PresetOrigin.TENANT, deleted=False),
        ]
        repo.restore_tenant_preset.return_value = True

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/restore",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 200
        assert _body(resp)["data"]["deleted"] is False
        # It must read tombstones — every other write path deliberately cannot.
        assert repo.get_preset.call_args_list[0].kwargs["include_deleted"] is True

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_restoring_a_live_preset_is_409(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT, deleted=False)
        repo.restore_tenant_preset.return_value = False

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/restore",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
        )
        assert resp["statusCode"] == 409
        assert _code(resp) == "PRESET_014_NOT_DELETED"


# ---------------------------------------------------------------------------
# Every route is reachable and mapped at the edge
# ---------------------------------------------------------------------------


def test_every_registered_preset_route_has_an_authorizer_entry():
    """An unmapped route resolves to NOT_FOUND and is DENIED for everyone.

    The generic guardrail enumerates all of ``backend/src``; this asserts it for the
    preset routes specifically, and names the capability, so a new route added here
    without a table entry fails in the file that owns the routes.
    """
    import re

    authorizer_root = Path(_src) / "auth" / "custom_authorizer"
    if str(authorizer_root) not in sys.path:
        sys.path.insert(0, str(authorizer_root))
    from route_permissions import get_required_permission

    source = (Path(_src) / "nodes" / "api" / "routes" / "presets.py").read_text()
    declared = re.findall(r'@app\.(get|post|patch|delete)\("(/nodes[^"]*)"', source)
    assert declared, "no preset routes discovered — the regex is wrong"

    for method, raw_path in declared:
        path = re.sub(r"<[^>]+>", "*", raw_path).strip("/")
        resolved = get_required_permission(method.upper(), path)
        assert resolved != "NOT_FOUND", f"{method.upper()} {path} is unmapped → 403 for all"
        assert resolved and resolved.startswith("nodes:"), (
            f"{method.upper()} {path} resolved to {resolved!r}"
        )


# ---------------------------------------------------------------------------
# Dated sunset
# ---------------------------------------------------------------------------


class TestDatedSunset:
    """PATCH-level behaviour of the sunset announcement.

    Three things are asserted that the repository tests cannot see, because they are
    decisions about the SHAPE of the API rather than the write:

    * a sunset is legal on BOTH shared planes. The system plane is where it matters
      most — those are the presets with the most pipelines built on them — and it was
      the plane the first cut refused;
    * one PATCH can announce and withdraw together, because "withdraw it and say when
      support ends" is one decision, not two;
    * a tenant preset REFUSES it out loud. The repository's field allowlist silently
      dropped the attributes, so the request returned 200 having written nothing —
      an API reporting success for work it did not do.
    """

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_platform_admin_can_announce_a_sunset_on_a_platform_preset(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)
        repo.set_sunset.return_value = _preset(
            origin=PresetOrigin.PLATFORM,
            owner_tenant_id=None,
            sunset_at="2026-12-01",
            sunset_note="Superseded by web-proxy-1080p",
        )

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01", "sunsetNote": "Superseded by web-proxy-1080p"},
        )

        assert resp["statusCode"] == 200
        repo.set_sunset.assert_called_once()
        assert repo.set_sunset.call_args.kwargs["sunset_at"] == "2026-12-01"
        assert repo.set_sunset.call_args.kwargs["sunset_note"] == "Superseded by web-proxy-1080p"
        # Announcing must not withdraw.
        repo.set_deprecated.assert_not_called()
        # The wire shape is camelCase, which is what the badge reads.
        data = _body(resp)["data"]
        assert data["sunsetAt"] == "2026-12-01"
        assert data["sunsetNote"] == "Superseded by web-proxy-1080p"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_platform_admin_can_announce_a_sunset_on_a_SYSTEM_preset(self, repo, ctx):
        """The shipped catalog is the one that most needs a notice period."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)
        repo.set_sunset.return_value = _preset(
            origin=PresetOrigin.SYSTEM, owner_tenant_id=None, sunset_at="2026-12-01"
        )

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01"},
        )

        assert resp["statusCode"] == 200
        assert _body(resp)["data"]["sunsetAt"] == "2026-12-01"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_system_preset_still_refuses_every_non_governance_write(self, repo, ctx):
        """Widening the system branch must not turn it into a general update path."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"name": "Renamed"},
        )

        assert resp["statusCode"] == 403
        assert _code(resp) == "PRESET_010_SYSTEM_READ_ONLY"
        repo.set_sunset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_non_admin_cannot_announce_a_sunset(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=False)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.SYSTEM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01"},
        )

        assert resp["statusCode"] == 403
        repo.set_sunset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_one_patch_can_announce_and_withdraw_together(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)
        repo.set_sunset.return_value = _preset(
            origin=PresetOrigin.PLATFORM, owner_tenant_id=None, sunset_at="2026-12-01"
        )
        repo.set_deprecated.return_value = _preset(
            origin=PresetOrigin.PLATFORM,
            owner_tenant_id=None,
            sunset_at="2026-12-01",
            deprecated=True,
        )

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01", "deprecated": True},
        )

        assert resp["statusCode"] == 200
        repo.set_sunset.assert_called_once()
        repo.set_deprecated.assert_called_once()
        # The response is the record from the LAST write, so both are visible.
        data = _body(resp)["data"]
        assert data["sunsetAt"] == "2026-12-01"
        assert data["deprecated"] is True

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_an_empty_string_cancels_the_announcement(self, repo, ctx):
        """`''` is "cancel"; `None`/absent is "leave alone". A PATCH needs both."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(
            origin=PresetOrigin.PLATFORM, owner_tenant_id=None, sunset_at="2026-12-01"
        )
        repo.set_sunset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": ""},
        )

        assert resp["statusCode"] == 200
        assert repo.set_sunset.call_args.kwargs["sunset_at"] == ""
        assert _body(resp)["data"]["sunsetAt"] is None

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_tenant_preset_refuses_a_sunset_out_loud(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_preset.return_value = _preset(origin=PresetOrigin.TENANT)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01"},
        )

        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_015_SUNSET_NOT_APPLICABLE"
        # The write that would have dropped the field must not happen at all.
        repo.update_tenant_preset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_vanished_pointer_during_a_sunset_is_404_not_500(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)
        repo.set_sunset.return_value = None

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01"},
        )

        assert resp["statusCode"] == 404
        assert _code(resp) == "PRESET_002_NOT_FOUND"
        # A failed sunset must not fall through to the deprecation write.
        repo.set_deprecated.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_platform_patch_touching_nothing_mutable_is_400(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"name": "Renamed"},
        )

        assert resp["statusCode"] == 400
        assert _code(resp) == "PRESET_011_IMMUTABLE_CONFIGURATION"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_date_that_is_not_iso8601_is_rejected(self, repo, ctx):
        """Every comparison on this field is lexicographic, so the format IS the contract.

        Without validation `"next Tuesday"` stores fine and the badge's "is this in
        the past?" test silently means nothing.
        """
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "next Tuesday"},
        )

        # 400, not 422: a malformed BODY is `parse_request_body`'s BadRequestError,
        # while 422 is reserved for a configuration that fails the node's configSchema.
        assert resp["statusCode"] == 400
        repo.set_sunset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_note_with_no_date_is_rejected(self, repo, ctx):
        """The note explains a date; the write that stores it is keyed off the date."""
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetNote": "going away soon"},
        )

        assert resp["statusCode"] == 400
        repo.set_sunset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_a_full_datetime_is_accepted(self, repo, ctx):
        ctx.return_value = _ctx(platform_admin=True)
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)
        repo.set_sunset.return_value = _preset(
            origin=PresetOrigin.PLATFORM,
            owner_tenant_id=None,
            sunset_at="2026-12-01T23:59:00",
        )

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"sunsetAt": "2026-12-01T23:59:00"},
        )

        assert resp["statusCode"] == 200


# ---------------------------------------------------------------------------
# Request-body casing
# ---------------------------------------------------------------------------


class TestRequestBodyContract:
    """The wire contract for a preset request body: camelCase, and strict.

    These models were plain ``BaseModel``s with pydantic's default
    ``extra="ignore"``, while every response from the same routes is camelCased by
    ``json_response``. So ``targetNodeVersion``, ``nodeVersionRange`` and
    ``expectedRevision`` — the three the browser client actually sends — were
    accepted and then DISCARDED, and nothing failed loudly:

    * create answered 422 for a missing ``target_node_version`` the caller had sent;
    * a range edit returned 200 and did not change the range;
    * ``expectedRevision`` never reached the conditional write, so the optimistic
      lock silently did not exist and two editors overwrote each other with no 409.

    They now derive from the shared ``BaseRequest``, which is the repo's API-boundary
    base everywhere else (``UpdatePipelineRequest`` and friends): camelCase aliases
    plus ``extra="forbid"``. The second half is what stops this recurring — the next
    wrong spelling is a 400 at the boundary, not a value dropped on the floor.
    """

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_create_accepts_camelCase(self, repo, node_repo, ctx, node_version):
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = None
        repo.create_tenant_preset.side_effect = lambda preset, **kw: preset

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Web Proxy",
                "targetNodeVersion": "2.0.0",
                "nodeVersionRange": ">=2.0.0 <3.0.0",
                "configuration": {},
            },
        )

        assert resp["statusCode"] == 201
        written = repo.create_tenant_preset.call_args.args[0]
        assert written.target_node_version == "2.0.0"
        # The explicit range must survive — not be replaced by the `^target` default.
        assert written.node_version_range == ">=2.0.0 <3.0.0"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_misspelled_field_is_rejected_rather_than_dropped(
        self, repo, node_repo, ctx, node_version
    ):
        """The half that stops the silent-drop class of bug recurring."""
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = None

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets",
            path_params={"node_id": "mediaconvert-submit"},
            body={
                "name": "Web Proxy",
                "targetNodeVersion": "2.0.0",
                "configuration": {},
                # One character off. Under `extra="ignore"` this was a 201 that
                # quietly stored `^2.0.0` instead of the range the caller asked for.
                "nodeVersionRang": ">=2.0.0 <3.0.0",
            },
        )

        assert resp["statusCode"] == 400
        repo.create_tenant_preset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_a_misspelled_optimistic_lock_is_rejected(self, repo, node_repo, ctx, node_version):
        """The one that was doing real damage, at the layer that can catch it.

        A dropped ``expectedRevision`` is invisible in the response: the PATCH
        succeeds either way, and the only symptom is a lost update some time later
        when two people had the same preset open.
        """
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(revision=4)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"name": "Renamed", "expected_revison": 4},
        )

        assert resp["statusCode"] == 400
        repo.update_tenant_preset.assert_not_called()

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_the_optimistic_lock_guard_reaches_the_write(self, repo, node_repo, ctx, node_version):
        """`expectedRevision` is the whole point of the 409 path."""
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(revision=4)
        repo.update_tenant_preset.return_value = _preset(revision=5)

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"name": "Renamed", "expectedRevision": 4},
        )

        assert resp["statusCode"] == 200
        assert repo.update_tenant_preset.call_args.kwargs["expected_revision"] == 4

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_an_edited_version_range_actually_changes(self, repo, node_repo, ctx, node_version):
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset()
        repo.update_tenant_preset.return_value = _preset(node_version_range="^3.0.0")

        resp = _resolve(
            "PATCH",
            "/nodes/mediaconvert-submit/presets/web-proxy",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={"nodeVersionRange": "^3.0.0"},
        )

        assert resp["statusCode"] == 200
        updates = repo.update_tenant_preset.call_args.args[2]
        assert updates["node_version_range"] == "^3.0.0"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_save_as_preset_accepts_camelCase(self, repo, node_repo, ctx, node_version):
        ctx.return_value = _ctx()
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = None
        repo.create_tenant_preset.side_effect = lambda preset, **kw: preset

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/from-instance",
            path_params={"node_id": "mediaconvert-submit"},
            body={"name": "From Instance", "targetNodeVersion": "2.0.0", "configuration": {}},
        )

        assert resp["statusCode"] == 201
        assert repo.create_tenant_preset.call_args.args[0].target_node_version == "2.0.0"

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._get_node_repo")
    @patch("nodes.api.routes.presets._repo")
    def test_publish_accepts_camelCase(self, repo, node_repo, ctx, node_version):
        ctx.return_value = _ctx(platform_admin=True)
        node_repo.return_value.get_version.return_value = node_version
        repo.get_preset.return_value = _preset(origin=PresetOrigin.PLATFORM, owner_tenant_id=None)

        resp = _resolve(
            "POST",
            "/nodes/mediaconvert-submit/presets/web-proxy/versions",
            path_params={"node_id": "mediaconvert-submit", "preset_id": "web-proxy"},
            body={
                "version": "1.1.0",
                "configuration": {},
                "nodeVersionRange": "^2.1.0",
                "targetNodeVersion": "2.1.0",
            },
        )

        assert resp["statusCode"] == 201
        pointer = repo.publish_version.call_args.args[0]
        assert pointer.node_version_range == "^2.1.0"
        assert pointer.target_node_version == "2.1.0"
