"""Every package declares exactly the self-hosted models its pipelines call.

Self-hosted models are installed at runtime, not deployed by ``cdk deploy``, so a package
whose pipeline calls one runs only once an administrator installs it. ``model_requirements``
is how the package says so: the import plan reports each one as installed or missing.

The set is DERIVED here from the newest version of each package, the newest pipeline
version each of its ranges resolves to, and the nodes those pipelines pin, never restated.
A pipeline that starts calling another model then fails this test instead of shipping a
package whose import plan claims nothing is missing.

Where a pipeline names a model:

- in a node's configuration, as ``internal/<model_id>`` or as a model reference whose
  ``providerId`` is ``internal``, or as a ``modelId`` value;
- in a node's source, as a module constant ``<NAME>_MODEL_ID = "<model_id>"``;
- in a node's manifest, as a parameter default.

Only ids that are shipped model packages (``extensions/models/<id>``) count.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from domain.semver import satisfies

REPO = Path(__file__).resolve().parents[3]
EXT = REPO / "extensions"
PACKAGES = EXT / "templates" / "packages"
PIPELINES = EXT / "templates" / "resources" / "pipelines"
MODELS = EXT / "models"

_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_CONSTANT = re.compile(r'^[A-Z_]*MODEL_ID\s*=\s*"([^"]+)"', re.MULTILINE)
_INTERNAL = re.compile(r"^internal/([a-z0-9._-]+)$")


def _semver(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def _versions(folder: Path) -> list[str]:
    return sorted(
        (p.name for p in folder.iterdir() if p.is_dir() and _VERSION.match(p.name)), key=_semver
    )


SHIPPED_MODELS: dict[str, list[str]] = {
    p.name: _versions(p) for p in MODELS.iterdir() if p.is_dir() and _versions(p)
}


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _model_refs(value: Any) -> set[str]:
    """``internal/<id>`` strings and ``{providerId: internal, providerModelId}`` objects."""
    found = {m.group(1) for s in _strings(value) if (m := _INTERNAL.match(s))}
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if item.get("providerId") == "internal" and isinstance(
                item.get("providerModelId"), str
            ):
                found.add(item["providerModelId"])
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def _node_models(node_type: str, version: str) -> set[str]:
    folder = EXT / "nodes" / node_type / version
    found: set[str] = set()
    for module in (folder / "src").glob("**/*.py"):
        found.update(_CONSTANT.findall(module.read_text(encoding="utf-8")))
    manifest = folder / "node-manifest.json"
    if manifest.is_file():
        for param in json.loads(manifest.read_text(encoding="utf-8")).get("parameters", []):
            found |= _model_refs(param.get("default"))
    return found


def _body_models(body: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for node in body.get("nodes", []):
        config = node.get("configuration") or {}
        found |= _model_refs(config)
        if isinstance(config.get("modelId"), str):
            found.add(config["modelId"])
        if node.get("nodeType") and node.get("version"):
            found |= _node_models(node["nodeType"], node["version"])
    return found & set(SHIPPED_MODELS)


def _pipeline_models(resource_id: str, version_range: str) -> set[str]:
    folder = PIPELINES / resource_id
    matching = [v for v in _versions(folder) if satisfies(version_range, v)]
    assert matching, f"{resource_id} {version_range}: no shipped pipeline version"
    body = json.loads((folder / matching[-1] / "body.json").read_text(encoding="utf-8"))
    return _body_models(body)


def _newest_packages() -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for folder in sorted(p for p in PACKAGES.iterdir() if p.is_dir()):
        versions = [v for v in _versions(folder) if (folder / v / "manifest.yaml").is_file()]
        if versions:
            manifest = yaml.safe_load((folder / versions[-1] / "manifest.yaml").read_text())
            out.append((folder.name, versions[-1], manifest["spec"]))
    return out


NEWEST = _newest_packages()


def _needed(spec: dict[str, Any]) -> set[str]:
    needed: set[str] = set()
    for resource in spec.get("resources", []):
        if resource.get("kind") == "pipeline":
            needed |= _pipeline_models(resource["resource_ref"], resource["version_range"])
    return needed


def test_the_derivation_finds_the_known_dependencies() -> None:
    """Guards the derivation itself: an empty result would make the next test vacuous."""
    by_package = {name: _needed(spec) for name, _, spec in NEWEST}
    assert {
        "pyannote-segmentation-3-0-onnx",
        "whisper-large-v3-turbo-ct2",
        "wav2vec2-align-en-onnx",
        "sat-3l-sm-onnx",
        "wespeaker-voxceleb-resnet34-lm-onnx",
    } <= by_package["news-persona-package"]
    assert "moss-transcribe-diarize-0-9b" in by_package["moss-transcription-diarization"]


@pytest.mark.parametrize(
    ("package", "version", "spec"), NEWEST, ids=[f"{n}@{v}" for n, v, _ in NEWEST]
)
def test_the_newest_package_declares_exactly_the_models_it_calls(
    package: str, version: str, spec: dict[str, Any]
) -> None:
    declared = {r["model_id"] for r in spec.get("model_requirements", [])}
    needed = _needed(spec)
    assert declared == needed, (
        f"{package}@{version}: model_requirements {sorted(declared)} but its pipelines call "
        f"{sorted(needed)}. Cut a new version whose model_requirements lists exactly those."
    )


@pytest.mark.parametrize(
    ("package", "version", "spec"), NEWEST, ids=[f"{n}@{v}" for n, v, _ in NEWEST]
)
def test_every_declared_range_admits_a_shipped_model_version(
    package: str, version: str, spec: dict[str, Any]
) -> None:
    for requirement in spec.get("model_requirements", []):
        model_id, version_range = requirement["model_id"], requirement["version_range"]
        assert model_id in SHIPPED_MODELS, f"{package}@{version}: {model_id} is not shipped"
        assert any(satisfies(version_range, v) for v in SHIPPED_MODELS[model_id]), (
            f"{package}@{version}: {model_id} {version_range} admits no shipped version "
            f"({SHIPPED_MODELS[model_id]})"
        )


# ---------------------------------------------------------------------------
# Each pipeline declares its own models
# ---------------------------------------------------------------------------
#
# A pipeline imported on its own, or pulled in as another resource's dependency, has no
# package to state its models, so its newest version declares them itself. The same
# derivation holds that list to the nodes the pipeline pins.


def _newest_pipelines() -> list[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    out = []
    for folder in sorted(p for p in PIPELINES.iterdir() if p.is_dir()):
        versions = [v for v in _versions(folder) if (folder / v / "manifest.yaml").is_file()]
        if not versions:
            continue
        newest = folder / versions[-1]
        manifest = yaml.safe_load((newest / "manifest.yaml").read_text())
        body = json.loads((newest / "body.json").read_text(encoding="utf-8"))
        out.append((folder.name, versions[-1], manifest["spec"], body))
    return out


NEWEST_PIPELINES = _newest_pipelines()


def test_the_pipeline_derivation_finds_the_known_dependencies() -> None:
    """Guards the derivation: an empty result would make the next test vacuous."""
    by_pipeline = {name: _body_models(body) for name, _, _, body in NEWEST_PIPELINES}
    assert by_pipeline["shot-detection-pipeline"] == {"dinov2-vits14-reg-cls"}
    assert len(by_pipeline["native-diarization-pipeline"]) == 5
    assert sum(1 for models in by_pipeline.values() if models) >= 12


@pytest.mark.parametrize(
    ("pipeline", "version", "spec", "body"),
    NEWEST_PIPELINES,
    ids=[f"{n}@{v}" for n, v, _, _ in NEWEST_PIPELINES],
)
def test_the_newest_pipeline_declares_exactly_the_models_it_calls(
    pipeline: str, version: str, spec: dict[str, Any], body: dict[str, Any]
) -> None:
    declared = {r["model_id"] for r in spec.get("model_requirements", [])}
    needed = _body_models(body)
    assert declared == needed, (
        f"{pipeline}@{version}: model_requirements {sorted(declared)} but its nodes call "
        f"{sorted(needed)}. Cut a new version whose model_requirements lists exactly those."
    )
    for requirement in spec.get("model_requirements", []):
        model_id, version_range = requirement["model_id"], requirement["version_range"]
        assert any(satisfies(version_range, v) for v in SHIPPED_MODELS[model_id]), (
            f"{pipeline}@{version}: {model_id} {version_range} admits no shipped version"
        )
