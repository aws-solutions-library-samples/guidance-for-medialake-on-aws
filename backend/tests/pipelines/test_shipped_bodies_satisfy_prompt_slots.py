"""Every shipped body supplies the variables its shipped prompt requires — PIPE_020, offline.

This module exists because four import failures on one pipeline were each found by a real
import. The repository's static gates — all seventeen extlint gates, the node suites, the
shipped-body compile and reachability suites — validate the body's GRAPH and its
derivations. None of them models what ``create_pipeline`` does, which is where a prompt
binding is actually judged:

* 1.0.0 wrote ``{{ref:shot-window-enrichment-prompt}}``, hyphens, which
  ``RESOURCE_REF_PATTERN`` does not match — so it was not a reference and the literal
  would have landed as the promptId;
* 1.0.1 named the logical id correctly and declared no import ordering (TEMPLATE-004);
* 1.0.2 bound alias ``production``, which a template import never creates (PROMPTS-003);
* 1.0.3 supplied no slot names at all (PIPE_020, three of them).

The first three are covered by ``test_shipped_refs_are_ordered`` and
``test_shipped_bodies_bind_prompt_aliases_that_exist``. This one covers the fourth, and it
runs the Pipelines service's OWN validator — ``collect_prompt_bindings`` plus
``validate_prompt_bindings`` — rather than a restatement of it, against the real slot
contract read out of each shipped prompt's body. The only thing faked is the resolver,
which in production asks the Prompt Service; here it answers from the shipped prompt.

Two things make this checkable at all, and both are worth stating because they are what a
reader will doubt:

* the validator reads only the KEYS of a node's ``variables`` config and the node's
  manifest ``supplied_variables``, so no runtime value is needed;
* a ``{{ref:}}`` promptId resolves, for a prompt shipped in the same package, to a prompt
  whose slot contract is in this repository — so it is knowable without a tenant.

Only the LATEST version of each pipeline is checked: older bodies are published and
immutable, and hydration derives the newest anyway.
"""

from __future__ import annotations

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
_PACKAGES = _REPO / "extensions" / "templates" / "packages"
_NODES = _REPO / "extensions" / "nodes"

_REF_RE = re.compile(
    r"^\{\{\s*ref:\s*([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)\s*\}\}$"
)


def _version_key(value: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", str(value))] or [0]


def _newest(root: Path) -> Path | None:
    versions = sorted(
        (p for p in root.iterdir() if p.is_dir() and p.name[:1].isdigit()),
        key=lambda p: _version_key(p.name),
    )
    return versions[-1] if versions else None


def _prompt_slot_contracts() -> dict[str, tuple[list[str], list[str]]]:
    """``{prompt_resource_id: (declared_variable_names, required_without_default)}``.

    Read from the newest shipped version of each prompt (Prompt Service v3 shape: one
    ``draft.variables`` list), which is what a fresh import installs and what the node's
    major range resolves to. A dotted name (``shots.frames``) declares a list item's
    shape and is not a variable the node maps.
    """
    out: dict[str, tuple[list[str], list[str]]] = {}
    for artifact in sorted(p for p in _PROMPTS.iterdir() if p.is_dir()):
        newest = _newest(artifact)
        if newest is None:
            continue
        manifest = newest / "manifest.yaml"
        if not manifest.is_file():
            continue
        parsed = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        meta = parsed.get("metadata") or {}
        resource_id = str(meta.get("standalone_resource_id") or artifact.name)
        body_rel = ((parsed.get("spec") or {}).get("body") or {}).get("path")
        if not body_rel or not (newest / body_rel).is_file():
            continue
        body = yaml.safe_load((newest / body_rel).read_text(encoding="utf-8")) or {}
        variables = ((body.get("draft") or {}).get("variables")) or body.get("variables") or []
        top_level = [v for v in variables if v.get("name") and "." not in str(v["name"])]
        declared = [str(v["name"]) for v in top_level]
        required = [
            str(v["name"])
            for v in top_level
            if v.get("required", True) and v.get("default") is None
        ]
        out[resource_id] = (declared, required)
    return out


def _logical_to_prompt() -> dict[str, str]:
    """``{package logical_id: prompt resource id}`` across every package version."""
    out: dict[str, str] = {}
    if not _PACKAGES.is_dir():
        return out
    for manifest in _PACKAGES.glob("*/*/manifest.yaml"):
        spec = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("spec") or {}
        for r in spec.get("resources") or []:
            if str(r.get("kind")) == "prompt" and r.get("logical_id") and r.get("resource_ref"):
                out[str(r["logical_id"])] = str(r["resource_ref"])
    return out


def _node_definition(node_type: str, version: str) -> dict[str, Any]:
    """The node version as the catalog would serve it to the binding check: its
    ``supplied_variables`` and its config-schema property names."""
    manifest = _NODES / node_type / version / "node-manifest.json"
    if not manifest.is_file():
        return {}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return {
        "supplied_variables": data.get("supplied_variables") or [],
        "config_schema": {
            "properties": {
                str(p.get("name")): {} for p in (data.get("parameters") or []) if p.get("name")
            }
        },
    }


def _unmaintained_pipelines() -> frozenset[str]:
    """Pipelines ``extensions/templates/unmaintained.yaml`` lists: never published, never
    given a new release, so their frozen bodies are not held to the current contract."""
    path = _REPO / "extensions" / "templates" / "unmaintained.yaml"
    if not path.is_file():
        return frozenset()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return frozenset(
        str(name) for name, kind in (data.get("resources") or {}).items() if kind == "pipeline"
    )


def _latest_bodies() -> dict[str, Path]:
    by_name: dict[str, list[tuple[list[int], Path]]] = defaultdict(list)
    unmaintained = _unmaintained_pipelines()
    for body in _PIPELINES.glob("*/*/body.json"):
        if body.parent.parent.name in unmaintained:
            continue
        by_name[body.parent.parent.name].append((_version_key(body.parent.name), body))
    return {name: sorted(entries)[-1][1] for name, entries in by_name.items()}


_CONTRACTS = _prompt_slot_contracts()
_LOGICAL = _logical_to_prompt()


def _cases() -> list[Any]:
    out = []
    for name, body_path in sorted(_latest_bodies().items()):
        body = json.loads(body_path.read_text(encoding="utf-8"))
        for node in body.get("nodes") or []:
            prompt = (node.get("configuration") or {}).get("prompt")
            if not isinstance(prompt, dict) or not prompt.get("promptId"):
                continue
            ref = str(prompt["promptId"])
            m = _REF_RE.match(ref)
            resource_id = _LOGICAL.get(m.group(1)) if m else ref
            if resource_id not in _CONTRACTS:
                continue  # a tenant-authored prompt: its slots are not in this repo
            out.append(
                pytest.param(
                    name,
                    body_path,
                    body,
                    resource_id,
                    f"{name}@{body_path.parent.name}:{node.get('instanceId')}",
                    id=f"{name}@{body_path.parent.name}:{node.get('instanceId')}",
                )
            )
    return out


CASES = _cases()

#: Shipped bodies this guard reports, which are PUBLISHED and therefore immutable: a fix
#: is a new version, and that is the owning workstream's call rather than this module's.
#: Both carry `slots: {}` — an EMPTY map, which `collect_prompt_bindings` reads as
#: supplying nothing — while their prompt requires `transcript` with no default. So
#: `create_pipeline` refuses them, exactly as it refused
#: `episodic-scene-extraction-pipeline` 1.0.2.
#:
#: Found by this guard rather than by a deployment, which is the whole point of it.
#:
#: CEILING: may shrink, never grow. Each entry is held to still existing and still failing
#: by the two tests below, so it cannot rot into a pass.
#: SHRUNK ON MERGING main, 2 entries to 1, and the movement is worth reading.
#:
#: `news-persona-diarization-pipeline` 1.0.3 is gone from the list because main carried
#: that lineage to 1.0.5 and the newest body now supplies the slot — the defect is
#: genuinely fixed, not merely superseded.
#:
#: `news-persona-native-diarization-pipeline` 1.2.0 supplies its required transcript
#: slot, so the superseded 1.1.6 exemption is removed rather than followed forward.
PUBLISHED_AND_REFUSED: dict[str, str] = {}


def test_there_are_bindings_to_check() -> None:
    """Guards the module: an empty case list would make every check below vanish, which is
    the failure mode that let four broken versions ship."""
    assert _CONTRACTS, f"no prompt slot contracts found under {_PROMPTS}"
    assert CASES, "no shipped body binds a shipped prompt — has the layout changed?"


@pytest.mark.parametrize(("name", "body_path", "body", "prompt_id", "case_id"), CASES)
def test_a_shipped_body_supplies_every_required_variable(
    name: str, body_path: Path, body: dict[str, Any], prompt_id: str, case_id: str
) -> None:
    """Run the Pipelines service's own binding validator over the body.

    The resolver is the only fake: in production it asks the Prompt Service, here it
    answers from the shipped prompt's declared slots.
    """
    from domain.models import NodeConfig  # noqa: PLC0415
    from domain.prompt_bindings import (  # noqa: PLC0415
        BindingVerdict,
        collect_prompt_bindings,
        validate_prompt_bindings,
    )

    if case_id in PUBLISHED_AND_REFUSED:
        pytest.skip(PUBLISHED_AND_REFUSED[case_id])
    declared, required = _CONTRACTS[prompt_id]
    nodes = [
        NodeConfig(
            id=n["instanceId"],
            instance_id=n["instanceId"],
            node_id=n["nodeType"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n["executionPattern"],
            configuration=n.get("configuration") or {},
            version=n["version"],
        )
        for n in body.get("nodes") or []
    ]
    definitions = {
        n["nodeType"]: _node_definition(n["nodeType"], n["version"])
        for n in body.get("nodes") or []
    }
    bindings = collect_prompt_bindings(nodes, definitions)

    def resolve(binding: Any) -> Any:
        ref = binding.prompt_ref
        m = _REF_RE.match(str(ref))
        resolved = _LOGICAL.get(m.group(1)) if m else str(ref)
        if resolved not in _CONTRACTS:
            # Not this module's business — a tenant prompt. Report found with no findings.
            return BindingVerdict(found=True, declared_variables=())
        d, req = _CONTRACTS[resolved]
        return BindingVerdict(
            found=True,
            unknown_variables=tuple(sorted(set(binding.variable_names) - set(d))),
            missing_required_variables=tuple(sorted(set(req) - set(binding.variable_names))),
            declared_variables=tuple(d),
        )

    result = validate_prompt_bindings(bindings, resolve)
    assert not result.errors, (
        f"{name}@{body_path.parent.name} would be refused by create_pipeline:\n"
        + "\n".join(f"  {e.code} {e.message}" for e in result.errors)
        + f"\n\nThe node must map the variable (its `variables` config keys) or supply it "
        f"itself (its manifest's `supplied_variables`), or the prompt must give it a "
        f"default. Prompt {prompt_id!r} declares {declared} and requires {required} without a default."
    )


def test_an_exempt_case_still_exists() -> None:
    """An exemption naming a case that is gone is dead weight, not coverage.

    Looped, not parametrized: PUBLISHED_AND_REFUSED is legitimately empty, and an empty
    parameter set made pytest skip the test.
    """
    for case_id in sorted(PUBLISHED_AND_REFUSED):
        assert any(c.values[4] == case_id for c in CASES), (
            f"{case_id} is exempted but no such binding is collected — the pipeline was "
            "superseded or renamed, so the exemption should go."
        )


def test_an_exempt_case_is_still_refused() -> None:
    """When an exempt body starts passing, this fails and forces its removal.

    Without it the ceiling only grows: a body fixed by a later version would sit here
    claiming a defect that no longer exists.
    """
    for case_id in sorted(PUBLISHED_AND_REFUSED):
        _assert_exempt_case_is_refused(case_id)


def _assert_exempt_case_is_refused(case_id: str) -> None:
    from domain.models import NodeConfig  # noqa: PLC0415
    from domain.prompt_bindings import (  # noqa: PLC0415
        BindingVerdict,
        collect_prompt_bindings,
        validate_prompt_bindings,
    )

    case = next(c for c in CASES if c.values[4] == case_id)
    _name, _path, body, _prompt_id, _cid = case.values
    nodes = [
        NodeConfig(
            id=n["instanceId"],
            instance_id=n["instanceId"],
            node_id=n["nodeType"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n["executionPattern"],
            configuration=n.get("configuration") or {},
            version=n["version"],
        )
        for n in body.get("nodes") or []
    ]
    definitions = {
        n["nodeType"]: _node_definition(n["nodeType"], n["version"])
        for n in body.get("nodes") or []
    }

    def resolve(binding: Any) -> Any:
        m = _REF_RE.match(str(binding.prompt_ref))
        resolved = _LOGICAL.get(m.group(1)) if m else str(binding.prompt_ref)
        if resolved not in _CONTRACTS:
            return BindingVerdict(found=True, declared_variables=())
        d, req = _CONTRACTS[resolved]
        return BindingVerdict(
            found=True,
            unknown_variables=tuple(sorted(set(binding.variable_names) - set(d))),
            missing_required_variables=tuple(sorted(set(req) - set(binding.variable_names))),
            declared_variables=tuple(d),
        )

    errors = validate_prompt_bindings(collect_prompt_bindings(nodes, definitions), resolve).errors
    assert errors, (
        f"{case_id} now satisfies its prompt's slots — remove it from "
        "PUBLISHED_AND_REFUSED so it is checked like everything else."
    )
