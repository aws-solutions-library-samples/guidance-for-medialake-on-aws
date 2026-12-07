"""A shipped body's `model` must be something the Models Service can resolve.

Two defects in ONE field cost a deployed pipeline its first three runs, and neither was
visible to any of the seventeen extlint gates, to the shipped-body compile suites, or to
the import validator — because both are only wrong at the moment the model is called.

**1. A `type: string` variable cannot carry a model reference.** The body read
``"model": "${scene_vision_model}"`` and the manifest declared that variable as a string
whose default was the whole reference serialised as JSON::

    default: '{"kind":"providerModel","providerId":"bedrock","providerModelId":"us.…"}'

A string variable can only ever produce a string, and ``ModelsClient._model_field``
short-circuits on ``isinstance(model, str)`` and forwards the value VERBATIM as the
service's ``model`` field — i.e. as a model NAME. So the Models Service was asked for a
model literally called ``{"kind":"providerModel",…}``::

    Model reference '{"kind":"providerModel",…}' not found     (12 of 12 windows)

**2. A cross-region inference prefix is not a catalog id.** The id was
``us.anthropic.claude-sonnet-4-5-20250929-v1:0``. The catalog row is
``PROVIDER_MODEL#bedrock#anthropic.claude-sonnet-4-5-20250929-v1:0`` and the catalog holds
no ``us.``-prefixed ids at all — ``us.`` addresses Bedrock's inference profile, which is
how the model is INVOKED, not how it is REGISTERED. Fixing either defect alone still
fails, which is why the first fix looked like it had not worked.

What this module can and cannot prove. The catalog is synced from the provider at runtime
and is not in the repository, so no static check can confirm a given id exists. What it
CAN confirm is the two things that were actually wrong: the SHAPE of the reference, and
that an id is not addressed by a form the catalog never holds. Both are decidable from the
tree alone.

Scoped to the NEWEST version of each artifact, following G10's rule — a published version
is immutable history and the rule binds what a new import would pick. The superseded
episodic bodies are therefore left alone, and are used below as the fixture that proves
this guard would have caught the live failure.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"

#: Prefixes Bedrock uses for cross-region inference profiles. The catalog registers the
#: BASE id; these address the profile that invokes it.
_INFERENCE_PREFIXES = ("us.", "eu.", "apac.")


def _newest(artifact: Path) -> Path | None:
    versions = sorted(
        (p for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda p: [int(x) for x in p.name.split(".")],
    )
    return versions[-1] if versions else None


def _load_version(version: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(body, manifest)`` for a resource version that ships a JSON body."""
    manifest_path = version / "manifest.yaml"
    if not manifest_path.is_file():
        return None
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    spec = manifest.get("spec") or {}
    body_rel = (spec.get("body") or {}).get("path")
    if not body_rel:
        return None
    body_path = version / body_rel
    if not body_path.is_file():
        return None
    try:
        body = json.loads(body_path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return body, manifest


def _variable_defaults(manifest: dict[str, Any]) -> dict[str, Any]:
    spec = manifest.get("spec") or {}
    return {
        str(v.get("name")): v.get("default") for v in (spec.get("variables") or []) if v.get("name")
    }


def _model_values(body: dict[str, Any]) -> list[tuple[str, Any]]:
    """``(instance_id, model)`` for every node config that names a model."""
    out = []
    for node in body.get("nodes") or []:
        config = node.get("configuration") or node.get("config") or {}
        if not isinstance(config, dict) or "model" not in config:
            continue
        instance = str(node.get("instanceId") or node.get("instance_id") or "?")
        out.append((instance, config["model"]))
    return out


def check_model_references(body: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    """Every reason a body's model references could not resolve. Empty means clean.

    A plain string is accepted: 102 shipped node configs name a registered model or alias
    that way (``internal/whisper-large-v3-turbo-onnx``, ``aws-transcribe/batch``), and the
    service resolves it by name. What is refused is a string that is obviously not a name.
    """
    defaults = _variable_defaults(manifest)
    problems: list[str] = []

    def _check_id(where: str, provider_model_id: Any) -> None:
        text = str(provider_model_id or "")
        if text.startswith(_INFERENCE_PREFIXES):
            problems.append(
                f"{where}: providerModelId {text!r} carries a cross-region inference "
                "prefix. The Models Service catalog registers the BASE id "
                f"({text.split('.', 1)[1]!r}) and holds no prefixed ids, so this resolves "
                "to nothing."
            )

    def _check_literal(where: str, value: Any) -> None:
        if isinstance(value, dict):
            _check_id(where, value.get("providerModelId"))
            return
        if not isinstance(value, str):
            problems.append(
                f"{where}: model must be an object or a string, got {type(value).__name__}"
            )
            return
        text = value.strip()
        if text.startswith("{") or text.startswith("["):
            problems.append(
                f"{where}: model is a STRING holding JSON. ModelsClient._model_field "
                "short-circuits on a string and forwards it verbatim as the service's "
                "model field, so this is looked up as a model NAME. Declare the reference "
                "as an object."
            )
            return
        # A bare name is resolved by name, so a prefixed Bedrock id is wrong here for the
        # same reason it is wrong as a providerModelId: the catalog holds neither.
        _check_id(where, text)

    for instance, value in _model_values(body):
        where = f"node {instance}"
        if (
            isinstance(value, str)
            and value.strip().startswith("${")
            and value.strip().endswith("}")
        ):
            name = value.strip()[2:-1]
            if name not in defaults:
                # Not this module's rule to enforce; the variable suites own it.
                continue
            default = defaults[name]
            resolved = f"{where} via ${{{name}}}"
            if isinstance(default, str) and default.strip().startswith("{"):
                problems.append(
                    f"{resolved}: the variable's default is a model reference serialised "
                    "as JSON, and a string variable can only produce a string — which is "
                    "then looked up as a model NAME. Assemble the object in the body and "
                    "let the variable carry only the provider model id."
                )
                continue
            _check_literal(resolved, default)
            continue
        _check_literal(where, value)

    return problems


def _newest_bodies() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    out = []
    for family in sorted(_RESOURCES.iterdir()):
        if not family.is_dir():
            continue
        for artifact in sorted(family.iterdir()):
            if not artifact.is_dir():
                continue
            version = _newest(artifact)
            if version is None:
                continue
            loaded = _load_version(version)
            if loaded is None:
                continue
            body, manifest = loaded
            if not _model_values(body):
                continue
            out.append((f"{artifact.name}/{version.name}", body, manifest))
    return out


_CASES = _newest_bodies()


def test_there_are_shipped_bodies_to_check() -> None:
    """A selector that silently matches nothing proves nothing."""
    assert _CASES, "no shipped body names a model — the walk is wrong"


@pytest.mark.parametrize(("label", "body", "manifest"), _CASES, ids=[case[0] for case in _CASES])
def test_every_model_reference_could_resolve(
    label: str, body: dict[str, Any], manifest: dict[str, Any]
) -> None:
    problems = check_model_references(body, manifest)
    assert not problems, f"[{label}]\n  " + "\n  ".join(problems)


class TestItReproducesTheLiveFailure:
    """The superseded episodic bodies are the fixture, so this is not a hypothesis.

    1.0.3 is the failing body and dies on every window; 1.0.4 is the fix. Both are on
    disk, both are immutable, and the guard has to separate them — otherwise it is only
    asserting that today's tree happens to be clean.
    """

    def _episodic(self, version: str) -> tuple[dict[str, Any], dict[str, Any]]:
        loaded = _load_version(
            Path(__file__).resolve().parent / "fixtures" / "episodic-history" / "pipeline" / version
        )
        assert loaded is not None, f"episodic {version} is missing"
        return loaded

    def test_the_body_that_failed_in_production_is_flagged(self) -> None:
        body, manifest = self._episodic("1.0.3")
        problems = check_model_references(body, manifest)
        assert len(problems) == 1
        assert "serialised" in problems[0]

    def test_the_fix_is_clean(self) -> None:
        body, manifest = self._episodic("1.0.4")
        assert check_model_references(body, manifest) == []

    def test_an_inference_prefix_is_flagged_in_the_object_form_too(self) -> None:
        """Fixing the shape without fixing the id still fails — which is exactly what the
        second deploy looked like."""
        body = {
            "nodes": [
                {
                    "instanceId": "n_analyze",
                    "configuration": {
                        "model": {
                            "kind": "providerModel",
                            "providerId": "bedrock",
                            "providerModelId": "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
                        }
                    },
                }
            ]
        }
        problems = check_model_references(body, {})
        assert len(problems) == 1
        assert "cross-region inference prefix" in problems[0]
        assert "'anthropic.claude-sonnet-4-5-20250929-v1:0'" in problems[0]

    def test_a_prefixed_id_inside_a_variable_default_is_flagged(self) -> None:
        body = {"nodes": [{"instanceId": "n", "configuration": {"model": "${m}"}}]}
        manifest = {"spec": {"variables": [{"name": "m", "default": "eu.anthropic.x"}]}}
        problems = check_model_references(body, manifest)
        assert len(problems) == 1
        assert "cross-region inference prefix" in problems[0]

    def test_a_registered_name_is_accepted(self) -> None:
        """102 shipped node configs name a model this way; the service resolves by name."""
        body = {
            "nodes": [
                {
                    "instanceId": "n",
                    "configuration": {"model": "internal/whisper-large-v3-turbo-onnx"},
                }
            ]
        }
        assert check_model_references(body, {}) == []
