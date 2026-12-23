"""An unfiltered search must not widen what the next node acts on.

Purposes on an item win over the next node's own ``purposes`` setting
(``resolve_targets``), so ``search-assets`` may put purposes on an item only when the search
itself was filtered by them. The three nodes below pick their files through
``resolve_targets`` with these defaults; ``set-asset-state remove`` has its own end-to-end
test in its suite.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_LAYER = _ROOT.parents[1] / "layers" / "node-middleware-python" / "python"
sys.path.insert(0, str(_LAYER))

from medialake_node_core.targets import resolve_targets  # noqa: E402


def _search_hit_to_item():
    src = _ROOT / "search-assets" / "1.0.0" / "src"
    sys.path.insert(0, str(src))
    try:
        spec = importlib.util.spec_from_file_location("_search_assets_handler", src / "handler.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(src))
    return module.hit_to_item


class _Assets:
    REPS = [
        {"representationId": "r-src", "purposes": ["source/original"]},
        {"representationId": "r-proxy", "purposes": ["proxy/reframe"]},
        {"representationId": "r-view", "purposes": ["proxy/viewing"]},
        {"representationId": "r-master", "purposes": ["master/mezzanine"]},
    ]

    def list_representations(self, asset_id):
        return self.REPS


def _hit():
    return {
        "documentKind": "asset",
        "assetId": "A1",
        "representations": _Assets.REPS,
    }


#: node: (resolve_targets settings, expected representation ids)
_CHAINS = {
    "set-asset-state remove": (
        {"scope": "representations", "purposes": ["proxy/reframe"]},
        {},
        ("r-proxy",),
    ),
    "set-storage-tier": (
        {},
        {
            "default_scope": "representations",
            "default_purposes": ["source/original"],
            "expand": True,
        },
        ("r-src",),
    ),
    "request-download": (
        {"purposes": ["proxy/viewing"]},
        {
            "default_scope": "representations",
            "default_purposes": ["source/original"],
            "expand": True,
        },
        ("r-view",),
    ),
    "detect-objects": (
        {},
        {"default_scope": "representations", "default_purposes": ["proxy/viewing"]},
        ("r-view",),
    ),
}


@pytest.mark.parametrize("name", sorted(_CHAINS))
def test_an_unfiltered_search_then_the_nodes_own_purposes(name):
    config, kwargs, expected = _CHAINS[name]
    item = _search_hit_to_item()(_hit(), None)
    targets = resolve_targets({**config, "items": [item]}, {}, _Assets(), **kwargs)
    assert [t.representation_ids for t in targets] == [expected]


def test_a_filtered_search_narrows_a_node_without_purposes():
    item = _search_hit_to_item()(_hit(), {"proxy/reframe", "master/mezzanine"})
    targets = resolve_targets({"scope": "representations", "items": [item]}, {}, _Assets())
    assert [t.representation_ids for t in targets] == [("r-proxy", "r-master")]


def test_a_filtered_search_feeding_a_node_with_its_own_purposes_takes_the_nodes():
    item = _search_hit_to_item()(_hit(), {"proxy/reframe", "master/mezzanine"})
    targets = resolve_targets(
        {"scope": "representations", "purposes": ["proxy/viewing"], "items": [item]}, {}, _Assets()
    )
    assert [t.representation_ids for t in targets] == [("r-view",)]
