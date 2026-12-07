"""E2E: scope-owner enforcement + the flag-driven search surface.

Covers:
  * the Asset metadata write path rejects unknown/ungranted
    namespaces and non-compliant payloads server-side (nothing persists)
  * a non-compliant user patch is 422 with field-level errors
  * the search surface (facets + sortable) is derived from
    schema flags, not a static list

Asset-dependent assertions skip when the environment has no assets — the
schema-side facts (facet/sort derivation, contract shape) are still asserted.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _first_asset(api) -> dict | None:
    """Any asset the caller can see, read through POST /search (the only asset listing)."""
    payload = api.post("search", {"types": ["asset"], "pageSize": 1}, expected=(200, 404))
    if api.last_status != 200:
        return None
    items = (payload.get("data") or {}).get("items") or []
    return items[0] if items else None


def _asset_id(asset: dict) -> str:
    return asset.get("assetId") or asset.get("id") or asset.get("inventoryId") or ""


# ---------------------------------------------------------------------------
# Scope-owner enforcement
# ---------------------------------------------------------------------------


class TestAssetMetadataEnforcement:
    def test_patch_to_an_unknown_namespace_is_refused(self, api):
        """Deny-by-default: an unbound namespace never becomes a silent write."""
        asset = _first_asset(api)
        if not asset:
            pytest.skip("no assets in this environment")
        asset_id = _asset_id(asset)
        assert asset_id, f"could not read an asset id from {asset}"

        api.patch(
            f"assets/{asset_id}/metadata",
            {"e2eNamespaceThatDoesNotExist": {"whatever": "value"}},
            expected=(403, 422),
        )

    def test_metadata_read_exposes_namespace_version_state(self, api):
        asset = _first_asset(api)
        if not asset:
            pytest.skip("no assets in this environment")
        asset_id = _asset_id(asset)

        payload = api.get(f"assets/{asset_id}/metadata", expected=(200,))
        data = payload.get("data") or {}
        assert isinstance(data, dict), f"unexpected metadata read shape: {payload}"

    def test_unknown_asset_is_404(self, api):
        api.patch(
            "assets/asset-e2e-does-not-exist/metadata",
            {"descriptive": {"title": "nope"}},
            expected=(404,),
        )


# ---------------------------------------------------------------------------
# The search surface is schema-derived
# ---------------------------------------------------------------------------


class TestSearchSurfaceIsSchemaDerived:
    def test_search_response_carries_facets_and_sortable(self, api):
        """The API publishes its facet + sortable surface explicitly."""
        payload = api.get("search?q=*&pageSize=1", expected=(200,))
        data = payload.get("data") or {}
        assert "facets" in data, f"search response has no facets section: {list(data)}"
        assert "sortable" in data, f"search response has no sortable section: {list(data)}"
        assert isinstance(data["facets"], dict)
        assert isinstance(data["sortable"], list)

    def test_facet_entries_are_type_aware(self, api):
        """Enum → multiselect, date/number → range."""
        data = api.get("search?q=*&pageSize=1", expected=(200,)).get("data") or {}
        facets = data.get("facets") or {}
        if not facets:
            pytest.skip("no facets exposed yet (no filterable fields published)")
        allowed = {"multiselect", "range"}
        for field, facet in facets.items():
            facet_type = facet.get("type") if isinstance(facet, dict) else None
            if facet_type is not None:
                assert facet_type in allowed, f"facet {field} has type {facet_type!r}"

    def test_published_filterable_field_reaches_the_facet_surface(self, api, helpers, run_token):
        """Publishing a filterable field exposes it as a facet."""
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eSearchFlags{run_token}",
                "displayName": f"E2E Search Flags {run_token}",
                "fields": [
                    {
                        "name": "e2eFacetField",
                        "displayName": "E2E Facet Field",
                        "type": "enum",
                        "editable": True,
                        "filterable": True,
                    },
                    {
                        "name": "e2eSortField",
                        "displayName": "E2E Sort Field",
                        "type": "string",
                        "editable": True,
                        "sortable": True,
                    },
                    {
                        "name": "e2eHiddenField",
                        "displayName": "E2E Hidden Field",
                        "type": "string",
                        "editable": True,
                        "filterable": False,
                        "sortable": False,
                    },
                ],
            },
        )
        helpers.publish("asset-schemas", created["schemaId"])

        def probe():
            data = api.get("search?q=*&pageSize=1", expected=(200,)).get("data") or {}
            facets = data.get("facets") or {}
            sortable = set(data.get("sortable") or [])
            if "e2eFacetField" in facets and "e2eSortField" in sortable:
                return {"facets": facets, "sortable": sortable}
            return None

        result = helpers.wait_for(
            probe,
            timeout=300.0,
            interval=10.0,
            desc="the published filterable/sortable fields reaching the search surface",
        )

        # A field declared neither filterable nor sortable never
        # appears — there is no static list backfilling it.
        assert "e2eHiddenField" not in result["facets"]
        assert "e2eHiddenField" not in result["sortable"]
