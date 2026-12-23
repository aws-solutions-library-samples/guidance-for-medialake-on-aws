"""Run the web-verified lower-third's deterministic nodes offline, as the body configures them.

Shared by the template tests that replay recorded artefacts through the chain
(normalize-partition -> merge-onscreen-names -> classify-entities-web -> resolve-entities). Each
node is loaded by path at the version news-interview-lower-third-routed-pipeline pins, with
the configuration its body ships. Web search, the classifier and the Entity Service are fakes:
nothing reaches AWS, and no search result text exists anywhere in these tests.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PIPELINE = "news-interview-lower-third-routed-pipeline"
LAYER = REPO / "layers" / "node-middleware-python" / "python"
ENTITY_BASE = "https://api.example.test"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def body() -> dict[str, Any]:
    """The shipped body of the web-verified lower-third."""
    path = REPO / "extensions/templates/resources/pipelines" / PIPELINE / "1.0.0" / "body.json"
    return json.loads(path.read_text())


def node(pipeline: dict[str, Any], instance_id: str) -> dict[str, Any]:
    [found] = [n for n in pipeline["nodes"] if n["instanceId"] == instance_id]
    return found


def load(node_type: str, version: str):
    """A node's handler module, loaded by path under a name of its own."""
    if str(LAYER) not in sys.path:
        sys.path.insert(0, str(LAYER))
    path = REPO / "extensions/nodes" / node_type / version / "src" / "handler.py"
    name = f"chain_{node_type.replace('-', '_')}_{version.replace('.', '_')}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # A handler imports its sibling modules flat, as Lambda's source root allows: put its
    # own source directory first and drop any same-named sibling another node loaded.
    for sibling in path.parent.glob("*.py"):
        if sibling.stem != "handler":
            sys.modules.pop(sibling.stem, None)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def _context(config: dict[str, Any], **extra: Any):
    from node_middleware import NodeContext

    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="test",
        instance_id="test",
        version="test",
        config=config,
        logger=logging.getLogger("lower-third-chain"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
        **extra,
    )


def _input(data: dict[str, Any], secondary: dict[str, Any] | None = None):
    from node_middleware import NodeInput

    ninput = NodeInput(data=copy.deepcopy(data))
    if secondary is not None:
        ninput.inputs = {"read_lower_thirds": NodeInput(data=copy.deepcopy(secondary))}
    return ninput


def resolved(config: dict[str, Any], references: dict[str, Any]) -> dict[str, Any]:
    """A node configuration with its ``{{nodes.…}}`` references replaced as the middleware
    would: ``references`` maps the reference text to its value."""
    out = {}
    for key, value in config.items():
        if isinstance(value, str) and value in references:
            out[key] = references[value]
        else:
            out[key] = value
    return out


def run_normalize(pipeline: dict[str, Any], analysis: dict[str, Any], transcript: str):
    config = node(pipeline, "n_normalize_partition")
    module = load("normalize-partition", config["version"])
    cfg = resolved(config["configuration"], {"{{nodes.load_output.output.transcript}}": transcript})
    return module.handler.__wrapped__(_context(cfg), _input({"analysis": analysis})).data


def run_merge(
    pipeline: dict[str, Any],
    data: dict[str, Any],
    frames: list[dict[str, Any]],
    transcript: str | None,
    *,
    overrides: dict[str, Any] | None = None,
):
    config = node(pipeline, "n_merge_onscreen")
    module = load("merge-onscreen-names", config["version"])
    cfg = resolved(
        config["configuration"], {"{{nodes.load_output.output.transcript}}": transcript or ""}
    )
    cfg.update(overrides or {})
    return module.handler.__wrapped__(_context(cfg), _input(data, {"frames": frames})).data


class Routing:
    """Web search: two neutral example.com results per query, with no text worth storing."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
        self.queries.append(searchQuery)
        slug = searchQuery.lower().replace(" ", "-")
        return {
            "results": [
                {"title": f"{searchQuery} {n}", "url": f"https://www.example.com/{slug}/{n}"}
                for n in (1, 2)
            ]
        }


class Classifier:
    """The Models Service: ``table`` maps a candidate name to (verdict, canonical, org_type);
    every other name is not_found. ``text`` answers as the shipped Entity Web Classification
    prompt does (no output contract, the JSON as message text); otherwise with a structured
    ``output.object``."""

    def __init__(
        self, table: dict[str, tuple[str, str, str]] | None = None, *, text: bool = False
    ) -> None:
        self.table = table or {}
        self.text = text
        self.calls = 0

    def invoke(self, model, input, *, mode="chat", prompt=None, **_):
        self.calls += 1
        verdicts = []
        for candidate in json.loads(prompt["variables"]["candidates"]):
            kind, canonical, org_type = self.table.get(
                candidate["name"], ("not_found", candidate["name"], "none")
            )
            verdicts.append(
                {
                    "id": candidate["id"],
                    "verdict": kind,
                    "canonical_name": canonical,
                    "org_type": org_type,
                    "confidence": 0.95,
                    "source_urls": [r["url"] for r in candidate["results"]][:2],
                    "reason": "The cited result names this entity.",
                    "same_subject": True,
                    "excluded_results": [],
                }
            )
        if self.text:
            content = json.dumps({"verdicts": verdicts})
            return {"output": {"messages": [{"role": "assistant", "content": content}]}}
        return {"output": {"messages": [], "object": {"verdicts": verdicts}}}


def run_classify(
    pipeline: dict[str, Any],
    data: dict[str, Any],
    *,
    http: Any,
    table: dict[str, tuple[str, str, str]] | None = None,
    text: bool = False,
):
    config = node(pipeline, "n_classify_web")
    module = load("classify-entities-web", config["version"])
    cfg = copy.deepcopy(config["configuration"])
    cfg["model"]["providerModelId"] = "anthropic.claude-haiku-5-5"
    cfg["prompt"]["promptId"] = "prompt-web-classification"
    ctx = SimpleNamespace(
        config=cfg,
        web_search=Routing(),
        models=Classifier(table, text=text),
        http=http,
        logger=logging.getLogger("lower-third-chain"),
        clock=None,
        record_model_invocation_from_result=lambda *a, **k: None,
    )
    return module.handler.__wrapped__(ctx, SimpleNamespace(data=copy.deepcopy(data))).data


class _Response:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status_code = status
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        return None


def _person_resolution():
    """The Entity Service's pure decision rules."""
    import importlib.util
    import sys

    name = "service_person_resolution"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[2] / "src/entities/domain/person_resolution.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _resolved(o, entity_id, outcome, rule, candidates=()) -> dict[str, Any]:
    out = {
        "status": "applied",
        "handle": o["handle"],
        "entityId": entity_id,
        "outcome": outcome,
        "rule": rule,
        "resolved": outcome == "matched",
    }
    if candidates:
        out["candidateIds"] = list(candidates)
    return out


class EntityService:
    """The Entity Service, empty at the start: creates and links are recorded, and a search
    finds what this run created by name, alias or external id."""

    def __init__(self, *, stateful: bool = False) -> None:
        #: Off (the default) every relationship read is empty, as the single-run tests
        #: expect. On, reads return what was written, removals delete and renames apply,
        #: so a second run over the same asset sees the first run's links.
        self.stateful = stateful
        self.created: list[dict[str, Any]] = []
        self.asset_edges: list[dict[str, Any]] = []
        self.entity_edges: list[dict[str, Any]] = []
        #: Relationship types the tenant has published (materialize reads them first).
        self.relationship_types: set[str] = set()
        #: The last resolve-entities output (its ``lookup`` feeds materialize).
        self.output: dict[str, Any] = {}
        #: mintKey -> entityId: a keyed create converges, as the Entity Service's does.
        self.keys: dict[str, str] = {}
        #: Relationship ids handed out (unique across creates and removals).
        self._serial = 0
        #: Relationship ids removed (stateful only).
        self.removed: list[str] = []
        #: POST /entities/resolve state: (asset, handle) -> person; person -> profile.
        self.observations: dict[tuple[str, str], str] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.name_index: dict[str, set[str]] = {}
        self.kb: dict[str, str] = {}

    def _matches(self, entity: dict[str, Any], query: str) -> bool:
        folded = query.casefold()
        values = [entity.get("name"), *(entity.get("aliases") or [])]
        values += list((entity.get("externalIds") or {}).values())
        return any(isinstance(v, str) and v.casefold() == folded for v in values)

    def get(self, url: str, params: dict[str, Any] | None = None, **_) -> _Response:
        if url.endswith("/v1/entities/relationship-types"):
            rows = [{"id": r, "cardinality": "many"} for r in sorted(self.relationship_types)]
            return _Response({"data": {"items": rows}})
        if self.stateful and "/v1/entities/assets/" in url and url.endswith("/relationships"):
            asset_id = url.rsplit("/", 2)[-2]
            groups: dict[str, list[dict[str, Any]]] = {}
            for e in self.asset_edges:
                if e.get("assetId", asset_id) != asset_id:
                    continue
                target = self.by_id(e["targetEntityId"])
                groups.setdefault(e["relationshipType"], []).append(
                    {
                        "relationshipId": e["relationshipId"],
                        "entityId": e["targetEntityId"],
                        "entityType": target.get("entityTypeId"),
                        "name": target.get("name"),
                        "attributes": e.get("metadata") or {},
                    }
                )
            return _Response(
                {
                    "data": {
                        "groups": [
                            {"relationshipType": t, "count": len(v), "links": v}
                            for t, v in groups.items()
                        ],
                        "pagination": {"nextCursor": None, "hasMore": False},
                    }
                }
            )
        if self.stateful and url.endswith("/relationships"):
            entity_id = url.rsplit("/", 2)[-2]
            rows = [
                {
                    "relationshipId": e["relationshipId"],
                    "relationshipType": e["relationshipType"],
                    "sourceId": e.get("assetId"),
                    "targetId": e["targetEntityId"],
                    "metadata": e.get("metadata") or {},
                    "provenance": {"actor": {"id": "pipe-1", "kind": "pipeline"}},
                }
                for e in self.asset_edges
                if e["targetEntityId"] == entity_id
            ] + [
                {
                    "relationshipId": e["relationshipId"],
                    "relationshipType": e["relationshipType"],
                    "sourceId": e["sourceEntityId"],
                    "targetId": e["targetEntityId"],
                    "metadata": e.get("metadata") or {},
                }
                for e in self.entity_edges
                if entity_id in (e["sourceEntityId"], e["targetEntityId"])
            ]
            return _Response({"data": {"items": rows}})
        if "/relationships" in url or "/v1/entities/asset/" in url:
            return _Response(
                {
                    "data": {
                        "items": [],
                        "groups": [],
                        "pagination": {"nextCursor": None, "hasMore": False},
                    }
                }
            )
        if url.endswith("/v1/entities"):
            query = str((params or {}).get("q") or "")
            items = [e for e in self.created if self._matches(e, query)]
            return _Response({"data": {"items": items}})
        prefix = f"{ENTITY_BASE}/v1/entities/"
        for entity in self.created:
            if url == prefix + entity["entityId"]:
                return _Response({"data": entity})
        return _Response({"error": {"message": "not found"}}, 404)

    def _create(self, body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        key = body.pop("mintKey", None)
        if key and key in self.keys:
            return self.by_id(self.keys[key]), True
        entity = {**body, "entityId": f"ent-{len(self.created) + 1}"}
        self.created.append(entity)
        if key:
            self.keys[key] = entity["entityId"]
        return entity, False

    def _batch(self, body: dict[str, Any]) -> _Response:
        """``POST /v1/entities/batch``: creates, links and unlinks in order; ``$ref`` resolves."""
        made: dict[str, str] = {}
        results = []

        def resolve(value: Any) -> Any:
            if isinstance(value, dict) and "$ref" in value:
                return made[value["$ref"]]
            return value

        for op in body.get("operations") or []:
            payload = {k: resolve(v) for k, v in (op.get("payload") or {}).items()}
            kind = op["type"]
            if kind == "create":
                entity, existed = self._create(payload)
                made[op["ref"]] = entity["entityId"]
                result = {"entityId": entity["entityId"], "coreVersion": 1}
                if existed:
                    result["existed"] = True
            elif kind == "addAssetRelationship":
                self._serial += 1
                edge = {k: v for k, v in payload.items() if k != "assetId"}
                rid = f"rel-{self._serial}"
                if self.stateful:
                    edge.update(assetId=payload["assetId"], relationshipId=rid)
                self.asset_edges.append(edge)
                result = {"relationshipId": rid}
            elif kind == "addRelationship":
                self._serial += 1
                edge = {k: v for k, v in payload.items() if k != "entityId"}
                edge["sourceEntityId"] = payload["entityId"]
                rid = f"erel-{self._serial}"
                if self.stateful:
                    edge["relationshipId"] = rid
                self.entity_edges.append(edge)
                result = {"relationshipId": rid}
            elif kind == "removeRelationship" and self.stateful:
                rid = payload["relationshipId"]
                before = len(self.asset_edges) + len(self.entity_edges)
                self.asset_edges = [e for e in self.asset_edges if e.get("relationshipId") != rid]
                self.entity_edges = [e for e in self.entity_edges if e.get("relationshipId") != rid]
                if before == len(self.asset_edges) + len(self.entity_edges):
                    results.append(
                        {
                            "ref": op["ref"],
                            "type": kind,
                            "status": "rejected",
                            "error": {"code": "NOT_FOUND", "message": "relationship not found"},
                        }
                    )
                    continue
                self.removed.append(rid)
                result = {"relationshipId": rid}
            elif kind == "updateCore" and self.stateful:
                entity = self.by_id(payload["entityId"])
                entity["name"] = payload["name"]
                entity["coreVersion"] = payload["expectedVersion"] + 1
                result = {"entityId": entity["entityId"], "coreVersion": entity["coreVersion"]}
            else:
                result = {}
            results.append({"ref": op["ref"], "type": kind, "status": "applied", "result": result})
        return _Response({"data": {"batchId": body.get("batchId"), "results": results}})

    def _resolve(self, body: dict[str, Any]) -> _Response:
        """``POST /v1/entities/resolve`` with the SERVICE's decision table.

        ``domain/person_resolution.py`` is pure, so the harness decides exactly as the
        route does; storage is this fake's ``created`` list, observations and profiles.
        """
        d = _person_resolution()
        asset = body["assetId"]
        etype = body["entityTypeId"]
        results = []
        for o in body["observations"]:
            names = [o["name"], *(o.get("aliases") or [])]
            seen = self.observations.get((asset, o["handle"]))
            if seen:
                results.append(_resolved(o, seen, "matched", "observation"))
                continue
            forms = set(d.name_forms(o["name"], o.get("aliases") or []))
            pool = []
            for e in self.created:
                if e.get("entityTypeId") != etype:
                    continue
                e_forms = set(d.name_forms(e.get("name") or "", e.get("aliases") or []))
                e_forms |= self.name_index.get(e["entityId"], set())
                if not e_forms & forms:
                    continue
                prof = self.profiles.setdefault(
                    e["entityId"],
                    {"affiliations": [], "keys": set(), "assets": set(), "count": 0},
                )
                pool.append(
                    d.Candidate(
                        entity_id=e["entityId"],
                        affiliations=tuple(prof["affiliations"]),
                        identity_keys=frozenset(prof["keys"]),
                        asset_ids=frozenset(prof["assets"]),
                        observation_count=prof["count"],
                        created_at=e["entityId"].rjust(12, "0"),
                        external_ids=frozenset(
                            (str(k), str(v)) for k, v in (e.get("externalIds") or {}).items()
                        ),
                    )
                )
            keys = d.encyclopedia_keys(o.get("webSources"), names)
            held = next((self.kb[k] for k in sorted(keys) if k in self.kb), None)
            if held:
                self.observations[(asset, o["handle"])] = held
                self.name_index.setdefault(held, set()).update(forms)
                results.append(_resolved(o, held, "matched", "knowledge_base"))
                continue
            decision = d.decide(
                d.Observation(
                    asset_id=asset,
                    handle=o["handle"],
                    name=o["name"],
                    aliases=tuple(o.get("aliases") or []),
                    affiliation=o.get("affiliation") or "",
                    identity_keys=frozenset(keys),
                    external_ids=frozenset(
                        (str(k), str(v)) for k, v in (o.get("externalIds") or {}).items() if v
                    ),
                ),
                pool,
            )
            entity_id = decision.entity_id
            if not entity_id:
                metadata = dict(o.get("metadata") or {})
                if o.get("affiliation"):
                    metadata.setdefault("affiliation", o["affiliation"])
                entity, _ = self._create(
                    {
                        "entityTypeId": etype,
                        "name": o["name"],
                        "aliases": [a for a in o.get("aliases") or [] if a != o["name"]],
                        "externalIds": dict(o.get("externalIds") or {}),
                        "metadata": metadata,
                        "producedBy": body.get("run"),
                    }
                )
                entity_id = entity["entityId"]
            for key in keys:
                self.kb.setdefault(key, entity_id)
            prof = self.profiles.setdefault(
                entity_id, {"affiliations": [], "keys": set(), "assets": set(), "count": 0}
            )
            if o.get("affiliation") and o["affiliation"] not in prof["affiliations"]:
                prof["affiliations"].append(o["affiliation"])
            prof["keys"] |= keys
            if asset not in prof["assets"]:
                prof["assets"].add(asset)
                prof["count"] += 1
            self.observations[(asset, o["handle"])] = entity_id
            # The name index: a linked observation's names, as the route writes them.
            self.name_index.setdefault(entity_id, set()).update(forms)
            results.append(
                _resolved(
                    o,
                    entity_id,
                    decision.outcome,
                    decision.rule,
                    list(decision.review_with or decision.duplicates),
                )
            )
        return _Response({"data": {"assetId": asset, "results": results}})

    def post(self, url: str, json: dict[str, Any] | None = None, **_) -> _Response:  # noqa: A002
        body = dict(json or {})
        if url.endswith("/v1/entities/resolve"):
            return self._resolve(body)
        if url.endswith("/v1/entities/batch"):
            return self._batch(body)
        if "/v1/entities/asset/" in url and url.endswith("/relationships"):
            self.asset_edges.append(body)
            return _Response({"data": {"relationshipId": f"rel-{len(self.asset_edges)}"}})
        if url.endswith("/relationships"):
            body["sourceEntityId"] = url.split("/v1/entities/")[1].split("/")[0]
            self.entity_edges.append(body)
            return _Response({"data": {"relationshipId": f"erel-{len(self.entity_edges)}"}})
        entity, existed = self._create(body)
        return _Response({"data": entity}, 200 if existed else 201)

    def named(self, name: str) -> list[dict[str, Any]]:
        return [e for e in self.created if (e.get("name") or "").casefold() == name.casefold()]

    def by_id(self, entity_id: str) -> dict[str, Any]:
        [entity] = [e for e in self.created if e["entityId"] == entity_id]
        return entity


def run_collect(
    pipeline: dict[str, Any],
    data: dict[str, Any],
    *,
    keys: tuple[str, ...] | None = None,
    asset_id: str = "asset-1",
    service: EntityService | None = None,
) -> EntityService:
    config = node(pipeline, "n_collect_entities")
    module = load(config["nodeType"], config["version"])
    cfg = copy.deepcopy(config["configuration"])
    if keys is not None:
        cfg["collect"] = [s for s in cfg["collect"] if s["key"] in keys]
    cfg["assetId"] = asset_id
    service = service or EntityService()
    service.output = module.handler.__wrapped__(_context(cfg, http=service), _input(data)).data
    return service


def run_materialize(
    pipeline: dict[str, Any],
    item: dict[str, Any],
    service: EntityService,
    *,
    asset_id: str = "asset-1",
) -> dict[str, Any]:
    """One item through materialize-entity-graph, as the body's per-item map runs it."""
    config = node(pipeline, "n_materialize_graph")
    module = load(config["nodeType"], config["version"])
    cfg = copy.deepcopy(config["configuration"])
    cfg["assetId"] = asset_id
    cfg["lookupPath"] = service.output.get("lookup") or {}
    service.relationship_types |= {e["relationshipType"] for e in cfg["edges"]}
    data = {"items": [item]}
    return module.handler.__wrapped__(_context(cfg, http=service), _input(data)).data


def run_materialize_all(
    pipeline: dict[str, Any],
    data: dict[str, Any],
    service: EntityService,
    *,
    asset_id: str = "asset-1",
) -> list[dict[str, Any]]:
    """Every item through materialize-entity-graph, one per run, as map-items does with
    ``chunk_size`` 1: interviews and every other kind alike (the node gates by itself)."""
    return [run_materialize(pipeline, item, service, asset_id=asset_id) for item in data["items"]]


def person_key(name: Any) -> str:
    return "".join(ch for ch in str(name or "").casefold() if ch.isalpha())
