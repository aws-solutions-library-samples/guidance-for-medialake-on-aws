"""extlint G21 (and the family wiring in G1/G5/G7): green on the tree, red on a broken package."""

from __future__ import annotations

import copy
import shutil
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from .paths import MOSS_MANIFEST, REPO_ROOT

_SCRIPTS = str(REPO_ROOT / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.append(_SCRIPTS)  # appended: nothing in scripts/ may shadow a real import

from extlint import common  # noqa: E402
from extlint.discovery import Artifact, Version, iter_artifacts  # noqa: E402
from extlint.gates_docs import gate_g7_docs  # noqa: E402
from extlint.gates_identity import gate_g5_identity  # noqa: E402
from extlint.gates_models import gate_g21_model_packages  # noqa: E402
from extlint.gates_release import Context, gate_g1_structure  # noqa: E402


@pytest.fixture()
def repo_tmp():
    """A scratch dir INSIDE the repo (gate findings are reported repo-relative)."""
    scratch = common.REPO_ROOT / ".pytest-extlint" / uuid.uuid4().hex
    scratch.mkdir(parents=True)
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        try:
            scratch.parent.rmdir()
        except OSError:
            pass


def _context(root: Path, manifest: dict[str, Any]) -> Context:
    model_id = manifest["metadata"]["model_id"]
    art_root = root / "models" / model_id
    vdir = art_root / manifest["metadata"]["version"]
    vdir.mkdir(parents=True)
    (vdir / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    version = Version("model", model_id, vdir.name, vdir)
    return Context(
        extensions_root=root,
        artifacts=[Artifact("model", model_id, art_root, (version,))],
        records={},
        today=date(2026, 11, 7),
    )


def _moss() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8")))


def test_discovery_finds_the_models_family() -> None:
    models = [a for a in iter_artifacts(common.EXTENSIONS) if a.family == "model"]
    ids = {a.artifact_id for a in models}
    # The 15 registry entries converted in task 3.2, MOSS first (task 1.x).
    assert {
        "moss-transcribe-diarize-0-9b",
        "qwen25-05b-search-intent",
        "dinov2-vits14-reg-cls",
    } <= ids
    assert len(ids) >= 15
    assert all(v.manifest.name == "manifest.yaml" for a in models for v in a.versions)


def test_g19_is_green_on_the_tree() -> None:
    result = gate_g21_model_packages(Context.build(common.EXTENSIONS))
    assert result.checked >= 1
    assert not result.findings, [str(f) for f in result.findings]


@pytest.mark.parametrize("gate", [gate_g1_structure, gate_g5_identity, gate_g7_docs])
def test_family_aware_gates_are_green_for_models(gate) -> None:
    ctx = Context.build(common.EXTENSIONS)
    ctx.artifacts = [a for a in ctx.artifacts if a.family == "model"]
    result = gate(ctx)
    assert result.checked >= 1
    assert not result.findings, [str(f) for f in result.findings]


def test_g19_is_red_on_a_future_driver(repo_tmp) -> None:
    data = _moss()
    data["spec"]["runtime"]["drivers"][0].update(
        driver="sagemaker-serverless", driver_version="0.0.0"
    )
    result = gate_g21_model_packages(_context(repo_tmp, data))
    assert any("DRIVER_NOT_ACCEPTED" in f.message for f in result.findings)


def test_g19_is_red_on_a_config_the_driver_schema_refuses(repo_tmp) -> None:
    data = _moss()
    data["spec"]["runtime"]["drivers"][0]["config"]["max_capacity"] = 0
    result = gate_g21_model_packages(_context(repo_tmp, data))
    assert [f.message.split(" ")[0] for f in result.findings] == ["DRIVER_CONFIG_INVALID"]


def test_g19_is_red_on_an_image_ref_that_does_not_exist(repo_tmp) -> None:
    data = _moss()
    data["spec"]["images"][0]["ref"] = "extensions/images/moss-transcribe-diarize-serving/9.9.9"
    result = gate_g21_model_packages(_context(repo_tmp, data))
    assert any("has no image-manifest.json" in f.message for f in result.findings)


def test_g19_is_red_on_an_image_built_for_another_architecture(repo_tmp) -> None:
    data = _moss()
    # onnx-inference builds linux/arm64 only.
    onnx = sorted((REPO_ROOT / "extensions/images/onnx-inference").glob("*.*.*"))[-1]
    data["spec"]["images"][0]["ref"] = onnx.relative_to(REPO_ROOT).as_posix()
    result = gate_g21_model_packages(_context(repo_tmp, data))
    assert any("not linux/amd64" in f.message for f in result.findings)


def test_g19_reports_a_broken_registry(repo_tmp) -> None:
    broken = repo_tmp / "registry.yaml"
    broken.write_text("api_version: medialake.model-runtime-drivers/v1\ndrivers: []\n")
    result = gate_g21_model_packages(Context.build(common.EXTENSIONS), registry_path=broken)
    assert any("driver registry does not load" in f.message for f in result.findings)


def test_g1_reports_a_forbidden_key(repo_tmp) -> None:
    data = _moss()
    data["spec"]["driver_code"] = "import os"
    result = gate_g1_structure(_context(repo_tmp, data))
    assert any("MANIFEST_FORBIDDEN_KEY at spec.driver_code" in f.message for f in result.findings)


# --- image reproducibility --------------------------------------------


def _image(tmp_path, dockerfile: str, **scripts: str):
    d = tmp_path / "img"
    d.mkdir()
    (d / "Dockerfile").write_text(dockerfile)
    for name, body in scripts.items():
        (d / name).write_text(body)
    return d


def test_reproducible_image_passes(tmp_path):
    from extlint.gates_models import reproducibility_problems

    d = _image(
        tmp_path,
        "FROM python:3.12@sha256:" + "a" * 64 + " AS build\n"
        "RUN pip install --require-hashes --no-deps \\\n    -r /tmp/lock.txt\n"
        "FROM build\n# apt-get upgrade is only mentioned here\n",
        **{
            "install.sh": 'echo "pip install x"\npip install --require-hashes -r l.txt && echo ok\n'
        },
    )
    assert reproducibility_problems(d) == []


def test_unpinned_base_upgrade_and_unhashed_pip_are_each_reported(tmp_path):
    from extlint.gates_models import reproducibility_problems

    d = _image(
        tmp_path,
        "FROM python:3.12\nRUN apt-get update \\\n  && apt-get -y upgrade\n",
        **{"install.sh": "pip3 install torch && pip install --require-hashes -r l.txt\n"},
    )
    problems = reproducibility_problems(d)
    assert len(problems) == 3, problems
    assert any("does not pin a digest" in p for p in problems)
    assert any("package upgrade" in p for p in problems)
    assert any("pip3 install torch" in p for p in problems)


def test_the_shipped_moss_image_is_reproducible():
    from extlint import common
    from extlint.gates_models import reproducibility_problems

    images = common.REPO_ROOT / "extensions/images/moss-transcribe-diarize-serving"
    assert reproducibility_problems(images / "1.0.0") == []


def _repo_image(root, image_id, version, dockerfile, base=None):
    import json

    d = root / "extensions" / "images" / image_id / version
    d.mkdir(parents=True)
    (d / "Dockerfile").write_text(dockerfile)
    build = {"dockerfile": "Dockerfile", "platform": "linux/arm64"}
    if base:
        build["base_image"] = base
    (d / "image-manifest.json").write_text(json.dumps({"image_id": image_id, "build": build}))
    return d


_PINNED = "FROM python:3.13@sha256:" + "b" * 64 + "\n"


def test_an_in_repo_base_counts_when_it_is_reproducible(tmp_path, monkeypatch):
    from extlint import common
    from extlint.gates_models import reproducibility_problems

    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    _repo_image(tmp_path, "base", "1.0.0", _PINNED)
    _repo_image(tmp_path, "base", "0.9.0", "FROM python:3.13\n")
    derived = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n"
    good = _repo_image(tmp_path, "app", "1.0.0", derived, base="base@1.0.0")
    assert reproducibility_problems(good) == []
    bad = _repo_image(tmp_path, "app", "0.9.0", derived, base="base@0.9.0")
    (problem,) = reproducibility_problems(bad)
    assert problem.startswith("base base@0.9.0:") and "does not pin a digest" in problem


def test_an_undeclared_or_missing_in_repo_base_is_reported(tmp_path, monkeypatch):
    from extlint import common
    from extlint.gates_models import reproducibility_problems

    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    derived = "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n"
    none = _repo_image(tmp_path, "app", "1.0.0", derived)
    assert "without build.base_image" in reproducibility_problems(none)[0]
    gone = _repo_image(tmp_path, "app", "2.0.0", derived, base="base@9.9.9")
    assert "does not exist" in reproducibility_problems(gone)[0]


def test_g19_refuses_a_listing_of_a_test_only_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``test-`` package is never named outside its own directory."""
    from extlint import gates_models  # noqa: PLC0415

    root = tmp_path / "repo"
    (root / "extensions" / "models" / "test-x" / "1.0.0").mkdir(parents=True)
    (root / "extensions" / "models" / "test-x" / "1.0.0" / "manifest.yaml").write_text(
        "metadata: {model_id: test-x}\\n", encoding="utf-8"
    )
    catalog = root / "extensions" / "models" / "huggingface-catalog.yaml"
    catalog.write_text("import: []\\n", encoding="utf-8")
    monkeypatch.setattr(common, "REPO_ROOT", root)
    clean = gates_models.GateResult("G21", "t")
    gates_models._check_test_fixtures(clean)
    assert clean.findings == []

    catalog.write_text("import: []\\n# test-x\\n", encoding="utf-8")
    listed = gates_models.GateResult("G21", "t")
    gates_models._check_test_fixtures(listed)
    assert [f.message for f in listed.findings] == [
        "lists the test-only package test-x; fixtures are never in a catalog"
    ]
