"""The asset indexer splits a stored value into named and loose keys (R-12 to R-14)."""

from __future__ import annotations

from unittest.mock import patch

from workers.index_assets import logic

_TENANT = "t1"


def _row(namespace="acme.editorial", *, open_=True, loose=False, **types) -> dict:
    return {
        "namespace": namespace,
        "field_types": types or {"title": "string", "count": "integer"},
        "open": open_,
        "loose_blob_index": loose,
    }


def _shape(metadata: dict, *rows: dict) -> dict:
    with patch.object(logic, "_repository") as repo:
        repo.list_namespace_eligibility.return_value = list(rows)
        return logic.apply_index_shape(_TENANT, metadata)


def test_with_the_switch_on_a_word_in_a_loose_value_lands_in_the_blob() -> None:
    shaped = _shape({"acme.editorial": {"title": "x", "mood": "melancholy"}}, _row(loose=True))
    assert shaped["acme.editorial"]["_loose"] == {"mood": "melancholy"}
    assert shaped["acme.editorial"]["_loose_text"] == "melancholy"
    assert shaped["acme.editorial"]["title"] == "x"


def test_with_the_switch_off_the_word_is_not_in_the_document() -> None:
    shaped = _shape({"acme.editorial": {"title": "x", "mood": "melancholy"}}, _row(loose=False))
    assert shaped == {"acme.editorial": {"title": "x"}}
    assert "melancholy" not in str(shaped)


def test_an_old_loose_value_that_fits_a_newly_named_field_is_indexed() -> None:
    shaped = _shape({"acme.editorial": {"count": 7}}, _row())
    assert shaped == {"acme.editorial": {"count": 7}}


def test_an_old_loose_value_that_does_not_fit_is_left_out_without_failing_the_reindex() -> None:
    shaped = _shape({"acme.editorial": {"count": "plenty", "title": "kept"}}, _row())
    assert shaped == {"acme.editorial": {"title": "kept"}}


def test_a_namespace_with_no_row_is_passed_through_as_before() -> None:
    value = {"general": {"duration": 5}}
    assert _shape({"technical": value}, _row()) == {"technical": value}


def test_a_namespace_left_with_nothing_to_index_is_dropped() -> None:
    assert _shape({"acme.editorial": {"mood": "calm"}}, _row()) == {}


def test_no_metadata_reads_no_projection() -> None:
    with patch.object(logic, "_repository") as repo:
        assert logic.apply_index_shape(_TENANT, {}) == {}
    repo.list_namespace_eligibility.assert_not_called()
