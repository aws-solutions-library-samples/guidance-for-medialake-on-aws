"""Shipped pipeline bodies may bind a shipped prompt only at an alias an import creates.

A node binds a prompt as ``{"promptId": <slug>, "alias": <name>}``. When the slug is one of
the prompts the catalog itself ships (``extensions/templates/resources/prompts/*``), the
prompt in a fresh tenant is whatever template import made of it — and import publishes
version 1 and moves only the service's RESERVED, auto-managed aliases. Any other alias
(``production``, ``prod_eu``…) is author-chosen and never exists until somebody sets it.

Binding one anyway does not fail quietly. ``create_pipeline`` validates prompt bindings
(PIPE_018) and refuses the pipeline with "Alias 'production' not found". For an
auto-hydrated pipeline that refusal rolls back ``PipelineHydrationStack`` on every fresh
deployment, and ``DeprovisionStack`` — which depends on it — is then never created. That is
exactly what ``agent-topic-extraction`` 1.1.0 did: adopting ``analyze-image`` 1.1.0 copied
the node's own default alias (``production``) over the ``latest`` the body had bound since
1.0.1, and nothing caught it before a real deployment did.

The allowed set is read from the Prompts Service's own ``_RESERVED_ALIASES`` rather than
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


def _reserved_aliases() -> frozenset[str]:
    """``_RESERVED_ALIASES`` from the Prompts Service, read without importing it."""
    tree = ast.parse(_PROMPT_VALIDATION.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_RESERVED_ALIASES" for t in node.targets
        ):
            return frozenset(ast.literal_eval(node.value))
    raise AssertionError(f"_RESERVED_ALIASES not found in {_PROMPT_VALIDATION}")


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
    for body in _PIPELINES.glob("*/*/body.json"):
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
def test_a_shipped_prompt_is_bound_at_an_alias_import_creates(name, body, instance, prompt):
    alias = prompt.get("alias") or "latest"
    assert alias in RESERVED, (
        f"{name}@{body.parent.name} node {instance} binds shipped prompt "
        f"{prompt['promptId']!r} at alias {alias!r}, which template import never creates "
        f"(it moves only {sorted(RESERVED)}). The pipeline will be refused with PIPE_018 on "
        f"import, and an auto-hydrated one rolls back PipelineHydrationStack on every fresh "
        f"deployment. Bind {sorted(RESERVED)[0]!r}, or ship the alias with the prompt."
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


@pytest.mark.parametrize(("name", "body", "instance", "prompt"), REF_CASES)
def test_a_sibling_prompt_ref_is_bound_at_an_alias_import_creates(name, body, instance, prompt):
    """A `{{ref:}}` to a prompt in the SAME package is bound at a reserved alias.

    The import creates that prompt itself, so it carries only the reserved, auto-managed
    aliases — author-chosen ones do not exist until somebody promotes them, and alias
    resolution is a plain ``meta.aliases.get(alias)`` with no fallback.
    """
    alias = prompt.get("alias") or "latest"
    assert alias in RESERVED, (
        f"{name}@{body.parent.name} node {instance} binds {prompt['promptId']}, a prompt "
        f"shipped in its OWN package, at alias {alias!r}. The import that creates that "
        f"prompt moves only {sorted(RESERVED)}, so the alias does not exist and the "
        f"pipeline is refused at creation with PROMPTS-003. Bind "
        f"{sorted(RESERVED)[0]!r}, or promote the alias as part of the package."
    )
