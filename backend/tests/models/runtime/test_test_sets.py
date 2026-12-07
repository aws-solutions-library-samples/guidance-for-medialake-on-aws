"""Test sets and ``tested`` evidence (task 5.1a)."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from extlint.gates_models import gate_g23_test_sets  # noqa: E402
from extlint.gates_release import Context  # noqa: E402

from models.runtime import hf_catalog as hf  # noqa: E402
from models.runtime import test_sets as ts  # noqa: E402

ROOT = REPO_ROOT / ts.TEST_SETS_RELATIVE_PATH
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"


def _t2i() -> dict[str, Any]:
    return copy.deepcopy(
        yaml.safe_load((ROOT / "text-to-image" / "1" / "test-set.yaml").read_text())
    )


def _evidence(**over: Any) -> dict[str, Any]:
    e = {
        "deployment": "m2-dev",
        "date": "2026-11-12",
        "revision": SHA,
        "profile": "diffusers-async",
        "instance_or_memory": "ml.g6e.xlarge",
        "test_set": "text-to-image@1",
        "executions": [f"e{i}" for i in range(10)],
        "errors": 0,
        "metrics": {
            "p50_seconds": 8.0,
            "p95_seconds": 11.0,
            "cost_per_item_usd": 0.01,
            "cold_start_seconds": 420.0,
        },
        "reviewer": "medialake-maintainers",
        "signed_off_at": "2026-11-12",
        "mr": "!123",  # ml-scan: allow mr-reference fixture value for the mr field
    }
    e.update(over)
    return e


def _problems(**over: Any) -> list[str]:
    ev = ts.TrustEvidence.model_validate(_evidence(**over))
    return ts.evidence_problems(
        ev, task="text-to-image", root=ROOT, revision=SHA, profile="diffusers-async"
    )


def test_the_shipped_test_sets_validate_and_g21_is_green() -> None:
    result = gate_g23_test_sets(Context.build(REPO_ROOT / "extensions"))
    assert result.findings == [] and result.checked == 2


def test_complete_evidence_has_no_problems() -> None:
    assert _problems() == []


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"executions": ["e1", "e2"]}, "executions for 10"),
        ({"errors": 1}, "errors"),
        ({"metrics": {"p50_seconds": 1.0}}, "is not recorded"),
        ({"revision": "0" * 40}, "pinned"),
        ({"profile": "onnx-asr-lambda"}, "profile"),
        ({"test_set": "image-to-image@1"}, "is for image-to-image"),
        ({"test_set": "text-to-image@9"}, "test set text-to-image@9"),
        ({"downstream": "fal-ai"}, "no downstream"),
    ],
)
def test_incomplete_evidence_is_reported(over, expected) -> None:
    assert any(expected in p for p in _problems(**over)), _problems(**over)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"reviewer": "TODO-reviewer"}, "placeholder"),
        ({"mr": "TODO-mr"}, "placeholder"),
        ({"signed_off_at": "TODO-date"}, "date"),
        ({"signed_off_at": "2026-11-01"}, "before the run"),
        ({"executions": ["e1", "e1"]}, "twice"),
        ({"test_set": "text-to-image"}, "<task>@<version>"),
    ],
)
def test_evidence_without_a_real_sign_off_is_refused(over, message) -> None:
    with pytest.raises(ValueError, match=message):
        ts.TrustEvidence.model_validate(_evidence(**over))


def test_a_remote_run_must_name_its_downstream() -> None:
    ev = ts.TrustEvidence.model_validate(_evidence(revision=None, profile=None))
    assert any(
        "downstream" in p
        for p in ts.evidence_problems(ev, task="text-to-image", root=ROOT, remote=True)
    )
    ev = ts.TrustEvidence.model_validate(
        _evidence(revision=None, profile=None, downstream="fal-ai")
    )
    assert ts.evidence_problems(ev, task="text-to-image", root=ROOT, remote=True) == []


def test_a_threshold_is_enforced(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415

    shutil.copytree(ROOT, tmp_path / "sets")
    th = tmp_path / "sets" / "text-to-image" / "1" / "thresholds.yaml"
    doc = yaml.safe_load(th.read_text())
    doc["metrics"] = {"p95_seconds": {"max": 10.0}}
    th.write_text(yaml.safe_dump(doc))
    ev = ts.TrustEvidence.model_validate(_evidence())
    assert any(
        "exceeds 10.0" in p
        for p in ts.evidence_problems(ev, task="text-to-image", root=tmp_path / "sets")
    )


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["items"].__delitem__(slice(9, None)), "at least 10"),
        (
            lambda d: [i.update(category="objects") for i in d["items"] if i["category"] == "text"],
            "'text'",
        ),
        (lambda d: [i.update(aspect_ratio="1:1") for i in d["items"]], "two aspect ratios"),
        (lambda d: d["items"].append(dict(d["items"][0])), "twice"),
        (lambda d: d.update(provenance={"kind": "licensed", "notes": "x"}), "license and source"),
        (lambda d: d["items"][0].update(id="Bad Id"), "lowercase id"),
    ],
)
def test_test_set_coverage_rules(mutate, message) -> None:
    d = _t2i()
    mutate(d)
    with pytest.raises(ValueError, match=message):
        ts.TestSet.model_validate(d)


def test_g21_reports_a_changed_input_and_a_stray_file(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415

    shutil.copytree(ROOT, tmp_path / "sets")
    folder = tmp_path / "sets" / "image-to-image" / "1"
    (folder / "inputs" / "cube.png").write_bytes(b"changed")
    (folder / "inputs" / "extra.png").write_bytes(b"x")
    result = gate_g23_test_sets(Context.build(REPO_ROOT / "extensions"), root=tmp_path / "sets")
    messages = [f.message for f in result.findings]
    assert any("does not match its input_sha256" in m for m in messages)
    assert any("extra.png is not an item input" in m for m in messages)


def test_the_image_inputs_regenerate_byte_for_byte(tmp_path: Path) -> None:
    import hashlib  # noqa: PLC0415
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "mk", ROOT / "image-to-image" / "1" / "make_sources.py"
    )
    assert spec and spec.loader
    mk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mk)
    doc = yaml.safe_load((ROOT / "image-to-image" / "1" / "test-set.yaml").read_text())
    for item in doc["items"]:
        fn = mk.SOURCES[item["input"].removeprefix("inputs/")]
        assert hashlib.sha256(mk.png(mk.W, mk.H, fn)).hexdigest() == item["input_sha256"]


def test_a_tested_catalog_entry_needs_evidence() -> None:
    with pytest.raises(ValueError, match="trust_evidence"):
        hf.RemoteModel.model_validate(
            {
                "repo": "a/b",
                "task": "text-to-image",
                "license": "MIT",
                "trust": "tested",
                "reviewed_at": "2026-11-12",
            }
        )
