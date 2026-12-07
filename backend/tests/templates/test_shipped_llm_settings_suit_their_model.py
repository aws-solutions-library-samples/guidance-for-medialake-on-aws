"""A shipped pipeline must not send settings its model rejects or cannot finish with.

Found the hard way: news-interview-lower-third-pipeline with its model swapped from
Claude Sonnet 4.6 to Sonnet 5.5 failed every run at ``wait_analysis`` with "Model did not
produce a schema-conformant object (finishReason: length)". Sonnet 5.5 thinks by default and
its thinking shares the output budget; the partition sent ``temperature: 0`` and no
reasoning effort, so nothing bounded the thinking and the JSON answer was cut off. Every gate was green: nothing looked at what a
template's LLM settings mean for the model it names.

This reads the NEWEST version of every maintained pipeline, resolves each node's model
through the manifest's variable defaults (the value an unattended import installs), and
for a model in :data:`THINKS_BY_DEFAULT` requires:

* no ``temperature`` (a reasoning model refuses a sampling temperature);
* on a node in :data:`_REASONING_NODES` (``analyze-text``, ``classify-entities-web``), at
  least the version that can send ``reasoningEffort``, with it set to low, medium or high
  (the only lever that bounds the thinking);
* ``maxTokens`` no larger than the model's output limit.

A model joins the table when it is shown to think by default; the table is the place to
record that, so the next swap is checked rather than discovered in an account.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions/templates/resources/pipelines"
_UNMAINTAINED = _REPO / "extensions/templates/unmaintained.yaml"

#: provider model id -> maximum output tokens. Models that think by default and refuse
#: sampling settings while thinking.
THINKS_BY_DEFAULT: dict[str, int] = {
    "anthropic.claude-sonnet-5-5": 128_000,
    "anthropic.claude-haiku-5-5": 128_000,
}

#: node type -> the first version that can send ``input.reasoning.effort``.
_REASONING_NODES: dict[str, tuple[int, ...]] = {
    "analyze-text": (1, 0, 0),
    "classify-entities-web": (1, 0, 0),
}
_EFFORTS = {"low", "medium", "high"}
_WHOLE_VARIABLE = re.compile(r"^\$\{([a-zA-Z0-9_]+)\}$")


def _semver(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _substitute(value: Any, defaults: dict[str, Any]) -> Any:
    """Apply variable defaults the way hydration does, keeping a whole value's type."""
    if isinstance(value, str):
        whole = _WHOLE_VARIABLE.match(value)
        if whole and whole.group(1) in defaults:
            return defaults[whole.group(1)]
        for name, default in defaults.items():
            value = value.replace(f"${{{name}}}", str(default))
        return value
    if isinstance(value, list):
        return [_substitute(item, defaults) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, defaults) for key, item in value.items()}
    return value


def _resolved_body(version_dir: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((version_dir / "manifest.yaml").read_text())
    defaults = {
        decl["name"]: decl["default"]
        for decl in manifest["spec"].get("variables", [])
        if decl.get("substitute_into", "body") == "body" and "default" in decl
    }
    return _substitute(json.loads((version_dir / "body.json").read_text()), defaults)


def _model_id(config: dict[str, Any]) -> str | None:
    model = config.get("model")
    if isinstance(model, dict):
        return model.get("providerModelId")
    return model if isinstance(model, str) else None


def unsuitable_settings(body: dict[str, Any]) -> list[str]:
    """Every LLM setting in ``body`` that its (resolved) model rejects or cannot finish with."""
    findings: list[str] = []
    for node in body["nodes"]:
        config = node.get("configuration") or {}
        model_id = _model_id(config)
        if model_id not in THINKS_BY_DEFAULT:
            continue
        where = f"{node['instanceId']} ({node['nodeType']} {node['version']}, {model_id})"
        if config.get("temperature") not in (None, ""):
            findings.append(f"{where}: sends temperature {config['temperature']!r}")
        node_type = node["nodeType"]
        floor = _REASONING_NODES.get(node_type)
        if floor is not None:
            if _semver(node["version"]) < floor:
                findings.append(
                    f"{where}: {node_type} before {'.'.join(map(str, floor))} "
                    "cannot bound the thinking"
                )
            elif config.get("reasoningEffort") not in _EFFORTS:
                findings.append(
                    f"{where}: reasoningEffort {config.get('reasoningEffort')!r} leaves the "
                    "thinking unbounded"
                )
        max_tokens = config.get("maxTokens")
        if isinstance(max_tokens, (int, float)) and max_tokens > THINKS_BY_DEFAULT[model_id]:
            findings.append(
                f"{where}: maxTokens {max_tokens} exceeds the model's "
                f"{THINKS_BY_DEFAULT[model_id]} output limit"
            )
    return findings


def _unmaintained_resources() -> set[str]:
    data = yaml.safe_load(_UNMAINTAINED.read_text()) or {}
    return set((data.get("resources") or {}).keys())


def _newest_maintained() -> list[Path]:
    skip = _unmaintained_resources()
    out = []
    for artifact in sorted(_PIPELINES.iterdir()):
        if not artifact.is_dir() or artifact.name in skip:
            continue
        versions = [p for p in artifact.iterdir() if (p / "manifest.yaml").is_file()]
        if versions:
            out.append(max(versions, key=lambda p: _semver(p.name)))
    return out


_NEWEST = _newest_maintained()


def test_there_are_pipelines_to_check() -> None:
    assert len(_NEWEST) > 10, "the walk over extensions/templates found almost nothing"


@pytest.mark.parametrize("version_dir", _NEWEST, ids=[f"{p.parent.name}@{p.name}" for p in _NEWEST])
def test_no_shipped_pipeline_sends_settings_its_model_rejects(version_dir: Path) -> None:
    findings = unsuitable_settings(_resolved_body(version_dir))
    assert not findings, "\n  ".join([version_dir.parent.name, *findings])


class TestTheCheckDiscriminates:
    def test_the_failing_shape_on_sonnet_5_5_is_flagged(self) -> None:
        """The shape that failed in an account: the partition nodes sending
        ``temperature: 0`` and no reasoning effort to Sonnet 5.5, built from the shipped
        body."""
        body = _resolved_body(_PIPELINES / "news-interview-lower-third-pipeline/1.0.0")
        for node in body["nodes"]:
            if node["instanceId"] in ("n_analyze_text", "n_analyze_collect"):
                node["configuration"]["temperature"] = 0
                node["configuration"].pop("reasoningEffort", None)
        findings = unsuitable_settings(body)
        for instance in ("n_analyze_text", "n_analyze_collect"):
            mine = [f for f in findings if f.startswith(instance)]
            assert any("temperature" in f for f in mine), findings
            assert any("leaves the thinking unbounded" in f for f in mine), findings

    @pytest.mark.parametrize(
        "resource_version",
        ["news-interview-lower-third-pipeline/1.0.0", "content-routing-pipeline/1.0.0"],
    )
    def test_the_bodies_that_run_on_sonnet_5_5_pass(self, resource_version: str) -> None:
        body = _resolved_body(_PIPELINES / resource_version)
        assert any(
            _model_id(n.get("configuration") or {}) in THINKS_BY_DEFAULT for n in body["nodes"]
        ), f"{resource_version} no longer runs on a model in the table; pick another fixture"
        assert unsuitable_settings(body) == []

    def test_an_unset_effort_and_an_oversized_budget_are_flagged(self) -> None:
        body = _resolved_body(_PIPELINES / "news-interview-lower-third-pipeline/1.0.0")
        node = next(n for n in body["nodes"] if n["instanceId"] == "n_analyze_text")
        node["configuration"]["reasoningEffort"] = "none"
        node["configuration"]["maxTokens"] = 200_000
        findings = unsuitable_settings(body)
        assert any("reasoningEffort 'none'" in f for f in findings), findings
        assert any("exceeds the model's 128000" in f for f in findings), findings

    def test_the_agentcore_body_passes_on_haiku_5_5(self) -> None:
        body = _resolved_body(_PIPELINES / "news-interview-lower-third-routed-pipeline/1.0.0")
        node = next(n for n in body["nodes"] if n["instanceId"] == "n_classify_web")
        assert _model_id(node["configuration"]) == "anthropic.claude-haiku-5-5"
        assert unsuitable_settings(body) == []

    def test_the_agentcore_body_without_an_effort_is_flagged(self) -> None:
        body = _resolved_body(_PIPELINES / "news-interview-lower-third-routed-pipeline/1.0.0")
        node = next(n for n in body["nodes"] if n["instanceId"] == "n_classify_web")
        node["configuration"]["reasoningEffort"] = "none"
        findings = unsuitable_settings(body)
        mine = [f for f in findings if f.startswith("n_classify_web")]
        assert any("reasoningEffort 'none'" in f for f in mine), findings
