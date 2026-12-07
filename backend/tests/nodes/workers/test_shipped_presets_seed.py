"""Every shipped node preset must survive the catalog seeder's own validation.

Why this exists. A preset that fails ``PresetManifest`` does not fail the deploy:
the seeder catches it, logs it, counts it as an error and carries on, so the node
lands in the catalog with no preset and the stack still reports UPDATE_COMPLETE.
Two presets sat like that on a live environment until their absence was noticed
by hand — one of them for two days — because the only symptom was something
missing from a picker.

The failure was a description over ``max_length``, which is exactly the kind of
constraint prose cannot enforce on itself. Checking it here turns "remember the
limit" into a build-time fact, and it uses the seeder's OWN model rather than a
copy of its rules, so the two cannot drift.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nodes.domain.validation import (
    validate_config_against_schema,
    validate_config_partial,
)
from nodes.workers.seed_catalog.preset_seeding import PresetManifest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_NODES_ROOT = _REPO_ROOT / "extensions" / "nodes"


def _shipped_presets() -> list[tuple[Path, Path]]:
    """Every ``presets/*.json`` paired with its node manifest."""
    found = [
        (preset, manifest)
        for manifest in sorted(_NODES_ROOT.glob("*/*/node-manifest.json"))
        for preset in sorted((manifest.parent / "presets").glob("*.json"))
    ]
    assert found, (
        "no shipped presets were discovered — the glob is wrong, and a test that "
        "silently checks nothing is worse than no test"
    )
    return found


_PRESETS = _shipped_presets()
_IDS = [f"{p.parent.parent.parent.name}/{p.parent.parent.name}/{p.name}" for p, _ in _PRESETS]


@pytest.mark.parametrize(("preset_path", "manifest_path"), _PRESETS, ids=_IDS)
def test_a_shipped_preset_passes_the_seeder_model(preset_path: Path, manifest_path: Path) -> None:
    """The seeder parses the file with this exact model before writing anything."""
    data = json.loads(preset_path.read_text())
    PresetManifest.model_validate(data)


@pytest.mark.parametrize(("preset_path", "manifest_path"), _PRESETS, ids=_IDS)
def test_a_shipped_preset_validates_against_its_node_config_schema(
    preset_path: Path, manifest_path: Path
) -> None:
    """A partial preset is checked for type/range/enum only; a full one must also
    satisfy every required field — the same split the seeder applies."""
    preset = json.loads(preset_path.read_text())
    schema = json.loads(manifest_path.read_text()).get("config_schema") or {}
    configuration = preset.get("configuration") or {}
    check = validate_config_partial if preset.get("partial") else validate_config_against_schema
    result = check(configuration, schema)
    assert result.valid, "; ".join(f"{e.field}: {e.message}" for e in result.errors)


@pytest.mark.parametrize(("preset_path", "manifest_path"), _PRESETS, ids=_IDS)
def test_a_shipped_preset_declares_an_explicit_version(
    preset_path: Path, manifest_path: Path
) -> None:
    """An omitted ``version`` silently pins the preset at 1.0.0 forever.

    ``PresetManifest.version`` defaults to ``"1.0.0"``, and the ``#VERSION#`` record
    it writes is immutable — so a file with no ``version`` can never be revised. The
    next edit to its body is not a new version, it is a hard seed failure demanding
    a bump that the file has no field to express. Every MediaConvert preset was in
    that state.

    Requiring the field makes the version a decision rather than a default.
    """
    data = json.loads(preset_path.read_text())
    assert "version" in data, (
        "declare an explicit `version` — omitting it pins this preset at 1.0.0 and "
        "makes its body unrevisable"
    )


@pytest.mark.parametrize(("preset_path", "manifest_path"), _PRESETS, ids=_IDS)
def test_a_shipped_preset_declares_partial_explicitly(
    preset_path: Path, manifest_path: Path
) -> None:
    """``partial`` decides whether required-field completeness is enforced.

    It is the difference between "a complete, deploy-valid config" and "an overlay",
    which changes both how the preset validates and how the builder applies it. That
    is too load-bearing to leave to a default that happens to be ``False``.
    """
    data = json.loads(preset_path.read_text())
    assert "partial" in data, "state `partial` explicitly — it changes apply semantics"


def test_no_two_shipped_files_claim_the_same_immutable_version_with_different_bodies() -> None:
    """The catalog must not contain a self-inflicted seed failure.

    The immutable key is ``PRESET#{node_id}#{preset_id}#VERSION#{version}`` — note it
    includes ``node_id``, so the same ``preset_id`` on two different nodes is fine
    (``news-interview`` legitimately ships on both ``collect-entities`` and
    ``materialize-entity-graph``). What is NOT fine is one node shipping the same
    preset id and version at two node versions with different bodies: the second
    write hits the write-once condition and, now that preset failures fail the
    deploy, takes the whole stack with it.

    Checked over the whole tree rather than per file, because the collision is a
    relationship between files and no single file can see it.
    """
    bodies: dict[tuple[str, str, str], set[str]] = {}
    locations: dict[tuple[str, str, str], list[str]] = {}
    for preset_path, _ in _PRESETS:
        data = json.loads(preset_path.read_text())
        node_id = preset_path.parent.parent.parent.name
        key = (node_id, data["preset_id"], data.get("version", "1.0.0"))
        bodies.setdefault(key, set()).add(
            json.dumps(data.get("configuration") or {}, sort_keys=True)
        )
        locations.setdefault(key, []).append(str(preset_path.relative_to(_REPO_ROOT)))

    collisions = {k: locations[k] for k, v in bodies.items() if len(v) > 1}
    assert not collisions, "bump the version where the body diverges:\n" + "\n".join(
        f"  {node}/{pid}@{ver}:\n    " + "\n    ".join(files)
        for (node, pid, ver), files in collisions.items()
    )
