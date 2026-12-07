"""A node minor that removes an input in use is authoring work, not a bump (R15).

Found by running a real asset through a deployed environment: `update-asset-metadata`
1.1.0 deleted the `updateAsset` / `updateRepresentation` inputs and shipped as a MINOR,
so the automated bump adopted it into four shipped pipelines whose bodies still spoke the
1.0.x shape. They deployed and then failed at run time with
"grain=asset requires 'namespace'". The tool must refuse that adoption.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "bump-node-deps.py"


@pytest.fixture(scope="module")
def bump():
    spec = importlib.util.spec_from_file_location("_bump_node_deps", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _node_version(tmp_path: Path, name: str, parameters: list[str]) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    (d / "node-manifest.json").write_text(
        json.dumps({"parameters": [{"name": p, "type": "text"} for p in parameters]})
    )
    return d


def test_a_candidate_that_drops_an_input_in_use_is_named(bump, tmp_path: Path) -> None:
    old = _node_version(tmp_path, "1.0.0", ["updateRepresentation", "fail_on_invalid"])
    new = _node_version(tmp_path, "1.1.0", ["grain", "namespace", "fail_on_invalid"])
    body_node = {
        "configuration": {
            "updateRepresentation": {"purpose": "source/original"},
            "fail_on_invalid": False,
            "label": "Write Technical Metadata",
        }
    }
    assert bump.dropped_inputs_in_use(body_node, old, new) == ["updateRepresentation"]


def test_an_additive_minor_is_bumpable(bump, tmp_path: Path) -> None:
    old = _node_version(tmp_path, "1.0.0", ["a", "b"])
    new = _node_version(tmp_path, "1.1.0", ["a", "b", "c"])
    assert bump.dropped_inputs_in_use({"configuration": {"a": 1, "b": 2}}, old, new) == []


def test_instance_metadata_is_not_an_input(bump, tmp_path: Path) -> None:
    old = _node_version(tmp_path, "1.0.0", ["a"])
    new = _node_version(tmp_path, "1.1.0", ["a"])
    body = {"configuration": {"a": 1, "label": "x", "note": "y", "description": "z"}}
    assert bump.dropped_inputs_in_use(body, old, new) == []


def test_a_candidate_without_declared_parameters_is_not_judged(bump, tmp_path: Path) -> None:
    """No parameters declared means nothing to compare — never guess a break."""
    old = _node_version(tmp_path, "1.0.0", ["a"])
    bare = tmp_path / "1.1.0"
    bare.mkdir()
    assert bump.dropped_inputs_in_use({"configuration": {"a": 1}}, old, bare) == []


def test_the_shipped_tree_has_no_unheld_input_dropping_bump(bump) -> None:
    """The four pipelines this caught are held; nothing else may be silently adopted."""
    offenders = [
        (p.template.artifact_id, b.node_type, b.dropped_inputs)
        for p in bump.plan_all()
        if not p.held
        for b in p.majors
        if b.dropped_inputs
    ]
    assert offenders == [], offenders


def _node_version_with_handles(tmp_path, name: str, inputs: list[str]):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "node-manifest.json").write_text(
        json.dumps({"parameters": [], "connections": {"inputs": [{"name": i} for i in inputs]}})
    )
    return d


def test_a_candidate_that_drops_an_input_handle_in_use_is_named(bump, tmp_path: Path) -> None:
    """transcribe-audio 1.4.x replaced `completion` with `audio` — a handle change no
    parameter comparison can see."""
    new = _node_version_with_handles(tmp_path, "1.4.1", ["audio"])
    body = {
        "edges": [
            {"source": "n_wait", "target": "n_read", "targetHandle": "completion"},
            {"source": "n_read", "target": "n_segments", "targetHandle": "upstream_result"},
        ]
    }
    assert bump.dropped_handles_in_use(body, "n_read", new) == ["completion"]


def test_a_handle_that_still_exists_is_not_flagged(bump, tmp_path: Path) -> None:
    new = _node_version_with_handles(tmp_path, "1.4.1", ["audio"])
    body = {"edges": [{"source": "n_presign", "target": "n_read", "targetHandle": "audio"}]}
    assert bump.dropped_handles_in_use(body, "n_read", new) == []


def test_a_version_declaring_no_handles_is_not_judged(bump, tmp_path: Path) -> None:
    bare = tmp_path / "1.4.1"
    bare.mkdir()
    (bare / "node-manifest.json").write_text(json.dumps({"parameters": []}))
    body = {"edges": [{"source": "a", "target": "n_read", "targetHandle": "completion"}]}
    assert bump.dropped_handles_in_use(body, "n_read", bare) == []


def test_floors_is_opt_in_and_only_raises_within_range(bump) -> None:
    """`--floors` adds patch-floor raises; the default (and G14's --check) never does."""
    default = {(p.template.artifact_id, b.node_type) for p in bump.plan_all() for b in p.behind}
    floors = [b for p in bump.plan_all(floors=True) for b in p.behind]
    for b in floors:
        # A floor raise stays inside the range the template already declared.
        if (b.template_id, b.node_type) not in default:
            assert bump.NR.satisfies(b.current_range, b.newest), b


def test_floors_cannot_be_combined_with_check(bump) -> None:
    with pytest.raises(SystemExit, match="--floors is a --write option"):
        bump.main(["--check", "--floors"])


def test_unmaintained_pipelines_are_never_planned(bump) -> None:
    """They stay in the repository but are never published and get no new release, so no
    bump is cut for one and G14, which runs `plan_all`, does not report it."""
    planned = {p.template.artifact_id for p in bump.plan_all(floors=True)}
    assert not planned & bump._unmaintained_pipelines(), sorted(
        planned & bump._unmaintained_pipelines()
    )


def test_listing_a_pipeline_unmaintained_takes_it_out_of_the_plan(bump, monkeypatch) -> None:
    plans = bump.plan_all(floors=True)
    if not plans:
        pytest.skip("no shipped pipeline has a node bump or major to plan today")
    target = plans[0].template.artifact_id
    monkeypatch.setattr(bump, "_unmaintained_pipelines", lambda: frozenset({target}))
    assert target not in {p.template.artifact_id for p in bump.plan_all(floors=True)}


def test_naming_an_unmaintained_pipeline_with_only_says_so(bump, monkeypatch, capsys) -> None:
    monkeypatch.setattr(bump, "_unmaintained_pipelines", lambda: frozenset({"retired-pipeline"}))
    assert bump.main(["--check", "--only", "retired-pipeline"]) == 0
    assert "unmaintained.yaml" in capsys.readouterr().out
