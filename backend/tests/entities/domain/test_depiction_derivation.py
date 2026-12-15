"""The pure half of the derived depictions."""

from __future__ import annotations

from domain.depiction_derivation import (
    SCOPE_BY_INT_EXT,
    SceneShooting,
    derived_depiction,
    pairs_of,
)


def _scene(scene_id: str, **kw) -> SceneShooting:
    return SceneShooting(
        production_scene_id=scene_id,
        location_ids=frozenset(kw.pop("locations", {"loc-1"})),
        narrative_location_ids=frozenset(kw.pop("narrative_locations", {"nl-1"})),
        **kw,
    )


class TestOnePairOneEdge:
    def test_nothing_connects_the_pair(self):
        assert derived_depiction("loc-1", "nl-1", []) is None
        # A scene at another place, or for another story place, does not count.
        assert derived_depiction("loc-1", "nl-1", [_scene("p1", locations={"loc-2"})]) is None
        assert (
            derived_depiction("loc-1", "nl-1", [_scene("p1", narrative_locations={"nl-2"})]) is None
        )

    def test_one_scene_gives_its_scope_period_and_header(self):
        metadata = derived_depiction(
            "loc-1",
            "nl-1",
            [
                _scene(
                    "p1",
                    int_ext="EXT",
                    shoot_dates=("2001-03-01", "2001-03-04"),
                    scene_header="EXT. EXAMPLE HOUSE - DAY",
                )
            ],
        )
        assert metadata == {
            "depictionScope": "exterior",
            "startDate": "2001-03-01",
            "endDate": "2001-03-04",
            "description": "EXT. EXAMPLE HOUSE - DAY",
        }

    def test_the_period_spans_every_contributing_scene(self):
        metadata = derived_depiction(
            "loc-1",
            "nl-1",
            [
                _scene("p1", int_ext="EXT", shoot_dates=("2009-06-30",)),
                _scene("p2", int_ext="EXT", shoot_dates=("2001-03-01", "2003-01-01")),
            ],
        )
        assert (metadata["startDate"], metadata["endDate"]) == ("2001-03-01", "2009-06-30")

    def test_disagreeing_scopes_mean_the_place_stood_in_for_all_of_it(self):
        metadata = derived_depiction(
            "loc-1", "nl-1", [_scene("p1", int_ext="INT"), _scene("p2", int_ext="EXT")]
        )
        assert metadata["depictionScope"] == "full"

    def test_an_unscheduled_unscoped_scene_still_depicts(self):
        """The fact is the connection; dates and scope are what it adds when known."""
        assert derived_depiction("loc-1", "nl-1", [_scene("p1")]) == {}

    def test_the_description_names_three_headers_and_counts_the_rest(self):
        scenes = [_scene(f"p{i}", scene_header=f"SC {i}") for i in range(5)]
        assert derived_depiction("loc-1", "nl-1", scenes)["description"] == (
            "SC 0; SC 1; SC 2 (+2 more)"
        )

    def test_every_int_ext_value_has_a_scope(self):
        """Total over the catalog's closed `intExt` vocabulary."""
        assert set(SCOPE_BY_INT_EXT) == {"INT", "EXT", "INT-EXT", "EST"}
        assert set(SCOPE_BY_INT_EXT.values()) <= {
            "exterior",
            "interior",
            "establishing",
            "aerial",
            "full",
        }


def test_a_scene_connects_the_cross_product_of_its_places():
    scene = _scene("p1", locations={"loc-1", "loc-2"}, narrative_locations={"nl-1"})
    assert pairs_of(scene) == {("loc-1", "nl-1"), ("loc-2", "nl-1")}
