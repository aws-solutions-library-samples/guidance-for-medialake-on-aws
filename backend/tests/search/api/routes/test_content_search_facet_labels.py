"""Facets must carry a FRIENDLY label, not leak a minted field id to the UI.

A facet arrives keyed by its logical ``fieldId`` (e.g. ``fld-system-asset-base-tags``).
Without a label the frontend humanizes that id into "Fld system asset base tags" —
a UID leaking as a facet title. The route attaches the binding's ``logical_name``
so the client renders a real label; this pins that contract.
"""

from __future__ import annotations

from domain.field_binding import BindingProjection, BindingSet, FieldBinding, Operation
from routes.content_search import _label_facets


def _proj(bindings: dict) -> BindingSet:
    """A BindingSet, because `_label_facets` searches every projection for a label.

    A facet is bound in whichever projection holds its field, and the label is the same
    wherever it came from — so labelling resolves across the set while a CLAUSE never does.
    """
    return BindingSet(
        {
            "asset": BindingProjection(
                projection="asset", revision=1, manifest_hash="test", bindings=bindings
            )
        }
    )


def _binding(field_id: str, logical_name: str | None) -> FieldBinding:
    return FieldBinding(
        field_id=field_id,
        projection="asset",
        projection_revision=1,
        mapping_type="keyword",
        operation_fields={Operation.FACET: field_id.replace("fld-system-asset-base-", "")},
        logical_name=logical_name,
    )


class TestFacetLabels:
    def test_a_facet_gets_its_bindings_logical_name(self):
        bindings = _proj(
            {"fld-system-asset-base-tags": _binding("fld-system-asset-base-tags", "Tags")}
        )
        labelled = _label_facets(
            {"fld-system-asset-base-tags": {"control": "multiselect", "buckets": []}}, bindings
        )
        assert labelled["fld-system-asset-base-tags"]["label"] == "Tags"
        # The original facet payload is preserved alongside the label.
        assert labelled["fld-system-asset-base-tags"]["control"] == "multiselect"

    def test_a_facet_without_a_binding_is_left_unlabelled(self):
        """An intrinsic facet with no logical name must not gain a bogus label —
        the client falls back to humanizing, which is correct for `asset_type`."""
        labelled = _label_facets(
            {"asset.assetType": {"control": "multiselect", "buckets": []}},
            _proj({}),
        )
        assert "label" not in labelled["asset.assetType"]

    def test_a_binding_with_no_logical_name_is_left_unlabelled(self):
        bindings = _proj({"fld-x": _binding("fld-x", None)})
        labelled = _label_facets({"fld-x": {"control": "range", "min": 0, "max": 9}}, bindings)
        assert "label" not in labelled["fld-x"]


class _Profile:
    """The one thing `_label_facets` reads from a profile: its facet list."""

    def __init__(self, *facets):
        self.facets = facets


class TestFacetOrderAndAuthoredLabels:
    def _facets(self, *ids):
        return {field_id: {"control": "multiselect", "buckets": []} for field_id in ids}

    def test_facets_come_back_in_the_profiles_order_not_the_merge_order(self):
        """The channels' aggregations merge in arbitrary order; the panel renders the keys in
        order, so without this an author's first facet could land 13th."""
        from domain.profile import FacetBinding

        profile = _Profile(FacetBinding("festival"), FacetBinding("year"), FacetBinding("codec"))
        labelled = _label_facets(self._facets("codec", "year", "festival"), _proj({}), profile)
        assert list(labelled) == ["festival", "year", "codec"]

    def test_a_facet_the_profile_does_not_list_goes_last(self):
        from domain.profile import FacetBinding

        profile = _Profile(FacetBinding("festival"))
        labelled = _label_facets(self._facets("stray", "festival"), _proj({}), profile)
        assert list(labelled) == ["festival", "stray"]

    def test_an_authored_label_wins_over_the_logical_name(self):
        from domain.profile import FacetBinding

        bindings = _proj({"fld-f": _binding("fld-f", "festival")})
        profile = _Profile(FacetBinding("fld-f", label="Festival"))
        labelled = _label_facets(self._facets("fld-f"), bindings, profile)
        assert labelled["fld-f"]["label"] == "Festival"

    def test_without_an_authored_label_the_logical_name_still_applies(self):
        from domain.profile import FacetBinding

        bindings = _proj({"fld-f": _binding("fld-f", "festival")})
        labelled = _label_facets(self._facets("fld-f"), bindings, _Profile(FacetBinding("fld-f")))
        assert labelled["fld-f"]["label"] == "festival"

    def test_without_a_profile_the_order_is_by_field_id(self):
        labelled = _label_facets(self._facets("b", "a"), _proj({}))
        assert list(labelled) == ["a", "b"]
