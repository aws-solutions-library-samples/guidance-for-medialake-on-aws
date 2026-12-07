"""The asset document's derived ``storage_tier``.

One classification for every reader: the search facet must say ``offline`` for exactly
the files resolve refuses with ``ASSET_RESOLVE_ARCHIVED``.
"""

from __future__ import annotations

import pytest
from workers.index_assets.logic import _build_index_document


def _tree(*locations: dict, effective_class: str | None = None) -> dict:
    return {
        "asset_id": "a1",
        "tenant_id": "t1",
        "effective_storage_class": effective_class,
        "representations": [
            {
                "representation_id": "rep-1",
                "purposes": ["source/original"],
                "components": [
                    {"component_id": "c1", "locations": [dict(loc) for loc in locations]}
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    ("locations", "expected"),
    [
        ([{"storage_class": "STANDARD"}], "online"),
        ([{"storage_class": "GLACIER_IR"}], "nearline"),
        ([{"storage_class": "STANDARD"}, {"storage_class": "DEEP_ARCHIVE"}], "offline"),
        ([{"storage_class": "INTELLIGENT_TIERING", "access_tier": "ARCHIVE_ACCESS"}], "offline"),
        ([{"storage_class": "INTELLIGENT_TIERING", "access_tier": "FREQUENT_ACCESS"}], "online"),
        # A superseded Location holds a previous version's bytes; it says nothing.
        (
            [
                {"storage_class": "STANDARD"},
                {"storage_class": "GLACIER", "storage_status": "superseded"},
            ],
            "online",
        ),
    ],
)
def test_storage_tier_is_the_coldest_current_location(locations, expected):
    assert _build_index_document(_tree(*locations))["storage_tier"] == expected


def test_without_locations_the_effective_class_decides():
    assert _build_index_document(_tree(effective_class="GLACIER"))["storage_tier"] == "offline"
    assert _build_index_document(_tree())["storage_tier"] == "online"
