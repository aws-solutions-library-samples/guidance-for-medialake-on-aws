"""Publishing a block major must emit the mapping that makes its fields queryable.

The gap this closes was end-to-end invisible. Publishing stored the major and nothing ever
generated or applied a mapping. A tenant could
therefore declare a field filterable, write values to it, and get zero results forever, with no
error anywhere: the projection is `dynamic: False`, so the value lands in `_source` and is
simply not indexed.

What is asserted here is the *derivation*, because that is what cannot be checked downstream:

* a `filterable` field must produce an exactly-matchable physical type — the product outcome
  the author asked for, not a Lucene choice they had to make;
* the wire name must come from the block's **reference**, not the field record, since one field
  may appear under different names in different blocks and the mapping has to use the
  name the documents will carry;
* an `openMap` must land on the flat rung, because that is what the type *means*;
* a refused publish of the committed event must not fail the request: the event is in the
  outbox and the relay sends it.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest


def _capability(**overrides: Any) -> dict[str, Any]:
    base = {
        "editable": True,
        "searchable": False,
        "filterable": False,
        "sortable": False,
        "matchStrategies": [],
    }
    base.update(overrides)
    return base


def _published_mapping(
    monkeypatch: pytest.MonkeyPatch,
    *,
    field_type: str,
    capability: dict,
    wire_name: str = "campaignCode",
    constraints: dict | None = None,
):
    """Publish one block major and return the emitted event, or None."""
    from domain.capability import rung_for_field_type
    from domain.mapping_generator import FieldSearchDeclaration, generate_namespace_mapping

    declaration = FieldSearchDeclaration.from_capability(
        name=wire_name,
        field_type=field_type,
        capability=capability,
        rung=rung_for_field_type(field_type),
        item_type=(constraints or {}).get("items"),
    )
    return generate_namespace_mapping([declaration])


def test_a_filterable_string_becomes_exactly_matchable() -> None:
    """The product outcome, not a Lucene decision the author had to make."""
    mapping = _published_mapping(None, field_type="string", capability=_capability(filterable=True))
    spec = mapping["properties"]["campaignCode"]
    # Either a keyword, or a text field carrying an exact `.keyword` sub-field — both give an
    # exact term. What must NOT happen is an analysed-only field, which cannot be filtered.
    assert spec.get("type") == "keyword" or "keyword" in (spec.get("fields") or {})


def test_a_searchable_text_field_is_analysed() -> None:
    mapping = _published_mapping(
        None,
        field_type="text",
        capability=_capability(searchable=True, matchStrategies=["phrase"]),
    )
    assert mapping["properties"]["campaignCode"]["type"] == "text"


def test_a_sortable_field_gets_an_exact_term_too() -> None:
    """Bug 1d's shape: a mapping that supports sort but not filter must be unproducible."""
    mapping = _published_mapping(None, field_type="string", capability=_capability(sortable=True))
    spec = mapping["properties"]["campaignCode"]
    assert spec.get("type") == "keyword" or "keyword" in (spec.get("fields") or {})


def test_a_numeric_field_is_not_a_keyword() -> None:
    """A guessed physical type is how a number sorts lexicographically."""
    mapping = _published_mapping(
        None, field_type="integer", capability=_capability(filterable=True, sortable=True)
    )
    assert mapping["properties"]["campaignCode"]["type"] in {"integer", "long"}


def test_an_open_map_lands_on_the_flat_rung() -> None:
    mapping = _published_mapping(None, field_type="openMap", capability=_capability())
    assert mapping["properties"]["campaignCode"]["type"] == "flat_object"


def test_there_is_no_extension_slot_entry() -> None:
    mapping = _published_mapping(None, field_type="string", capability=_capability())
    assert set(mapping["properties"]) == {"campaignCode"}


def test_the_namespace_block_stays_dynamic_false() -> None:
    """With a generator there is no reason to let OpenSearch infer, and inference produces a
    field per distinct key across all tenants."""
    mapping = _published_mapping(None, field_type="string", capability=_capability())
    assert mapping["dynamic"] is False


def test_an_array_without_an_item_type_is_refused() -> None:
    """An array's mapping IS its item's mapping; there is nothing to generate without it."""
    with pytest.raises(ValueError, match="item_type"):
        _published_mapping(None, field_type="array", capability=_capability(filterable=True))


# --- the emission itself ---------------------------------------------------------------


def test_a_refused_publish_of_committed_events_never_raises() -> None:
    """The change is committed with its outbox row; a bus outage leaves the row for the relay.

    ``publish_recorded`` reports how many events the relay still owes instead of raising, so a
    publish whose write committed is never answered with a 5xx."""
    from domain.events import BlockArchived
    from infra.events import publish_recorded, record

    entry = record(BlockArchived(block_id="blk-1", tenant_id="t-acme", namespace="ns"))
    with patch("shared_utilities.outbox.publish_prepared", side_effect=RuntimeError("bus down")):
        assert publish_recorded([entry]) == 1


def test_an_unmappable_field_refuses_the_publish_before_anything_is_written() -> None:
    """An unknown type is a 422 (SCHEMA-068) from the pre-write mapping step.

    It used to be caught inside the emitter, AFTER the major was already active, so an
    unmappable block published "dark": active and pinnable, never queryable."""
    from api.routes import block_versions
    from domain.errors import UnmappableBlockError

    block = MagicMock()
    block.block_id = "blk-1"
    block.namespace = "ns"
    block.plane = "asset"

    reference = MagicMock()
    reference.field_id = "fld-1"
    reference.name = "weird"

    field_record = MagicMock()
    field_record.field_id = "fld-1"
    field_record.type = "notARealType"
    field_record.constraints = {}
    field_record.capability_floor.searchable = True
    field_record.capability_floor.filterable = True
    field_record.capability_floor.sortable = False
    field_record.capability_floor.match_strategies = []

    version = MagicMock()
    version.major = 1
    version.fields = [reference]
    version.field_snapshot = [field_record]

    with pytest.raises(UnmappableBlockError) as exc:
        block_versions._mapping_or_refuse(block, version.fields, version.field_snapshot)
    assert exc.value.error_code == "SCHEMA-068"
    assert exc.value.status_code == 422
    assert "notARealType" in str(exc.value)


def test_the_wire_name_comes_from_the_reference_not_the_field() -> None:
    """One field may appear under different names in different blocks."""
    from api.routes import block_versions

    block = MagicMock()
    block.block_id = "blk-1"
    block.namespace = "ns"
    block.plane = "asset"

    reference = MagicMock()
    reference.field_id = "fld-1"
    reference.name = "localName"

    field_record = MagicMock()
    field_record.field_id = "fld-1"
    field_record.type = "string"
    field_record.constraints = {}
    field_record.capability_floor.searchable = False
    field_record.capability_floor.filterable = True
    field_record.capability_floor.sortable = False
    field_record.capability_floor.match_strategies = []

    mapping, queryable, field_ids = block_versions._mapping_for_publish(
        block, [reference], [field_record]
    )
    assert "localName" in mapping["properties"]
    assert queryable == ["localName"]
    # The binding is keyed by the MINTED id, so it must travel keyed by the wire name.
    assert field_ids == {"localName": "fld-1"}


def test_a_field_with_no_flag_gets_no_path_until_the_block_setting_turns_one_on() -> None:
    """Named but not flagged is stored only: no typed path, and nothing queryable."""
    from api.routes import block_versions

    block = MagicMock()
    block.block_id = "blk-1"
    block.namespace = "ns"
    block.plane = "asset"

    reference = MagicMock()
    reference.field_id = "fld-1"
    reference.name = "note"

    field_record = MagicMock()
    field_record.field_id = "fld-1"
    field_record.type = "string"
    field_record.constraints = {}
    field_record.capability_floor.searchable = False
    field_record.capability_floor.filterable = False
    field_record.capability_floor.sortable = False
    field_record.capability_floor.match_strategies = []

    mapping, queryable, field_ids = block_versions._mapping_for_publish(
        block, [reference], [field_record]
    )
    assert "note" not in mapping["properties"]
    assert queryable == []

    from domain.records import BlockConfig, IndexFlags

    config = BlockConfig(indexing={"note": IndexFlags(filterable=True)})
    mapping, queryable, _ = block_versions._mapping_for_publish(
        block, [reference], [field_record], config
    )
    assert mapping["properties"]["note"]["type"] == "keyword"
    assert queryable == ["note"]


def test_the_emitted_event_carries_namespace_plane_and_mapping() -> None:
    """The consumer needs all three; a default for any of them writes to the wrong place."""
    from api.routes import block_versions

    block = MagicMock()
    block.block_id = "blk-9"
    block.namespace = "marketing.campaign"
    block.plane = "asset"

    reference = MagicMock()
    reference.field_id = "fld-1"
    reference.name = "campaignCode"

    field_record = MagicMock()
    field_record.field_id = "fld-1"
    field_record.type = "string"
    field_record.constraints = {}
    field_record.capability_floor.searchable = False
    field_record.capability_floor.filterable = True
    field_record.capability_floor.sortable = False
    field_record.capability_floor.match_strategies = []

    version = MagicMock()
    version.major = 3
    version.minor = 1
    version.patch = 0
    version.fields = [reference]
    version.field_snapshot = [field_record]

    mapping = block_versions._mapping_or_refuse(block, version.fields, version.field_snapshot)
    event = block_versions._published_event("t-acme", block, version, mapping, 7)

    assert event.namespace == "marketing.campaign"
    assert event.plane == "asset"
    assert event.major == 3
    assert event.version == "3.1.0"
    assert event.publish_seq == 7
    assert event.block_id == "blk-9"
    assert event.queryable_fields == ["campaignCode"]
    assert "campaignCode" in event.mapping["properties"]
    # Routing fields must be present or the event publishes undeliverable.
    assert event.source == "media-lake.schema"
    assert event.detail_type == "BlockVersionPublished"
    # Serialisable: it has to survive json.dumps on the way to the bus.
    json.dumps(event.mapping)


# --- the scoring spine -------------------------------------------------------------------


def test_a_searchable_field_feeds_the_scoring_spine() -> None:
    """Declaring `searchable` must make the field findable by typing words.

    The query path reads ONE field — the spine — because per-field statistics make scores
    incomparable. So a `text` mapping without `copy_to` leaves the field indexed, exactly
    matchable, and invisible to free-text search: a `regionCode` declared searchable and
    mapped with the correct type is not found by `q="EMEA-NORTH"`.
    """
    mapping = _published_mapping(
        None, field_type="string", capability=_capability(searchable=True, filterable=True)
    )
    assert mapping["properties"]["campaignCode"]["copy_to"] == "search_text"


def test_a_searchable_only_field_also_feeds_the_spine() -> None:
    mapping = _published_mapping(None, field_type="text", capability=_capability(searchable=True))
    spec = mapping["properties"]["campaignCode"]
    assert spec["type"] == "text"
    assert spec["copy_to"] == "search_text"


def test_a_field_that_is_not_searchable_does_not_feed_the_spine() -> None:
    """Filterable-only must NOT be copied: the spine is for words someone would type, and
    padding it with codes nobody searches by dilutes every score computed from it."""
    mapping = _published_mapping(None, field_type="string", capability=_capability(filterable=True))
    assert "copy_to" not in mapping["properties"]["campaignCode"]


def test_an_open_map_never_feeds_the_spine() -> None:
    """`copy_to` cannot source from a `flat_object` — it is a mapper_parsing_exception."""
    mapping = _published_mapping(
        None, field_type="openMap", capability=_capability(searchable=True)
    )
    assert "copy_to" not in mapping["properties"]["campaignCode"]


def test_the_spine_is_mapped_by_every_block_kind_baseline() -> None:
    """Schema and the content-index baselines are separate packages, so the name is duplicated.

    A drift would produce a `copy_to` target the index does not map, which `put_mapping`
    rejects outright — every publish would stop reaching the tenants' indexes.
    """
    import json
    from pathlib import Path

    from domain.mapping_generator import _SEARCH_TEXT_SPINE

    baselines = Path(__file__).resolve().parents[4] / "contracts" / "indexes"
    for family, kinds in (("assets", ("asset", "segment")), ("entities", ("entity",))):
        document = json.loads((baselines / f"{family}.baseline.json").read_text())
        for kind in kinds:
            spine = document["kinds"][kind]["mappings"]["properties"][_SEARCH_TEXT_SPINE]
            assert spine["type"] == "text", (family, kind)
