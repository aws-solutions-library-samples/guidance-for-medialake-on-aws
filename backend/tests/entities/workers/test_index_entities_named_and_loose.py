"""The entity indexer puts named keys that fit at typed paths and loose keys in ``_loose`` (R-13, R-14)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

NS = "blk-person"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def logic_mod():
    from workers.index_entities import logic

    logic.reset_caches()
    yield logic
    logic.reset_caches()


def _row(**extra) -> dict:
    return {
        "entity_type_id": "person",
        "source_schema_id": NS,
        "fields": [
            {"name": "nickname", "type": "string"},
            {"name": "age", "type": "integer"},
        ],
        **extra,
    }


def _entity(value: dict) -> dict:
    return {
        "entity_id": "e-1",
        "tenant_id": "t-1",
        "entity_type_id": "person",
        "name": "Ada",
        "metadata": {NS: value},
    }


def _doc(logic_mod, row: dict, value: dict) -> dict:
    with patch.object(logic_mod, "_repository") as repo:
        repo.list_entity_types.return_value = [row]
        return logic_mod._build_doc(_entity(value))


def test_with_the_switch_on_a_word_in_a_loose_value_lands_in_the_blob(logic_mod):
    doc = _doc(
        logic_mod,
        _row(open=True, loose_blob_index=True),
        {"nickname": "lady", "hobby": "astronomy"},
    )
    assert doc["metadata"] == {
        "entity.person": {
            "nickname": "lady",
            "_loose": {"hobby": "astronomy"},
            "_loose_text": "astronomy",
        }
    }


def test_with_the_switch_off_a_loose_key_is_not_in_the_document(logic_mod):
    doc = _doc(logic_mod, _row(open=True), {"nickname": "lady", "hobby": "astronomy"})
    assert doc["metadata"] == {"entity.person": {"nickname": "lady"}}
    assert "astronomy" not in str(doc["metadata"])


def test_a_closed_type_never_gets_the_blob(logic_mod):
    doc = _doc(logic_mod, _row(loose_blob_index=True), {"hobby": "astronomy"})
    assert doc["metadata"] == {}


def test_an_old_loose_value_that_fits_a_newly_named_field_is_indexed(logic_mod):
    doc = _doc(logic_mod, _row(open=True), {"age": 36})
    assert doc["metadata"] == {"entity.person": {"age": 36}}


def test_an_old_loose_value_that_does_not_fit_is_left_out_without_failing(logic_mod):
    doc = _doc(logic_mod, _row(open=True), {"age": "thirty-six", "nickname": "lady"})
    assert doc["metadata"] == {"entity.person": {"nickname": "lady"}}


def test_a_type_with_no_field_summary_indexes_nothing_here(logic_mod):
    row = _row(open=True, loose_blob_index=True)
    row.pop("fields")
    assert _doc(logic_mod, row, {"hobby": "astronomy"})["metadata"] == {}
