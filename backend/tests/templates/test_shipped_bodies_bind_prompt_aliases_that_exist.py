"""Shipped pipeline bodies may bind a shipped prompt only at a reference an import satisfies.

A node binds a prompt as ``{"promptId": <slug>, range | label | version}`` (Prompt Service
v3). When the slug is one of the prompts the catalog itself ships
(``extensions/templates/resources/prompts/*``), the prompt in a fresh tenant is whatever
template import made of it: import publishes the TEMPLATE'S version and moves only the
service's RESERVED, auto-managed label. So a binding is satisfiable only as a major range
the shipped version falls in, that exact version, or the reserved label. Any other label
(``production``, ``prod_eu``…) is author-chosen and never exists until somebody sets it.

Binding one anyway does not fail quietly. ``create_pipeline`` validates prompt bindings
(PIPE_018) and refuses the pipeline with "Alias 'production' not found". For an
auto-hydrated pipeline that refusal rolls back ``PipelineHydrationStack`` on every fresh
deployment, and ``DeprovisionStack`` — which depends on it — is then never created. That is
exactly what ``agent-topic-extraction`` 1.1.0 did: adopting ``analyze-image`` 1.1.0 copied
the node's own default alias (``production``) over the ``latest`` the body had bound since
1.0.1, and nothing caught it before a real deployment did.

The reserved label is read from the Prompts Service's own ``LATEST_LABEL`` rather than
restated here, so the two cannot disagree. It is parsed from source instead of imported:
backend domains share flat top-level module names, and importing another domain's
``domain.validation`` into this suite's process is the collision the per-domain runner
exists to avoid.

Only bindings to SHIPPED prompts are checked. A ``{{ref:…}}`` placeholder is resolved at
import to a prompt the importer chooses, which may well carry a promoted alias.

Only the LATEST version of each pipeline is checked, as in the sibling preset guard: older
bodies are published and immutable, and hydration derives the newest version anyway.

"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions" / "templates" / "resources" / "pipelines"
_PROMPTS = _REPO / "extensions" / "templates" / "resources" / "prompts"
_PROMPT_VALIDATION = _REPO / "backend" / "src" / "prompts" / "domain" / "validation.py"


def _version_key(value: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", str(value))] or [0]


_PROMPT_MODELS = _REPO / "backend" / "src" / "prompts" / "domain" / "models.py"


def _reserved_aliases() -> frozenset[str]:
    """``{LATEST_LABEL}`` from the Prompts Service, read without importing it."""
    for path in (_PROMPT_VALIDATION, _PROMPT_MODELS):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "LATEST_LABEL" for t in node.targets
            ):
                return frozenset({ast.literal_eval(node.value)})
    raise AssertionError(f"LATEST_LABEL not found in {_PROMPT_VALIDATION} or {_PROMPT_MODELS}")


def _shipped_prompt_versions() -> dict[str, str]:
    """``{resource_id: newest shipped version}`` — what a fresh import publishes."""
    out: dict[str, list[str]] = defaultdict(list)
    for manifest in _PROMPTS.glob("*/*/manifest.yaml"):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        resource_id = (data.get("metadata") or {}).get("standalone_resource_id")
        if resource_id:
            out[str(resource_id)].append(manifest.parent.name)
    return {rid: max(vs, key=_version_key) for rid, vs in out.items()}


def _unmaintained_pipelines() -> frozenset[str]:
    path = _REPO / "extensions" / "templates" / "unmaintained.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.is_file() else {}
    return frozenset(
        str(n) for n, kind in (data.get("resources") or {}).items() if kind == "pipeline"
    )


def _range_admits(range_: str, version: str) -> bool:
    m = re.fullmatch(r"\^(\d+)(?:\.(\d+))?(?:\.(\d+))?", range_.strip())
    if not m:
        return False
    floor = tuple(int(x or 0) for x in m.groups())
    v = tuple(_version_key(version)[:3])
    return v[0] == floor[0] and v >= floor


def _binding_is_satisfiable(
    prompt: dict[str, Any], shipped_version: str | None
) -> tuple[bool, str]:
    """Whether import leaves something this binding resolves to, and what it binds."""
    if prompt.get("alias"):
        return False, f"alias {prompt['alias']!r} (v2 shape; v3 binds a range, label or version)"
    if prompt.get("version"):
        return str(prompt["version"]) == shipped_version, f"version {prompt['version']!r}"
    if prompt.get("label"):
        return str(prompt["label"]) in RESERVED, f"label {prompt['label']!r}"
    if prompt.get("range"):
        ok = shipped_version is not None and _range_admits(str(prompt["range"]), shipped_version)
        return ok, f"range {prompt['range']!r}"
    return True, "the current major (no explicit binding)"


def _shipped_prompt_ids() -> frozenset[str]:
    ids: set[str] = set()
    for manifest in _PROMPTS.glob("*/*/manifest.yaml"):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        resource_id = (data.get("metadata") or {}).get("standalone_resource_id")
        if resource_id:
            ids.add(str(resource_id))
    return frozenset(ids)


def _latest_bodies() -> dict[str, Path]:
    by_name: dict[str, list[tuple[list[int], Path]]] = defaultdict(list)
    unmaintained = _unmaintained_pipelines()
    for body in _PIPELINES.glob("*/*/body.json"):
        if body.parent.parent.name in unmaintained:
            continue
        by_name[body.parent.parent.name].append((_version_key(body.parent.name), body))
    return {name: sorted(entries)[-1][1] for name, entries in by_name.items()}


def _prompt_bindings(body: Path) -> list[tuple[str, dict[str, Any]]]:
    data = json.loads(body.read_text(encoding="utf-8"))
    out = []
    for node in data.get("nodes") or []:
        prompt = (node.get("configuration") or {}).get("prompt")
        if isinstance(prompt, dict) and prompt.get("promptId"):
            out.append((str(node.get("instanceId")), prompt))
    return out


RESERVED = _reserved_aliases()
SHIPPED_PROMPTS = _shipped_prompt_ids()
SHIPPED_VERSIONS = _shipped_prompt_versions()

CASES = [
    pytest.param(name, body, instance, prompt, id=f"{name}@{body.parent.name}:{instance}")
    for name, body in sorted(_latest_bodies().items())
    for instance, prompt in _prompt_bindings(body)
    if prompt["promptId"] in SHIPPED_PROMPTS
]


def test_the_reserved_alias_set_was_found():
    # Guards the guard: an empty set would fail every case for the wrong reason, and a
    # renamed constant would otherwise surface as a confusing parse error below.
    assert "latest" in RESERVED


def test_there_is_something_to_check():
    # Also guards the guard: if the catalog layout moved, CASES would be empty and every
    # parametrized test would silently vanish rather than fail.
    assert SHIPPED_PROMPTS, f"no prompt resources found under {_PROMPTS}"
    assert CASES, "no shipped pipeline binds a shipped prompt — has the layout changed?"


@pytest.mark.parametrize(("name", "body", "instance", "prompt"), CASES)
def test_a_shipped_prompt_is_bound_at_a_reference_import_satisfies(name, body, instance, prompt):
    shipped = SHIPPED_VERSIONS.get(str(prompt["promptId"]))
    ok, what = _binding_is_satisfiable(prompt, shipped)
    assert ok, (
        f"{name}@{body.parent.name} node {instance} binds shipped prompt "
        f"{prompt['promptId']!r} at {what}, which template import never satisfies (it "
        f"publishes {shipped} and moves only the {sorted(RESERVED)} label). The pipeline "
        f"will be refused with PIPE_018 on import, and an auto-hydrated one rolls back "
        f"PipelineHydrationStack on every fresh deployment. Bind the shipped major's range."
    )


# ---------------------------------------------------------------------------
# The {{ref:}} case the module header excludes — and when that exclusion is wrong
# ---------------------------------------------------------------------------
#
# The header's reasoning is that a `{{ref:…}}` is resolved at import to a prompt the
# importer chooses, "which may well carry a promoted alias". True in general, and FALSE
# when the reference resolves to a prompt shipped in the SAME package: then the importer
# chooses nothing, the prompt is created by that same import, and its aliases are exactly
# the reserved ones. The aliases are knowable, so the binding is checkable.
#
# This is not hypothetical. `episodic-scene-extraction-pipeline` 1.0.1 bound
# `{{ref:prompt.shot.window.enrichment}}` at `production`, passed this module because the
# promptId was a placeholder rather than a shipped id, imported, and was refused at
# pipeline creation with PROMPTS-003. The prompt the package had just created carried
# `aliases: {"latest": 1}` and nothing else.

_PACKAGES = _REPO / "extensions" / "templates" / "packages"


def _package_ref_targets() -> dict[str, set[str]]:
    """``{pipeline_resource_id: {logical_id of every prompt in its package}}``.

    Built across ALL package versions: a published package version stays importable, so a
    pipeline reachable through any of them is reachable.
    """
    out: dict[str, set[str]] = defaultdict(set)
    for manifest in _PACKAGES.glob("*/*/manifest.yaml"):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        resources = ((data.get("spec") or {}).get("resources")) or []
        prompts = {
            str(r.get("logical_id"))
            for r in resources
            if str(r.get("kind")) == "prompt" and r.get("logical_id")
        }
        if not prompts:
            continue
        for r in resources:
            if str(r.get("kind")) == "pipeline" and r.get("resource_ref"):
                out[str(r["resource_ref"])] |= prompts
    return dict(out)


_REF_RE = re.compile(
    r"^\{\{\s*ref:\s*([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)\s*\}\}$"
)
_SIBLING_PROMPTS = _package_ref_targets()

REF_CASES = [
    pytest.param(name, body, instance, prompt, id=f"{name}@{body.parent.name}:{instance}")
    for name, body in sorted(_latest_bodies().items())
    for instance, prompt in _prompt_bindings(body)
    if (m := _REF_RE.match(str(prompt["promptId"])))
    and m.group(1) in _SIBLING_PROMPTS.get(name, set())
]


def test_there_is_a_sibling_ref_case_to_check():
    """Guards the guard: an empty set here would make the case below vanish silently,
    which is the same failure mode the exclusion it replaces had."""
    assert _SIBLING_PROMPTS, f"no package pairs a pipeline with a prompt under {_PACKAGES}"
    assert REF_CASES, "no shipped pipeline references a prompt from its own package"


def _ref_target_versions() -> dict[str, str]:
    """``{logical_id: newest shipped version of the prompt it names}`` across packages."""
    out: dict[str, str] = {}
    for manifest in _PACKAGES.glob("*/*/manifest.yaml"):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        for r in ((data.get("spec") or {}).get("resources")) or []:
            if str(r.get("kind")) == "prompt" and r.get("logical_id") and r.get("resource_ref"):
                version = SHIPPED_VERSIONS.get(str(r["resource_ref"]))
                if version:
                    out[str(r["logical_id"])] = version
    return out


_REF_VERSIONS = _ref_target_versions()


@pytest.mark.parametrize(("name", "body", "instance", "prompt"), REF_CASES)
def test_a_sibling_prompt_ref_is_bound_at_a_reference_import_satisfies(
    name, body, instance, prompt
):
    """A `{{ref:}}` to a prompt in the SAME package is bound at a range the shipped
    version falls in, or at the reserved label.

    The import creates that prompt itself at the template's version, so it carries only
    the reserved, auto-managed label — author-chosen ones do not exist until somebody
    sets them, and label resolution is a plain lookup with no fallback.
    """
    logical = _REF_RE.match(str(prompt["promptId"])).group(1)
    ok, what = _binding_is_satisfiable(prompt, _REF_VERSIONS.get(logical))
    assert ok, (
        f"{name}@{body.parent.name} node {instance} binds {prompt['promptId']}, a prompt "
        f"shipped in its OWN package, at {what}. The import that creates that prompt "
        f"publishes {_REF_VERSIONS.get(logical)} and moves only {sorted(RESERVED)}, so the "
        f"binding does not resolve and the pipeline is refused at creation. Bind the "
        f"shipped major's range."
    )
