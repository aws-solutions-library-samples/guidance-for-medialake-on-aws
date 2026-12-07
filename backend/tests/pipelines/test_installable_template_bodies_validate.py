"""Every pipeline an install or upgrade can create passes ``POST /pipelines/validate``.

``test_template_bodies_pass_node_settings`` checks each body as published, with its
``${variable}`` placeholders still in place, and the node-settings check treats a
placeholder as a run-time value. An import never sends that body: it substitutes the
variables first, type-preserving (``"${live_stories}"`` becomes ``true``), and only then
calls ``POST /pipelines`` / ``PUT /pipelines/{id}``. A boolean landing in a text-typed
setting, or a pipeline-settings key the state parser no longer knows, is invisible to the
unrendered check and refused by the real save. The 2026-12 merge of main into the
live-source line shipped exactly that: the live-source re-cuts passed the body test and
failed every upgrade on a dev deployment (PIPE_035, PIPE_037, PIPE_049).

So this renders each installable body the way the import does (``templates``
``domain.substitution``, with each declared variable's default, or a value of the
declared type when it has none) and runs the route's checks on the result: the request
shape, ``validate_pipeline_configuration`` (graph, connections, ``settings.state``),
node settings, port firing and step settings. The checks that need AWS (prompt
bindings, composition, governed namespaces) are left to the route.

Installable means what a fresh install or an upgrade resolves: the newest release of
every pipeline template, and every pipeline the newest release of every package resolves
to. Older releases are immutable and an install never picks them by default.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from domain.derived_params import apply_derived
from domain.models import EdgeConfig, NodeConfig
from domain.node_settings import validate_node_settings
from domain.port_firing import validate_port_firing
from domain.step_settings import validate_step_settings
from domain.validation import validate_pipeline_configuration
from infra.catalog_client import CatalogNodeDefinition

_REPO = Path(__file__).resolve().parents[3]
_TEMPLATES = _REPO / "extensions" / "templates"
_PIPELINES = _TEMPLATES / "resources" / "pipelines"
_PACKAGES = _TEMPLATES / "packages"
_NODES = _REPO / "extensions" / "nodes"
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def _load_templates_module(name: str) -> types.ModuleType:
    """A ``templates`` domain module, loaded beside this process's ``pipelines`` domain.

    Both domains are flat ``domain.*`` packages (each Lambda unpacks at ``/var/task``),
    so one process cannot import both. The two pure modules used here depend only on
    ``domain.errors``; that one import is satisfied by a throwaway module for the
    duration of the load, and the real ``domain`` package is restored afterwards.
    """
    path = _REPO / "backend" / "src" / "templates" / "domain" / f"{name}.py"
    stub = types.ModuleType("domain.errors")

    class _TemplateError(Exception):
        pass

    for attr in ("UnresolvedVariableError", "InvalidManifestError", "UnresolvableRangeError"):
        setattr(stub, attr, type(attr, (_TemplateError,), {}))
    saved = sys.modules.get("domain.errors")
    sys.modules["domain.errors"] = stub
    try:
        spec = importlib.util.spec_from_file_location(f"_templates_{name}", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        # dataclasses resolve their own module through sys.modules.
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        if saved is not None:
            sys.modules["domain.errors"] = saved
        else:
            del sys.modules["domain.errors"]
    return module


_substitution = _load_templates_module("substitution")
_semver = _load_templates_module("semver")


def _versions(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return [d.name for d in directory.iterdir() if d.is_dir() and _VERSION.match(d.name)]


def _newest(directory: Path) -> str:
    return _semver.resolve_range(">=0.0.0", _versions(directory))


def _targets() -> dict[str, str]:
    """``template id -> version`` for every installable pipeline body."""
    targets: dict[tuple[str, str], None] = {}
    for template in sorted(p for p in _PIPELINES.iterdir() if p.is_dir()):
        if _versions(template):
            targets[(template.name, _newest(template))] = None
    for package in sorted(p for p in _PACKAGES.iterdir() if p.is_dir()):
        if not _versions(package):
            continue
        manifest = yaml.safe_load((package / _newest(package) / "manifest.yaml").read_text())
        for resource in manifest["spec"]["resources"]:
            if resource["kind"] != "pipeline":
                continue
            directory = _PIPELINES / resource["resource_ref"]
            version = _semver.resolve_range(str(resource["version_range"]), _versions(directory))
            targets[(resource["resource_ref"], version)] = None
    return dict.fromkeys(f"{t}@{v}" for t, v in targets)


_SAMPLE = {"boolean": True, "number": 1, "integer": 1, "string": "sample", "text": "sample"}


def _variables(manifest: dict) -> dict[str, Any]:
    """Each declared variable's default, or a value of its declared type."""
    values: dict[str, Any] = {}
    for declared in manifest["spec"].get("variables") or []:
        if "default" in declared:
            values[declared["name"]] = declared["default"]
        else:
            values[declared["name"]] = _SAMPLE.get(str(declared.get("type")), "sample")
    return values


def _definition(node_type: str, version: str) -> dict | None:
    """The catalog definition of one node version, as ``GET /nodes/...`` serves it."""
    path = _NODES / node_type / version / "node-manifest.json"
    if not path.is_file():
        return None
    src = str(_REPO / "backend" / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from nodes.domain.models import NodeVersionDefinition  # noqa: PLC0415

    raw = json.loads(path.read_text())
    definition = NodeVersionDefinition.model_validate(raw)
    data = definition.model_dump(mode="json", exclude_none=True)
    data["config_schema"] = definition.config_schema
    data["parameters"] = [
        p.model_dump(mode="json", exclude_none=True) for p in definition.parameters
    ]
    data["connections"] = raw.get("connections") or {}
    return CatalogNodeDefinition(data)


def _nodes(configuration: dict) -> list[NodeConfig]:
    nodes = []
    for raw in configuration.get("nodes") or []:
        retry = raw.get("retryPolicy")
        nodes.append(
            NodeConfig.model_validate(
                {
                    "instance_id": raw["instanceId"],
                    "node_type": raw["nodeType"],
                    "alias": raw.get("alias") or raw["instanceId"],
                    "category": raw.get("category") or "utility",
                    "execution_pattern": raw.get("executionPattern") or "lambda",
                    "configuration": raw.get("configuration") or {},
                    "retry_policy": retry,
                    "label": raw.get("label"),
                    "compute": raw.get("compute"),
                    "version": raw.get("version"),
                    "event_params": raw.get("eventParams"),
                }
            )
        )
    return nodes


def _edges(configuration: dict) -> list[EdgeConfig]:
    return [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e.get("sourceHandle") or "",
            target=e["target"],
            target_handle=e.get("targetHandle") or "",
            data_type=e.get("dataType") or "any",
            is_primary=bool(e.get("isPrimary")),
        )
        for e in configuration.get("edges") or []
    ]


def problems(template_id: str, version: str) -> list[str]:
    """Every error ``POST /pipelines/validate`` would return for the rendered body."""
    directory = _PIPELINES / template_id / version
    manifest = yaml.safe_load((directory / "manifest.yaml").read_text())
    body = json.loads((directory / "body.json").read_text())
    rendered = _substitution.substitute(body, _variables(manifest))
    configuration = rendered.get("configuration", rendered)
    settings = configuration.get("settings") or {}
    nodes = _nodes(configuration)
    edges = _edges(configuration)
    definitions = {}
    for node in nodes:
        definition = node.version and _definition(node.node_type, node.version)
        if definition:
            definitions[node.node_type] = definition
    apply_derived(nodes, definitions)
    validation = validate_pipeline_configuration(
        nodes,
        edges,
        re.sub(r"[^A-Za-z0-9-]+", "-", manifest["metadata"]["name"]).strip("-")[:64],
        node_definitions=definitions,
        known_node_types=set(definitions),
        state_settings=settings.get("state"),
        parallel_branches=bool(settings.get("parallelBranches")),
    )
    errors = [
        *validation.errors,
        *validate_node_settings(nodes, definitions),
        *validate_port_firing(nodes, edges, definitions),
        *validate_step_settings(nodes, definitions),
    ]
    return [f"{e.code} {e.message}" for e in errors]


_TARGETS = list(_targets())


def test_there_are_installable_bodies() -> None:
    assert len(_TARGETS) >= 75


@pytest.mark.parametrize("target", _TARGETS)
def test_the_rendered_body_passes_validate(target: str) -> None:
    template_id, version = target.split("@")
    found = problems(template_id, version)
    assert not found, "\n".join(found)
