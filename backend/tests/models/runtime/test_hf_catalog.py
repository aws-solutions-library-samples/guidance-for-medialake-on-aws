"""The Hugging Face catalog schema and extension lint gate G22."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from extlint import common  # noqa: E402
from extlint.gates_models import gate_g22_huggingface_catalog  # noqa: E402
from extlint.gates_release import Context  # noqa: E402

from models.runtime import hf_catalog as hf  # noqa: E402

CATALOG = REPO_ROOT / hf.CATALOG_RELATIVE_PATH


def _data() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(CATALOG.read_text(encoding="utf-8")))


def test_the_shipped_catalog_validates() -> None:
    catalog = hf.load_catalog(CATALOG)
    assert catalog.recommended_downstream.version >= 1
    assert {m.task for m in catalog.remote} == set(hf.REMOTE_TASKS)


def test_g20_is_green_on_the_tree() -> None:
    result = gate_g22_huggingface_catalog(Context.build(common.EXTENSIONS))
    assert result.checked == 1 and not result.findings, [str(f) for f in result.findings]


def test_the_generated_json_carries_no_import_section_and_is_sorted() -> None:
    rendered = json.loads(hf.render(hf.load_catalog(CATALOG)))
    assert set(rendered) == {
        "_generatedFrom",
        "recommendedDownstream",
        "taskGroups",
        "downstreams",
        "remote",
    }
    keys = [(m["task"], m["repo"]) for m in rendered["remote"]]
    assert keys == sorted(keys)


def test_a_recommended_downstream_needs_a_posture_entry() -> None:
    data = _data()
    data["recommended_downstream"]["images"].append("nscale")
    with pytest.raises(ValueError, match="no downstreams entry"):
        hf.HuggingFaceCatalog.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("repo", "black-forest-labs/FLUX.1-schnell:fastest", "not a Hub repository id"),
        ("license", "flux-1-dev-non-commercial-license", "not in the reviewed remote set"),
        ("task", "text-generation", "Input should be"),
        ("trust", "unreviewed", "Input should be"),
    ],
)
def test_remote_entry_rules(field: str, value: str, message: str) -> None:
    data = _data()
    data["remote"][0][field] = value
    with pytest.raises(ValueError, match=message):
        hf.HuggingFaceCatalog.model_validate(data)


def test_a_duplicate_remote_entry_is_refused() -> None:
    data = _data()
    data["remote"].append(dict(data["remote"][0]))
    with pytest.raises(ValueError, match="twice"):
        hf.HuggingFaceCatalog.model_validate(data)


def test_a_posture_source_must_be_https() -> None:
    data = _data()
    data["downstreams"]["fal-ai"]["sources"] = ["http://fal.ai/legal"]
    with pytest.raises(ValueError, match="not an https URL"):
        hf.HuggingFaceCatalog.model_validate(data)


def test_an_unquoted_boolean_posture_is_refused() -> None:
    """`trains_on_input: false` unquoted is a YAML bool; the schema wants the word."""
    data = _data()
    data["downstreams"]["fal-ai"]["trains_on_input"] = False
    with pytest.raises(ValueError):
        hf.HuggingFaceCatalog.model_validate(data)


def test_g20_reports_a_stale_generated_copy(tmp_path: Path, monkeypatch) -> None:
    stale = tmp_path / "generated.json"
    stale.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(hf, "GENERATED_RELATIVE_PATH", stale.relative_to(tmp_path))
    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    (tmp_path / hf.CATALOG_RELATIVE_PATH).parent.mkdir(parents=True)
    (tmp_path / hf.CATALOG_RELATIVE_PATH).write_text(CATALOG.read_text(), encoding="utf-8")
    result = gate_g22_huggingface_catalog(Context.build(common.EXTENSIONS))
    assert any("stale" in str(f) for f in result.findings)


# ── track C: import entries ───────────────────────

from extlint.gates_models import hub_vetting, import_entry_problems  # noqa: E402

FLUX_REPO = "black-forest-labs/FLUX.1-schnell"
FLUX_SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"
SNAPSHOTS = REPO_ROOT / "extensions" / "models" / "hub-snapshots"


def _fake_sha(name: str) -> str:
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(name.encode()).hexdigest()


@pytest.fixture
def complete_snapshots(tmp_path: Path) -> Path:
    """The real FLUX snapshot, with a SHA-256 recorded for every selected non-LFS file.

    The real snapshot lacks those (the repository is gated and its files were not readable),
    so the values here are stand-ins: what is under test is the cross-check, not the bytes.
    """
    snap = json.loads(
        (SNAPSHOTS / "black-forest-labs" / f"FLUX.1-schnell@{FLUX_SHA}.json").read_text()
    )
    hv = hub_vetting()
    v = hv.vet_hub_model(
        repo=FLUX_REPO,
        revision=FLUX_SHA,
        profile="diffusers-async",
        api=snap["api"],
        has_import_token=True,
    )
    for f in v.selected:
        if not f.lfs:
            snap["files"].setdefault(f.path, {"git_sha1": f.git_sha1})
            snap["files"][f.path].setdefault("sha256", _fake_sha(f.path))
    out = tmp_path / "hub-snapshots" / "black-forest-labs"
    out.mkdir(parents=True)
    (out / f"FLUX.1-schnell@{FLUX_SHA}.json").write_text(json.dumps(snap))
    return tmp_path / "hub-snapshots"


def _entry_dict(snapshots: Path) -> dict[str, Any]:
    snap = json.loads(
        (snapshots / "black-forest-labs" / f"FLUX.1-schnell@{FLUX_SHA}.json").read_text()
    )
    v = hub_vetting().vet_hub_model(
        repo=FLUX_REPO,
        revision=FLUX_SHA,
        profile="diffusers-async",
        api=snap["api"],
        has_import_token=True,
    )
    files = []
    for f in v.selected:
        d: dict[str, Any] = {"file": f.path, "size": f.size, "lfs": f.lfs}
        d["sha256"] = f.sha256 if f.lfs else snap["files"][f.path]["sha256"]
        if not f.lfs:
            d["git_sha1"] = f.git_sha1
        files.append(d)
    return {
        "repo": FLUX_REPO,
        "revision": FLUX_SHA,
        "task": "text-to-image",
        "profile": "diffusers-async",
        "license": "Apache-2.0",
        "trust": "reviewed",
        "reviewed_at": "2026-11-11",
        "files": files,
    }


def test_an_entry_that_matches_its_snapshot_has_no_problems(complete_snapshots: Path) -> None:
    entry = hf.ImportModel.model_validate(_entry_dict(complete_snapshots))
    assert import_entry_problems(entry, complete_snapshots) == []
    assert len(entry.files) == 23


def test_the_shipped_flux_entry_matches_its_real_snapshot() -> None:
    """Every selected file of the shipped entry has the SHA-256 the Hub's bytes produced."""
    catalog = hf.load_catalog(CATALOG)
    (entry,) = [e for e in catalog.import_ if e.repo == FLUX_REPO]
    assert entry.revision == FLUX_SHA and len(entry.files) == 23
    assert import_entry_problems(entry, SNAPSHOTS) == []


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda e: e["files"].pop(), "does not list"),
        (
            lambda e: e["files"].append(
                {
                    "file": "README.md",
                    "sha256": "0" * 64,
                    "size": 1,
                    "lfs": False,
                    "git_sha1": "1" * 40,
                }
            ),
            "does not select",
        ),
        (lambda e: e["files"][0].update(sha256="f" * 64), "sha256 differs"),
        (
            lambda e: [f.update(size=f["size"] + 1) for f in e["files"] if f["lfs"]][:1],
            "size/lfs differ",
        ),
        (lambda e: e.update(revision="0" * 40), "no snapshot"),
    ],
)
def test_an_entry_that_disagrees_with_its_snapshot_is_reported(
    complete_snapshots, mutate, expected
) -> None:
    raw = _entry_dict(complete_snapshots)
    mutate(raw)
    entry = hf.ImportModel.model_validate(raw)
    problems = import_entry_problems(entry, complete_snapshots)
    assert any(expected in p for p in problems), problems


def test_a_vetting_refusal_on_the_snapshot_is_reported(complete_snapshots: Path) -> None:
    path = complete_snapshots / "black-forest-labs" / f"FLUX.1-schnell@{FLUX_SHA}.json"
    snap = json.loads(path.read_text())
    snap["api"]["securityRepoStatus"]["filesWithIssues"] = [{"path": "vae/x"}]
    path.write_text(json.dumps(snap))
    entry = hf.ImportModel.model_validate(_entry_dict(complete_snapshots))
    assert any("R9.3 SECURITY_SCAN" in p for p in import_entry_problems(entry, complete_snapshots))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("revision", "main", "40-character"),
        ("repo", "a..b/c", "repository id"),
        ("profile", "vllm-async", "profile"),
        ("task", "automatic-speech-recognition", "does not serve"),
        ("license", "OpenRAIL-M", "license"),
        ("variant", "Default", "variant"),
        ("trust", "tested", "trust_evidence"),
        ("trust", "unreviewed", "Input should be"),
    ],
)
def test_import_entry_schema_rules(complete_snapshots, field, value, message) -> None:
    raw = _entry_dict(complete_snapshots) | {field: value}
    with pytest.raises(ValueError, match=message):
        hf.ImportModel.model_validate(raw)


@pytest.mark.parametrize(
    ("file", "message"),
    [
        (
            {"file": "a.json", "sha256": "A" * 64, "size": 1, "lfs": False, "git_sha1": "1" * 40},
            "64 lowercase",
        ),
        ({"file": "a.json", "sha256": "0" * 64, "size": 1, "lfs": False}, "git_sha1"),
        (
            {
                "file": "w.safetensors",
                "sha256": "0" * 64,
                "size": 1,
                "lfs": True,
                "git_sha1": "1" * 40,
            },
            "sha256 only",
        ),
        (
            {
                "file": "../a.json",
                "sha256": "0" * 64,
                "size": 1,
                "lfs": False,
                "git_sha1": "1" * 40,
            },
            "normalized",
        ),
    ],
)
def test_import_file_rules(file, message) -> None:
    with pytest.raises(ValueError, match=message):
        hf.ImportFile.model_validate(file)


def test_admin_imports_are_never_in_the_catalog_file() -> None:
    """`unreviewed` is the admin-import trust level; the reviewed file cannot carry it."""
    assert "unreviewed" not in hf.ImportModel.model_fields["trust"].annotation.__args__


def test_the_import_licenses_match_the_package_and_vetting_lists() -> None:
    from models.runtime.manifest import ALLOWED_LICENSES  # noqa: PLC0415

    assert hf.IMPORT_LICENSES == ALLOWED_LICENSES == hub_vetting().ALLOWED_LICENSES


def test_a_scan_review_is_only_for_reviewed_publishers() -> None:
    from models.runtime.hf_catalog import ImportModel

    base = {
        "repo": "someone/sam2-copy",
        "revision": "a" * 40,
        "task": "mask-generation",
        "profile": "sam-async",
        "license": "Apache-2.0",
        "trust": "reviewed",
        "reviewed_at": "2026-11-20",
        "scan_review": {"decision": "d", "reviewer": "r", "mr": "m"},
        "files": [
            {
                "file": "config.json",
                "sha256": "b" * 64,
                "size": 1,
                "lfs": False,
                "git_sha1": "c" * 40,
            }
        ],
    }
    with pytest.raises(ValueError, match="scan_review is allowed only"):
        ImportModel.model_validate(base)
    ImportModel.model_validate({**base, "repo": "facebook/sam2.1-hiera-large"})
