"""``medialake_node_core.refs`` — the node-side twin of ``shared_utilities.refs``.

Duplicated rather than imported (a node is not guaranteed the shared-utilities layer), so
the only honest way to keep the two equal is to assert it: every golden vector keys to the
recorded string here, and — when the shared layer happens to be importable in this test
process — to the same string the shared implementation produces, on every vector and on a
grid of generated extents the fixture does not enumerate.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest
from medialake_node_core.refs import (
    AssetSegmentRef,
    RefError,
    TimeRangeExtent,
    owning_asset_id,
    parse_ref,
    parse_subject_input,
    ref_key,
)

_REPO = Path(__file__).resolve().parents[3]
_GOLDEN = json.loads(
    (_REPO / "contracts" / "events" / "fixtures" / "ref-key.golden.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("vector", _GOLDEN["valid"], ids=lambda v: v["name"])
def test_golden_vector_keys(vector: dict) -> None:
    assert ref_key(parse_ref(vector["ref"])) == vector["key"]


@pytest.mark.parametrize("vector", _GOLDEN["invalid"], ids=lambda v: v["name"])
def test_golden_invalid_vectors_are_refused(vector: dict) -> None:
    with pytest.raises(RefError):
        parse_ref(vector["ref"])


def test_parsed_shapes() -> None:
    ref = parse_ref(_GOLDEN["valid"][2]["ref"])
    assert isinstance(ref, AssetSegmentRef)
    assert isinstance(ref.extent, TimeRangeExtent)
    assert owning_asset_id(ref) == "ast_a"
    assert owning_asset_id(parse_ref({"kind": "entity", "entityId": "e"})) is None


def test_subject_input_three_fields() -> None:
    subject = parse_subject_input(
        {
            "ref": {"kind": "asset", "assetId": "a"},
            "provenance": [{"namespace": "x.y", "version": 2, "rowId": "r"}],
            "metadata": {"include": ["x.y"], "versions": {"x.y": 2}},
        }
    )
    assert subject.provenance[0].version == 2
    assert subject.metadata is not None
    assert subject.metadata.include == ("x.y",)
    assert subject.metadata.versions == {"x.y": 2}
    with pytest.raises(RefError):
        parse_subject_input({"ref": {"kind": "asset", "assetId": "a"}, "uri": "s3://b/k"})


def test_ref_refuses_smuggled_provenance() -> None:
    with pytest.raises(RefError, match="provenance is not identity"):
        parse_ref({"kind": "asset", "assetId": "a", "version": 3})


# ---------------------------------------------------------------------------
# Cross-layer parity, when the shared layer is importable
# ---------------------------------------------------------------------------


def _shared_refs():
    shared_src = _REPO / "layers" / "shared-utilities" / "python"
    if str(shared_src) not in sys.path:
        sys.path.append(str(shared_src))
    try:
        return importlib.import_module("shared_utilities.refs")
    except Exception:
        return None


def _grid() -> list[dict]:
    refs: list[dict] = []
    rates = (1, 24, 25, 29.97, 30, 1000, 48000, 90000)
    values = (0, 1, 7, 1001, 123456.789, 0.5, 2.5)
    for rate in rates:
        for value in values:
            refs.append(
                {
                    "kind": "asset_segment",
                    "assetId": "g",
                    "extent": {"kind": "time_point", "time": {"value": value, "rate": rate}},
                }
            )
            refs.append(
                {
                    "kind": "asset_segment",
                    "assetId": "g",
                    "extent": {
                        "kind": "time_range",
                        "timeRange": {
                            "start_time": {"value": value, "rate": rate},
                            "duration": {"value": 3, "rate": rate},
                        },
                    },
                }
            )
    for x, y, w, h in (
        (0, 0, 1, 1),
        (0.1, 0.2, 0.3, 0.4),
        (0.3333333, 0.6666667, 0.3333333, 0.0000005),
    ):
        refs.append(
            {
                "kind": "asset_segment",
                "assetId": "g",
                "extent": {"kind": "region", "box": {"x": x, "y": y, "width": w, "height": h}},
            }
        )
    return refs


def test_parity_with_shared_utilities_on_golden_and_grid() -> None:
    shared = _shared_refs()
    if shared is None:
        pytest.skip("shared_utilities.refs not importable in this environment")
    for raw in [v["ref"] for v in _GOLDEN["valid"]] + _grid():
        assert ref_key(parse_ref(raw)) == shared.ref_key(shared.parse_ref(raw)), raw
    for vector in _GOLDEN["invalid"]:
        with pytest.raises(shared.RefError):
            shared.parse_ref(vector["ref"])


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
