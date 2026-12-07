"""Shipped pipeline bodies that name a preset must name a real one, and mean it.

A node in ``extensions/templates/resources/pipelines/*/*/body.json`` may carry
``sourcePresetId`` / ``sourcePresetVersion`` / ``sourcePresetOrigin``. That is a
claim: "this configuration came from that preset". Nothing verified the claim
until now. Two ways it goes wrong, both silent:

* the body points at a preset that is not shipped beside the pinned node
  version — the canvas chip renders "source no longer available" on a fresh
  install, and "used by" never finds the pipeline;
* the body's configuration drifted from the preset it still claims — the chip
  asserts a lineage that is not true, and "preset updated — review?" offers to
  overwrite a deliberate divergence with the catalog's copy.

The second failure is exactly what happened in reverse to ``proxy-plus-frames``:
it advertised parity with the default video pipeline for several versions after
the pipeline split its MediaConvert work into two jobs. Binding the pipeline to
presets only helps if this test keeps the two sides honest.

Every ``sourcePresetOrigin`` in a shipped body must be ``system``. Shipped
content is authored by Media Lake; a ``platform`` or ``tenant`` id is unique to
one deployment and cannot resolve anywhere else.

Only the LATEST version of each pipeline is checked. Older bodies are published
and immutable; an old body binding to a since-retired preset is history, not a
defect.

"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"
_PIPELINES = _REPO / "extensions" / "templates" / "resources" / "pipelines"

#: Canvas-cosmetic configuration keys a body may carry that a preset never does —
#: the node handlers exclude them from strict validation for the same reason
#: (``PRESENTATION_KEYS`` in ``mediaconvert-submit``'s handler).
_PRESENTATION_KEYS = frozenset({"label"})


def _version_key(value: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", str(value))] or [0]


def _latest_bodies() -> dict[str, Path]:
    by_name: dict[str, list[tuple[list[int], Path]]] = defaultdict(list)
    for body in _PIPELINES.glob("*/*/body.json"):
        by_name[body.parent.parent.name].append((_version_key(body.parent.name), body))
    return {name: sorted(entries)[-1][1] for name, entries in by_name.items()}


def _provenance_nodes(body: Path) -> list[dict[str, Any]]:
    data = json.loads(body.read_text(encoding="utf-8"))
    return [n for n in data.get("nodes") or [] if n.get("sourcePresetId")]


def _shipped_preset(node_type: str, node_version: str, preset_id: str) -> dict[str, Any] | None:
    path = _NODES / node_type / node_version / "presets" / f"{preset_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _without_presentation(config: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in config.items() if k not in _PRESENTATION_KEYS}


_LATEST = _latest_bodies()
_BOUND = {name: _provenance_nodes(body) for name, body in _LATEST.items()}
_BOUND = {name: nodes for name, nodes in _BOUND.items() if nodes}


def test_some_shipped_pipeline_binds_to_a_preset() -> None:
    """Guard against the glob silently matching nothing — and against the
    flagship pipeline quietly losing its bindings again."""
    assert "default-video-pipeline" in _BOUND, (
        "default-video-pipeline no longer binds any node to a preset; "
        "1.9.0 bound both mediaconvert-submit nodes"
    )


@pytest.mark.parametrize("name", sorted(_BOUND))
def test_provenance_is_system_origin(name: str) -> None:
    bad = [
        f"{n['instanceId']} → {n['sourcePresetId']} ({n.get('sourcePresetOrigin')})"
        for n in _BOUND[name]
        if n.get("sourcePresetOrigin") != "system"
    ]
    assert not bad, f"{name}: shipped bodies may only bind to system presets: {bad}"


@pytest.mark.parametrize("name", sorted(_BOUND))
def test_provenance_resolves_to_a_shipped_preset(name: str) -> None:
    """The preset file must exist beside the node version the body pins, and
    the recorded version must not be AHEAD of the one that file ships.

    Recording an OLDER version is a valid state, not drift: the preset file was
    bumped after the body was authored, and on a fresh install the chip shows
    "preset updated — review?" for exactly that node — which is the designed
    behaviour. Recording a NEWER version claims a lineage that cannot exist.
    """
    problems = []
    for n in _BOUND[name]:
        preset = _shipped_preset(n["nodeType"], str(n["version"]), n["sourcePresetId"])
        if preset is None:
            problems.append(
                f"{n['instanceId']}: no extensions/nodes/{n['nodeType']}/{n['version']}"
                f"/presets/{n['sourcePresetId']}.json"
            )
            continue
        shipped = preset.get("version", "1.0.0")
        recorded = str(n.get("sourcePresetVersion"))
        if _version_key(recorded) > _version_key(shipped):
            problems.append(
                f"{n['instanceId']}: records {n['sourcePresetId']} {recorded}, "
                f"but the shipped file is only {shipped}"
            )
    assert not problems, f"{name}:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("name", sorted(_BOUND))
def test_a_current_full_preset_binding_matches_the_node_configuration(name: str) -> None:
    """``partial: false`` means "this IS the configuration". When the body
    records the version the tree ships, compare exactly — minus the canvas-only
    keys a body carries and a preset never does.

    Two bindings are deliberately outside this check:

    * ``partial: true`` presets overlay onto whatever the author had, and the
      author is expected to adapt them (re-point an ``assetId`` at a different
      trigger, say). Equality is not their contract; resolvability is.
    * a full preset whose recorded version LAGS the shipped file. The body's
      configuration matches the older version by definition, and the chip's
      review nudge is the mechanism for closing that gap, not this test.
    """
    problems = []
    for n in _BOUND[name]:
        preset = _shipped_preset(n["nodeType"], str(n["version"]), n["sourcePresetId"])
        if preset is None or preset.get("partial", False):
            continue
        if str(n.get("sourcePresetVersion")) != preset.get("version", "1.0.0"):
            continue
        actual = _without_presentation(n.get("configuration") or {})
        if actual != (preset.get("configuration") or {}):
            problems.append(
                f"{n['instanceId']}: configuration differs from full preset "
                f"{n['sourcePresetId']} {preset.get('version', '1.0.0')}"
            )
    assert not problems, f"{name}:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("name", sorted(_BOUND))
def test_a_shipped_body_does_not_bind_to_a_retired_preset(name: str) -> None:
    """The latest version of a pipeline must not point new installs at a
    preset the catalog has retired — that is the drift the retirement exists
    to stop, re-introduced from the other side."""
    retired = [
        f"{n['instanceId']} → {n['sourcePresetId']}"
        for n in _BOUND[name]
        if (
            (p := _shipped_preset(n["nodeType"], str(n["version"]), n["sourcePresetId"]))
            and p.get("deprecated", False)
        )
    ]
    assert not retired, f"{name}: latest body binds to deprecated presets: {retired}"
