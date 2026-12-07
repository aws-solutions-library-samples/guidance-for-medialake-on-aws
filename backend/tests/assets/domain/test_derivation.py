"""Derivations (``domain.derivation``) — pure."""

from __future__ import annotations

import pytest
from domain.derivation import (
    Derivation,
    DerivationInvalid,
    default_title,
    derivation_from,
    derived_ranges,
)

RAW = {
    "rule_id": "hourly",
    "method": "interval",
    "range": {"start": "1000", "end": "2000"},
    "label": " Hour 14:00 ",
}


def test_a_derivation_is_validated_and_recorded_snake_case():
    d = derivation_from("src", RAW)
    assert d == Derivation("src", "hourly", "interval", "1000", "2000", "Hour 14:00", None)
    assert d.record() == {
        "rule_id": "hourly",
        "method": "interval",
        "start": "1000",
        "end": "2000",
        "label": "Hour 14:00",
    }
    assert (
        derivation_from("src", {**RAW, "label": None, "entry_id": "e1"}).record()["entry_id"]
        == "e1"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {**RAW, "rule_id": ""},
        {**RAW, "rule_id": "has space"},
        {**RAW, "method": "x" * 65},
        {**RAW, "range": {"start": "2000", "end": "1000"}},
        {**RAW, "range": {"start": "1000", "end": "1000"}},
        {**RAW, "range": {"start": "abc", "end": "2000"}},
        {**RAW, "range": None},
        {**RAW, "label": ""},
        {**RAW, "entry_id": "no/slash"},
    ],
)
def test_a_derivation_outside_the_rule_is_refused(bad):
    with pytest.raises(DerivationInvalid):
        derivation_from("src", bad)


def test_default_title_uses_the_label_else_the_range():
    d = derivation_from("src", RAW)
    assert default_title("Studio A", d) == "Studio A — Hour 14:00"
    unlabelled = derivation_from("src", {**RAW, "label": None})
    assert default_title(None, unlabelled) == "src — 1000-2000"


def test_derived_ranges_reads_only_derivation_edges_oldest_first():
    edges = [
        {
            "edge_type": "DERIVED_FROM",
            "source_asset_id": "d2",
            "metadata": {"rule_id": "r", "start": "500", "end": "900"},
        },
        {
            "edge_type": "DERIVED_FROM",
            "source_asset_id": "d1",
            "metadata": {"rule_id": "r", "start": "100", "end": "500"},
        },
        {"edge_type": "DERIVED_FROM", "source_asset_id": "edit", "metadata": {"tool": "cut"}},
        {
            "edge_type": "ATTACHES_TO",
            "source_asset_id": "cap",
            "metadata": {"start": "0", "end": "9"},
        },
    ]
    assert derived_ranges(edges) == [
        {"asset_id": "d1", "rule_id": "r", "start": 100, "end": 500},
        {"asset_id": "d2", "rule_id": "r", "start": 500, "end": 900},
    ]
