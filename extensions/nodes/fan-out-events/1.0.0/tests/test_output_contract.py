"""fan-out-events (1.2.0): the Announced output matches the manifest.

Required by extensions/nodes/tests/test_declared_outputs_are_checked_against_the_handler.py.
"""

from __future__ import annotations

from pathlib import Path

from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from test_handler import ITEMS, _ctx, _run, events  # noqa: F401 — events is a fixture

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def test_a_publish_matches_the_declaration(events) -> None:  # noqa: F811
    out = _run(_ctx(itemsSourcePath="speakers"), {"speakers": ITEMS[:3]})
    assert out.data["emitted"] == 3
    assert_output_matches_manifest(out.data, _MANIFEST, handle="announced", label="published")


def test_an_empty_list_matches_the_declaration(events) -> None:  # noqa: F811
    out = _run(_ctx(itemsSourcePath="speakers"), {"speakers": []})
    assert out.data["emitted"] == 0
    assert_output_matches_manifest(out.data, _MANIFEST, handle="announced", label="empty")
