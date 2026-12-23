"""Every shipped metadata writer names a namespace that has a block, and depends on it.

A write to a namespace with no block is refused, so a shipped pipeline or preset that
names one fails at run time, after the work it follows has been paid for. Three facts keep
that from shipping:

* every namespace a shipped writer names has a block: a platform catalog block, a seeded
  segment lane, or a schema resource of the template library;
* a pipeline that writes a namespace a template schema resource ships names that
  resource in its manifest ``dependencies`` (``depends_on`` or ``references``), so
  importing the pipeline on its own plans the schema too;
* a package that ships such a pipeline ships the schema;
* no shipped pipeline names a namespace through ``{{ref:...}}``, as a writer or as a
  reader. A ref resolves to the schema's runtime id (its block id). A namespace is the
  name the block claims, no block claims a block id, and a write under one is refused:
  on a deployed stack every Content Routing write failed that way.

A writer is a ``update-asset-metadata`` or ``update-entity-metadata`` node (its
``namespace`` at asset or entity grain, its ``segmentsNamespace`` at segment grain) or a
preset of those nodes. A ``${variable}`` namespace resolves to the variable's default.
Readers (``load-output``, ``asset-conditions-trigger``, ``metadata-trigger``) are not
writers: only the ref rule covers them.
"""

from __future__ import annotations

import collections
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from templates.domain.import_plan import build_plan
from templates.infra.plan_loader import PLANE_RESOURCE, load_plan_source
from tests.shipped_templates import unmaintained_package_ids
from tests.templates.test_shipped_refs_resolve_standalone import _ShippedCatalog

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_PACKAGES = _REPO_ROOT / "extensions" / "templates" / "packages"
_NODES = _REPO_ROOT / "extensions" / "nodes"
_CATALOG = _REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog"

_WRITER_NODES = ("update-asset-metadata", "update-entity-metadata")
_ORDERING = ("depends_on", "references")

#: The pipelines the review found writing a template namespace with no dependency on it.
#: Named so a regression is read as the specific pipeline that lost its dependency.
_FORMERLY_UNDECLARED = (
    "episodic-scene-extraction-pipeline",
    "script-alignment-pipeline",
    "live-hour-interviews-incremental",
    "news-interview-extraction-pipeline",
    "news-persona-diarization-async-pipeline",
    "news-persona-native-diarization-async-pipeline",
    "news-interview-lower-third-pipeline",
    "news-interview-lower-third-live-pipeline",
    "news-interview-lower-third-routed-pipeline",
)


def _claims() -> dict[str, set[str]]:
    """``{namespace: {schema resource ids that ship a block for it}}``, every version."""
    out: dict[str, set[str]] = collections.defaultdict(set)
    for path in sorted((_RESOURCES / "schemas").glob("*/*/body.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        if body.get("namespace"):
            out[str(body["namespace"])].add(path.parent.parent.name)
    return out


def _catalog_namespaces() -> set[str]:
    """Namespaces the platform seeds a block for, whatever the tenant imports."""
    blocks = json.loads((_CATALOG / "blocks.json").read_text(encoding="utf-8"))
    return {str(b["namespace"]) for b in blocks["blocks"]}


_CLAIMS = _claims()
_CATALOG_NAMESPACES = _catalog_namespaces()


def _writes(nodes: list[dict[str, Any]]) -> set[str]:
    """The raw namespace strings a body's writer nodes name."""
    found: set[str] = set()
    for node in nodes:
        config = node.get("configuration") or {}
        if not isinstance(config, dict):
            continue
        if node.get("nodeType") in _WRITER_NODES and isinstance(config.get("namespace"), str):
            found.add(config["namespace"])
        for key in ("segmentsNamespace", "segments_namespace"):
            if isinstance(config.get(key), str):
                found.add(config[key])
    return {ns for ns in found if ns}


_NAMESPACE_KEYS = ("namespace", "segmentsNamespace", "segments_namespace")


def _ref_namespaces(node: Any) -> set[str]:
    """Every namespace value, anywhere in a body, that is named through ``{{ref:...}}``."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _NAMESPACE_KEYS and isinstance(value, str) and "{{ref:" in value:
                found.add(value)
            else:
                found |= _ref_namespaces(value)
    elif isinstance(node, list):
        for value in node:
            found |= _ref_namespaces(value)
    return found


class _Pipeline:
    def __init__(self, resource_id: str, version: str, directory: Path) -> None:
        self.resource_id = resource_id
        self.version = version
        manifest = yaml.safe_load((directory / "manifest.yaml").read_text(encoding="utf-8")) or {}
        spec = manifest.get("spec") or {}
        body = json.loads((directory / "body.json").read_text(encoding="utf-8"))
        self.dependencies: list[dict[str, Any]] = list(spec.get("dependencies") or [])
        self._defaults = {
            str(v["name"]): v.get("default") for v in spec.get("variables") or [] if "name" in v
        }
        self.raw = _writes(list(body.get("nodes") or []))
        self.ref_namespaces = sorted(_ref_namespaces(body))

    @property
    def label(self) -> str:
        return f"{self.resource_id}@{self.version}"

    def resolved(self) -> set[str]:
        """The namespaces written, a ``${variable}`` resolved to its default."""
        namespaces: set[str] = set()
        for raw in self.raw:
            if match := re.fullmatch(r"\$\{(\w+)\}", raw):
                default = self._defaults.get(match.group(1))
                if default:
                    namespaces.add(str(default))
            elif "{{ref:" not in raw:
                namespaces.add(raw)
        return namespaces

    def named(self, resource_id: str) -> list[dict[str, Any]]:
        return [d for d in self.dependencies if d.get("target") == resource_id]


def _pipelines() -> list[_Pipeline]:
    out = []
    for directory in sorted((_RESOURCES / "pipelines").glob("*/*")):
        if (directory / "manifest.yaml").is_file() and (directory / "body.json").is_file():
            out.append(_Pipeline(directory.parent.name, directory.name, directory))
    return out


_PIPELINES = _pipelines()
_IDS = [p.label for p in _PIPELINES]


def _preset_writes() -> list[tuple[str, str]]:
    """``(preset path, namespace)`` for every writer preset of the metadata nodes."""
    out = []
    for node in _WRITER_NODES:
        for path in sorted((_NODES / node).glob("*/presets/*.json")):
            config = (json.loads(path.read_text(encoding="utf-8")).get("configuration")) or {}
            for key in ("namespace", "segmentsNamespace"):
                if isinstance(config.get(key), str) and config[key]:
                    out.append((str(path.relative_to(_REPO_ROOT)), config[key]))
    return out


_PRESET_WRITES = _preset_writes()


def test_the_inputs_are_populated() -> None:
    assert len(_PIPELINES) > 60, "the pipeline walk found too few pipelines"
    assert len(_CLAIMS) > 50, "the schema walk found too few template namespaces"
    assert "technical.model" in _CATALOG_NAMESPACES
    assert "audio.transcript" in _CATALOG_NAMESPACES
    assert _PRESET_WRITES, "no writer preset was found"


@pytest.mark.parametrize("pipeline", _PIPELINES, ids=_IDS)
def test_every_namespace_a_pipeline_writes_has_a_block(pipeline: _Pipeline) -> None:
    namespaces = pipeline.resolved()
    missing = sorted(ns for ns in namespaces if ns not in _CATALOG_NAMESPACES and ns not in _CLAIMS)
    assert not missing, (
        f"{pipeline.label} writes {missing}, which no platform block and no template schema "
        "resource ships a block for. A write to a namespace with no block is refused."
    )


@pytest.mark.parametrize(("path", "namespace"), _PRESET_WRITES, ids=[p for p, _ in _PRESET_WRITES])
def test_every_namespace_a_preset_writes_has_a_block(path: str, namespace: str) -> None:
    assert namespace in _CATALOG_NAMESPACES or namespace in _CLAIMS, (
        f"{path} writes {namespace!r}, which has no block"
    )


@pytest.mark.parametrize("pipeline", _PIPELINES, ids=_IDS)
def test_a_pipeline_depends_on_every_template_schema_it_writes(pipeline: _Pipeline) -> None:
    namespaces = pipeline.resolved()
    problems = []
    for namespace in sorted(namespaces):
        owners = _CLAIMS.get(namespace)
        if not owners:
            continue
        if not any(
            dep.get("type") in _ORDERING for owner in owners for dep in pipeline.named(owner)
        ):
            problems.append(
                f"writes {namespace!r}, shipped by {sorted(owners)}, with no `depends_on` on it"
            )
    assert not problems, f"{pipeline.label}: " + "; ".join(problems)


@pytest.mark.parametrize("pipeline", _PIPELINES, ids=_IDS)
def test_no_pipeline_names_a_namespace_through_a_ref(pipeline: _Pipeline) -> None:
    assert not pipeline.ref_namespaces, (
        f"{pipeline.label} names a namespace through a ref: {pipeline.ref_namespaces}. A ref "
        "resolves to the schema's block id, and no block claims a block id as a namespace. "
        "Write the namespace the schema's block claims and keep the dependency on the schema."
    )


def test_the_ref_rule_reads_writers_and_readers() -> None:
    body = {
        "nodes": [
            {"configuration": {"namespace": "{{ref:schema.a}}"}},
            {"configuration": {"conditions": [{"namespace": " {{ref:schema.b}} "}]}},
            {"configuration": {"segmentsNamespace": "{{ref:schema.c}}", "namespace": "a.b"}},
            {"configuration": {"prompt": {"promptId": "{{ref:prompt.d}}"}}},
        ]
    }
    assert sorted(_ref_namespaces(body)) == [
        " {{ref:schema.b}} ",
        "{{ref:schema.a}}",
        "{{ref:schema.c}}",
    ]


@pytest.mark.parametrize("resource_id", _FORMERLY_UNDECLARED)
def test_the_pipelines_the_review_found_now_declare_depends_on(resource_id: str) -> None:
    newest = [p for p in _PIPELINES if p.resource_id == resource_id][-1]
    namespaces = newest.resolved()
    owners = sorted(o for ns in namespaces for o in _CLAIMS.get(ns, ()))
    assert owners, f"{resource_id} writes no template namespace; the list is stale"
    # A schema the pipeline already names with `references` stays as it was; the
    # rest, which the review found undeclared, are `depends_on`.
    for owner in owners:
        types = {d.get("type") for d in newest.named(owner)}
        assert "depends_on" in types or "references" in types, f"{resource_id}: {owner}"
    assert any(
        d.get("type") == "depends_on" and d.get("target") in owners for d in newest.dependencies
    ), f"{resource_id} must `depends_on` the schema it writes"


def _written_template_resources(pipeline: _Pipeline) -> set[str]:
    namespaces = pipeline.resolved()
    return {owner for ns in namespaces for owner in _CLAIMS.get(ns, ())}


_WITH_SCHEMAS = [p for p in _PIPELINES if _written_template_resources(p)]


def test_some_pipelines_write_template_namespaces() -> None:
    assert len(_WITH_SCHEMAS) >= 20


#: The newest release of each of those pipelines: the shipped catalog a standalone import
#: reads holds one release per resource, the newest (``_PIPELINES`` runs oldest to newest).
_NEWEST_WITH_SCHEMAS = list({p.resource_id: p for p in _WITH_SCHEMAS}.values())


@pytest.mark.parametrize(
    "pipeline", _NEWEST_WITH_SCHEMAS, ids=[p.label for p in _NEWEST_WITH_SCHEMAS]
)
def test_a_standalone_import_of_a_pipeline_plans_the_schemas_it_writes(
    pipeline: _Pipeline,
) -> None:
    loaded = load_plan_source(
        _ShippedCatalog(),
        plane=PLANE_RESOURCE,
        entry_id=pipeline.resource_id,
        version=pipeline.version,
        tenant_id="t-1",
    )
    plan = build_plan(loaded.source, {})
    level = {r.source_resource_id: r.level for r in plan.resources}
    wanted = _written_template_resources(pipeline)
    # Every schema owner of a namespace it writes is planned, and created before it.
    assert wanted <= set(level), sorted(wanted - set(level))
    assert all(level[w] < level[pipeline.resource_id] for w in wanted)


def _package_pipeline_cases() -> list[tuple[str, list[str], set[str]]]:
    """``(package label, pipelines it ships, resources it ships)`` for the newest releases."""
    newest_pipelines: dict[str, _Pipeline] = {}
    for pipeline in _PIPELINES:
        newest_pipelines[pipeline.resource_id] = pipeline
    cases = []
    for artifact in sorted(_PACKAGES.iterdir()):
        versions = sorted(
            (p for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
            key=lambda p: [int(x) for x in p.name.split(".")],
        )
        if not versions:
            continue
        manifest = yaml.safe_load((versions[-1] / "manifest.yaml").read_text(encoding="utf-8"))
        entries = (manifest.get("spec") or {}).get("resources") or []
        shipped = {str(e.get("resource_ref")) for e in entries}
        pipelines = [r for r in shipped if r in newest_pipelines]
        if pipelines:
            cases.append((f"{artifact.name}/{versions[-1].name}", pipelines, shipped))
    return cases


_PACKAGE_CASES = _package_pipeline_cases()
_UNMAINTAINED = unmaintained_package_ids()


@pytest.mark.parametrize(
    ("label", "pipelines", "shipped"), _PACKAGE_CASES, ids=[c[0] for c in _PACKAGE_CASES]
)
def test_a_package_ships_the_schemas_its_pipelines_write(
    label: str, pipelines: list[str], shipped: set[str]
) -> None:
    if label.split("/")[0] in _UNMAINTAINED:
        pytest.skip("unmaintained package")
    newest = {p.resource_id: p for p in _PIPELINES}
    problems = []
    for resource_id in sorted(pipelines):
        namespaces = newest[resource_id].resolved()
        for namespace in sorted(namespaces):
            owners = _CLAIMS.get(namespace)
            if owners and not owners & shipped:
                problems.append(f"{resource_id} writes {namespace!r}; none of {sorted(owners)}")
    assert not problems, f"[{label}] does not ship: " + "; ".join(problems)
