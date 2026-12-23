"""``shared_utilities.loose_index``: named and loose keys, and what an old value may do."""

from __future__ import annotations

import pytest
from shared_utilities.loose_index import (
    LOOSE_KEY,
    LOOSE_TEXT_KEY,
    fits_type,
    index_namespace_value,
    split_named_and_loose,
)

TYPES = {"title": "string", "count": "integer", "shot": "date", "tags": "array<string>"}


def test_a_key_is_named_when_a_version_names_it() -> None:
    named, loose = split_named_and_loose({"title": "x", "mood": "calm"}, TYPES)
    assert named == {"title": "x"} and loose == {"mood": "calm"}


def test_with_the_switch_on_a_word_in_a_loose_value_lands_in_the_blob() -> None:
    out = index_namespace_value(
        {"title": "x", "mood": "melancholy calm"}, TYPES, open=True, loose_blob_index=True
    )
    assert out == {
        "title": "x",
        LOOSE_KEY: {"mood": "melancholy calm"},
        LOOSE_TEXT_KEY: "melancholy calm",
    }


def test_the_loose_text_holds_values_only_and_reaches_into_nested_values() -> None:
    out = index_namespace_value(
        {"mood": "calm", "deep": {"a": ["one", 2, True, None]}, "n": 3.5},
        TYPES,
        open=True,
        loose_blob_index=True,
    )
    assert out[LOOSE_TEXT_KEY] == "calm one 2 3.5"
    assert "mood" not in out[LOOSE_TEXT_KEY]


def test_with_the_switch_off_a_loose_key_is_not_indexed_anywhere() -> None:
    out = index_namespace_value(
        {"title": "x", "mood": "melancholy"}, TYPES, open=True, loose_blob_index=False
    )
    assert out == {"title": "x"}
    assert "melancholy" not in str(out)
    assert LOOSE_TEXT_KEY not in out


def test_a_closed_block_never_gets_the_blob() -> None:
    out = index_namespace_value({"mood": "calm"}, TYPES, open=False, loose_blob_index=True)
    assert out == {}


def test_no_loose_keys_means_no_blob_entry() -> None:
    assert LOOSE_KEY not in index_namespace_value(
        {"title": "x"}, TYPES, open=True, loose_blob_index=True
    )


def test_an_old_loose_value_that_fits_a_newly_named_field_is_indexed() -> None:
    # `count` was a loose key holding 7 before a version named it as an integer.
    out = index_namespace_value({"count": 7}, TYPES, open=True, loose_blob_index=True)
    assert out == {"count": 7}


def test_an_old_loose_value_that_does_not_fit_is_left_out_and_does_not_raise() -> None:
    out = index_namespace_value(
        {"count": "a lot", "shot": "last week", "title": {"nested": 1}},
        TYPES,
        open=True,
        loose_blob_index=True,
    )
    assert out == {}


def test_a_non_object_value_indexes_nothing() -> None:
    assert index_namespace_value("text", TYPES, open=True, loose_blob_index=True) == {}
    assert index_namespace_value(None, TYPES, open=True, loose_blob_index=True) == {}


@pytest.mark.parametrize(
    ("declared", "value", "expected"),
    [
        ("integer", 3, True),
        ("number", 1.5, True),
        ("integer", True, False),
        ("number", "3", False),
        ("string", "x", True),
        ("string", {"a": 1}, False),
        ("date", "2026-12-01", True),
        ("date", "2026-12-01T10:00:00Z", True),
        ("date", "soon", False),
        ("boolean", True, True),
        ("boolean", "yes", False),
        ("geoPoint", {"lat": 1.0, "lon": 2.0}, True),
        ("geoPoint", "1.5,2.5", True),
        ("geoPoint", "here", False),
        ("array<string>", ["a", "b"], True),
        ("array<integer>", [1, "x"], False),
        ("integer", [1, 2], True),
        ("integer", [], False),
        ("openMap", {"a": 1}, True),
        ("string", None, False),
    ],
)
def test_a_value_fits_a_declared_type(declared: str, value: object, expected: bool) -> None:
    assert fits_type(declared, value) is expected
