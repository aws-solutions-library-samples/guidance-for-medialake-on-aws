"""The mapping vocabulary the content-index reconciler applies."""

from __future__ import annotations

from shared_utilities.content_mapping import (
    Family,
    count_mapped_fields,
    derivation_from_mapping,
    mapping_path,
    merge_namespace_mappings,
)

#: The shape ``mapping_for_block_major`` returns for a block with two fields and an ext slot.
EXIF = {
    "type": "object",
    "dynamic": False,
    "properties": {
        "make": {"type": "keyword", "ignore_above": 256},
        "lens": {
            "type": "text",
            "copy_to": "search_text",
            "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
        },
        "ext": {"type": "flat_object"},
    },
}


def test_a_dotted_namespace_nests_under_metadata_one_object_per_segment() -> None:
    derivation = derivation_from_mapping("embedded.exif", "asset", EXIF)
    assert derivation.family is Family.ASSETS
    root = derivation.mapping["properties"]["metadata"]["properties"]
    assert root["embedded"]["properties"]["exif"] == EXIF
    assert set(derivation.paths) == {"ext", "lens", "make"}
    assert derivation.paths["make"].field == mapping_path("embedded.exif", "make")


def test_field_count_charges_every_parent_leaf_and_multi_field() -> None:
    derivation = derivation_from_mapping("embedded.exif", "asset", EXIF)
    # ``embedded`` and ``exif`` objects, three leaves, and ``lens.keyword``.
    assert derivation.field_count == 2 + 3 + 1
    assert count_mapped_fields(EXIF["properties"]) == 4


def test_an_unmapped_kind_or_an_empty_mapping_derives_nothing() -> None:
    assert derivation_from_mapping("custom.rel", "relationship", EXIF).mapping == {}
    empty = derivation_from_mapping("custom.rights", "asset", {"properties": {}})
    assert empty.mapping == {} and empty.field_count == 0


def test_later_majors_only_add_paths() -> None:
    first = {"properties": {"make": {"type": "keyword"}}}
    second = {"properties": {"make": {"type": "text"}, "model": {"type": "keyword"}}}
    merged = merge_namespace_mappings([first, second])
    assert merged["properties"] == {"make": {"type": "keyword"}, "model": {"type": "keyword"}}
