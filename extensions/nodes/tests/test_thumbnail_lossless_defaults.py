"""The thumbnail producers do NOT all default the same way, and that is deliberate.

Three nodes register `still/thumbnail`, and their `thumbnail_lossless` defaults
diverge because their content does:

    document-proxy   true    rendered text and line art
    model-proxy      true    flat-shaded synthetic render
    image-proxy      false   photographs

On the first two, lossless WebP is exact AND SMALLER than quality-82 lossy — flat
regions and hard strokes are what lossless compresses well — so it costs nothing.
Measured on the deployed objects: 3,928B -> 1,062B for a model render, 2,260B ->
1,958B for a document page.

On photographs it costs about 8x (800 px tier: 63 KB -> 510 KB), and there is no
useful middle setting: Q82 -> Q100 costs 3.4x while the WORST pixel error does not
move (89 -> 88), because it sits on hard edges rather than in the quantiser's
average. At 400-800 px that floor is not visible for navigating a grid, while the
page weight is.

This reads the MANIFESTS rather than importing the handlers: every node's source is
laid out flat at /var/task, so three `handler` modules in one process would shadow
each other. The manifest is also the value that actually reaches a deployed node,
which makes it the right thing to assert.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _manifest_support import config_schema, defaults

NODES_DIR = Path(__file__).resolve().parent.parent

#: node dir -> the default it must declare, and why.
EXPECTED: dict[str, tuple[bool, str]] = {
    "document-proxy": (True, "rendered text: lossless is exact AND smaller"),
    "model-proxy": (True, "flat-shaded render: lossless is exact AND smaller"),
    "image-proxy": (False, "photographs: lossless costs ~8x for no visible grid gain"),
}


def _thumbnail_producer_manifests() -> list[tuple[str, Path]]:
    """Every manifest that declares a `thumbnail_lossless` knob."""
    found: list[tuple[str, Path]] = []
    for manifest in sorted(NODES_DIR.glob("*/*/node-manifest.json")):
        data = json.loads(manifest.read_text())
        props = config_schema(data).get("properties") or {}
        if "thumbnail_lossless" in props:
            found.append((manifest.parent.parent.name, manifest))
    return found


def test_every_expected_producer_declares_the_knob() -> None:
    """Guard against a rename silently emptying this whole module."""
    names = {name for name, _ in _thumbnail_producer_manifests()}
    missing = set(EXPECTED) - names
    assert not missing, (
        f"node(s) {sorted(missing)} no longer declare a `thumbnail_lossless` config. "
        "If the knob was renamed or removed, this file's claims are stale."
    )


@pytest.mark.parametrize(
    "node_name,manifest",
    _thumbnail_producer_manifests(),
    ids=lambda v: v if isinstance(v, str) else v.parent.name,
)
def test_declared_default_matches_the_content_type(node_name: str, manifest: Path) -> None:
    if node_name not in EXPECTED:
        pytest.skip(f"{node_name} is not one of the documented thumbnail producers")

    expected, reason = EXPECTED[node_name]
    data = json.loads(manifest.read_text())
    actual = defaults(data).get("thumbnail_lossless")

    assert actual is expected, (
        f"{node_name} declares thumbnail_lossless={actual!r}, expected {expected!r} "
        f"— {reason}.\n"
        "These three defaults are deliberately NOT uniform. If you are making them "
        "consistent, that is the bug: the right setting follows the content, and the "
        "measurements are in this module's docstring and in each handler's "
        "DEFAULT_THUMBNAIL_LOSSLESS comment."
    )


def test_the_defaults_are_not_all_the_same() -> None:
    """Stated directly, because 'make these consistent' is the tempting wrong move.

    If every producer ever legitimately agrees, this test is what forces the person
    making that change to justify it rather than tidy it.
    """
    declared = {
        name: defaults(json.loads(m.read_text())).get("thumbnail_lossless")
        for name, m in _thumbnail_producer_manifests()
        if name in EXPECTED
    }
    assert len(set(declared.values())) > 1, (
        f"all thumbnail producers now default the same way ({declared}). That is only "
        "correct if the size/fidelity trade stopped depending on content, which would "
        "be surprising — photographs and rendered text compress very differently."
    )
