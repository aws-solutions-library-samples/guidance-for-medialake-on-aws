"""The asset snapshot an entity relationship carries, built from the asset's own records."""

from __future__ import annotations

import pytest
from domain.link_snapshot import MAX_FIELDS, build_link_snapshot, parse_fields

TREE = {
    "asset_id": "ast-1",
    "tenant_id": "default",
    "title": "Election Night",
    "asset_type": "video",
    "status": "active",
    "content_date": "2024-11-05",
    "metadata": {"descriptive.base": {"tags": ["news", "politics"], "language": "en"}},
}


def test_the_display_has_the_endpoint_shape():
    snap = build_link_snapshot(TREE, [], [])
    assert snap["display"] == {
        "title": "Election Night",
        "subtitle": None,
        "thumbnail": None,
        "type": "video",
        "tombstone": False,
        "status": "active",
    }


@pytest.mark.parametrize("status", ["trashed", "purging", "deleted"])
def test_a_trashed_or_purging_asset_is_a_tombstone(status):
    assert build_link_snapshot({**TREE, "status": status}, [], [])["display"]["tombstone"]


def test_predicates_resolve_names_aliases_snake_case_and_base_metadata():
    snap = build_link_snapshot(TREE, [], ["title", "type", "id", "contentDate", "tags", "language"])
    assert snap["predicates"] == {
        "title": "Election Night",
        "type": "video",
        "id": "ast-1",
        "contentDate": "2024-11-05",
        "tags": ["news", "politics"],
        "language": "en",
    }


def test_absent_and_empty_values_are_omitted():
    snap = build_link_snapshot(
        {**TREE, "metadata": {"descriptive.base": {"tags": []}}}, [], ["tags", "nope"]
    )
    assert snap["predicates"] == {}


def test_fields_are_parsed_and_deduplicated():
    assert parse_fields("title, tags,title,,") == ["title", "tags"]
    assert parse_fields(None) == []


@pytest.mark.parametrize("raw", ["ti tle", "1title", "a;b"])
def test_a_bad_field_name_is_refused(raw):
    with pytest.raises(ValueError):
        parse_fields(raw)


def test_too_many_fields_are_refused():
    with pytest.raises(ValueError):
        parse_fields(",".join(f"f{i}" for i in range(MAX_FIELDS + 1)))
