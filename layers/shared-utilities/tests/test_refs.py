"""``shared_utilities.refs`` — the platform reference and its canonical key.

Three things are pinned:

1. **Golden parity.** Every vector in ``contracts/events/fixtures/ref-key.golden.json``
   parses and keys to exactly the recorded string. The TypeScript suite asserts the same
   file, so a divergence between the two languages fails CI on whichever side drifted.
2. **Exact arithmetic.** The key is computed from the decimal the JSON carried, not from
   the float's binary expansion, with round-half-to-even — proven on values where the two
   disagree.
3. **Identity is not provenance.** A ref carrying a namespace, row id or version is
   refused; the same facts are accepted beside the ref on a ``SubjectInput``.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from shared_utilities.refs import (
    AssetSegmentRef,
    RationalTime,
    RefError,
    TimePointExtent,
    owning_asset_id,
    parse_ref,
    parse_subject_input,
    rational_to_microseconds,
    ref_key,
)

_CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
GOLDEN = _CONTRACTS / "events" / "fixtures" / "ref-key.golden.json"
_GOLDEN = json.loads(GOLDEN.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. Golden parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vector", _GOLDEN["valid"], ids=lambda v: v["name"])
def test_golden_vector_keys(vector: dict) -> None:
    assert ref_key(parse_ref(vector["ref"])) == vector["key"]


@pytest.mark.parametrize("vector", _GOLDEN["invalid"], ids=lambda v: v["name"])
def test_golden_invalid_vectors_are_refused(vector: dict) -> None:
    with pytest.raises(RefError):
        parse_ref(vector["ref"])


def test_golden_round_trips_through_json() -> None:
    """Parsing the key's own input after a JSON round trip must give the same key — the
    wire form is what every consumer sees."""
    for vector in _GOLDEN["valid"]:
        again = json.loads(json.dumps(vector["ref"]))
        assert ref_key(parse_ref(again)) == vector["key"], vector["name"]


# ---------------------------------------------------------------------------
# 2. Exact arithmetic
# ---------------------------------------------------------------------------


def test_json_float_is_read_as_its_decimal_not_its_binary_expansion() -> None:
    # 29.97 as a float is 29.969999999999998863… in binary; the decimal is 2997/100.
    assert RationalTime(value=1, rate=29.97).seconds == Fraction(100, 2997)


def test_round_half_to_even_on_the_exact_rational() -> None:
    # 2.5 µs -> 2, 3.5 µs -> 4: banker's rounding, not half-up.
    assert rational_to_microseconds(RationalTime(value=25, rate=10_000_000)) == 2
    assert rational_to_microseconds(RationalTime(value=35, rate=10_000_000)) == 4


def test_end_is_summed_before_rounding() -> None:
    """start and duration each round down alone, but their exact sum rounds up; the key
    must carry the exact sum's rounding."""
    ref = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a",
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 3, "rate": 10_000_000},  # 0.3 µs -> 0
                    "duration": {"value": 3, "rate": 10_000_000},  # 0.3 µs -> 0
                },
            },
        }
    )
    # exact end = 0.6 µs -> rounds to 1, even though each part rounds to 0
    assert ref_key(ref) == "ASEG#a#T#0000000000000000#0000000000000001"


def test_same_instant_two_rates_one_key() -> None:
    ms = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a",
            "extent": {"kind": "time_point", "time": {"value": 1200, "rate": 1000}},
        }
    )
    s = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a",
            "extent": {"kind": "time_point", "time": {"value": 1.2, "rate": 1}},
        }
    )
    assert ref_key(ms) == ref_key(s)


def test_keys_sort_in_time_order() -> None:
    def key_at(seconds: float) -> str:
        return ref_key(
            parse_ref(
                {
                    "kind": "asset_segment",
                    "assetId": "a",
                    "extent": {"kind": "time_point", "time": {"value": seconds, "rate": 1}},
                }
            )
        )

    assert key_at(9) < key_at(10) < key_at(100) < key_at(36_000)


# ---------------------------------------------------------------------------
# 3. Identity is not provenance; semantics the schema cannot express
# ---------------------------------------------------------------------------


def test_ref_refuses_smuggled_provenance_keys_with_a_pointed_message() -> None:
    with pytest.raises(RefError, match="provenance is not identity"):
        parse_ref(
            {
                "kind": "asset_segment",
                "assetId": "a",
                "namespace": "audio.transcript",
                "extent": {"kind": "time_point", "time": {"value": 0, "rate": 1}},
            }
        )


def test_subject_input_carries_provenance_beside_the_ref() -> None:
    subject = parse_subject_input(
        {
            "ref": {
                "kind": "asset_segment",
                "assetId": "ast_1",
                "extent": {"kind": "time_point", "time": {"value": 8, "rate": 1}},
            },
            "provenance": [{"namespace": "editorial.stories", "version": 7, "rowId": "seg_3"}],
            "metadata": {"include": ["audio.transcript"], "versions": {"editorial.stories": 7}},
        }
    )
    assert isinstance(subject.ref, AssetSegmentRef)
    assert isinstance(subject.ref.extent, TimePointExtent)
    assert subject.provenance[0].row_id == "seg_3"
    assert subject.metadata is not None and subject.metadata.versions == {"editorial.stories": 7}


def test_subject_input_refuses_a_location() -> None:
    with pytest.raises(RefError):
        parse_subject_input({"ref": {"kind": "asset", "assetId": "a"}, "uri": "s3://b/k"})


def test_subject_input_default_metadata_is_all() -> None:
    subject = parse_subject_input({"ref": {"kind": "asset", "assetId": "a"}})
    assert subject.metadata is None
    assert subject.provenance == []


def test_metadata_selection_refuses_duplicates_and_bad_versions() -> None:
    with pytest.raises(RefError):
        parse_subject_input(
            {"ref": {"kind": "asset", "assetId": "a"}, "metadata": {"include": ["x.y", "x.y"]}}
        )
    with pytest.raises(RefError):
        parse_subject_input(
            {"ref": {"kind": "asset", "assetId": "a"}, "metadata": {"versions": {"x.y": 0}}}
        )


def test_owning_asset_id() -> None:
    assert owning_asset_id(parse_ref({"kind": "asset", "assetId": "a"})) == "a"
    assert owning_asset_id(parse_ref({"kind": "entity", "entityId": "e"})) is None
    assert (
        owning_asset_id(
            parse_ref(
                {
                    "kind": "asset_segment",
                    "assetId": "a",
                    "extent": {"kind": "page_range", "pageStart": 1, "pageEnd": 1},
                }
            )
        )
        == "a"
    )


@pytest.mark.parametrize("bad", [None, "ASSET#a", 42, []])
def test_non_object_is_refused(bad: object) -> None:
    with pytest.raises(RefError):
        parse_ref(bad)


def test_non_finite_and_boolean_numbers_are_refused() -> None:
    for value in (float("nan"), float("inf"), True):
        with pytest.raises(RefError):
            parse_ref(
                {
                    "kind": "asset_segment",
                    "assetId": "a",
                    "extent": {"kind": "time_point", "time": {"value": value, "rate": 1}},
                }
            )


class TestExtentParam:
    """``serialize_extent_param`` is byte-identical to the frontend's ``?seg=`` form."""

    def test_time_range_point_pages_and_region(self):
        from shared_utilities.refs import parse_ref, serialize_extent_param

        def seg(extent):
            return parse_ref({"kind": "asset_segment", "assetId": "a", "extent": extent}).extent

        assert (
            serialize_extent_param(
                seg(
                    {
                        "kind": "time_range",
                        "timeRange": {
                            "start_time": {"value": 12500, "rate": 1000},
                            "duration": {"value": 5750, "rate": 1000},
                        },
                    }
                )
            )
            == "t:12.5-18.25"
        )
        assert (
            serialize_extent_param(seg({"kind": "time_point", "time": {"value": 8, "rate": 1}}))
            == "p:8"
        )
        assert (
            serialize_extent_param(seg({"kind": "page_range", "pageStart": 3, "pageEnd": 4}))
            == "g:3-4"
        )
        assert (
            serialize_extent_param(
                seg(
                    {
                        "kind": "region",
                        "box": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.25},
                        "frameTime": {"value": 8, "rate": 1},
                    }
                )
            )
            == "r:0.1,0.2,0.3,0.25@8"
        )

    def test_a_region_thinner_than_a_millionth_has_no_url(self):
        from shared_utilities.refs import RefError, parse_ref, serialize_extent_param

        extent = parse_ref(
            {
                "kind": "asset_segment",
                "assetId": "a",
                "extent": {
                    "kind": "region",
                    "box": {"x": 0, "y": 0, "width": 0.5, "height": 0.0000004},
                },
            }
        ).extent
        with pytest.raises(RefError):
            serialize_extent_param(extent)


def test_a_subject_pins_its_representation_version_by_id() -> None:
    """The trigger envelope pins the source version the run is for."""
    subject = parse_subject_input(
        {
            "ref": {"kind": "asset", "assetId": "a"},
            "metadata": {"representation": {"representationId": "rep-1", "versionId": "01VER"}},
        }
    )
    assert subject.metadata is not None
    pin = subject.metadata.representation
    assert pin is not None and (pin.representation_id, pin.version_id) == ("rep-1", "01VER")


@pytest.mark.parametrize(
    "pin",
    [
        {"representationId": "rep-1", "version": 3},
        {"representationId": "rep-1"},
        {"representationId": "rep-1", "versionId": ""},
    ],
)
def test_a_representation_pin_needs_a_version_id(pin: dict) -> None:
    with pytest.raises(RefError):
        parse_subject_input(
            {"ref": {"kind": "asset", "assetId": "a"}, "metadata": {"representation": pin}}
        )
