"""The counterpart display block's ``geo`` member (pure domain).

A page maps the places it is RELATED to — a story place's shooting locations — from
one section query. That only works if every relationship document already carries
each counterpart's point, so the display builder copies it from the type's geo
display role (``geo_field``), the same way it copies the thumbnail from
``thumbnail_field``.

"""

from __future__ import annotations

from decimal import Decimal

import pytest
from domain.read_plane import build_entity_display, geo_point_of

_LOCATION_TYPE_ROW = {"title_field": "name", "geo_field": "coordinates"}


def _location(point: object) -> dict:
    return {
        "entity_id": "ent-stage-12",
        "entity_type_id": "location",
        "name": "Stage 12",
        "status": "active",
        "metadata": {"location": {"coordinates": point}},
    }


class TestTheGeoMember:
    def test_a_located_counterpart_carries_its_point(self):
        display = build_entity_display(
            _location({"lat": Decimal("34.14"), "lon": Decimal("-118.35")}),
            _LOCATION_TYPE_ROW,
        )
        assert display["geo"] == {"lat": 34.14, "lon": -118.35}

    def test_a_type_with_no_geo_role_carries_no_key(self):
        """'No key' means one thing — nothing to plot — so it is absent, not null."""
        display = build_entity_display(_location({"lat": 1, "lon": 2}), {"title_field": "name"})
        assert "geo" not in display

    def test_an_unset_point_carries_no_key(self):
        display = build_entity_display(_location(None), _LOCATION_TYPE_ROW)
        assert "geo" not in display

    def test_a_tombstone_carries_no_point(self):
        display = build_entity_display(None, _LOCATION_TYPE_ROW, entity_type_id="location")
        assert display["tombstone"] is True
        assert "geo" not in display


class TestOnlyARealPointIsPlotted:
    @pytest.mark.parametrize(
        "value",
        [
            {"lat": 91, "lon": 0},
            {"lat": 0, "lon": 181},
            {"lat": True, "lon": 0},
            {"lat": "north", "lon": 0},
            {"lat": float("nan"), "lon": 0},
            {"lat": 10},
            # The removed legacy spellings are a data defect, never a shape to accept.
            {"latitude": 34.1, "longitude": -118.3},
            [34.1, -118.3],
            "34.1, -118.3",
        ],
    )
    def test_anything_else_is_not_a_point(self, value):
        assert geo_point_of(value) is None

    def test_the_bounds_themselves_are_points(self):
        assert geo_point_of({"lat": -90, "lon": 180}) == {"lat": -90.0, "lon": 180.0}
