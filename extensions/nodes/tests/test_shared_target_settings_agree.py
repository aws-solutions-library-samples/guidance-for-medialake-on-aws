"""The four target settings read the same on every node that carries them.

``items``, ``scope``, ``purposes`` and ``representation_ids`` feed ``resolve_targets``. A person
who learns them on one node meets them on the next, so label, help text, ``face``, ``required``
and the rest must match, with ``get-asset`` as the reference. Only ``default`` may differ.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent
_SHARED = ("items", "scope", "purposes", "representation_ids")
_REFERENCE = "get-asset"
_CARRIERS = (
    "set-asset-state",
    "add-asset-comment",
    "set-storage-tier",
    "request-download",
    "retrieve-offline-media",
    "set-share-link",
    "detect-objects",
)
#: Nodes that act on whole assets carry only ``items``; it must read as on the reference.
_ITEMS_ONLY_CARRIERS = (
    "place-asset-hold",
    "remove-asset-relationship",
)


def _settings(node: str) -> dict[str, dict]:
    path = _NODES_ROOT / node / "1.0.0" / "node-manifest.json"
    params = json.loads(path.read_text())["parameters"]
    return {p["name"]: {k: v for k, v in p.items() if k != "default"} for p in params}


@pytest.mark.parametrize("node", _CARRIERS)
@pytest.mark.parametrize("name", _SHARED)
def test_shared_setting_matches_the_reference(node, name):
    reference = _settings(_REFERENCE)[name]
    assert _settings(node)[name] == reference, f"{node}.{name} drifted from {_REFERENCE}"


@pytest.mark.parametrize("node", _ITEMS_ONLY_CARRIERS)
def test_items_only_carriers_match_the_reference_items_and_carry_no_other(node):
    settings = _settings(node)
    assert settings["items"] == _settings(_REFERENCE)["items"], f"{node}.items drifted"
    assert not set(_SHARED[1:]) & set(settings), f"{node} carries more than items"


#: Per-node defaults the comparison above leaves out. The three file nodes act on picked
#: files by default; their source/original default is built into the code (the last rule
#: of resolve_targets), so the manifest's purposes has no default that could pass for an
#: author's setting.
_DEFAULTS = {
    "get-asset": {"scope": "asset"},
    "set-asset-state": {"scope": "asset"},
    "add-asset-comment": {"scope": "asset"},
    "set-storage-tier": {"scope": "representations"},
    "request-download": {"scope": "representations"},
    "retrieve-offline-media": {"scope": "representations"},
    "set-share-link": {"scope": "asset"},
    "detect-objects": {"scope": "representations"},
}


@pytest.mark.parametrize("node", sorted(_DEFAULTS))
def test_each_nodes_scope_default_and_no_purposes_default(node):
    path = _NODES_ROOT / node / "1.0.0" / "node-manifest.json"
    params = {p["name"]: p for p in json.loads(path.read_text())["parameters"]}
    assert params["scope"].get("default") == _DEFAULTS[node]["scope"]
    assert "default" not in params["purposes"], f"{node}.purposes must not default"
