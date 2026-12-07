"""Three views of a pipeline configuration.

- :func:`definition` — what the pipeline does: every node's type, version, parameters
  and behavioural step settings, the edges and the settings. Two configurations equal
  here behave the same when deployed. Saves that change it are versioned, and the diff
  engine compares it.
- :func:`presentation` — what only a reader sees: each step's ``label``, ``note`` and
  ``face_overrides``, by instance id.
- :func:`layout` — where each node is drawn, by instance id.

Lineage (preset and block provenance) is in none of them: it records where a value came
from, and changes nothing about what runs or what a reader sees.

Each takes a ``PipelineConfiguration`` or its dumped dict (snake_case or camelCase keys),
so the save route, the diff engine and the hashes share one rule.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Node keys that are presentation, in both casings.
PRESENTATION_KEYS = ("label", "note", "face_overrides", "faceOverrides")

#: Node keys that are lineage, in both casings.
LINEAGE_KEYS = (
    "source_preset_id",
    "source_preset_version",
    "source_preset_revision",
    "source_preset_origin",
    "source_block_id",
    "source_block_version",
    "block_instance_id",
    "block_member_id",
    "block_preset_id",
    "sourcePresetId",
    "sourcePresetVersion",
    "sourcePresetRevision",
    "sourcePresetOrigin",
    "sourceBlockId",
    "sourceBlockVersion",
    "blockInstanceId",
    "blockMemberId",
    "blockPresetId",
)

_LAYOUT_KEYS = ("position",)


def _as_dict(configuration: Any) -> dict[str, Any]:
    if configuration is None:
        return {}
    if hasattr(configuration, "model_dump"):
        return configuration.model_dump(mode="json")
    return dict(configuration) if isinstance(configuration, Mapping) else {}


def _instance_id(node: Mapping[str, Any]) -> str:
    return str(node.get("instance_id", node.get("instanceId", "")))


def definition(configuration: Any) -> dict[str, Any]:
    """The configuration without layout, presentation or lineage."""
    dumped = _as_dict(configuration)
    out = {k: v for k, v in dumped.items() if k != "nodes"}
    out["nodes"] = [
        {
            k: v
            for k, v in node.items()
            if k not in PRESENTATION_KEYS and k not in LINEAGE_KEYS and k not in _LAYOUT_KEYS
        }
        for node in dumped.get("nodes") or []
        if isinstance(node, Mapping)
    ]
    return out


def presentation(configuration: Any) -> dict[str, dict[str, Any]]:
    """Each node's label, note and pins, by instance id."""
    out: dict[str, dict[str, Any]] = {}
    for node in _as_dict(configuration).get("nodes") or []:
        if not isinstance(node, Mapping):
            continue
        out[_instance_id(node)] = {
            "label": node.get("label"),
            "note": node.get("note"),
            "face_overrides": node.get("face_overrides", node.get("faceOverrides")),
        }
    return out


def layout(configuration: Any) -> dict[str, dict[str, Any]]:
    """Each node's canvas position, by instance id."""
    return {
        _instance_id(node): dict(node.get("position") or {})
        for node in _as_dict(configuration).get("nodes") or []
        if isinstance(node, Mapping)
    }


def save_kind(new: Any, old: Any) -> list[str]:
    """The versioning values one save records, in a fixed order.

    ``["configuration"]`` when the definition changed (versioned; presentation and
    layout ride along); else ``["presentation"]``, plus ``"layout"`` when positions also
    moved; else ``["layout"]``; else ``[]``: a save that changes nothing records
    nothing. Minting a version for it made Deploy (which saves the canvas first) create
    an empty new version every time it followed a Save.
    """
    if definition(new) != definition(old):
        return ["configuration"]
    if presentation(new) != presentation(old):
        return ["presentation", "layout"] if layout(new) != layout(old) else ["presentation"]
    if layout(new) != layout(old):
        return ["layout"]
    return []
