"""The ``space`` extension family in the extension lint.

Covers discovery (the fixed list of families), the strict manifest model (G1), identity
(G5), the scope-grammar gate (G29), the first-party list, and the committed generated
schema (G11) staying equal to the model.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.append(str(SCRIPTS))

from extlint import common  # noqa: E402
from extlint.cli import GATES, ORDER  # noqa: E402
from extlint.discovery import iter_artifacts  # noqa: E402
from extlint.gates_identity import gate_g5_identity  # noqa: E402
from extlint.gates_release import Context, gate_g1_structure, generated_docs  # noqa: E402
from extlint.gates_spaces import gate_g29_spaces  # noqa: E402

GOOD = {
    "id": "demo",
    "name": "Demo",
    "icon": "Sparkles",
    "description": "A demo Space.",
    "version": "1.0.0",
    "entry": "src/index.tsx",
    "scopes": ["assets:read", "spaces.demo:open", "chat:*"],
    "handles": [{"kind": "asset", "route": "/asset"}],
    "example": False,
    "accent": "teal",
    "tagline": "A short line",
}

RELEASE = (
    "api_version: medialake.release/v1\nreleased_at: 2026-12-01\ndate_source: authored\n"
    "change_kind: feature\nbreaking: false\nnotes: |\n  First release.\n"
)


def _write_space(root: Path, space_id: str, version: str, manifest: dict) -> Path:
    vdir = root / "spaces" / space_id / version
    (vdir / "src").mkdir(parents=True)
    (vdir / "space-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (vdir / "release.yaml").write_text(RELEASE, encoding="utf-8")
    (vdir.parent / "README.md").write_text(f"# {manifest.get('name', space_id)}\n\nText.\n")
    return vdir


@pytest.fixture
def ext(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "extensions"
    (root / "spaces").mkdir(parents=True)
    first_party = root / "spaces" / "first-party.yaml"
    first_party.write_text("first_party:\n  - agents\n  - console\n", encoding="utf-8")
    monkeypatch.setattr(common, "SPACES_FIRST_PARTY", first_party)
    # Findings carry repo-relative paths; the fixture tree is its own repo.
    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    return root


def _g1(root: Path):
    ctx = Context.build(root)
    return gate_g1_structure(ctx)


def test_gate_is_registered() -> None:
    assert "G29" in GATES and "G29" in ORDER


def test_discovery_finds_space_versions_and_skips_files(ext: Path) -> None:
    _write_space(ext, "demo", "1.9.0", GOOD)
    _write_space(ext, "demo", "1.10.0", {**GOOD, "version": "1.10.0"})
    (ext / "spaces" / "notes.txt").write_text("not an artifact")
    artifacts = [a for a in iter_artifacts(ext) if a.family == "space"]
    assert [a.artifact_id for a in artifacts] == ["demo"]
    # 1.10.0 sorts after 1.9.0 (numeric, not string order).
    assert [v.version for v in artifacts[0].versions] == ["1.9.0", "1.10.0"]


def test_valid_manifest_passes_g1_g5_g29(ext: Path) -> None:
    _write_space(ext, "demo", "1.0.0", GOOD)
    ctx = Context.build(ext)
    assert gate_g1_structure(ctx).ok
    assert gate_g5_identity(ctx).ok
    assert gate_g29_spaces(ctx).ok


@pytest.mark.parametrize(
    ("patch", "needle"),
    [
        ({"extra_key": 1}, "extra_key"),
        ({"accent": "magenta"}, "accent"),
        ({"tagline": "x" * 41}, "tagline"),
        ({"description": "x" * 201}, "description"),
        ({"id": "Demo"}, "id"),
        ({"id": "a.b"}, "id"),
        ({"id": "demo/../x"}, "id"),
        ({"entry": "src/other.tsx"}, "entry"),
        ({"version": "1.0"}, "version"),
        ({"scopes": ["Assets:Read"]}, "scopes"),
        ({"handles": [{"kind": "video", "route": "/x"}]}, "kind"),
    ],
)
def test_manifest_that_fails_the_schema_is_a_g1_finding(
    ext: Path, patch: dict, needle: str
) -> None:
    manifest = {**copy.deepcopy(GOOD), **patch}
    _write_space(ext, "demo", "1.0.0", manifest)
    result = _g1(ext)
    assert not result.ok
    assert needle in " ".join(f.message for f in result.findings)


def test_missing_required_key_is_a_finding(ext: Path) -> None:
    manifest = {k: v for k, v in GOOD.items() if k != "accent"}
    _write_space(ext, "demo", "1.0.0", manifest)
    assert not _g1(ext).ok


def test_directory_and_manifest_id_must_agree_g5(ext: Path) -> None:
    _write_space(ext, "demo", "1.0.0", {**GOOD, "id": "other"})
    assert not gate_g5_identity(Context.build(ext)).ok


def test_version_directory_and_manifest_version_must_agree_g5(ext: Path) -> None:
    _write_space(ext, "demo", "1.0.0", {**GOOD, "version": "1.0.1"})
    assert not gate_g5_identity(Context.build(ext)).ok


@pytest.mark.parametrize(
    "scope",
    ["nothing:read", "assets:nope", "assets", "spaces.Bad:open", "spaces.demo:open", "*:*"],
)
def test_scope_grammar_gate(ext: Path, scope: str) -> None:
    _write_space(ext, "demo", "1.0.0", {**GOOD, "scopes": [scope]})
    result = gate_g29_spaces(Context.build(ext))
    valid = scope in {"spaces.demo:open", "*:*"}
    assert result.ok is valid


def test_first_party_list_must_be_sorted_unique_and_well_formed(ext: Path) -> None:
    _write_space(ext, "demo", "1.0.0", GOOD)
    path = common.SPACES_FIRST_PARTY
    for text in (
        "first_party:\n  - console\n  - agents\n",
        "first_party:\n  - agents\n  - agents\n",
        "first_party:\n  - Agents\n",
        "other:\n  - agents\n",
        "- agents\n",
    ):
        path.write_text(text, encoding="utf-8")
        assert not gate_g29_spaces(Context.build(ext)).ok, text


def test_missing_first_party_list_fails_when_a_space_exists(ext: Path) -> None:
    _write_space(ext, "demo", "1.0.0", GOOD)
    common.SPACES_FIRST_PARTY.unlink()
    assert not gate_g29_spaces(Context.build(ext)).ok


def test_no_extensions_spaces_directory_is_clean(tmp_path: Path) -> None:
    root = tmp_path / "extensions"
    root.mkdir()
    assert gate_g29_spaces(Context.build(root)).ok


def test_committed_schema_equals_the_model() -> None:
    expected = generated_docs()[common.SPACE_MANIFEST_SCHEMA]
    on_disk = json.loads(common.SPACE_MANIFEST_SCHEMA.read_text(encoding="utf-8"))
    assert on_disk == expected


def test_real_tree_first_party_list_names_the_phase_one_ids() -> None:
    import yaml

    ids = yaml.safe_load(common.SPACES_FIRST_PARTY.read_text(encoding="utf-8"))["first_party"]
    assert ids == ["agents", "console", "feed-triage", "library", "starter"]
