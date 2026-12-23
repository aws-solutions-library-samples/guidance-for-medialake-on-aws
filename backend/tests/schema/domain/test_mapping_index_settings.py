"""Design 6.1: what the block's index settings put in the content-index mapping."""

from __future__ import annotations

from domain.content_mappings import mapping_item
from domain.mapping_generator import mapping_for_block_major
from domain.records import (
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    IndexFlags,
)
from domain.vocabulary import Plane, Scope, VersionStatus


def _field(field_id: str, type_: str, **floor: bool) -> Field:
    return Field(
        field_id=field_id,
        type=type_,
        owner_tenant_id="t-1",
        capability_floor=Capability(**{"searchable": False, **floor}),
    )


FIELDS = [
    _field("f1", "string"),
    _field("f2", "integer"),
    _field("f3", "date"),
    _field("f4", "geoPoint"),
    _field("f5", "openMap"),
    _field("f6", "object"),
    _field("f7", "string", searchable=True),
]
NAMES = {"f1": "title", "f2": "count", "f3": "shot", "f4": "where", "f5": "blob", "f6": "obj"}
NAMES["f7"] = "notes"
REFS = [BlockFieldReference(field_id=f.field_id, name=NAMES[f.field_id]) for f in FIELDS]


def _map(**kwargs):
    return mapping_for_block_major(references=REFS, resolved_fields=FIELDS, **kwargs)[0][
        "properties"
    ]


def test_a_named_field_without_a_flag_has_no_path() -> None:
    props = _map()
    assert set(props) == {"notes"}  # only the field whose floor flags it


def test_a_named_field_with_a_flag_gets_a_typed_path() -> None:
    props = _map(
        indexing={
            "title": IndexFlags(filterable=True),
            "count": IndexFlags(sortable=True),
            "shot": IndexFlags(filterable=True),
        }
    )
    assert props["title"]["type"] == "keyword"
    assert props["count"]["type"] == "double" or props["count"]["type"] == "long"
    assert props["shot"]["type"] == "date"
    assert "where" not in props and "obj" not in props


def test_a_flag_set_for_free_text_maps_text_into_the_spine() -> None:
    props = _map(indexing={"title": IndexFlags(searchable=True)})
    assert props["title"] == {"type": "text", "copy_to": "search_text"}


def test_an_object_field_without_a_flag_is_stored_only() -> None:
    assert "obj" not in _map(open=True, loose_blob_index=True)


def test_an_open_map_field_with_a_flag_is_one_flat_object() -> None:
    props = _map(indexing={"blob": IndexFlags(searchable=True)})
    assert props["blob"] == {"type": "flat_object"}


def test_loose_keys_have_no_path_when_the_switch_is_off() -> None:
    assert "_loose" not in _map(open=True)
    assert "_loose_text" not in _map(open=True)


def test_the_switch_adds_one_flat_object_entry_on_an_open_block() -> None:
    props = _map(open=True, loose_blob_index=True)
    assert props["_loose"] == {"type": "flat_object"}


def test_the_switch_also_maps_a_text_field_that_feeds_the_free_text_spine() -> None:
    # A flat object cannot be a `copy_to` source, so the words of the loose values get their own
    # text field. Nothing about it is filterable or sortable: it is text, and no capability
    # rung binds it.
    props = _map(open=True, loose_blob_index=True)
    assert props["_loose_text"] == {"type": "text", "copy_to": "search_text"}


def test_the_switch_maps_nothing_on_a_closed_block() -> None:
    assert "_loose" not in _map(open=False, loose_blob_index=True)
    assert "_loose_text" not in _map(open=False, loose_blob_index=True)


def test_new_numeric_date_and_geo_mappings_of_an_open_block_ignore_malformed() -> None:
    flags = {n: IndexFlags(filterable=True) for n in ("count", "shot", "where", "title")}
    props = _map(indexing=flags, open=True)
    assert props["count"]["ignore_malformed"] is True
    assert props["shot"]["ignore_malformed"] is True
    assert props["where"]["ignore_malformed"] is True
    assert "ignore_malformed" not in props["title"]  # a keyword never fails on a value


def test_a_closed_block_does_not_set_ignore_malformed() -> None:
    flags = {n: IndexFlags(filterable=True) for n in ("count", "shot", "where")}
    props = _map(indexing=flags, open=False)
    assert not any("ignore_malformed" in props[n] for n in ("count", "shot", "where"))


def test_no_leftover_slot_mapping_is_emitted() -> None:
    flags = {n: IndexFlags(filterable=True) for n in ("title", "count")}
    props = _map(indexing=flags, open=True, loose_blob_index=True)
    assert "ext" not in props and not any(k.startswith("ext") for k in props)


def _version(minor: int, *, open_: bool, status=VersionStatus.ACTIVE) -> BlockVersion:
    return BlockVersion(
        block_id="b",
        major=1,
        minor=minor,
        status=status,
        fields=REFS,
        field_snapshot=[] if status is VersionStatus.DRAFT else FIELDS,
        open=open_,
        published_at="2026-01-01T00:00:00Z",
    )


def _block() -> Block:
    return Block(
        block_id="b",
        namespace="acme.x",
        scope=Scope.ASSET,
        plane=Plane.ASSET,
        owner_tenant_id="t-1",
        origin="tenant",
        display_name="X",
        publish_seq=3,
    )


def test_the_item_unions_every_non_draft_row_and_only_grows() -> None:
    rows = [_version(0, open_=True, status=VersionStatus.SUPERSEDED), _version(1, open_=False)]
    before = mapping_item(_block(), "asset", rows, BlockConfig(loose_blob_index=True))
    after = mapping_item(
        _block(),
        "asset",
        rows,
        BlockConfig(
            loose_blob_index=True,
            indexing={"title": IndexFlags(filterable=True)},
        ),
    )
    old, new = before["mapping"]["properties"], after["mapping"]["properties"]
    assert set(old) <= set(new) and "title" in new and "title" not in old
    assert "_loose" in old  # the open row contributed it and the closed row did not remove it
    assert "acme.x.title" in after["flaggedPaths"]
    assert "acme.x.title" not in before["flaggedPaths"]
    assert after["revision"] == 3


def test_a_draft_contributes_nothing() -> None:
    draft = _version(0, open_=True, status=VersionStatus.DRAFT)
    assert mapping_item(_block(), "asset", [draft], BlockConfig()) is None


def _spine_words(mapping: dict, document: dict, spine: str = "search_text") -> set[str]:
    """What the spine would hold: the words of every field the mapping `copy_to`s into it."""
    words: set[str] = set()
    for name, value in document.items():
        entry = mapping.get(name, {})
        if entry.get("copy_to") == spine and isinstance(value, str):
            words.update(value.lower().split())
    return words


def _shaped(*, loose_blob_index: bool) -> dict:
    from shared_utilities.loose_index import index_namespace_value

    return index_namespace_value(
        {"title": "x", "mood": "Melancholy calm"},
        {"title": "string"},
        open=True,
        loose_blob_index=loose_blob_index,
    )


def test_with_the_switch_on_a_loose_word_reaches_the_free_text_spine() -> None:
    props = _map(open=True, loose_blob_index=True)
    assert "melancholy" in _spine_words(props, _shaped(loose_blob_index=True))


def test_with_the_switch_off_a_loose_word_never_reaches_the_free_text_spine() -> None:
    props = _map(open=True, loose_blob_index=False)
    assert "melancholy" not in _spine_words(props, _shaped(loose_blob_index=False))
    # Even a document that carried the text would not feed the spine: nothing maps it.
    assert "melancholy" not in _spine_words(props, _shaped(loose_blob_index=True))


def test_the_loose_entries_are_never_flag_driven_so_no_filter_or_sort_binds_to_them() -> None:
    props = _map(open=True, loose_blob_index=True)
    assert props["_loose"] == {"type": "flat_object"}
    assert "fields" not in props["_loose_text"]


def test_the_loose_paths_carry_the_time_they_were_first_published() -> None:
    """The reconcile backfills a path from its ``introducedAt``; without one the loose paths
    of a block whose named fields were already mapped stayed pending for ever."""
    rows = [_version(0, open_=True)]
    item = mapping_item(_block(), "asset", rows, BlockConfig(loose_blob_index=True))
    stamp = rows[0].published_at
    assert item["introducedAt"]["_loose"] == stamp
    assert item["introducedAt"]["_loose_text"] == stamp


def test_no_loose_time_when_the_switch_is_off() -> None:
    item = mapping_item(_block(), "asset", [_version(0, open_=True)], BlockConfig())
    assert "_loose" not in item["introducedAt"]
