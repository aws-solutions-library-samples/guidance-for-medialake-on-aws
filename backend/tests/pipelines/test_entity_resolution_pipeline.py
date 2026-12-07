"""The Resolve Entities Step by Step template: it deploys, and its steps resolve entities..

Two halves:

* The canonical body (``extensions/templates``) goes through the code the deploy worker
  runs: ``validate_graph``, ``validate_connections`` against the shipped node manifests,
  Map Items configuration and processor eligibility, and ``SfnDefinitionGenerator``.
* The body's own node configurations then run, in the body's order, through the real node
  handlers against a fake Entity Service: Map Items is played by chunking and
  concatenating ``results`` the way its ``concat`` reduce does. That is what proves the
  JSONata between the steps and the field names agree with what each node emits.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from domain.map_config import parse_map_items_config, validate_processor_eligibility
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from domain.validation import validate_connections, validate_graph
from infra.catalog_client import CatalogNodeDefinition
from infra.sfn_generator import SfnDefinitionGenerator

_REPO = Path(__file__).resolve().parents[3]
_ROOT = _REPO / "extensions/templates/resources/pipelines/entity-resolution-pipeline/1.0.0"
_NODES = _REPO / "extensions/nodes"

# The node handlers import the node middleware layer, as test_node_handlers does.
_LAYER = _REPO / "layers" / "node-middleware-python" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))


def _substitute(value: Any, values: dict[str, Any]) -> Any:
    """Apply variables the way hydration does, keeping a whole-value reference's type."""
    if isinstance(value, str):
        if value.startswith("${") and value.endswith("}") and value.count("${") == 1:
            name = value[2:-1]
            if name in values:
                return values[name]
        for name, default in values.items():
            value = value.replace(f"${{{name}}}", str(default))
        return value
    if isinstance(value, list):
        return [_substitute(v, values) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, values) for k, v in value.items()}
    return value


def _body(**overrides: Any) -> dict[str, Any]:
    manifest = yaml.safe_load((_ROOT / "manifest.yaml").read_text())
    values = {
        d["name"]: d.get("default")
        for d in manifest["spec"]["variables"]
        if d.get("substitute_into", "body") == "body"
    }
    values.update(overrides)
    return _substitute(json.loads((_ROOT / "body.json").read_text()), values)


def _manifest(node_type: str, version: str) -> dict[str, Any]:
    return json.loads((_NODES / node_type / version / "node-manifest.json").read_text())


# ---------------------------------------------------------------------------
# It deploys
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def graph():
    body = _body()
    nodes, definitions = [], {}
    for raw in body["nodes"]:
        manifest = _manifest(raw["nodeType"], raw["version"])
        definitions[raw["nodeType"]] = CatalogNodeDefinition(manifest)
        nodes.append(
            NodeConfig(
                instance_id=raw["instanceId"],
                node_type=raw["nodeType"],
                alias=raw["alias"],
                category=NodeCategory(manifest["category"]),
                execution_pattern=ExecutionPattern(manifest["execution_pattern"]),
                configuration=raw.get("configuration") or {},
                version=raw["version"],
            )
        )
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e["sourceHandle"],
            target=e["target"],
            target_handle=e["targetHandle"],
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", True),
        )
        for e in body["edges"]
    ]
    return body, nodes, edges, definitions


def test_the_graph_validates(graph):
    _, nodes, edges, _ = graph
    result = validate_graph(nodes, edges)
    assert result.is_valid, [(e.code, e.message) for e in result.errors]


def test_every_connection_validates(graph):
    _, nodes, edges, definitions = graph
    result = validate_connections(nodes, edges, definitions)
    assert result.is_valid, [(e.code, e.message) for e in result.errors]


def test_both_maps_have_eligible_processors(graph):
    body, _, _, _ = graph
    by_id = {n["instanceId"]: n for n in body["nodes"]}
    maps = [n for n in body["nodes"] if n["nodeType"] == "map-items"]
    assert len(maps) == 2
    for node in maps:
        config = parse_map_items_config(node["configuration"])
        processor = by_id[node["configuration"]["processor"]["node_instance_id"]]
        validate_processor_eligibility(
            _manifest(processor["nodeType"], processor["version"]),
            node_type=processor["nodeType"],
        )
        assert config.reduce_strategy == "concat"


def test_it_compiles(graph):
    _, nodes, edges, _ = graph
    body_nodes = [n for n in nodes if n.category is not NodeCategory.TRIGGER]
    ids = {n.instance_id for n in body_nodes}
    body_edges = [e for e in edges if {e.source, e.target} <= ids]
    arns = {
        n.alias: f"arn:aws:lambda:us-east-1:123456789012:function:{n.alias}" for n in body_nodes
    }
    asl = SfnDefinitionGenerator().generate(
        body_nodes, body_edges, PipelineSettings(), lambda_arns=arns
    )
    assert asl["StartAt"] and asl["States"]


# ---------------------------------------------------------------------------
# Its steps resolve entities
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _entity_service_url(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://entities.test")


def _load_handler(node_type: str, version: str):
    path = _NODES / node_type / version / "src" / "handler.py"
    name = f"_erp_{node_type.replace('-', '_')}_{version.replace('.', '_')}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.handler.__wrapped__


@dataclass
class Resp:
    status_code: int
    body: dict[str, Any]

    def json(self) -> dict[str, Any]:
        return self.body


class EntityService:
    """Search plus keyed creates, the way the Entity Service answers them.

    ``index_lag`` hides newly created entities from search, as the OpenSearch projection
    does for a few seconds; the mintKey still converges.
    """

    def __init__(self, existing: list[dict[str, Any]], index_lag: bool = False) -> None:
        self.entities = {e["entityId"]: dict(e) for e in existing}
        self.indexed = set(self.entities)
        self.keys: dict[str, str] = {}
        self.index_lag = index_lag
        self.creates = 0

    def get(self, url: str, params: dict[str, Any] | None = None, **_: Any) -> Resp:
        params = params or {}
        words = set(params.get("q", "").casefold().replace(".", " ").split())
        hits = []
        for entity_id in self.indexed:
            e = self.entities[entity_id]
            if e["entityTypeId"] != params.get("type"):
                continue
            names = " ".join([e["name"], *e.get("aliases", [])]).casefold().split()
            if words & set(names):
                hits.append(e)
        return Resp(200, {"data": {"items": hits}})

    def post(self, url: str, json: dict[str, Any] | None = None, **_: Any) -> Resp:  # noqa: A002
        body = json or {}
        key = body["mintKey"]
        if key in self.keys:
            return Resp(200, {"data": dict(self.entities[self.keys[key]])})
        self.creates += 1
        entity_id = f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, key)}"
        entity = {
            "entityId": entity_id,
            "entityTypeId": body["entityTypeId"],
            "name": body["name"],
            "aliases": body.get("aliases") or [],
            "externalIds": body.get("externalIds") or {},
            "metadata": body.get("metadata") or {},
        }
        self.entities[entity_id] = entity
        self.keys[key] = entity_id
        if not self.index_lag:
            self.indexed.add(entity_id)
        return Resp(201, {"data": dict(entity)})


@dataclass
class Ctx:
    config: dict[str, Any]
    http: Any = None
    instance_id: str = "n"
    node_id: str = "n"
    execution_id: str = "exec-1"
    pipeline_id: str = "pipe-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_run_id: str = "nr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = None
    map_block: Any = None
    chunk_index: Any = None
    retry_attempt: int = 0


def _run_pipeline(
    service: EntityService, mentions: list[dict[str, Any]], execution: str = "exec-1", **variables
):
    from node_middleware import NodeInput

    body = _body(**variables)
    by_alias = {n["alias"]: n for n in body["nodes"]}
    config = {alias: n["configuration"] for alias, n in by_alias.items()}

    def step(alias: str, data: Any, inputs: dict[str, Any] | None = None, chunk: bool = False):
        node = by_alias[alias]
        run = _load_handler(node["nodeType"], node["version"])
        ctx = Ctx(
            config=config[alias],
            http=service,
            instance_id=node["instanceId"],
            execution_id=execution,
        )
        if chunk:
            ctx.map_block, ctx.chunk_index = {"manifest_uri": "s3://b/m/manifest.json"}, 0
        node_input = NodeInput(data=data)
        if inputs:
            node_input.inputs = {k: NodeInput(data=v) for k, v in inputs.items()}
        return run(ctx, node_input).data

    def map_over(alias: str, items: list[Any]) -> dict[str, Any]:
        """Map Items: chunks of chunk_size, the processor per chunk, concat of results."""
        size = config[alias]["chunking"]["chunk_size"]
        processor = next(
            a
            for a, n in by_alias.items()
            if n["instanceId"] == config[alias]["processor"]["node_instance_id"]
        )
        results: list[Any] = []
        for start in range(0, len(items), size):
            out = step(processor, {"items": items[start : start + size]}, chunk=True)
            results.extend(out["results"])
        return {"results": results, "result_count": len(results), "results_inline": True}

    trigger = {"params": {"mentions": mentions}}
    picked = step("pick_mentions", trigger)
    dedupe = step("dedupe", picked)
    matched = map_over("match_map", dedupe["items"])
    split = step("split", matched, inputs={"dedupe": dedupe, "match_map": matched})
    created = map_over("create_map", split["result"]["create"])
    final = step("resolved", created, inputs={"split": split, "create_map": created})
    return final["result"], service


FED = {
    "entityId": "e-fed",
    "entityTypeId": "organization",
    "name": "Federal Reserve",
    "aliases": ["Fed"],
}


def test_link_create_and_dedupe_for_organisations():
    service = EntityService([FED])
    out, service = _run_pipeline(
        service,
        [
            {"name": "Fed"},
            {"name": "Acme Corp"},
            {"name": "ACME  corp"},
            {"name": ""},
            "not an object",
        ],
    )
    by_name = {r["name"]: r for r in out["resolved"]}
    assert by_name["Fed"]["entity_id"] == "e-fed"
    assert by_name["Fed"]["resolution"]["outcome"] == "matched_exact"
    assert by_name["Acme Corp"]["resolution"]["outcome"] == "created"
    assert service.creates == 1  # the two spellings of Acme are one identity
    assert out["counts"] == {"linked": 1, "created": 1, "review": 0}


def test_a_second_run_converges_while_search_lags():
    service = EntityService([], index_lag=True)
    first, _ = _run_pipeline(service, [{"name": "Acme Corp"}], execution="exec-1")
    second, _ = _run_pipeline(service, [{"name": "acme corp"}], execution="exec-2")
    assert first["resolved"][0]["entity_id"] == second["resolved"][0]["entity_id"]
    assert second["resolved"][0]["resolution"]["outcome"] == "converged"
    assert second["resolved"][0]["resolution"]["resolved"] is True
    assert service.creates == 1


def test_people_need_corroboration():
    powers = {
        "entityId": "e-powers",
        "entityTypeId": "person",
        "name": "Gareth Pryce",
        "metadata": {"profile": {"affiliation": "Federal Reserve"}},
    }
    service = EntityService([powers])
    out, service = _run_pipeline(
        service,
        [
            {"name": "Gareth Pryce", "affiliation": "Federal Reserve"},
            {"name": "G. Pryce"},
            {"name": "John Smith", "affiliation": "Acme"},
            {"name": "John Smith", "affiliation": "Globex"},
        ],
        entity_type_id="person",
    )
    linked = {r["name"]: r for r in out["resolved"]}
    assert linked["Gareth Pryce"]["entity_id"] == "e-powers"
    assert [r["name"] for r in out["review"]] == ["G. Pryce"]
    assert out["review"][0]["candidate_id"] == "e-powers"
    smiths = [r for r in out["resolved"] if r["name"] == "John Smith"]
    assert len(smiths) == 2 and smiths[0]["entity_id"] != smiths[1]["entity_id"]
    assert out["counts"] == {"linked": 1, "created": 2, "review": 1}


def test_parallel_creates_of_one_identity_make_one_entity():
    """Two Map iterations that both create the same identity converge (R5)."""
    from node_middleware import NodeInput

    body = _body()
    create = next(n for n in body["nodes"] if n["alias"] == "create")
    run = _load_handler("create-entity", create["version"])
    service = EntityService([], index_lag=True)
    ids = []
    for chunk in range(2):
        ctx = Ctx(config=create["configuration"], http=service, instance_id="n_create")
        ctx.map_block, ctx.chunk_index = {"manifest_uri": "s3://b/m/manifest.json"}, chunk
        out = run(
            ctx, NodeInput(data={"items": [{"name": "Acme Corp", "_identity": "acme corp|"}]})
        )
        ids.append(out.data["results"][0]["entity_id"])
    assert ids[0] == ids[1] and service.creates == 1


def test_an_empty_mention_list_resolves_nothing():
    out, service = _run_pipeline(EntityService([]), [])
    assert out == {"resolved": [], "review": [], "counts": {"linked": 0, "created": 0, "review": 0}}


def test_the_delay_is_optional():
    """Nothing reads the delay's output: removing it leaves every reference resolvable (R11)."""
    body = _body()
    text = json.dumps([n["configuration"] for n in body["nodes"]])
    assert "nodes.settle" not in text and "$inputs.settle" not in text
