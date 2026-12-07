"""The seeded reframe crop lanes (social reframe phase 2).

One lane per preset ratio, one row per span, each holding a crop box in source pixels from
its start until the next span. A namespace is one block, so each ratio is its own block over
one shared field list; a custom ratio gets a tenant lane with exactly those fields.
"""

from __future__ import annotations

import ast
from fractions import Fraction
from pathlib import Path

from domain.catalog import (
    REFRAME_CROP_FIELD_NAMES,
    REFRAME_CROP_PRESETS,
    SEGMENT_BLOCK_IDS,
    block_by_namespace,
    field_by_id,
    segment_lanes_for_profile,
)

_NODE_REFRAME = sorted(
    (Path(__file__).resolve().parents[4] / "extensions" / "nodes" / "mediaconvert-submit").glob(
        "*/src/reframe.py"
    ),
    key=lambda p: tuple(int(x) for x in p.parts[-3].split(".")),
)[-1]


def _node_preset_keys() -> list[str]:
    """The node's ASPECT_RATIOS keys, read from source (the node is not importable here)."""
    tree = ast.parse(_NODE_REFRAME.read_text(encoding="utf-8"))
    keys: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "AspectRatioSpec":
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                keys.append(first.value)
    return keys


def test_presets_mirror_the_render_node_catalog():
    """A preset with no lane cannot be reviewed; a lane with no preset cannot be rendered."""
    expected = [k.replace(".", "_") for k in _node_preset_keys()]
    assert expected, f"no AspectRatioSpec found in {_NODE_REFRAME}"
    assert list(REFRAME_CROP_PRESETS) == expected


def test_every_preset_lane_is_a_video_segment_block_with_the_shared_fields():
    for key in REFRAME_CROP_PRESETS:
        block = block_by_namespace(f"reframe.crop.{key}")
        assert block.plane == "segment"
        assert block.block_id in SEGMENT_BLOCK_IDS
        assert [field_by_id(f).name for f in block.field_ids] == list(REFRAME_CROP_FIELD_NAMES)
        assert f"reframe.crop.{key}" in segment_lanes_for_profile("video")
        assert f"reframe.crop.{key}" not in segment_lanes_for_profile("audio")


def test_crop_lanes_stay_out_of_search():
    """A crop span is a render instruction. No text field is nominated and nothing coalesces."""
    for key in REFRAME_CROP_PRESETS:
        policy = block_by_namespace(f"reframe.crop.{key}").granularity_policy
        assert policy is not None and policy.enabled is False


def test_box_fields_are_editable_integers_and_the_source_is_closed():
    by_name = {}
    block = block_by_namespace("reframe.crop.9x16")
    for fid in block.field_ids:
        f = field_by_id(fid)
        by_name[f.name] = f
    for name in ("cropX", "cropY", "cropWidth", "cropHeight"):
        assert by_name[name].field_type == "integer" and by_name[name].editable
    for name in ("sourceWidth", "sourceHeight"):
        assert by_name[name].field_type == "integer" and not by_name[name].editable
    assert by_name["cropSource"].allowed_values == ("inference", "manual", "adjusted")


def test_preset_keys_are_namespace_safe():
    for key in REFRAME_CROP_PRESETS:
        w, h = key.replace("_", ".").split("x")
        assert Fraction(w) > 0 and Fraction(h) > 0
        assert "." not in key
