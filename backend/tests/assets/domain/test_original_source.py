"""Derivation matrix for the ⭑ original marker."""

from domain.original_source import derive_original_source


def _connector_rep(purposes=None, locations=None) -> dict:
    return {
        "representation_id": "rep-1",
        "purposes": purposes or ["source/original"],
        "produced_by": {"kind": "connector_run"},
        "components": [
            {
                "component_id": "comp-1",
                "locations": locations
                if locations is not None
                else [{"provider": "s3", "connector_id": "conn-42"}],
            }
        ],
    }


class TestDeriveOriginalSource:
    def test_connector_rep_carries_marker(self):
        marker = derive_original_source(_connector_rep())
        assert marker == {
            "provider": "s3",
            "connector_id": "conn-42",
            "classified_as": "source/original",
        }

    def test_non_connector_provenance_returns_none(self):
        for kind in ("node_run", "upload_run", "pipeline_run"):
            rep = _connector_rep()
            rep["produced_by"] = {"kind": kind}
            assert derive_original_source(rep) is None

    def test_missing_produced_by_returns_none(self):
        rep = _connector_rep()
        del rep["produced_by"]
        assert derive_original_source(rep) is None

    def test_reclassified_rep_keeps_marker_with_updated_classification(self):
        """Zero-copy promote adds a delivery purpose; the marker survives and
        classifiedAs tracks the promoted one.

        Under the type/subtype registry there is no separate `original` purpose to add:
        `source/original` and the old delivery-eligible `original` were two tags on one
        set of bytes, which is one purpose and one question about delivery. Promoting
        now means adding a real delivery purpose.
        """
        rep = _connector_rep(purposes=["source/original", "proxy/viewing"])
        marker = derive_original_source(rep)
        assert marker is not None
        assert marker["classified_as"] == "proxy/viewing"

    def test_producer_declared_purpose_is_the_classification(self):
        rep = _connector_rep(purposes=["master/preservation"])
        marker = derive_original_source(rep)
        assert marker is not None
        assert marker["classified_as"] == "master/preservation"

    def test_legacy_location_falls_back_to_asset_connector_id(self):
        """Rows without location.connector_id use first-location provider + core connector_id."""
        rep = _connector_rep(locations=[{"provider": "gcs"}])
        marker = derive_original_source(rep, asset_connector_id="conn-core")
        assert marker == {
            "provider": "gcs",
            "connector_id": "conn-core",
            "classified_as": "source/original",
        }

    def test_intake_location_wins_over_later_copies(self):
        """A replica location added later (no connector_id) does not steal provider."""
        rep = _connector_rep(
            locations=[
                {"provider": "azure_blob"},  # later copy, first in list
                {"provider": "s3", "connector_id": "conn-42"},  # intake-stamped
            ]
        )
        marker = derive_original_source(rep)
        assert marker is not None
        assert marker["provider"] == "s3"
        assert marker["connector_id"] == "conn-42"

    def test_no_locations_still_marks_with_core_fallback(self):
        rep = _connector_rep(locations=[])
        marker = derive_original_source(rep, asset_connector_id="conn-core")
        assert marker == {
            "provider": None,
            "connector_id": "conn-core",
            "classified_as": "source/original",
        }
