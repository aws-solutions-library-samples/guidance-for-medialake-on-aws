"""Every purpose option list a node manifest offers must equal the purpose registry.

Why this exists
---------------
Two shipped node manifests carry a hand-typed list of representation purposes for the
canvas picker: ``representation-registered-trigger`` (an enum + options) and
``presign-url`` (``purpose`` / ``fallbackPurposes`` options). Nothing pinned those lists
to ``backend/src/assets/domain/purposes.py``. When the decomposition review looked,
``presign-url`` offered ``plate`` and ``render`` (never purposes), listed
``source/original`` twice, and omitted ``still/poster`` and ``text/transcript`` — a
picker that lets an author choose a value the resolver will refuse at the first run.

The guardrail in ``test_canonical_representation_purposes.py`` catches a LEGACY flat
spelling in a manifest; it does not catch an omission or an unregistered word, and it
does not require the list to be complete. This test does both, for the LATEST version of
each manifest that carries such a list.

Immutability
------------
A shipped node version is never edited (its identity is part of every deployed
pipeline's reuse key), so a drifted version cannot be fixed in place — it is retired by
publishing a new version whose list is exact. Until then it sits in ``KNOWN_DRIFTED`` below,
which may SHRINK but never grow: a version listed here that becomes exact fails the test
(remove it), and a new latest version that drifts fails the test (fix it).
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "extensions/nodes"
REGISTRY = REPO_ROOT / "backend/src/assets/domain/purposes.py"

#: Shipped versions whose purpose PICKER lists are known not to match the registry.
#: Shrink-only. Each entry names the version dir relative to ``extensions/nodes``.
KNOWN_DRIFTED: frozenset[str] = frozenset()

#: Keys under which a manifest offers the AUTHOR a choice. Only these are checked:
#: a node's ``consumes.accepts`` is a deliberate subset (what it can read), a config
#: default is one value, and neither is a picker.
PICKER_KEYS: frozenset[str] = frozenset({"options", "enum"})

#: Nodes whose pickers are GENERIC — they resolve or register any representation, so
#: their list must equal the registry. Every other node's picker is a deliberate
#: subset (``generate-embeddings`` cannot embed a ``text/caption``); those are still
#: checked for unregistered values and duplicates, never for completeness.
GENERIC_PICKER_NODES: frozenset[str] = frozenset(
    {"presign-url", "representation-registered-trigger", "representation-register"}
)


def _registry() -> frozenset[str]:
    """Parse ``type/subtype`` pairs out of the registry source, like the sibling guardrail."""
    src = REGISTRY.read_text(encoding="utf-8")
    body = src.split("_REGISTRY: dict[Purpose, PurposeSpec] = dict(", 1)[1].split("\n)", 1)[0]
    pairs = re.finditer(r"_spec\(\s*PurposeType\.(\w+),\s*\"([\w-]+)\"", body)
    return frozenset(f"{m.group(1).lower()}/{m.group(2)}" for m in pairs)


def _looks_like_purpose_list(values: list[Any]) -> bool:
    """A list is a purpose list when it contains any canonical ``type/subtype``."""
    canonical = _registry()
    return any(isinstance(v, str) and v in canonical for v in values)


def _purpose_lists(manifest: dict[str, Any]) -> dict[str, list[str]]:
    """Every PICKER array in the manifest that reads as a purpose list, keyed by path.

    Handles both shapes the manifests use: a bare enum (``["proxy/viewing", ...]``) and
    an options list (``[{"value": "proxy/viewing", "label": ...}, ...]``). Only arrays
    directly under a :data:`PICKER_KEYS` key are considered.
    """
    found: dict[str, list[str]] = {}

    def walk(node: Any, path: str, key: str) -> None:
        if isinstance(node, dict):
            for child_key, value in node.items():
                walk(value, f"{path}.{child_key}" if path else child_key, child_key)
        elif isinstance(node, list):
            if key in PICKER_KEYS:
                scalars = [v for v in node if isinstance(v, str)]
                option_values = [
                    v["value"]
                    for v in node
                    if isinstance(v, dict) and isinstance(v.get("value"), str)
                ]
                if scalars and _looks_like_purpose_list(scalars):
                    found[path] = scalars
                    return
                if option_values and _looks_like_purpose_list(option_values):
                    found[path] = option_values
                    return
            for idx, item in enumerate(node):
                walk(item, f"{path}[{idx}]", key)

    walk(manifest, "", "")
    return found


def _latest_version_dir(node_dir: pathlib.Path) -> pathlib.Path:
    def key(p: pathlib.Path) -> tuple[int, ...]:
        return tuple(int(x) if x.isdigit() else 0 for x in p.name.split("."))

    versions = [p for p in node_dir.iterdir() if p.is_dir() and (p / "node-manifest.json").exists()]
    return max(versions, key=key)


def _manifests_with_purpose_lists() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for node_dir in sorted(p for p in NODES.iterdir() if p.is_dir()):
        try:
            latest = _latest_version_dir(node_dir)
        except ValueError:
            continue
        manifest_path = latest / "node-manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if _purpose_lists(manifest):
            out.append(manifest_path)
    return out


def _rel(manifest_path: pathlib.Path) -> str:
    return str(manifest_path.parent.relative_to(NODES))


MANIFESTS = _manifests_with_purpose_lists()


def test_the_scan_finds_the_known_carriers() -> None:
    """If this fails the walker changed meaning, not the manifests."""
    names = {_rel(p).split("/")[0] for p in MANIFESTS}
    assert {"presign-url", "representation-registered-trigger", "representation-register"} <= names


@pytest.mark.parametrize("manifest_path", MANIFESTS, ids=_rel)
def test_latest_manifest_purpose_lists_are_exact(manifest_path: pathlib.Path) -> None:
    canonical = _registry()
    lists = _purpose_lists(json.loads(manifest_path.read_text(encoding="utf-8")))
    rel = _rel(manifest_path)

    problems: list[str] = []
    require_complete = rel.split("/")[0] in GENERIC_PICKER_NODES
    for path, values in lists.items():
        unknown = sorted(set(values) - canonical)
        missing = sorted(canonical - set(values)) if require_complete else []
        duplicates = sorted({v for v in values if values.count(v) > 1})
        if unknown:
            problems.append(f"{path}: not purposes: {unknown}")
        if missing:
            problems.append(f"{path}: missing: {missing}")
        if duplicates:
            problems.append(f"{path}: duplicated: {duplicates}")

    if rel in KNOWN_DRIFTED:
        assert problems, (
            f"{rel} is listed in KNOWN_DRIFTED but its purpose lists are now exact — "
            "remove it from the allowlist (shrink-only)."
        )
        return

    assert not problems, (
        f"{rel} purpose lists do not match backend/src/assets/domain/purposes.py:\n  "
        + "\n  ".join(problems)
        + "\nShipped versions are immutable: publish a new version with an exact list."
    )


def test_known_drifted_entries_still_exist() -> None:
    """An allowlist entry for a version that no longer exists is dead weight."""
    for rel in KNOWN_DRIFTED:
        assert (NODES / rel / "node-manifest.json").exists(), (
            f"KNOWN_DRIFTED names a missing version: {rel}"
        )
