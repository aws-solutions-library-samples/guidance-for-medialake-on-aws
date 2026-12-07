"""Flattening the asset tree into editable representation candidates.

``_list_asset_representations`` turns the Assets API tree into one candidate per
available Location. Two properties matter for the edit flow: an unavailable
Location is not a candidate (offering one sends the user after bytes that are not
there), and the candidate carries enough description to be named back to them.
"""

from __future__ import annotations

from unittest.mock import patch

import server
from server import _list_asset_representations


def _tree(*representations):
    return {"representations": list(representations)}


def _rep(rep_id, purposes, locations, technical=None, fmt=None):
    return {
        "representationId": rep_id,
        "purposes": list(purposes),
        "technical": technical or {},
        "components": [
            {
                "componentId": f"{rep_id}-c1",
                **({"format": fmt} if fmt else {}),
                "locations": list(locations),
            }
        ],
    }


def _loc(uri, status="available"):
    return {"uri": uri, "storageStatus": status}


class TestOnlyFetchableLocationsBecomeCandidates:
    def test_available_location_is_a_candidate(self):
        tree = _tree(_rep("rep-1", ["source_original"], [_loc("s3://b/a.jpg")]))
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            candidates = _list_asset_representations("asset-1", "t-1")

        assert [c["representation_id"] for c in candidates] == ["rep-1"]
        assert candidates[0]["uri"] == "s3://b/a.jpg"

    def test_archived_or_deleted_locations_are_excluded(self):
        tree = _tree(
            _rep("rep-cold", ["original"], [_loc("s3://b/cold.tif", "archived")]),
            _rep("rep-live", ["viewing_proxy"], [_loc("s3://b/live.jpg")]),
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            candidates = _list_asset_representations("asset-1", "t-1")

        assert [c["representation_id"] for c in candidates] == ["rep-live"]

    def test_a_location_without_a_uri_is_not_a_candidate(self):
        tree = _tree(_rep("rep-1", ["original"], [{"storageStatus": "available"}]))
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            assert _list_asset_representations("asset-1", "t-1") == []

    def test_an_unreadable_asset_yields_no_candidates_rather_than_raising(self):
        with patch.object(server, "_fetch_asset_tree", return_value=None):
            assert _list_asset_representations("asset-1", "t-1") == []


class TestCandidatesCarryADescription:
    def test_label_reports_purpose_format_and_dimensions(self):
        tree = _tree(
            _rep(
                "rep-hi",
                ["original"],
                [_loc("s3://b/hi.png")],
                technical={"format": "png", "width": 4000, "height": 3000},
            )
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            (candidate,) = _list_asset_representations("asset-1", "t-1")

        assert "original" in candidate["label"]
        assert "PNG" in candidate["label"]
        assert "4000×3000" in candidate["label"]
        assert "rep-hi" in candidate["label"]

    def test_component_format_wins_over_the_representation_default(self):
        tree = _tree(
            _rep(
                "rep-1",
                ["original"],
                [_loc("s3://b/a.webp")],
                technical={"format": "jpeg"},
                fmt="webp",
            )
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            (candidate,) = _list_asset_representations("asset-1", "t-1")

        assert candidate["format"] == "webp"

    def test_a_representation_without_metadata_is_still_offerable(self):
        """Open-world: a legacy rep with no technical block must not vanish."""
        tree = _tree(_rep("rep-bare", [], [_loc("s3://b/bare.bin")]))
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            (candidate,) = _list_asset_representations("asset-1", "t-1")

        assert candidate["representation_id"] == "rep-bare"
        assert "unclassified" in candidate["label"]


class TestOneCandidatePerRepresentation:
    """A representation is offered ONCE however many Locations it stores.

    Found against live <dev-env> data: the image-proxy ladder stores 400.webp and
    800.webp under a single `thumbnail` representation, so a per-Location
    enumeration listed that rep twice under one identical label — two options the
    user cannot tell apart, both resolving to the same choice.
    """

    def test_a_multi_tier_thumbnail_is_listed_once(self):
        tree = _tree(
            _rep(
                "rep-thumb",
                ["thumbnail"],
                [_loc("s3://b/400.webp"), _loc("s3://b/800.webp")],
                technical={"format": "webp", "width": 800, "height": 800},
            )
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            candidates = _list_asset_representations("asset-1", "t-1")

        assert [c["representation_id"] for c in candidates] == ["rep-thumb"]
        # The first AVAILABLE location is the one that gets fetched.
        assert candidates[0]["uri"] == "s3://b/400.webp"

    def test_an_unavailable_first_location_does_not_shadow_a_good_one(self):
        tree = _tree(
            _rep(
                "rep-thumb",
                ["thumbnail"],
                [_loc("s3://b/cold.webp", "archived"), _loc("s3://b/warm.webp")],
            )
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            (candidate,) = _list_asset_representations("asset-1", "t-1")

        assert candidate["uri"] == "s3://b/warm.webp"

    def test_a_representation_with_no_available_location_is_not_offered(self):
        tree = _tree(
            _rep("rep-cold", ["original"], [_loc("s3://b/a.tif", "archived")]),
            _rep("rep-live", ["thumbnail"], [_loc("s3://b/b.webp")]),
        )
        with patch.object(server, "_fetch_asset_tree", return_value=tree):
            candidates = _list_asset_representations("asset-1", "t-1")

        assert [c["representation_id"] for c in candidates] == ["rep-live"]
