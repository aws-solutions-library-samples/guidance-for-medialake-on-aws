"""Unit tests for the resolve-entities node handler (1.0.0).

The behaviour worth pinning is deduplication and honesty, not plumbing:

* the same person across several list items is resolved ONCE (the whole reason
  this node exists outside the Map),
* an existing entity is matched only on an exact external-id or name/alias hit,
  never on search rank,
* a source with no name is skipped and counted, never invented,
* a re-spelled name is marked unverified and keeps its verbatim reading as an
  alias,
* nothing in the node names an interview — the same code serves another shape by
  configuration alone.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler
from medialake_node_core.entity_batch import EntityBatchFailed, EntityBatchIncomplete
from medialake_node_core.errors import NodePermanentError, NodeTransientError
from node_middleware import NodeContext, NodeInput


@pytest.fixture(autouse=True)
def _gateway(monkeypatch):
    """A gateway origin, as every deployed node has: merge reviews are on by default."""
    from medialake_node_core import service_urls

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://gateway.test")
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakePeople:
    """``POST /v1/entities/resolve`` backed by the SERVICE's own decision table.

    The Entity Service's ``domain/person_resolution.py`` is pure, so it is loaded here
    and the fake decides exactly as the route does; only storage is a dict. A node test
    therefore cannot pass against a resolver the service does not implement.
    """

    def __init__(self, http: Any = None) -> None:
        self.http = http
        self.domain = _service_domain()
        #: (asset, handle) -> entity id; entity id -> profile; name form -> entity ids.
        self.observations: dict[tuple[str, str], str] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.names: dict[str, set[str]] = {}
        #: knowledge-base key -> the person holding it.
        self.kb: dict[str, str] = {}
        self.created = 0

    def seed(self, entity_id: str, name: str, *, affiliation: str = "", assets=()) -> None:
        self.profiles[entity_id] = {
            "affiliations": [affiliation] if affiliation else [],
            "identity_keys": set(),
            "asset_ids": set(assets),
            "count": len(assets),
        }
        for form in self.domain.name_forms(name):
            self.names.setdefault(form, set()).add(entity_id)

    def resolve(self, body: dict[str, Any]) -> dict[str, Any]:
        d = self.domain
        asset = body["assetId"]
        results = []
        for o in body["observations"]:
            handle = o["handle"]
            names = [o["name"], *o.get("aliases", [])]
            seen = self.observations.get((asset, handle))
            if seen:
                results.append(self._result(o, seen, "matched", "observation"))
                continue
            forms = set(d.name_forms(o["name"], o.get("aliases", [])))
            ids = set().union(*(self.names.get(f, set()) for f in forms))
            ids |= self._legacy(o, forms)
            candidates = [
                d.Candidate(
                    entity_id=i,
                    affiliations=tuple(self.profiles[i]["affiliations"]),
                    identity_keys=frozenset(self.profiles[i]["identity_keys"]),
                    asset_ids=frozenset(self.profiles[i]["asset_ids"]),
                    observation_count=self.profiles[i]["count"],
                    created_at=i,
                    external_ids=frozenset(self.profiles[i].get("external_ids", ())),
                )
                for i in sorted(ids)
            ]
            keys = d.encyclopedia_keys(o.get("webSources"), names)
            held = next((self.kb[k] for k in sorted(keys) if k in self.kb), None)
            if held:
                self._link(held, o, asset, keys, forms)
                results.append(self._result(o, held, "matched", "knowledge_base"))
                continue
            decision = d.decide(
                d.Observation(
                    asset_id=asset,
                    handle=handle,
                    name=o["name"],
                    aliases=tuple(o.get("aliases", [])),
                    affiliation=o.get("affiliation", ""),
                    identity_keys=frozenset(keys),
                    external_ids=frozenset(
                        (str(k), str(v)) for k, v in (o.get("externalIds") or {}).items() if v
                    ),
                ),
                candidates,
            )
            entity_id = decision.entity_id
            if not entity_id:
                self.created += 1
                entity_id = (
                    self.http.record_create(body, o) if self.http else f"person-{self.created}"
                )
                self.profiles[entity_id] = {
                    "affiliations": [],
                    "identity_keys": set(),
                    "asset_ids": set(),
                    "count": 0,
                }
            for key in keys:
                self.kb.setdefault(key, entity_id)
            profile = self.profiles[entity_id]
            if o.get("affiliation") and o["affiliation"] not in profile["affiliations"]:
                profile["affiliations"].append(o["affiliation"])
            profile["identity_keys"] |= keys
            if asset not in profile["asset_ids"]:
                profile["asset_ids"].add(asset)
                profile["count"] += 1
            for form in d.name_forms(o["name"], o.get("aliases", [])):
                self.names.setdefault(form, set()).add(entity_id)
            self.observations[(asset, handle)] = entity_id
            results.append(
                self._result(
                    o,
                    entity_id,
                    decision.outcome,
                    decision.rule,
                    list(decision.review_with or decision.duplicates),
                )
            )
        return {"assetId": asset, "results": results}

    def _link(self, entity_id, o, asset, keys, forms) -> None:
        profile = self.profiles[entity_id]
        if o.get("affiliation") and o["affiliation"] not in profile["affiliations"]:
            profile["affiliations"].append(o["affiliation"])
        profile["identity_keys"] |= keys
        if asset not in profile["asset_ids"]:
            profile["asset_ids"].add(asset)
            profile["count"] += 1
        for form in forms:
            self.names.setdefault(form, set()).add(entity_id)
        self.observations[(asset, o["handle"])] = entity_id

    def _legacy(self, o: dict[str, Any], forms: set[str]) -> set[str]:
        """The route's search for people from before the index (``_legacy``): the
        external ids, the name and the aliases, as queries; profile from the hit."""
        if self.http is None:
            return set()
        ext = {str(v) for v in (o.get("externalIds") or {}).values() if v}
        found: set[str] = set()
        for query in dict.fromkeys([*sorted(ext), o["name"], *o.get("aliases", [])]):
            for hit in self.http.search_results.get(query, []):
                entity_id = str(hit.get("entityId") or "")
                names = [str(hit.get("name") or ""), *(hit.get("aliases") or [])]
                hit_ext = {str(v) for v in (hit.get("externalIds") or {}).values()}
                hit_forms = {self.domain.normalise_name(n) for n in names} - {""}
                if not entity_id or not (hit_forms & forms or hit_ext & ext):
                    continue
                if entity_id not in self.profiles:
                    meta = self.domain_flat(hit.get("metadata") or {})
                    self.profiles[entity_id] = {
                        "affiliations": [meta["affiliation"]] if meta.get("affiliation") else [],
                        "identity_keys": self.domain.encyclopedia_keys(
                            meta.get("webSources"), names
                        ),
                        "asset_ids": set(),
                        "count": 0,
                        "external_ids": {
                            (str(k), str(v)) for k, v in (hit.get("externalIds") or {}).items()
                        },
                    }
                    for form in hit_forms:
                        self.names.setdefault(form, set()).add(entity_id)
                found.add(entity_id)
        return found

    @staticmethod
    def domain_flat(metadata: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for value in metadata.values():
            if isinstance(value, dict):
                out.update({k: v for k, v in value.items() if k not in out})
        out.update({k: v for k, v in metadata.items() if not isinstance(v, dict)})
        return out

    @staticmethod
    def _result(o, entity_id, outcome, rule, candidates=()) -> dict[str, Any]:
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


def _service_domain():
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[5] / "backend/src/entities/domain/person_resolution.py"
    spec = importlib.util.spec_from_file_location("service_person_resolution", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeHttp:
    """Records calls and replays search results by query string."""

    def __init__(
        self,
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        asset_links: list[tuple[str, str]] | None = None,
        entity_links: dict[str, list[tuple[str, str]]] | None = None,
        entities: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.search_results = search_results or {}
        #: entity id -> its outgoing (relationship_type, target_id) links.
        self.entity_links = entity_links or {}
        #: entity id -> the entity a GET /v1/entities/{id} returns.
        self.entities = entities or {}
        #: POST /v1/entities/resolve bodies, and the fake service behind them.
        self.resolves: list[dict[str, Any]] = []
        self.people = FakePeople(self)
        #: (relationship_type, entity_id) pairs the asset already carries.
        self.asset_links = asset_links or []
        self.gets: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.batches: list[dict[str, Any]] = []
        #: POST /v1/reviews bodies: merge reviews are on by default.
        self.review_posts: list[dict[str, Any]] = []
        self._next_id = 0

    def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        self.gets.append({"url": url, "params": params or {}})
        if "/v1/entities/assets/" in url:
            groups: dict[str, dict[str, Any]] = {}
            for rel, entity_id in self.asset_links:
                group = groups.setdefault(rel, {"relationshipType": rel, "count": 0, "links": []})
                group["links"].append({"entityId": entity_id})
                group["count"] += 1
            return FakeResponse(
                {
                    "data": {
                        "assetId": url.rsplit("/", 1)[-1],
                        "groups": list(groups.values()),
                        "pagination": {"nextCursor": None, "hasMore": False},
                    }
                }
            )
        tail = url.split("/v1/entities/", 1)[1] if "/v1/entities/" in url else ""
        if tail.endswith("/relationships"):
            source = tail[: -len("/relationships")]
            rows = [
                {"sourceId": source, "targetId": t, "relationshipType": r}
                for r, t in self.entity_links.get(source, [])
            ]
            return FakeResponse({"data": {"items": rows}})
        if tail and "/" not in tail:
            if tail in self.entities:
                return FakeResponse({"data": self.entities[tail]})
            return FakeResponse({"error": {"code": "NOT_FOUND"}}, status_code=404)
        items = self.search(params or {})
        return FakeResponse({"data": {"items": items}})

    def search(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self.search_results.get(params.get("q", ""), [])

    def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        if url.endswith("/v1/entities/resolve"):
            self.resolves.append(json or {})
            return FakeResponse({"data": self.people.resolve(json or {})})
        if url.endswith("/v1/reviews"):
            self.review_posts.append(json or {})
            return FakeResponse({"data": {"reviewId": f"rev-{len(self.review_posts)}"}}, 201)
        return self._batch_post(url, json)

    def _batch_post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        """``POST /v1/entities/batch``. Each operation is recorded the way the old
        per-call routes were (``posts`` for creates and links, ``edges`` for links), with
        the batch's ``run`` shown as the body's ``producedBy`` (the service stamps every
        operation of a batch with it), so the assertions read the same."""
        body = json or {}
        assert url.endswith("/v1/entities/batch"), url
        self.batches.append(body)
        results = [self._apply(op, body.get("run")) for op in body["operations"]]
        return FakeResponse({"data": {"batchId": body["batchId"], "results": results}})

    def record_create(self, body: dict[str, Any], observation: dict[str, Any]) -> str:
        """A person the fake resolver creates, recorded as a create would be."""
        metadata = dict(observation.get("metadata") or {})
        if observation.get("affiliation"):
            metadata.setdefault("affiliation", observation["affiliation"])
        payload = {
            "entityTypeId": body["entityTypeId"],
            "name": observation["name"],
            "aliases": [a for a in observation.get("aliases", []) if a != observation["name"]],
            "externalIds": dict(observation.get("externalIds") or {}),
            "metadata": metadata,
        }
        stamped = {"producedBy": body["run"]} if body.get("run") else {}
        self.posts.append({"url": "https://api.test/v1/entities", "body": {**payload, **stamped}})
        self._next_id += 1
        return f"ent-{self._next_id}"

    def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
        """Hook for a test: a result item to return instead of applying *op*."""
        return None

    def _apply(self, op: dict[str, Any], run: dict[str, Any] | None) -> dict[str, Any]:
        override = self.reject(op)
        if override is not None:
            return {"ref": op["ref"], "type": op["type"], **override}
        payload = op["payload"]
        stamped = {"producedBy": run} if run else {}
        result: dict[str, Any] = {}
        if op["type"] == "create":
            self.posts.append(
                {"url": "https://api.test/v1/entities", "body": {**payload, **stamped}}
            )
            self._next_id += 1
            result = {"entityId": f"ent-{self._next_id}", "coreVersion": 1}
        else:
            if op["type"] == "addAssetRelationship":
                url = f"https://api.test/v1/entities/assets/{payload['assetId']}/relationships"
                edge = {k: v for k, v in payload.items() if k != "assetId"}
            else:
                url = f"https://api.test/v1/entities/{payload['entityId']}/relationships"
                edge = {k: v for k, v in payload.items() if k != "entityId"}
            record = {"url": url, "body": {**edge, **stamped}}
            self.posts.append(record)
            self.edges.append(record)
            result = {"relationshipId": f"rel-{len(self.edges)}"}
        return {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}


def _node_resolver(config: dict[str, Any]) -> dict[str, Any]:
    """The same config with people resolved by the node's own 1.0.0 search rules
    (``resolver: node``) rather than ``POST /entities/resolve``. For the tests of those
    rules and of the batch create machinery; the service path is tested below."""
    config = copy.deepcopy(config)
    for spec in config.get("collect") or []:
        spec["resolver"] = "node"
    return config


_PRESET = json.loads(
    (Path(__file__).resolve().parents[1] / "presets" / "news-interview.json").read_text()
)["configuration"]


def _resolve_people(config: dict[str, Any]) -> dict[str, Any]:
    """The preset with people under ``resolve``: Collect Entities 1.2.1's matching.

    For the inherited tests whose subject is name/alias matching across assets; the
    corroborate default is tested on its own below.
    """
    out = json.loads(json.dumps(config))
    for spec in out["collect"]:
        if spec["entityTypeId"] == "person":
            spec["resolution"] = "resolve"
    return out


def _preset_with_asset_edge(rel: str = "appearsIn") -> dict[str, Any]:
    """The shipped preset plus an asset edge on the persona spec.

    The ``news-interview`` preset no longer writes an asset -> person edge (the
    person reaches the asset through the interview via containsInterview ->
    hasParticipant). The node still SUPPORTS an ``assetEdge`` generically, so
    these tests exercise that capability with a synthetic edge type rather than
    relying on a shipped preset that happens to use it — the edge type name is
    arbitrary here because the fake service does not validate it against a real
    relationship schema.
    """
    import copy

    cfg = copy.deepcopy(_PRESET)
    cfg["collect"][0]["assetEdge"] = {
        "relationshipType": rel,
        "metadata": {"evidenceModality": "voice"},
    }
    return cfg


def _journal_logger() -> logging.Logger:
    """A logger that ACTUALLY builds records, so the journal call is exercised.

    A default test logger sits at WARNING, so ``log.info(..., extra=...)`` returns
    before ``Logger.makeRecord`` runs and any illegal ``extra`` key is invisible.
    That is exactly how ``extra={"created": ...}`` reached production: ``created``
    is a reserved LogRecord attribute, makeRecord raises
    ``KeyError("Attempt to overwrite 'created' in LogRecord")``, and 31 green
    tests never once built a record. Forcing INFO here makes every test in this
    file cover the logging path.
    """
    log = logging.getLogger("test-resolve-entities")
    log.setLevel(logging.INFO)
    if not log.handlers:
        log.addHandler(logging.NullHandler())
    return log


def _ctx(http: FakeHttp, config: dict[str, Any]) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="resolve-entities",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        http=http,
        logger=_journal_logger(),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


def _analysis(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap items in the shape the shipped preset reads.

    The upstream extraction partitions a transcript into ``segments`` covering
    the whole programme rather than selecting ``interviews`` out of it, and the
    preset's ``listPath`` follows. The key has to match the preset exactly:
    ``failOnEmpty`` is on by default, so a stale key here fails every
    preset-driven test at the first walk rather than quietly collecting nothing.
    """
    return {"asset_id": "asset-1", "analysis": {"segments": segments}}


def _participant(name: str, speaker: str, **kw: Any) -> dict[str, Any]:
    return {
        "name": name,
        "name_as_spoken": kw.get("spoken", name),
        "name_spelling_corrected": kw.get("corrected", False),
        "speaker_id": speaker,
        "role": kw.get("role"),
        "affiliation": kw.get("affiliation"),
    }


def test_a_recurring_person_is_resolved_once_across_items() -> None:
    """The reason this node exists outside the Map.

    On real material one presenter appears in most interviews; a per-item loop
    would race on entity search (eventually consistent) and create duplicates.
    """
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "topics": [{"category": "Politics", "description": "a"}],
            "locations": [],
        },
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "topics": [{"category": "Politics", "description": "b"}],
            "locations": [],
        },
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "topics": [{"category": "Health", "description": "c"}],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    topics = [p for p in http.posts if p["body"].get("entityTypeId") == "topic"]
    assert len(personas) == 1, "the recurring presenter was created more than once"
    assert {t["body"]["name"] for t in topics} == {"Politics", "Health"}
    assert out.data["created"] == 3
    assert out.data["item_count"] == 3


def test_a_shortened_name_on_the_same_handle_is_the_same_person() -> None:
    """Broadcast says the full name once and the first name for the rest of the
    hour. A handle claimed by "Haylee Ryons" and "Haylee" is still one voice."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Haylee Ryons", "SPEAKER_01"),
                _participant("Haylee", "SPEAKER_01"),
            ],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert len(personas) == 1
    assert personas[0]["body"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_01"}


def test_two_different_people_on_one_handle_are_both_kept_and_the_clash_reported() -> None:
    """Found by running the node on real output: a diarization run labelled two
    different guests SPEAKER_00, and keying on the handle alone silently
    discarded the second person entirely. Dropping a named person is the one
    outcome that is never acceptable — a wrong handle can be repaired, an absent
    person cannot even be noticed."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Paula Richardson", "SPEAKER_00")],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Sandra Whitlock", "SPEAKER_00")],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    personas = {
        p["body"]["name"]: p["body"]
        for p in http.posts
        if p["body"].get("entityTypeId") == "person"
    }
    assert set(personas) == {"Paula Richardson", "Sandra Whitlock"}
    # Both people are KEPT: a contested handle changes which person holds it,
    # never whether they appear in the programme. Neither is linked to the asset
    # here — participation is an interview-level edge written by the per-interview
    # materialize step, so this shared pre-pass writes no asset edge.
    assert http.edges == []
    # The handle goes to the first claimant; the second keeps no contested id.
    assert personas["Paula Richardson"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_00"}
    assert personas["Sandra Whitlock"]["externalIds"] == {}
    assert out.data["conflicts"] == [
        {
            "key": "persona",
            "external_id": "asset-1:SPEAKER_00",
            "held_by": "paula richardson",
            "also_claimed_by": "Sandra Whitlock",
        }
    ]
    # Still addressable by name, so a downstream edge can reach it.
    assert out.data["lookup"]["persona"]["sandra whitlock"]["entity_id"]


def test_an_existing_entity_is_matched_on_exact_external_id() -> None:
    http = FakeHttp(
        search_results={
            "asset-1:SPEAKER_07": [
                {
                    "entityId": "ent-existing",
                    "entityTypeId": "person",
                    "name": "Marianne Delcua",
                    "externalIds": {"medialake:voice": "asset-1:SPEAKER_07"},
                }
            ]
        }
    )
    interviews = [
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(
        _ctx(http, _node_resolver(_PRESET)), NodeInput(data=_analysis(interviews))
    )

    creates = [p for p in http.posts if p["body"].get("entityTypeId")]
    assert creates == [], "an existing entity must not be recreated"
    # The cross-asset case: the person exists from a previous programme and this
    # run matches them by external id rather than recreating them. No asset edge
    # is written here — the interview -> person participation link is the
    # downstream materialize step's job, so the match alone is the contract.
    assert http.edges == []
    assert out.data["matched"] == 1
    assert out.data["asset_edges"] == 0
    record = out.data["lookup"]["persona"]["asset-1:SPEAKER_07"]
    assert record == {
        "entity_id": "ent-existing",
        "entity_type_id": "person",
        "name": "Marianne Delcua",
        "matched": True,
        "unverified": False,
        "resolution": {
            "outcome": "matched_exact",
            "resolved": True,
            "basis": "external_id",
            "identityKey": "identity:v1:person:ext:medialake%3Avoice:asset-1%3ASPEAKER_07",
        },
    }


def test_search_rank_alone_never_counts_as_a_match() -> None:
    """A fuzzy hit on a different organisation must not be reused.

    'Northwind Research' scoring against a query for 'Northwind' is exactly the
    case that would silently merge two real organisations.
    """
    http = FakeHttp(
        search_results={
            "Northwind": [
                {
                    "entityId": "ent-other",
                    "entityTypeId": "organization",
                    "name": "Northwind Research",
                    "externalIds": {},
                }
            ]
        }
    )
    interviews = [
        {
            "participants": [_participant("Nina Park", "SPEAKER_03", affiliation="Northwind")],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    orgs = [p for p in http.posts if p["body"].get("entityTypeId") == "organization"]
    assert [o["body"]["name"] for o in orgs] == ["Northwind"]


def test_an_unnamed_speaker_is_skipped_and_counted_never_invented() -> None:
    """A diarized speaker the dialogue never names is common on real material."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Tom Bertram", "SPEAKER_10"),
                {
                    "name": None,
                    "name_as_spoken": None,
                    "name_spelling_corrected": False,
                    "speaker_id": "SPEAKER_05",
                    "role": None,
                    "affiliation": None,
                },
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert [p["body"]["name"] for p in personas] == ["Tom Bertram"]
    # Two skips: the unnamed persona, and its absent affiliation.
    assert out.data["skipped_unnamed"] >= 1


def test_a_respelled_name_is_marked_unverified_and_keeps_the_verbatim_alias() -> None:
    """Measured twice on real data: the model re-spells a garbled surname, the
    correction is usually right and occasionally not, and the same input gave
    two different surnames on two runs. So it is recorded, not trusted."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Brent Gruen", "SPEAKER_11", spoken="Brent Grun", corrected=True),
                _participant("Mitchell Feldon", "SPEAKER_06"),
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    by_name = {p["body"]["name"]: p["body"] for p in http.posts if p["body"].get("entityTypeId")}
    assert by_name["Brent Gruen"]["aliases"] == ["Brent Grun"]
    # A bare `person` carries no governed verificationState (that is set only via the
    # Entity Service's transition routes). The re-spelling provenance rides as a
    # free-text note on the entity metadata, and the run marks the lookup unverified.
    assert (
        "not present in the transcript"
        in by_name["Brent Gruen"]["metadata"]["description"].casefold()
    )
    # An uncorrected name carries no such note.
    assert "description" not in by_name["Mitchell Feldon"]["metadata"]
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_11"]["unverified"] is True
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_06"]["unverified"] is False


def test_lookup_is_addressable_by_external_id_and_by_name() -> None:
    """The per-item step downstream holds one or the other, and must not have to
    re-implement this node's identity rule to resolve an endpoint."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Marisa Holt", "SPEAKER_06", affiliation="Northwind")],
            "topics": [{"category": "Economy, business and finance", "description": "x"}],
            "locations": [{"name": "London", "evidence_sentence_id": 3, "quote": "q"}],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    lookup = out.data["lookup"]

    assert lookup["persona"]["asset-1:SPEAKER_06"]["entity_id"]
    assert (
        lookup["persona"]["marisa holt"]["entity_id"]
        == lookup["persona"]["asset-1:SPEAKER_06"]["entity_id"]
    )
    assert lookup["topic"]["economy, business and finance"]["entity_id"]
    assert lookup["organization"]["northwind"]["entity_id"]
    assert lookup["location"]["london"]["entity_id"]


def test_a_partial_external_id_template_yields_no_external_id() -> None:
    """A half-built key like 'asset-1:' collides with every other partial, so an
    unresolvable placeholder must produce nothing at all."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [{"name": "No Voice", "speaker_id": None}],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas[0]["body"]["externalIds"] == {}


def test_the_node_names_no_domain_and_serves_another_shape_by_config_alone() -> None:
    """A bulletin of stories, same code, different mapping."""
    http = FakeHttp()
    config = {
        "sourcePath": "analysis",
        "listPath": "stories",
        "collect": [
            {
                "key": "persona",
                "entityTypeId": "person",
                "itemsPath": "people",
                "namePath": "name",
            },
            {
                "key": "topic",
                "entityTypeId": "topic",
                "itemsPath": "subjects",
                "namePath": "category",
            },
        ],
    }
    data = {
        "asset_id": "asset-9",
        "analysis": {
            "stories": [
                {
                    "people": [{"name": "Evelyn Strand"}],
                    "subjects": [{"category": "Politics"}],
                },
                {
                    "people": [{"name": "Evelyn Strand"}],
                    "subjects": [{"category": "Politics"}],
                },
            ]
        },
    }
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=data))

    assert out.data["created"] == 2
    assert out.data["lookup"]["persona"]["evelyn strand"]["entity_id"]
    # Scoped to executable code: prose may cite a domain as an example (the
    # module docstring explains the load-output analogy), but no CODE line may
    # name one, or the node is a domain node wearing a generic coat.
    import ast

    tree = ast.parse(Path(handler_module.__file__).read_text())
    code_lines = {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.stmt) and not isinstance(node, ast.Expr)
    }
    raw = Path(handler_module.__file__).read_text().splitlines()
    code = " ".join(raw[i - 1] for i in sorted(code_lines)).casefold()
    for word in ("interview", "diariz", "northwind", "speaker", "topic", "persona"):
        assert word not in code, f"handler hardcodes the domain term {word!r}"


def test_a_bare_string_list_is_addressable_as_value() -> None:
    """['Politics'] is a legitimate upstream shape."""
    http = FakeHttp()
    config = {
        "sourcePath": "",
        "listPath": "items",
        "collect": [
            {
                "key": "topic",
                "entityTypeId": "topic",
                "itemsPath": "tags",
                "namePath": "value",
            }
        ],
    }
    out = handler.__wrapped__(
        _ctx(http, config),
        NodeInput(data={"items": [{"tags": ["Politics", "Sport", "Politics"]}]}),
    )
    assert out.data["created"] == 2
    assert set(out.data["lookup"]["topic"]) == {"politics", "sport"}


def test_a_json_string_analysis_is_parsed() -> None:
    """An LLM node returns the model answer verbatim, so the analysis can still
    be a string nothing downstream could walk into."""
    http = FakeHttp()
    config = {
        "sourcePath": "analysis",
        "listPath": "interviews",
        "collect": [
            {
                "key": "topic",
                "entityTypeId": "topic",
                "itemsPath": "topics",
                "namePath": "category",
            }
        ],
    }
    payload = json.dumps({"interviews": [{"topics": [{"category": "Sport"}]}]})
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data={"analysis": payload}))
    assert out.data["created"] == 1


def test_an_empty_list_fails_loudly_by_default() -> None:
    http = FakeHttp()
    config = {
        "sourcePath": "analysis",
        "listPath": "interviews",
        "collect": [{"key": "topic", "entityTypeId": "topic", "namePath": "category"}],
    }
    with pytest.raises(ValueError, match="no items at sourcePath"):
        handler.__wrapped__(_ctx(http, config), NodeInput(data={"analysis": {"interviews": []}}))


def test_a_malformed_spec_is_rejected() -> None:
    http = FakeHttp()
    with pytest.raises(ValueError, match="'collect' must be a non-empty array"):
        handler.__wrapped__(_ctx(http, {"collect": []}), NodeInput(data={}))
    with pytest.raises(ValueError, match="needs 'key' and 'entityTypeId'"):
        handler.__wrapped__(
            _ctx(http, {"listPath": "i", "collect": [{"namePath": "n"}]}),
            NodeInput(data={"i": [{"n": "x"}]}),
        )


def test_a_service_error_is_raised_not_swallowed() -> None:
    class Failing(FakeHttp):
        def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
            return FakeResponse({"error": {"message": "unknown entity type"}}, status_code=400)

    http = Failing()
    config = {
        "listPath": "i",
        "collect": [{"key": "t", "entityTypeId": "nope", "namePath": "n"}],
    }
    with pytest.raises(NodePermanentError, match="unknown entity type"):
        handler.__wrapped__(_ctx(http, config), NodeInput(data={"i": [{"n": "x"}]}))


def test_an_asset_edge_is_created_once_per_person_not_once_per_item() -> None:
    """When a spec DOES declare an asset edge, it is written once per person.

    A presenter appearing in nine items would otherwise produce nine relationship
    rows for one edge — the graph MERGE is idempotent, the relationship record is
    not. The ``news-interview`` preset no longer uses an asset edge, so this
    exercises the generic capability with a synthetic edge type.
    """
    http = FakeHttp()
    same = _participant("Tom Bertram", "SPEAKER_10")
    interviews = [{"participants": [same], "topics": [], "locations": []} for _ in range(9)]
    out = handler.__wrapped__(
        _ctx(http, _preset_with_asset_edge()), NodeInput(data=_analysis(interviews))
    )

    assert out.data["item_count"] == 9
    creates = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert len(creates) == 1
    assert len(http.edges) == 1, "one edge for one person, whatever the item count"
    assert out.data["asset_edges"] == 1
    edge = http.edges[0]["body"]
    assert edge["relationshipType"] == "appearsIn"
    assert edge["metadata"] == {"evidenceModality": "voice"}
    assert "/v1/entities/assets/asset-1/relationships" in http.edges[0]["url"]


def test_a_second_asset_converges_through_an_alias() -> None:
    """The cross-asset case, which the external id structurally cannot serve.

    The persona handle is `{assetId}:{speaker_id}` — scoped to one asset — so it
    never matches across assets. The only cross-asset keys are the name and the
    aliases, and asset 1 keeps the transcription's verbatim rendering as an alias.
    Here asset 2 arrives with THAT rendering as its name: matching name-to-name
    only would have created a duplicate.
    """
    existing = {
        "entityId": "ent-from-asset-1",
        "entityTypeId": "person",
        "name": "Brent Gruen",
        "aliases": ["Brent Grun"],
        "externalIds": {"medialake:voice": "asset-1:SPEAKER_11"},
    }
    http = FakeHttp(search_results={"Brent Grun": [existing]})
    interviews = [
        {
            "participants": [_participant("Brent Grun", "SPEAKER_07")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(
        _ctx(http, _resolve_people(_PRESET)), NodeInput(data=_analysis(interviews))
    )

    creates = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert creates == [], "the alias should have matched the person from asset 1"
    assert out.data["matched"] == 1
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_07"]["entity_id"] == "ent-from-asset-1"


def test_search_widens_to_aliases_only_after_id_and_name_miss() -> None:
    """Order matters: the strongest key first, and no extra call once matched."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Hailey Reinz", "SPEAKER_01", spoken="Haylee Ryons")],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, _node_resolver(_PRESET)), NodeInput(data=_analysis(interviews)))

    persona_queries = [g["params"]["q"] for g in http.gets if g["params"].get("type") == "person"]
    assert persona_queries == ["asset-1:SPEAKER_01", "Hailey Reinz", "Haylee Ryons"]


def test_an_edge_the_asset_already_carries_is_read_and_skipped() -> None:
    """Idempotence has to be read, not hoped for.

    The Entity Service mints a fresh rel-{uuid} for every link and enforces no
    uniqueness, so posting the same edge twice creates a SECOND relationship row
    and bumps the entity's counter again. There is no 409. An earlier version of
    this node posted blind and treated a 409 as "already linked" — a branch the
    service never takes, so every redrive silently doubled the asset's persona
    edges. The only honest test is that the existing links are READ first.
    """
    existing = {
        "entityId": "ent-known",
        "entityTypeId": "person",
        "name": "Tom Bertram",
        "externalIds": {"medialake:voice": "asset-1:SPEAKER_10"},
    }
    http = FakeHttp(
        search_results={"asset-1:SPEAKER_10": [existing]},
        asset_links=[("appearsIn", "ent-known")],
    )
    interviews = [
        {
            "participants": [_participant("Tom Bertram", "SPEAKER_10")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(
        _ctx(http, _preset_with_asset_edge()), NodeInput(data=_analysis(interviews))
    )
    assert out.data["matched"] == 1
    assert out.data["created"] == 0
    assert http.edges == [], "the edge already exists; posting it would duplicate it"
    assert out.data["asset_edges"] == 0
    assert out.data["asset_edges_existing"] == 1


def test_the_existing_links_are_read_once_and_only_after_the_entities_exist() -> None:
    """Entities first, then relationships.

    The read has to happen after the whole entity pass: done mid-loop it could
    miss links the same run created moments later, and it would be repeated for
    no reason. One read decides every edge.
    """
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Marianne Delcua", "SPEAKER_07"),
                _participant("Grant Ellis", "SPEAKER_00"),
            ],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Marisa Holt", "SPEAKER_06")],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(
        _ctx(http, _preset_with_asset_edge()), NodeInput(data=_analysis(interviews))
    )

    asset_reads = [i for i, g in enumerate(http.gets) if "/v1/entities/assets/" in g["url"]]
    assert len(asset_reads) == 1, "one read, whatever the number of edges"
    searches_before = [
        g for g in http.gets[: asset_reads[0]] if "/v1/entities/assets/" not in g["url"]
    ]
    assert len(searches_before) == len(http.gets) - 1, (
        "every entity search happened before the link read, not interleaved with it"
    )
    assert out.data["asset_edges"] == 3


def test_a_spec_without_an_asset_edge_creates_none() -> None:
    """Topics and organisations carry no asset edge in this preset — the node must
    not invent one.

    Places are no longer among them: the ``location`` spec now declares an
    ``assetEdge`` (mentions), so it is exercised separately by
    ``test_mentioned_people_and_places_get_an_asset_mentions_edge``. Here only a
    topic is present, so nothing is linked.
    """
    http = FakeHttp()
    interviews = [
        {
            "participants": [],
            "topics": [{"category": "Sport", "description": "x"}],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    assert http.edges == []


def test_mentioned_people_and_places_get_an_asset_mentions_edge() -> None:
    """The orphan fix: a person merely mentioned and a place named in the content
    are linked to the ASSET via a ``mentions`` edge, in this shared pre-pass.

    Without it, an entity mentioned only in a non-interview segment — where no
    interview root exists to anchor the materialize step's interview -> entity
    mentions edge — is created and never linked, so it is orphaned and
    unsearchable. The pre-pass sees every segment, so it is the only step that can
    link these once per distinct entity, and the ``mentions`` schema admits an
    asset source.
    """
    http = FakeHttp()
    segments = [
        {
            "participants": [],
            "mentioned_people": [{"name": "Dale Hendry"}],
            "topics": [],
            "locations": [{"name": "Rome", "quote": "q"}],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    # One mentions edge for the mentioned person (ent-1), one for the place
    # (ent-2); both sourced from the asset. Insertion order follows spec order in
    # the preset: mentionedPersona precedes location.
    assert [e["body"]["relationshipType"] for e in http.edges] == [
        "mentions",
        "mentions",
    ]
    for edge in http.edges:
        assert edge["url"].endswith("/assets/asset-1/relationships")
    assert {e["body"]["targetEntityId"] for e in http.edges} == {"ent-1", "ent-2"}


def test_a_participant_named_aloud_is_collected_only_as_a_participant() -> None:
    """The measured defect this option fixes.

    A presenter is regularly named aloud inside their own programme, so the
    extraction reports them twice: once in ``participants`` with a speaker handle
    and an affiliation, and once in ``mentioned_people`` as a bare name. Asking
    the model to leave them out of the second list was tried and ignored. Left
    alone the mention becomes a second person who is actually a speaker.

    The co-located case, kept because the wider list-wide scope covers it too.
    """
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "mentioned_people": [
                {"name": "Marianne Delcua", "name_as_spoken": "Marianne"},
                {"name": "R.T. Kessler", "name_as_spoken": "R.T. Kessler"},
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Marianne Delcua", "R.T. Kessler"]
    assert out.data["skipped_excluded"] == 1

    # The presenter keeps the speaker handle; the mention contributed nothing.
    delcua = next(p for p in http.posts if p["body"].get("name") == "Marianne Delcua")
    assert delcua["body"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_07"}

    # Exactly one asset -> mentions edge is written, for the genuine mention
    # (R.T. Kessler = ent-2). The excluded presenter, being a participant, is NOT
    # mention-linked to the asset here: her reach is the interview's
    # hasParticipant edge, written by the materialize step.
    assert [e["body"]["relationshipType"] for e in http.edges] == ["mentions"]
    assert http.edges[0]["url"].endswith("/assets/asset-1/relationships")
    assert http.edges[0]["body"]["targetEntityId"] == "ent-2"


def test_the_exclusion_is_case_insensitive() -> None:
    """The two lists are written independently by the model, so their casing is
    not guaranteed to agree — and a case difference is not a different person."""
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Anne-Katrine Pedersen", "SPEAKER_02")],
            "mentioned_people": [{"name": "ANNE-KATRINE PEDERSEN"}],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert len(personas) == 1
    assert out.data["skipped_excluded"] == 1


def test_the_exclusion_spans_the_whole_list_not_one_item() -> None:
    """Where the overlap actually is, measured.

    On a real programme every overlapping name is a participant in ONE segment
    and a mention in a DIFFERENT one, and no segment holds a name in both of its
    own lists. A per-item check would therefore be inert on exactly the material
    that motivated it — which is what the first dry-run showed. Within a single
    asset a name that speaks anywhere is a speaker everywhere, so the whole list
    is the right scope and it also covers the co-located case.
    """
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Hailey Reinz", "SPEAKER_04")],
            "mentioned_people": [],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Tom Bertrand", "SPEAKER_10")],
            "mentioned_people": [{"name": "Hailey Reinz"}, {"name": "Dale Hendry"}],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    assert out.data["skipped_excluded"] == 1
    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Hailey Reinz", "Tom Bertrand", "Dale Hendry"]
    # Hailey Reinz is excluded from the mention list (she speaks elsewhere), so
    # only Dale Hendry (ent-3) is a genuine mention — and he gets an asset ->
    # mentions edge here in the shared pre-pass. Hailey does not: as a participant
    # she reaches the asset through the interview's hasParticipant edge.
    assert [e["body"]["relationshipType"] for e in http.edges] == ["mentions"]
    assert http.edges[0]["url"].endswith("/assets/asset-1/relationships")
    assert http.edges[0]["body"]["targetEntityId"] == "ent-3"


def test_without_exclude_matching_nothing_is_excluded() -> None:
    """The option has to be inert when unset: every other spec in every other
    preset reads a single list and must keep collecting all of it."""
    http = FakeHttp()
    config = {
        "sourcePath": "",
        "listPath": "items",
        "collect": [
            {
                "key": "person",
                "entityTypeId": "person",
                "itemsPath": "named",
                "namePath": "name",
            }
        ],
    }
    payload = {
        "items": [
            {
                "speakers": [{"name": "A"}],
                "named": [{"name": "A"}, {"name": "B"}],
            }
        ]
    }
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=payload))
    assert out.data["created"] == 2
    assert out.data["skipped_excluded"] == 0


def test_exclude_matching_reads_a_bare_string_list() -> None:
    """The other list need not be objects. ``namePath`` defaults to the spec's
    own, and a bare string is addressable as 'value' — the same normalisation the
    collected side already relies on."""
    http = FakeHttp()
    config = {
        "sourcePath": "",
        "listPath": "items",
        "collect": [
            {
                "key": "topic",
                "entityTypeId": "topic",
                "itemsPath": "mentioned",
                "namePath": "value",
                "excludeMatching": {"itemsPath": "primary"},
            }
        ],
    }
    payload = {"items": [{"primary": ["Politics"], "mentioned": ["Politics", "Sport"]}]}
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=payload))
    assert [p["body"]["name"] for p in http.posts] == ["Sport"]
    assert out.data["skipped_excluded"] == 1


def test_an_affiliation_edge_is_created_once_per_person_not_once_per_item() -> None:
    """Why this edge belongs in the pre-pass and not in the per-item processor.

    An affiliation is a fact about the PERSON, not about the item that happened
    to state it. A fan-out would race: two concurrent iterations both read 'not
    linked' and both create it, and there is no uniqueness constraint to stop
    them. Only a step that sees the whole list can deduplicate it.
    """
    http = FakeHttp()
    speaker = _participant(
        "Grant Ellis",
        "SPEAKER_00",
        role="Europe executive editor",
        affiliation="Northwind",
    )
    segments = [{"participants": [speaker], "topics": [], "locations": []} for _ in range(6)]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    affiliations = [e for e in http.edges if e["body"]["relationshipType"] == "affiliated-with"]
    assert len(affiliations) == 1, "one edge for one person, whatever the item count"
    assert out.data["entity_edges"] == 1
    edge = affiliations[0]
    # Sourced from the PERSON, not from the asset.
    assert "/v1/entities/ent-1/relationships" in edge["url"]
    # affiliatedWith carries `role` (the shipped field) plus the free evidence note.
    assert edge["body"]["metadata"] == {
        "evidenceModality": "text",
        "role": "Europe executive editor",
    }


def test_the_affiliation_target_resolves_even_though_its_spec_runs_later() -> None:
    """The persona spec is declared before the organization spec, so at the moment
    the edge is noted its target does not exist yet. Storing the target by NAME and
    resolving it in the second pass is what makes declaration order irrelevant."""
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Grant Ellis", "SPEAKER_00", affiliation="Northwind")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    org = next(p for p in http.posts if p["body"].get("entityTypeId") == "organization")
    edge = next(e for e in http.edges if e["body"]["relationshipType"] == "affiliated-with")
    assert edge["body"]["targetEntityId"] == "ent-2"
    assert org["body"]["name"] == "Northwind"
    assert out.data["entity_edges_unresolved"] == []


def test_a_participant_with_no_affiliation_owes_no_edge() -> None:
    """A null affiliation is the normal case for a presenter: nothing was stated,
    so nothing is missing, and it must not be reported as unresolved either."""
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Marianne Delcua", "SPEAKER_07")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    # No affiliation stated and no asset edge in this preset, so no edge at all.
    assert http.edges == []
    assert out.data["entity_edges"] == 0
    assert out.data["entity_edges_unresolved"] == []


def test_an_affiliation_edge_the_person_already_carries_is_skipped() -> None:
    """Same read-before-write rule as the asset edges, for the same reason: a
    second post would create a second row, not a conflict."""

    class WithLinks(FakeHttp):
        def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
            if url.endswith("/relationships"):
                self.gets.append({"url": url, "params": params or {}})
                return FakeResponse(
                    {
                        "data": {
                            "items": [
                                {
                                    "relationshipType": "affiliated-with",
                                    "sourceId": "ent-1",
                                    "targetId": "ent-2",
                                }
                            ]
                        }
                    }
                )
            return super().get(url, params)

    http = WithLinks()
    segments = [
        {
            "participants": [_participant("Grant Ellis", "SPEAKER_00", affiliation="Northwind")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    # The affiliation already exists so it is skipped, and this preset writes no
    # asset edge, so nothing is posted.
    assert http.edges == []
    assert out.data["entity_edges"] == 0
    assert out.data["entity_edges_existing"] == 1


def test_every_page_of_an_entitys_outgoing_links_is_read() -> None:
    """The Entity Service pages an entity's links (1.1.1); the existing affiliation is on
    the second page, and reading only the first would post it a second time."""

    class Paged(FakeHttp):
        def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
            if url.endswith("/ent-1/relationships"):
                params = dict(params or {})
                self.gets.append({"url": url, "params": params})
                if not params.get("cursor"):
                    row = {"relationshipType": "mentions", "sourceId": "ent-1", "targetId": "x"}
                    page = {"items": [row], "pagination": {"nextCursor": "p2", "hasMore": True}}
                else:
                    row = {
                        "relationshipType": "affiliated-with",
                        "sourceId": "ent-1",
                        "targetId": "ent-2",
                    }
                    page = {"items": [row], "pagination": {"nextCursor": None, "hasMore": False}}
                return FakeResponse({"data": page})
            return super().get(url, params)

    http = Paged()
    segments = [
        {
            "participants": [_participant("Grant Ellis", "SPEAKER_00", affiliation="Northwind")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    assert http.edges == []
    assert out.data["entity_edges_existing"] == 1
    reads = [
        g["params"]
        for g in http.gets
        if isinstance(g, dict) and g["url"].endswith("/ent-1/relationships")
    ]
    assert reads == [
        {"direction": "outgoing", "pageSize": "500"},
        {"direction": "outgoing", "pageSize": "500", "cursor": "p2"},
    ]


def test_an_entity_edge_with_no_collected_target_is_reported() -> None:
    """A target key nothing collects means the specs disagree. Reported rather
    than invented: the graph projection would accept the edge and drop it."""
    http = FakeHttp()
    config = {
        "sourcePath": "",
        "listPath": "items",
        "collect": [
            {
                "key": "person",
                "entityTypeId": "person",
                "itemsPath": "people",
                "namePath": "name",
                "entityEdges": [
                    {
                        "relationshipType": "affiliated-with",
                        "targetKey": "organization",
                        "targetNamePath": "employer",
                    }
                ],
            }
        ],
    }
    payload = {"items": [{"people": [{"name": "A", "employer": "Acme"}]}]}
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=payload))
    assert http.edges == []
    assert out.data["entity_edges_unresolved"] == [
        {
            "relationship_type": "affiliated-with",
            "from": "A",
            "to": "Acme",
            "target_key": "organization",
        }
    ]


def test_no_journal_field_collides_with_a_reserved_log_record_attribute() -> None:
    """The class of bug, not just the one instance.

    ``Logger.makeRecord`` refuses to shadow any of its own attributes and raises
    instead, so a single reserved name in ``extra`` fails the whole node at the
    last line of a successful run — everything written, and then an error. Naming
    the rule here means the next journal field cannot reintroduce it.

    Read with the AST rather than a regex: a text search for the extra dict runs
    past its closing brace and starts reporting the node's OUTPUT keys, where
    ``created`` is legitimate and part of the contract. The first version of this
    test did exactly that and failed on correct code.
    """
    import ast

    reserved = set(logging.LogRecord("n", logging.INFO, "p", 1, "m", None, None).__dict__) | {
        "message",
        "asctime",
    }
    tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text())
    checked = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "extra" or not isinstance(kw.value, ast.Dict):
                continue
            checked += 1
            keys = {k.value for k in kw.value.keys if isinstance(k, ast.Constant)}
            clash = sorted(keys & reserved)
            assert not clash, f"reserved LogRecord field(s) in extra: {clash}"
    assert checked, "no extra= dict was inspected — the walk is wrong"


def test_one_person_split_across_two_speaker_handles_is_one_entity() -> None:
    """Diarization split Jordan Ellery into SPEAKER_00 and SPEAKER_01 in a dev deployment, and the node
    created two person entities one second apart — the second before the index could
    return the first to the name search. The name already resolved in this run decides."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Jordan Ellery", "SPEAKER_00")],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Jordan Ellery", "SPEAKER_01")],
            "topics": [],
            "locations": [],
        },
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert [p["body"]["name"] for p in personas] == ["Jordan Ellery"]


def test_two_different_names_on_two_handles_stay_two_people() -> None:
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Jordan Ellery", "SPEAKER_00"),
                _participant("Erin Cho", "SPEAKER_01"),
            ],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert sorted(p["body"]["name"] for p in personas) == ["Erin Cho", "Jordan Ellery"]


def test_every_link_carries_the_same_produced_by_as_the_entities() -> None:
    """An asset->entity edge and an entity->entity edge are this run's work, from the
    same calls that named their ends — stamped like the entities (1.1.1). In a dev deployment
    the asset 'mentions' links were the one unstamped artefact a run left."""
    http = FakeHttp()
    ctx = _ctx(http, _preset_with_asset_edge())
    ctx.node_run_id = "nr-collect"
    interviews = [
        {"participants": [_participant("Tom Bertram", "SPEAKER_10")], "topics": [], "locations": []}
    ]
    inputs = NodeInput(
        data=_analysis(interviews),
        generation=[
            {
                "role": "analyze-text",
                "invocationId": "inv-dialogue",
                "assurance": "asserted",
                "hops": 1,
                "model": {"kind": "model", "id": "bedrock/claude", "nameAtWrite": "Claude"},
                "prompt": {"kind": "prompt", "id": "01P", "version": 1, "nameAtWrite": "Dialogue"},
            }
        ],
    )
    handler.__wrapped__(ctx, inputs)

    creates = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert creates[0]["body"]["producedBy"]["runId"] == "nr-collect"
    assert len(http.edges) == 1
    produced_by = http.edges[0]["body"]["producedBy"]
    assert produced_by == creates[0]["body"]["producedBy"]
    assert [c["invocationId"] for c in produced_by["contributions"]] == ["inv-dialogue"]
    assert produced_by["contributions"][0]["hops"] == 2


def test_a_caption_corrected_host_is_not_also_a_mention() -> None:
    """The measured leak 1.1.2 fixes.

    The host spoke as "Tom Bertram"; the lower-third caption read "TOM BERTRAND", so
    merge-onscreen-names corrected the PARTICIPANT to "Tom Bertrand" and kept the
    spoken form as an alias. The programme opening named him aloud, so the
    extraction also listed "Tom Bertram" among the mentions. Names alone did not
    match, the mention resolved to the host through his alias, and he gained a
    "mentions" edge on his own show.
    """
    http = FakeHttp()
    segments = [
        {
            "participants": [],
            "mentioned_people": [{"name": "Tom Bertram", "name_as_spoken": "Tom Bertram"}],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Tom Bertrand", "SPEAKER_11", spoken="Tom Bertram")],
            "mentioned_people": [],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Tom Bertrand"]
    assert [e for e in http.edges if e["body"]["relationshipType"] == "mentions"] == []
    assert out.data["skipped_excluded"] == 1


def test_a_mention_resolving_to_a_participant_entity_gets_no_asset_edge() -> None:
    """Different spelling, same person, learned on an EARLIER asset.

    Nothing in this asset's participant list spells "Joey M.", so the name check
    cannot exclude it — but the entity search resolves it to the host, whom this
    run already collected as a participant. The resolved id is the stronger
    signal: the redundant "mentions" edge is dropped, the entity is not touched.
    """
    host = {
        "entityId": "ent-host",
        "entityTypeId": "person",
        "name": "Tom Bertrand",
        "aliases": ["Tom Bertram", "Joey M."],
        "externalIds": {},
    }
    http = FakeHttp(search_results={"Tom Bertrand": [host], "Joey M.": [host]})
    segments = [
        {
            "participants": [_participant("Tom Bertrand", "SPEAKER_11")],
            "mentioned_people": [
                {"name": "Joey M.", "name_as_spoken": "Joey M."},
                {"name": "Dale Hendry", "name_as_spoken": "Dale Hendry"},
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(
        _ctx(http, _resolve_people(_PRESET)), NodeInput(data=_analysis(segments))
    )

    mention_targets = [
        e["body"]["targetEntityId"]
        for e in http.edges
        if e["body"]["relationshipType"] == "mentions"
    ]
    assert "ent-host" not in mention_targets
    assert len(mention_targets) == 1  # Dale Hendry still gets his edge
    assert out.data["skipped_excluded"] == 1
    assert out.data["lookup"]["mentionedPersona"]["joey m."]["entity_id"] == "ent-host"


def test_an_organization_sharing_the_participant_list_is_not_an_exclusion_source() -> None:
    """The organization spec also walks ``participants``; its ids must never be
    treated as people the mention list should defer to."""
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("June Hartwell", "SPEAKER_03", affiliation="Northwind")],
            "mentioned_people": [{"name": "Northwind", "name_as_spoken": "Northwind"}],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    names = {p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"}
    assert "Northwind" in names


# ---------------------------------------------------------------------------
# extra external ids written beside the primary one
# ---------------------------------------------------------------------------


def _celebrity_spec(**overrides: Any) -> dict[str, Any]:
    """A spec shaped like the episodic pipeline's: one Person per public figure,
    keyed on the provider's stable celebrity id, with the provider's Wikidata item
    stated alongside."""
    spec: dict[str, Any] = {
        "key": "person",
        "entityTypeId": "person",
        "itemsPath": "named_clusters",
        "namePath": "name",
        "externalIdKey": "medialake:celebrity",
        "externalIdTemplate": "rekognition:celebrity:{celebrity_id}",
        "additionalExternalIds": {"wikidata": "wikidata_qid"},
    }
    spec.update(overrides)
    return {"sourcePath": "", "listPath": "", "failOnEmpty": False, "collect": [spec]}


def _named(name: str, celebrity_id: str, qid: str = "") -> dict[str, Any]:
    return {
        "cluster_id": "cl-0000",
        "name": name,
        "celebrity_id": celebrity_id,
        "wikidata_qid": qid,
    }


def _created_person(http: FakeHttp) -> dict[str, Any]:
    posts = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert len(posts) == 1, f"expected one create, got {len(posts)}"
    return posts[0]["body"]


class TestAdditionalExternalIds:
    """Why this exists: a STATED identity a downstream node can act on.

    `resolve-person-portrait` resolves a Person against Wikidata BY NAME and refuses a
    name two humans share as `ambiguous` — measured on real material, that is exactly
    what happened to Rhys Sutton while Elara Lenoir (a rarer name) got her portrait. A
    stated `wikidata:Q…` external id short-circuits that node's three identity gates,
    and the provider hands the QID over on every recognised face. So the pipeline can
    state the identity instead of making the portrait node guess at it.
    """

    def test_the_extra_id_is_written_beside_the_primary(self) -> None:
        http = FakeHttp()
        handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(data={"named_clusters": [_named("Rhys Sutton", "3AE9xu9k", "Q2139900")]}),
        )
        assert _created_person(http)["externalIds"] == {
            "medialake:celebrity": "rekognition:celebrity:3AE9xu9k",
            "wikidata": "Q2139900",
        }

    def test_an_empty_value_is_DROPPED_not_written_blank(self) -> None:
        """`wikidata: ""` is not a weaker claim about identity, it is a false one — and
        the consumer gate would act on it."""
        http = FakeHttp()
        handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(data={"named_clusters": [_named("Jane Doe", "1JANE", "")]}),
        )
        ext = _created_person(http)["externalIds"]
        assert ext == {"medialake:celebrity": "rekognition:celebrity:1JANE"}
        assert "wikidata" not in ext

    def test_a_path_that_resolves_to_nothing_is_dropped(self) -> None:
        http = FakeHttp()
        handler.__wrapped__(
            _ctx(http, _celebrity_spec(additionalExternalIds={"wikidata": "absent_field"})),
            NodeInput(data={"named_clusters": [_named("Jane Doe", "1JANE", "Q1")]}),
        )
        assert "wikidata" not in _created_person(http)["externalIds"]

    def test_the_PRIMARY_wins_a_namespace_collision(self) -> None:
        """Otherwise which one lands would depend on dict order."""
        http = FakeHttp()
        handler.__wrapped__(
            _ctx(
                http,
                _celebrity_spec(additionalExternalIds={"medialake:celebrity": "wikidata_qid"}),
            ),
            NodeInput(data={"named_clusters": [_named("Jane Doe", "1JANE", "Q1")]}),
        )
        assert _created_person(http)["externalIds"] == {
            "medialake:celebrity": "rekognition:celebrity:1JANE"
        }

    def test_identity_still_belongs_to_the_PRIMARY_alone(self) -> None:
        """Two clusters of the same figure are ONE person — decided by the primary id.
        Had the extra id joined that decision, two figures sharing a secondary link
        would merge, which is the expensive direction of error."""
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(
                data={
                    "named_clusters": [
                        _named("Rhys Sutton", "3AE9xu9k", "Q2139900"),
                        {
                            "cluster_id": "cl-0001",
                            "name": "Rhys Sutton",
                            "celebrity_id": "3AE9xu9k",
                            "wikidata_qid": "Q2139900",
                        },
                    ]
                }
            ),
        )
        assert out.data["created"] == 1

    def test_two_figures_sharing_a_secondary_id_stay_distinct(self) -> None:
        """The failure the exclusion from `identity` prevents, stated directly."""
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(
                data={
                    "named_clusters": [
                        _named("Jane Doe", "1JANE", "Q999"),
                        {
                            "cluster_id": "cl-0001",
                            "name": "John Roe",
                            "celebrity_id": "2JOHN",
                            "wikidata_qid": "Q999",
                        },
                    ]
                }
            ),
        )
        assert out.data["created"] == 2

    def test_a_spec_without_the_field_behaves_exactly_as_1_0_0(self) -> None:
        """The addition is opt-in: an existing spec must produce a byte-identical body."""
        http = FakeHttp()
        spec = _celebrity_spec()
        spec["collect"][0].pop("additionalExternalIds")
        handler.__wrapped__(
            _ctx(http, spec),
            NodeInput(data={"named_clusters": [_named("Jane Doe", "1JANE", "Q1")]}),
        )
        assert _created_person(http)["externalIds"] == {
            "medialake:celebrity": "rekognition:celebrity:1JANE"
        }

    def test_an_extra_id_with_no_primary_declared_is_still_written(self) -> None:
        """A spec may state an identity without owning a namespace of its own; the
        entity then keys on the folded name, exactly as it did before."""
        http = FakeHttp()
        spec = _celebrity_spec()
        spec["collect"][0].pop("externalIdKey")
        spec["collect"][0].pop("externalIdTemplate")
        handler.__wrapped__(
            _ctx(http, spec),
            NodeInput(data={"named_clusters": [_named("Jane Doe", "1JANE", "Q42")]}),
        )
        assert _created_person(http)["externalIds"] == {"wikidata": "Q42"}


# ---------------------------------------------------------------------------
# The declared output_schema holds against the real handler (both directions)
# ---------------------------------------------------------------------------

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestTheDeclarationMatchesTheHandler:
    """1.1.0 declares an `output_schema` where 1.0.0 declared none, and it had to.

    An empty schema is not a neutral default: G15 cannot check any reference into the
    version and fails them unless it sits on a frozen backlog — and cutting a new
    version takes it off that list. Seven shipped pipelines read
    `{{nodes.*.output.lookup}}` from this node, so the declaration is what keeps those
    references checkable.
    """

    def test_a_collecting_run_emits_exactly_what_is_declared(self) -> None:
        http = FakeHttp()
        result = handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(data={"named_clusters": [_named("Rhys Sutton", "3AE9xu9k", "Q2139900")]}),
        )
        assert_output_matches_manifest(
            result.data,
            _MANIFEST,
            label="collected",
            absent_ok=["excluded_resolved", "merge_reviews"],
        )

    def test_a_run_that_collected_nobody_emits_the_same_shape(self) -> None:
        """An asset with no recognised figures is a legitimate result under
        `failOnEmpty: false`, and the output must not change shape for it."""
        http = FakeHttp()
        result = handler.__wrapped__(
            _ctx(http, _celebrity_spec()), NodeInput(data={"named_clusters": []})
        )
        assert result.data["created"] == 0
        assert_output_matches_manifest(
            result.data, _MANIFEST, label="empty", absent_ok=["excluded_resolved", "merge_reviews"]
        )


# ---------------------------------------------------------------------------
# writes go through the entity batch client
# ---------------------------------------------------------------------------


def _many_people(count: int) -> tuple[dict[str, Any], dict[str, Any]]:
    config = {
        "listPath": "i",
        "collect": [
            {
                "key": "person",
                "entityTypeId": "person",
                "namePath": "n",
                "resolver": "node",
                "assetEdge": {"relationshipType": "appearsIn"},
            }
        ],
        "assetId": "asset-1",
    }
    return config, {"i": [{"n": f"Person {i}"} for i in range(count)]}


def _run_ctx(http: FakeHttp, config: dict[str, Any], run: str = "nr-9") -> NodeContext:
    ctx = _ctx(http, config)
    ctx.node_run_id = run
    ctx.step_name = "Collect"
    return ctx


def test_creates_and_links_are_batched_in_order_with_the_run() -> None:
    config, data = _many_people(3)
    http = FakeHttp()
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    kinds = [[op["type"] for op in b["operations"]] for b in http.batches]
    assert kinds == [["create"] * 3, ["addAssetRelationship"] * 3]
    assert all(b["run"] == {"runId": "nr-9"} for b in http.batches)
    assert all("producedBy" not in op["payload"] for b in http.batches for op in b["operations"])
    # The links point at the ids the creates returned, not at a placeholder.
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["ent-1", "ent-2", "ent-3"]
    assert {r["entity_id"] for r in out.data["lookup"]["person"].values()} == {
        "ent-1",
        "ent-2",
        "ent-3",
    }
    assert out.data["created"] == 3 and out.data["asset_edges"] == 3


def test_a_long_list_is_chunked_at_one_hundred_with_stable_batch_ids() -> None:
    config, data = _many_people(250)
    first, second = FakeHttp(), FakeHttp()
    handler.__wrapped__(_run_ctx(first, config), NodeInput(data=data))
    handler.__wrapped__(_run_ctx(second, config), NodeInput(data=data))
    assert [len(b["operations"]) for b in first.batches] == [100, 100, 50, 100, 100, 50]
    ids = [b["batchId"] for b in first.batches]
    assert len(set(ids)) == 6
    assert ids == [b["batchId"] for b in second.batches]
    assert len(first.edges) == 250
    assert first.edges[249]["body"]["targetEntityId"] == "ent-250"


def test_a_rejected_create_fails_the_node_with_the_table_and_writes_no_links() -> None:
    class Rejecting(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["payload"].get("name") == "Person 1":
                return {
                    "status": "rejected",
                    "error": {"code": "VALIDATION_ERROR", "message": "name is not allowed"},
                }
            return None

    config, data = _many_people(3)
    http = Rejecting()
    with pytest.raises(EntityBatchFailed) as caught:
        handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    bad = [r for r in caught.value.table if r["status"] == "rejected"]
    assert len(bad) == 1
    assert (bad[0]["operation"], bad[0]["code"]) == ("create", "VALIDATION_ERROR")
    assert "name is not allowed" in bad[0]["cause"]
    assert http.edges == [], "no link is written after a failed entity batch"


def test_unattempted_creates_are_resubmitted_then_fail_when_they_never_run() -> None:
    class Stalled(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["payload"].get("name") == "Person 2":
                return {"status": "notAttempted"}
            return None

    config, data = _many_people(3)
    http = Stalled()
    with pytest.raises(EntityBatchIncomplete) as caught:
        handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    assert [len(b["operations"]) for b in http.batches] == [3, 1, 1]
    assert [r["status"] for r in caught.value.table] == ["applied", "applied", "notAttempted"]


def test_unattempted_creates_that_run_on_resubmit_still_link_correctly() -> None:
    class Once(FakeHttp):
        stalled = False

        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["payload"].get("name") == "Person 0" and not self.stalled:
                self.stalled = True
                return {"status": "notAttempted"}
            return None

    config, data = _many_people(2)
    http = Once()
    http.stalled = False
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    assert [len(b["operations"]) for b in http.batches] == [2, 1, 2]
    assert out.data["created"] == 2 and len(http.edges) == 2


def test_a_replayed_link_counts_as_existing() -> None:
    class Replaying(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] == "addAssetRelationship":
                return {"status": "replayed", "result": {}}
            return None

    config, data = _many_people(2)
    out = handler.__wrapped__(_run_ctx(Replaying(), config), NodeInput(data=data))
    assert out.data["asset_edges"] == 0 and out.data["asset_edges_existing"] == 2


def test_nothing_to_create_and_nothing_to_link_sends_no_request() -> None:
    config = {
        "listPath": "i",
        "collect": [
            {"key": "person", "entityTypeId": "person", "namePath": "n", "resolution": "resolve"}
        ],
    }
    http = FakeHttp(
        search_results={"Ann": [{"entityId": "e-1", "name": "Ann", "entityTypeId": "person"}]}
    )
    handler.__wrapped__(_run_ctx(http, config), NodeInput(data={"i": [{"n": "Ann"}]}))
    assert http.batches == []


# ---------------------------------------------------------------------------
# resolve-entities 1.0.0 — identity keys, resolution policy, outcomes, edges: skip
# ---------------------------------------------------------------------------


class ConvergingHttp(FakeHttp):
    """A batch that answers creates like the Entity Service: a reused mintKey existed."""

    def __init__(self, *a: Any, merged: dict[str, str] | None = None, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.keys: dict[str, str] = {}
        self.merged = merged or {}

    def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
        key = op["payload"].get("mintKey") if op["type"] == "create" else None
        if not key:
            return None
        if key in self.merged:
            result = {"entityId": "ent-survivor", "existed": True, "resolvedFrom": self.merged[key]}
            return {"status": "applied", "result": result}
        if key in self.keys:
            return {"status": "applied", "result": {"entityId": self.keys[key], "existed": True}}
        self._next_id += 1
        self.keys[key] = f"ent-{self._next_id}"
        self.posts.append({"url": "create", "body": op["payload"]})
        return {"status": "applied", "result": {"entityId": self.keys[key], "coreVersion": 1}}


def _people(entries: list[dict[str, Any]], **spec: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    config = {
        "listPath": "items",
        "collect": [
            {
                "key": "person",
                "entityTypeId": "person",
                "namePath": "name",
                "resolver": "node",
                **spec,
            }
        ],
    }
    return config, {"items": entries}


def _records(out) -> list[dict[str, Any]]:
    seen, rows = set(), []
    for record in out.data["lookup"]["person"].values():
        if id(record) not in seen:
            seen.add(id(record))
            rows.append(record)
    return rows


def _creates(http) -> list[dict[str, Any]]:
    return [b for b in http.batches for o in b["operations"] if o["type"] == "create"]


def test_every_create_carries_the_identity_key() -> None:
    config = {
        "listPath": "items",
        "collect": [{"key": "topic", "entityTypeId": "topic", "namePath": "name"}],
    }
    http = FakeHttp()
    handler.__wrapped__(_run_ctx(http, config), NodeInput(data={"items": [{"name": "Politics"}]}))
    (op,) = [o for b in http.batches for o in b["operations"]]
    assert op["payload"]["mintKey"] == "identity:v1:topic:name:politics"


def test_a_second_run_converges_through_the_key_not_the_search() -> None:
    """The search found nothing (index lag); the key still returns the first entity."""
    config = {
        "listPath": "items",
        "collect": [{"key": "topic", "entityTypeId": "topic", "namePath": "name"}],
    }
    http = ConvergingHttp()
    first = handler.__wrapped__(
        _run_ctx(http, config, run="r1"), NodeInput(data={"items": [{"name": "Trade"}]})
    )
    second = handler.__wrapped__(
        _run_ctx(http, config, run="r2"), NodeInput(data={"items": [{"name": "trade"}]})
    )
    a = first.data["lookup"]["topic"]["trade"]
    b = second.data["lookup"]["topic"]["trade"]
    assert a["entity_id"] == b["entity_id"]
    assert a["resolution"]["outcome"] == "created" and a["resolution"]["resolved"] is False
    assert b["resolution"]["outcome"] == "converged" and b["resolution"]["resolved"] is True
    assert second.data["resolution_counts"] == {"converged": 1}


def test_a_merged_identity_resolves_to_the_survivor() -> None:
    config = {
        "listPath": "items",
        "collect": [{"key": "topic", "entityTypeId": "topic", "namePath": "name"}],
    }
    http = ConvergingHttp(merged={"identity:v1:topic:name:trade": "ent-old"})
    out = handler.__wrapped__(
        _run_ctx(http, config), NodeInput(data={"items": [{"name": "Trade"}]})
    )
    record = out.data["lookup"]["topic"]["trade"]
    assert record["entity_id"] == "ent-survivor"
    assert record["resolution"]["outcome"] == "merged_redirect"
    assert record["resolution"]["resolvedFrom"] == "ent-old"


def test_same_name_people_with_different_affiliations_stay_two() -> None:
    """R12: two John Smiths at different companies are two people, across runs too."""
    http = ConvergingHttp()
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Acme"}], corroborateWith=["affiliation"]
    )
    a = handler.__wrapped__(_run_ctx(http, config, run="r1"), NodeInput(data=data))
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Globex"}], corroborateWith=["affiliation"]
    )
    b = handler.__wrapped__(_run_ctx(http, config, run="r2"), NodeInput(data=data))
    config, data = _people(
        [{"name": "john smith", "affiliation": "ACME"}], corroborateWith=["affiliation"]
    )
    c = handler.__wrapped__(_run_ctx(http, config, run="r3"), NodeInput(data=data))
    ids = [_records(o)[0]["entity_id"] for o in (a, b, c)]
    assert ids[0] != ids[1] and ids[0] == ids[2]
    assert _records(c)[0]["resolution"]["basis"] == "name+affiliation"
    # The corroborating value is stored so later runs can compare against it.
    first_create = _creates(http)[0]["operations"][0]["payload"]
    assert first_create["metadata"]["affiliation"] == "Acme"


def test_a_same_name_stranger_found_by_search_is_not_reused() -> None:
    stranger = {
        "entityId": "ent-stranger",
        "entityTypeId": "person",
        "name": "John Smith",
        "metadata": {"affiliation": "Globex"},
    }
    http = FakeHttp(search_results={"John Smith": [stranger]})
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Acme"}], corroborateWith=["affiliation"]
    )
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    record = _records(out)[0]
    assert record["entity_id"] != "ent-stranger"
    assert out.data["matched"] == 0 and out.data["created"] == 1


def test_a_corroborated_person_found_by_search_is_reused() -> None:
    known = {
        "entityId": "ent-known",
        "entityTypeId": "person",
        "name": "John Smith",
        "metadata": {"profile": {"affiliation": "acme"}},
    }
    http = FakeHttp(search_results={"John Smith": [known]})
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Acme"}], corroborateWith=["affiliation"]
    )
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    record = _records(out)[0]
    assert record["entity_id"] == "ent-known"
    assert record["resolution"] == {
        "outcome": "matched_exact",
        "resolved": True,
        "basis": "name+affiliation",
        "identityKey": "identity:v1:person:name+affiliation:john smith|acme",
    }


def test_a_corroborated_person_ranked_below_same_name_strangers_is_still_reused() -> None:
    """A common name returns several same-name entities. Live, four mention-only people
    with no affiliation ranked above the affiliated one; only the first exact hit was
    checked, it was refused as uncorroborated, and a second programme created a twin of a
    person it should have joined. Every exact hit is now checked against the policy."""
    strangers = [
        {"entityId": f"ent-mention-{i}", "entityTypeId": "person", "name": "John Smith"}
        for i in range(4)
    ]
    globex = {
        "entityId": "ent-globex",
        "entityTypeId": "person",
        "name": "John Smith",
        "metadata": {"affiliation": "Globex"},
    }
    known = {
        "entityId": "ent-known",
        "entityTypeId": "person",
        "name": "John Smith",
        "metadata": {"affiliation": "Acme"},
    }
    http = FakeHttp(search_results={"John Smith": [*strangers, globex, known]})
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Acme"}], corroborateWith=["affiliation"]
    )
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    record = _records(out)[0]
    assert record["entity_id"] == "ent-known"
    assert record["resolution"]["outcome"] == "matched_exact"
    assert out.data["created"] == 0


def test_same_name_strangers_alone_are_still_never_reused() -> None:
    strangers = [
        {"entityId": "ent-mention", "entityTypeId": "person", "name": "John Smith"},
        {
            "entityId": "ent-globex",
            "entityTypeId": "person",
            "name": "John Smith",
            "metadata": {"affiliation": "Globex"},
        },
    ]
    http = FakeHttp(search_results={"John Smith": strangers})
    config, data = _people(
        [{"name": "John Smith", "affiliation": "Acme"}], corroborateWith=["affiliation"]
    )
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    assert _records(out)[0]["entity_id"] not in {"ent-mention", "ent-globex"}
    assert out.data["created"] == 1


def test_a_person_with_nothing_to_corroborate_is_created_and_flagged() -> None:
    known = {"entityId": "ent-known", "entityTypeId": "person", "name": "John Smith"}
    http = FakeHttp(search_results={"John Smith": [known]})
    config, data = _people([{"name": "John Smith"}])
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    record = _records(out)[0]
    assert record["entity_id"] != "ent-known"
    assert record["resolution"]["outcome"] == "uncorroborated"
    assert record["resolution"]["identityKey"] is None
    (op,) = [o for b in http.batches for o in b["operations"]]
    assert "mintKey" not in op["payload"]  # the batch derives a run-scoped key
    assert out.data["resolution_counts"] == {"uncorroborated": 1}


def test_create_policy_never_searches() -> None:
    http = FakeHttp()
    config = {
        "listPath": "items",
        "collect": [
            {"key": "t", "entityTypeId": "topic", "namePath": "name", "resolution": "create"}
        ],
    }
    handler.__wrapped__(_run_ctx(http, config), NodeInput(data={"items": [{"name": "x"}]}))
    assert [g for g in http.gets if "q" in g["params"]] == []


def test_a_bad_policy_fails_before_any_request() -> None:
    http = FakeHttp()
    config = {
        "listPath": "items",
        "collect": [
            {"key": "t", "entityTypeId": "topic", "namePath": "name", "resolution": "merge"}
        ],
    }
    with pytest.raises(ValueError, match="resolution"):
        handler.__wrapped__(_run_ctx(http, config), NodeInput(data={"items": [{"name": "x"}]}))
    assert http.gets == [] and http.batches == []


def test_edges_skip_resolves_without_linking() -> None:
    config = _preset_with_asset_edge()
    config["edges"] = "skip"
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Ann Example", "SPEAKER_00", affiliation="Acme")],
            "topics": [{"category": "Politics"}],
            "locations": [{"name": "Lyon"}],
            "mentioned_people": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_analysis(segments)))
    assert http.edges == []
    assert out.data["asset_edges"] == 0 and out.data["entity_edges"] == 0
    assert out.data["lookup"]["topic"]


def test_edges_mode_is_validated() -> None:
    config, data = _people([{"name": "x"}])
    config["edges"] = "later"
    with pytest.raises(ValueError, match="edges"):
        handler.__wrapped__(_run_ctx(FakeHttp(), config), NodeInput(data=data))


def test_the_preset_corroborates_speakers_on_affiliation() -> None:
    persona = next(s for s in _PRESET["collect"] if s["key"] == "persona")
    assert persona["resolution"] == "corroborate" and persona["corroborateWith"] == ["affiliation"]


# ===========================================================================
# a contested speaker id goes to the claimant with transcript evidence
# ===========================================================================


_EVIDENCE = ["name_as_spoken", "name_evidence_sentence_id", "name_origin"]
_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_evening_merge_items.json"


class RecordingHttp(FakeHttp):
    """FakeHttp that also keeps every request, GET and POST, in one ordered list."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.requests: list[tuple[str, str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        self.requests.append(("GET", url, copy.deepcopy(params or {})))
        return super().get(url, params)

    def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        self.requests.append(("POST", url, copy.deepcopy(json or {})))
        return super().post(url, json)


def _voice(name: str | None, speaker: str, **fields: Any) -> dict[str, Any]:
    """A participant with no transcript evidence unless a field says otherwise."""
    return {"name": name, "speaker_id": speaker, **fields}


def _persona_spec(**extra: Any) -> dict[str, Any]:
    """The persona and organisation specs of the web-verified lower-third body."""
    persona = {
        "key": "persona",
        "entityTypeId": "person",
        "itemsPath": "participants",
        "namePath": "name",
        "aliasPaths": ["name_as_spoken", "name_on_screen", "name_before_web"],
        "externalIdKey": "medialake:voice",
        "externalIdTemplate": "{assetId}:{speaker_id}",
        "metadataPaths": {"sortName": "name"},
        "unverifiedWhenPath": "name_spelling_corrected",
        "unverifiedMetadata": {"description": "Spelling normalised by the extraction model."},
        "entityEdges": [
            {
                "relationshipType": "affiliated-with",
                "targetKey": "organization",
                "targetNamePath": "affiliation",
                "metadata": {"evidenceModality": "text"},
                "metadataPaths": {"role": "role"},
            }
        ],
        **extra,
    }
    organization = {
        "key": "organization",
        "entityTypeId": "organization",
        "itemsPath": "participants",
        "namePath": "affiliation",
    }
    return {
        "sourcePath": "",
        "listPath": "items",
        "failOnEmpty": True,
        "collect": [persona, organization],
    }


def _items_data(*participant_lists: list[dict[str, Any]]) -> dict[str, Any]:
    return {"asset_id": "asset-1", "items": [{"participants": ps} for ps in participant_lists]}


def _persons(http: FakeHttp) -> dict[str, dict[str, Any]]:
    return {
        p["body"]["name"]: p["body"]
        for p in http.posts
        if p["body"].get("entityTypeId") == "person" and "/relationships" not in p["url"]
    }


class TestEvidenceHoldsTheId:
    def test_a_strong_claimant_after_weak_ones_holds_the_id(self) -> None:
        http = FakeHttp()
        data = _items_data(
            [_voice("Paula Richardson", "SPEAKER_01", name_on_screen="Paula Richardson")],
            [_voice("Paula Richardson", "SPEAKER_01")],
            [
                _voice(
                    "Tom Bertrand",
                    "SPEAKER_01",
                    name_as_spoken="Tom Bertram",
                    name_evidence_sentence_id=3,
                )
            ],
        )
        out = handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        persons = _persons(http)
        assert persons["Tom Bertrand"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_01"}
        assert persons["Paula Richardson"]["externalIds"] == {}
        assert (
            out.data["conflicts"]
            == [
                {
                    "key": "persona",
                    "external_id": "asset-1:SPEAKER_01",
                    "held_by": "tom bertrand",
                    "also_claimed_by": "Paula Richardson",
                    "resolved_by": "transcript_evidence",
                }
            ]
            * 2
        )

    def test_two_strong_claimants_first_holds(self) -> None:
        http = FakeHttp()
        data = _items_data(
            [_voice("Paula Richardson", "SPEAKER_04", name_as_spoken="Paula Richardson")],
            [_voice("Sandra Whitlock", "SPEAKER_04", name_evidence_sentence_id=296)],
        )
        out = handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert _persons(http)["Paula Richardson"]["externalIds"] == {
            "medialake:voice": "asset-1:SPEAKER_04"
        }
        assert out.data["conflicts"][0]["held_by"] == "paula richardson"
        assert out.data["conflicts"][0]["resolved_by"] == "first_claim"

    def test_two_weak_claimants_first_holds(self) -> None:
        http = FakeHttp()
        data = _items_data([_voice("Anna One", "S1")], [_voice("Bella Two", "S1")])
        out = handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert _persons(http)["Anna One"]["externalIds"] == {"medialake:voice": "asset-1:S1"}
        assert out.data["conflicts"][0]["resolved_by"] == "first_claim"

    @pytest.mark.parametrize("blank", ["", "   ", None, [], False])
    def test_a_blank_evidence_value_is_no_evidence(self, blank: Any) -> None:
        http = FakeHttp()
        data = _items_data(
            [_voice("Anna One", "S1")],
            [_voice("Bella Two", "S1", name_as_spoken=blank)],
        )
        handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert _persons(http)["Anna One"]["externalIds"] == {"medialake:voice": "asset-1:S1"}

    def test_sentence_zero_is_evidence(self) -> None:
        http = FakeHttp()
        data = _items_data(
            [_voice("Anna One", "S1")],
            [_voice("Bella Two", "S1", name_evidence_sentence_id=0)],
        )
        handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert _persons(http)["Bella Two"]["externalIds"] == {"medialake:voice": "asset-1:S1"}

    def test_a_merge_fill_counts_as_evidence(self) -> None:
        """merge-onscreen-names 1.3.0 marks a transcript-derived fill with name_origin."""
        http = FakeHttp()
        data = _items_data(
            [_voice("Paula Richardson", "S1")],
            [_voice("Tom Bertrand", "S1", name_origin="presenter")],
        )
        handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert _persons(http)["Tom Bertrand"]["externalIds"] == {"medialake:voice": "asset-1:S1"}

    def test_a_shortened_name_is_not_moved_by_evidence(self) -> None:
        """The holder is the same person as the first claimant: nothing was contested."""
        http = FakeHttp()
        data = _items_data(
            [_voice("Haylee", "S0")],
            [_voice("Haylee Ryons", "S0", name_as_spoken="Haylee Ryons")],
            [_voice("Bella Two", "S0")],
        )
        out = handler.__wrapped__(
            _ctx(http, _persona_spec(claimEvidencePaths=_EVIDENCE)), NodeInput(data=data)
        )
        assert [c["resolved_by"] for c in out.data["conflicts"]] == ["first_claim"]

    @pytest.mark.parametrize("bad", ["name_as_spoken", [""], ["  "], [1], {"a": "b"}, None])
    def test_a_malformed_option_is_fatal_before_any_call(self, bad: Any) -> None:
        http = RecordingHttp()
        config = _persona_spec()
        # On the SECOND spec, so a late check would already have called the service.
        config["collect"][1]["claimEvidencePaths"] = bad
        data = _items_data([_voice("Anna One", "S1", affiliation="Corp One")])
        with pytest.raises(ValueError, match="'organization': claimEvidencePaths"):
            handler.__wrapped__(_ctx(http, config), NodeInput(data=data))
        assert http.requests == []

    def test_resolved_by_only_for_a_spec_that_declares_the_option(self) -> None:
        http = FakeHttp()
        data = _items_data([_voice("Anna One", "S1")], [_voice("Bella Two", "S1")])
        out = handler.__wrapped__(_ctx(http, _persona_spec()), NodeInput(data=data))
        assert out.data["conflicts"] == [
            {
                "key": "persona",
                "external_id": "asset-1:S1",
                "held_by": "anna one",
                "also_claimed_by": "Bella Two",
            }
        ]

    def test_the_journal_counts_conflicts_resolved_by_evidence(self, caplog) -> None:
        data = _items_data(
            [_voice("Paula Richardson", "S1")],
            [_voice("Tom Bertrand", "S1", name_as_spoken="Tom Bertram")],
        )
        for config, expected in (
            (_persona_spec(claimEvidencePaths=_EVIDENCE), 1),
            (_persona_spec(), 0),
        ):
            caplog.clear()
            with caplog.at_level(logging.INFO, logger="test-resolve-entities"):
                handler.__wrapped__(_ctx(FakeHttp(), config), NodeInput(data=copy.deepcopy(data)))
            records = [r for r in caplog.records if r.getMessage() == "RESOLVE_ENTITIES_RESOLVED"]
            assert [r.conflicts_resolved_by_evidence for r in records] == [expected]


class TestAnUncorroboratedPersonIsKeyedToTheAsset:
    """Found re-running the routed lower-third on one asset: every person named only in
    passing (no affiliation) was created again by the second run, 19 of 42 people on a
    real programme, because an unkeyed create cannot converge."""

    def _run(self, asset_id: str):
        interviews = [
            {
                "participants": [],
                "mentioned_people": [{"name": "Nina Hadley"}],
                "topics": [],
                "locations": [],
            }
        ]
        config = _node_resolver(_PRESET)
        config["assetId"] = asset_id
        http = RecordingHttp()
        out = handler_module.handler.__wrapped__(
            _ctx(http, config), NodeInput(data=_analysis(interviews))
        )
        creates = [
            op["payload"]
            for r in http.requests
            if len(r) > 2 and isinstance(r[2], dict)
            for op in r[2].get("operations") or []
            if op.get("type") == "create"
        ]
        return out.data, creates

    def test_the_create_names_the_asset_in_its_key(self) -> None:
        out, creates = self._run("asset-1")
        [record] = out["lookup"]["mentionedPersona"].values()
        assert record["resolution"]["outcome"] == "uncorroborated"
        assert record["resolution"]["resolved"] is False
        assert record["resolution"]["basis"] == "name+asset"
        key = "identity:v1:person:name+asset:nina hadley|asset-1"
        assert record["resolution"]["identityKey"] == key
        assert [c.get("mintKey") for c in creates if c["name"] == "Nina Hadley"] == [key]

    def test_another_asset_gets_its_own_person(self) -> None:
        _, one = self._run("asset-1")
        _, two = self._run("asset-2")
        keys = {c["mintKey"] for c in one + two if c["name"] == "Nina Hadley"}
        assert len(keys) == 2


class TestWithoutClaimEvidencePaths:
    def test_two_guests_on_one_handle_is_a_conflict(self) -> None:
        interviews = [
            {
                "participants": [_participant("Paula Richardson", "SPEAKER_00")],
                "topics": [],
                "locations": [],
            },
            {
                "participants": [_participant("Sandra Whitlock", "SPEAKER_00")],
                "topics": [],
                "locations": [],
            },
        ]
        http = RecordingHttp()
        out = handler_module.handler.__wrapped__(
            _ctx(http, _node_resolver(dict(_PRESET))), NodeInput(data=_analysis(interviews))
        ).data
        assert out["conflicts"]


class TestNorthwind2Conflict:
    """The real 1.2.0 merge output of sample_evening.mp4: five caption-only claims of
    Paula Richardson on the co-anchor's SPEAKER_01, then one claim of Tom Bertrand
    from his own words."""

    def _run(self, config: dict[str, Any]):
        http = FakeHttp()
        items = json.loads(_FIXTURE.read_text())["items"]
        out = handler.__wrapped__(
            _ctx(http, config), NodeInput(data={"asset_id": "asset-1", "items": items})
        )
        return out.data, _persons(http)

    def test_the_fixture_is_the_real_merge_output(self) -> None:
        items = json.loads(_FIXTURE.read_text())["items"]
        on_01 = [
            p["name"] for it in items for p in it["participants"] if p["speaker_id"] == "SPEAKER_01"
        ]
        assert (
            on_01
            == ["Paula Richardson", "Paula Richardson", "Tom Bertrand"] + ["Paula Richardson"] * 3
        )

    def test_with_the_option_the_co_anchor_holds_his_id(self) -> None:
        out, persons = self._run(_persona_spec(claimEvidencePaths=_EVIDENCE))
        assert persons["Tom Bertrand"]["externalIds"]["medialake:voice"] == "asset-1:SPEAKER_01"
        on_01 = [c for c in out["conflicts"] if c["external_id"] == "asset-1:SPEAKER_01"]
        assert on_01
        assert all(
            c
            == {
                "key": "persona",
                "external_id": "asset-1:SPEAKER_01",
                "held_by": "tom bertrand",
                "also_claimed_by": "Paula Richardson",
                "resolved_by": "transcript_evidence",
            }
            for c in on_01
        )
        # The diarization merge of two guests on SPEAKER_04 is still reported.
        on_04 = [c for c in out["conflicts"] if c["external_id"] == "asset-1:SPEAKER_04"]
        assert [(c["held_by"], c["also_claimed_by"], c["resolved_by"]) for c in on_04] == [
            ("paula richardson", "Sandra Whitlock", "first_claim")
        ]

    def test_without_the_option_it_is_1_2_0_first_come(self) -> None:
        out, persons = self._run(_persona_spec())
        assert persons["Paula Richardson"]["externalIds"]["medialake:voice"] == "asset-1:SPEAKER_01"
        assert "medialake:voice" not in persons["Tom Bertrand"]["externalIds"]
        assert all("resolved_by" not in c for c in out["conflicts"])


# ===========================================================================
# an excluded name still resolves to the excluding list's entity
# ===========================================================================


def _resolving_preset(value: Any = True) -> dict[str, Any]:
    """The shipped preset with resolveExcluded on the mention spec."""
    cfg = copy.deepcopy(_PRESET)
    for spec in cfg["collect"]:
        if spec["key"] == "mentionedPersona":
            spec["excludeMatching"] = {**spec["excludeMatching"], "resolveExcluded": value}
    return cfg


def _mention(name: str, **fields: Any) -> dict[str, Any]:
    return {"name": name, "name_as_spoken": fields.pop("spoken", name), **fields}


def _segments_valdermoor() -> list[dict[str, Any]]:
    """A rundown that names a guest, then the guest's own interview."""
    return [
        {
            "participants": [_participant("Tessa Holden", "SPEAKER_00", affiliation="Northwind")],
            "mentioned_people": [_mention("Clarisse Valdermoor")],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [
                _participant("Clarisse Valdermoor", "SPEAKER_03", affiliation="ECB"),
            ],
            "mentioned_people": [_mention("Clarisse Valdermoor")],
            "topics": [],
            "locations": [],
        },
    ]


def _entity_creates(http: FakeHttp) -> list[dict[str, Any]]:
    return [p["body"] for p in http.posts if "/relationships" not in p["url"]]


class TestResolveExcluded:
    def test_an_excluded_mention_resolves_to_the_participant(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset()), NodeInput(data=_analysis(_segments_valdermoor()))
        ).data
        persona = out["lookup"]["persona"]["clarisse valdermoor"]
        assert out["lookup"]["mentionedPersona"]["clarisse valdermoor"] == persona
        assert out["excluded_resolved"] == 1
        assert out["skipped_excluded"] == 2  # both mention sources stay dropped
        names = [b["name"] for b in _entity_creates(http) if b.get("entityTypeId") == "person"]
        assert names.count("Clarisse Valdermoor") == 1  # one entity, nothing created for her
        # No asset mentions edge for a name that speaks in the programme.
        assert not [
            e for e in http.edges if e["body"].get("targetEntityId") == persona["entity_id"]
        ]

    def test_a_mention_matched_through_an_owner_alias_resolves_to_the_owner(self) -> None:
        segments = [
            {
                "participants": [
                    _participant("Tom Bertrand", "SPEAKER_01", spoken="Tom Bertram"),
                ],
                "mentioned_people": [],
                "topics": [],
                "locations": [],
            },
            {
                "participants": [_participant("Hailey Reinz", "SPEAKER_00")],
                "mentioned_people": [_mention("Tom Bertram")],
                "topics": [],
                "locations": [],
            },
        ]
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset()), NodeInput(data=_analysis(segments))
        ).data
        owner = out["lookup"]["persona"]["tom bertrand"]
        assert out["lookup"]["mentionedPersona"]["tom bertram"] == owner
        assert out["excluded_resolved"] == 1

    def test_a_shared_speaker_id_does_not_send_the_mention_to_the_other_claimant(self) -> None:
        """Measured on SampleShowEp07: Reeder held the speaker id Valdermoor also claimed,
        so resolving the owner by handle sent Valdermoor's mention to Reeder."""
        segments = [
            {
                "participants": [_participant("Rhona Reeder", "SPEAKER_03")],
                "mentioned_people": [],
                "topics": [],
                "locations": [],
            },
            {
                "participants": [_participant("Clarisse Valdermoor", "SPEAKER_03")],
                "mentioned_people": [],
                "topics": [],
                "locations": [],
            },
            {
                "participants": [_participant("Tessa Holden", "SPEAKER_00")],
                "mentioned_people": [_mention("Clarisse Valdermoor"), _mention("Rhona Reeder")],
                "topics": [],
                "locations": [],
            },
        ]
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset()), NodeInput(data=_analysis(segments))
        ).data
        persona, mentions = out["lookup"]["persona"], out["lookup"]["mentionedPersona"]
        assert out["conflicts"]  # the shared id is reported, as in 1.3.0
        assert mentions["clarisse valdermoor"] == persona["clarisse valdermoor"]
        assert mentions["rhona reeder"] == persona["rhona reeder"]
        assert persona["clarisse valdermoor"] != persona["rhona reeder"]

    def test_an_owner_without_a_record_indexes_nothing(self) -> None:
        """An unnamed participant has no record; its spelling cannot be resolved."""
        segments = [
            {
                "participants": [
                    {"name": None, "name_as_spoken": "Clarisse Valdermoor", "speaker_id": "S1"}
                ],
                "mentioned_people": [_mention("Clarisse Valdermoor")],
                "topics": [],
                "locations": [],
            }
        ]
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset()), NodeInput(data=_analysis(segments))
        ).data
        assert "clarisse valdermoor" not in out["lookup"]["mentionedPersona"]
        assert out["excluded_resolved"] == 0
        assert out["skipped_excluded"] == 1

    def test_false_declares_the_option_and_resolves_nothing(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset(False)), NodeInput(data=_analysis(_segments_valdermoor()))
        ).data
        assert "clarisse valdermoor" not in out["lookup"]["mentionedPersona"]
        assert out["excluded_resolved"] == 0

    @pytest.mark.parametrize("value", ["yes", 1, None, ["true"]])
    def test_a_malformed_value_is_fatal_before_any_call(self, value: Any) -> None:
        http = FakeHttp()
        with pytest.raises(ValueError, match="resolveExcluded must be a boolean"):
            handler.__wrapped__(
                _ctx(http, _resolving_preset(value)),
                NodeInput(data=_analysis(_segments_valdermoor())),
            )
        assert http.gets == [] and http.posts == []

    def test_an_organisation_mention_resolves_to_the_affiliation(self) -> None:
        """The web-verified lower-third's organisation specs: Northwind named in
        speech in the item where the anchor states it as her affiliation."""
        config = {
            "sourcePath": "",
            "listPath": "items",
            "failOnEmpty": True,
            "collect": [
                {
                    "key": "organization",
                    "entityTypeId": "organization",
                    "itemsPath": "participants",
                    "namePath": "affiliation",
                },
                {
                    "key": "mentionedOrganization",
                    "entityTypeId": "organization",
                    "itemsPath": "mentioned_organizations",
                    "namePath": "name",
                    "excludeMatching": {
                        "itemsPath": "participants",
                        "namePath": "affiliation",
                        "resolveExcluded": True,
                    },
                    "assetEdge": {"relationshipType": "mentions"},
                },
            ],
        }
        data = {
            "asset_id": "asset-1",
            "items": [
                {
                    "participants": [{"name": "Tessa Holden", "affiliation": "Northwind"}],
                    "mentioned_organizations": [{"name": "Northwind"}, {"name": "Netflix"}],
                }
            ],
        }
        http = FakeHttp()
        out = handler.__wrapped__(_ctx(http, config), NodeInput(data=data)).data
        org = out["lookup"]["organization"]["northwind"]
        assert out["lookup"]["mentionedOrganization"]["northwind"] == org
        assert out["lookup"]["mentionedOrganization"]["netflix"]["entity_id"] != org["entity_id"]
        orgs = [b["name"] for b in _entity_creates(http) if b.get("entityTypeId") == "organization"]
        assert sorted(orgs) == ["Netflix", "Northwind"]

    def test_the_output_matches_the_declaration(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _resolving_preset()), NodeInput(data=_analysis(_segments_valdermoor()))
        ).data
        assert_output_matches_manifest(
            out, _MANIFEST, label="resolving", absent_ok=["merge_reviews"]
        )


class TestWithoutResolveExcluded:
    def test_the_preset_with_overlapping_lists_reports_no_excluded_resolution(self) -> None:
        http = RecordingHttp()
        out = handler_module.handler.__wrapped__(
            _ctx(http, _node_resolver(dict(_PRESET))),
            NodeInput(data=_analysis(_segments_valdermoor())),
        ).data
        assert "excluded_resolved" not in out

    def test_the_real_programme_with_evidence(self) -> None:
        """resolveExcluded false is the same as absent, with claimEvidencePaths on."""
        items = json.loads(_FIXTURE.read_text())["items"]
        results = []
        for flag in (None, False):
            config = _persona_spec(claimEvidencePaths=_EVIDENCE)
            if flag is not None:
                for spec in config["collect"]:
                    spec.setdefault("excludeMatching", {"itemsPath": "x", "namePath": "name"})
                    spec["excludeMatching"]["resolveExcluded"] = flag
            http = RecordingHttp()
            out = handler_module.handler.__wrapped__(
                _ctx(http, config), NodeInput(data={"asset_id": "asset-1", "items": items})
            )
            results.append((out.data, http.requests))
        (a_out, a_req), (b_out, b_req) = results
        assert a_req == b_req
        assert {k: v for k, v in a_out.items() if k != "excluded_resolved"} == {
            k: v for k, v in b_out.items() if k != "excluded_resolved"
        }


# --- person-resolution: people are resolved by POST /entities/resolve -------------------


def _programme(asset: str, *participants: dict[str, Any]) -> dict[str, Any]:
    data = _analysis([{"participants": list(participants), "topics": [], "locations": []}])
    data["asset_id"] = asset
    return data


def _run_preset(http: FakeHttp, data: dict[str, Any]):
    config = dict(_PRESET)
    config["assetId"] = data["asset_id"]
    return handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data)).data


def _person_creates(http: FakeHttp) -> list[dict[str, Any]]:
    return [
        o
        for b in http.batches
        for o in b["operations"]
        if o["type"] == "create" and o["payload"]["entityTypeId"] == "person"
    ]


class TestPeopleThroughTheService:
    def test_the_preset_resolves_people_through_the_service_not_by_search(self) -> None:
        http = FakeHttp()
        out = _run_preset(
            http,
            _programme("asset-1", _participant("Theo Calden", "SPEAKER_01", affiliation="Acme")),
        )
        (call,) = http.resolves
        (obs,) = call["observations"]
        assert (obs["handle"], obs["name"], obs["affiliation"]) == (
            "asset-1:SPEAKER_01",
            "Theo Calden",
            "Acme",
        )
        assert call["run"]["runId"] == "nr-9"
        assert _person_creates(http) == [], "people are never batch-created by the node"
        assert not [g for g in http.gets if g["params"].get("type") == "person"]
        record = out["lookup"]["persona"]["theo calden"]
        assert record["entity_id"].startswith("ent-")
        assert record["resolution"]["outcome"] == "created"
        assert record["resolution"]["basis"] == "service"

    def test_the_affiliation_link_starts_at_the_resolved_person(self) -> None:
        http = FakeHttp()
        out = _run_preset(
            http,
            _programme("asset-1", _participant("Theo Calden", "SPEAKER_01", affiliation="Acme")),
        )
        person = out["lookup"]["persona"]["theo calden"]["entity_id"]
        assert any(e["url"].endswith(f"/v1/entities/{person}/relationships") for e in http.edges)

    def test_a_mover_stays_one_person_and_a_stranger_is_a_review(self) -> None:
        http = FakeHttp()
        page = [{"url": "https://en.wikipedia.org/wiki/Theo_Calden", "title": "Theo Calden"}]
        one = _run_preset(
            http,
            _programme(
                "asset-1",
                {
                    **_participant("Theo Calden", "SPEAKER_01", affiliation="Acme"),
                    "web_sources": page,
                },
            ),
        )
        moved = _run_preset(
            http,
            _programme(
                "asset-2",
                {
                    **_participant("Theo Calden", "SPEAKER_00", affiliation="Globex"),
                    "web_sources": page,
                },
            ),
        )
        stranger = _run_preset(
            http,
            _programme("asset-3", _participant("Theo Calden", "SPEAKER_02", affiliation="Initech")),
        )
        first = one["lookup"]["persona"]["theo calden"]["entity_id"]
        assert moved["lookup"]["persona"]["theo calden"]["entity_id"] == first
        assert moved["lookup"]["persona"]["theo calden"]["resolution"]["rule"] == "knowledge_base"
        other = stranger["lookup"]["persona"]["theo calden"]
        assert other["entity_id"] != first
        assert other["resolution"]["outcome"] == "review"
        assert other["resolution"]["candidateIds"] == [first]

    def test_a_rerun_returns_the_same_person(self) -> None:
        http = FakeHttp()
        data = _programme("asset-1", _participant("Theo Calden", "SPEAKER_01"))
        first = _run_preset(http, data)["lookup"]["persona"]["theo calden"]["entity_id"]
        again = _run_preset(http, data)["lookup"]["persona"]["theo calden"]
        assert again["entity_id"] == first and again["resolution"]["rule"] == "observation"

    def test_two_names_on_one_handle_get_two_observations(self) -> None:
        http = FakeHttp()
        data = _analysis(
            [
                {
                    "participants": [_participant("Paula Richardson", "SPEAKER_00")],
                    "topics": [],
                    "locations": [],
                },
                {
                    "participants": [_participant("Sandra Whitlock", "SPEAKER_00")],
                    "topics": [],
                    "locations": [],
                },
            ]
        )
        out = _run_preset(http, data)
        handles = [o["handle"] for call in http.resolves for o in call["observations"]]
        assert handles == ["asset-1:SPEAKER_00", "name:sandra whitlock"]
        people = {
            out["lookup"]["persona"][n]["entity_id"]
            for n in ("paula richardson", "sandra whitlock")
        }
        assert len(people) == 2

    def test_requests_are_chunked_at_twenty_five(self) -> None:
        http = FakeHttp()
        people = [_participant(f"Person {i:02d}", f"SPEAKER_{i:02d}") for i in range(30)]
        _run_preset(http, _programme("asset-1", *people))
        assert [len(c["observations"]) for c in http.resolves] == [25, 5]

    @pytest.mark.parametrize("status", [429, 500, 503])
    def test_a_busy_or_failing_service_is_retried(self, status: int) -> None:
        class Busy(FakeHttp):
            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/entities/resolve"):
                    return FakeResponse({"error": {"code": "RESOLVE_BUSY"}}, status_code=status)
                return super().post(url, json)

        with pytest.raises(NodeTransientError):
            _run_preset(Busy(), _programme("asset-1", _participant("Theo Calden", "SPEAKER_01")))

    def test_an_operation_the_service_did_not_attempt_is_retried(self) -> None:
        class Slow(FakeHttp):
            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/entities/resolve"):
                    handle = json["observations"][0]["handle"]
                    return FakeResponse(
                        {"data": {"results": [{"handle": handle, "status": "notAttempted"}]}}
                    )
                return super().post(url, json)

        with pytest.raises(NodeTransientError):
            _run_preset(Slow(), _programme("asset-1", _participant("Theo Calden", "SPEAKER_01")))

    def test_a_refused_request_fails_the_step(self) -> None:
        class Refusing(FakeHttp):
            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/entities/resolve"):
                    return FakeResponse({"error": {"message": "bad"}}, status_code=400)
                return super().post(url, json)

        with pytest.raises(NodePermanentError, match="bad"):
            _run_preset(
                Refusing(), _programme("asset-1", _participant("Theo Calden", "SPEAKER_01"))
            )


class TestMergeReviews:
    def _reviewing(self) -> FakeHttp:
        class Reviewing(FakeHttp):
            reviews: list[dict[str, Any]] = []
            open_pairs: set[tuple[str, str]] = set()

            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/reviews"):
                    pair = (
                        json["identityMerge"]["leftEntityId"],
                        json["identityMerge"]["rightEntityId"],
                    )
                    self.reviews.append(json)
                    if pair in self.open_pairs:
                        return FakeResponse(
                            {"error": {"code": "DUPLICATE_REVIEW"}}, status_code=409
                        )
                    self.open_pairs.add(pair)
                    return FakeResponse({"data": {"reviewId": f"rev-{len(self.reviews)}"}}, 201)
                return super().post(url, json)

        http = Reviewing()
        http.reviews, http.open_pairs = [], set()
        return http

    def _run(self, http, asset, affiliation, review_type=None, **extra):
        """``review_type`` None leaves the node's default (on, ``identity_merge``)."""
        config = dict(_PRESET)
        config.pop("mergeReviewType", None)
        config["assetId"] = asset
        if review_type is not None:
            config["mergeReviewType"] = review_type
        config.update(extra)
        data = _programme(asset, _participant("Theo Calden", "SPEAKER_01", affiliation=affiliation))
        return handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data)).data

    def test_with_no_configuration_a_flagged_pair_waits_in_the_identity_queue(
        self, monkeypatch
    ) -> None:
        """RQ-10: the built-in type, no queue and nobody named, so the Review Service puts
        it unassigned in Identity (the type's default queue)."""
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")
        http = self._reviewing()
        first = self._run(http, "asset-1", "Acme")["lookup"]["persona"]["theo calden"]["entity_id"]
        out = self._run(http, "asset-2", "Globex")
        second = out["lookup"]["persona"]["theo calden"]["entity_id"]
        (review,) = http.reviews
        assert review["purpose"] == "identity.merge" and review["typeId"] == "identity_merge"
        assert {
            review["identityMerge"]["leftEntityId"],
            review["identityMerge"]["rightEntityId"],
        } == {first, second}
        assert "stepToken" not in review
        assert not {"queueId", "assignees", "assignmentType", "teamId"} & review.keys()
        assert out["merge_reviews"] == {"opened": 1, "already_open": 0, "refused": 0}

    def test_a_pair_already_under_review_is_counted_not_failed(self, monkeypatch) -> None:
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")
        http = self._reviewing()
        self._run(http, "asset-1", "Acme")
        self._run(http, "asset-2", "Globex")
        # A retry of the same step: the observation resolves again and so does the pair.
        out = self._run(http, "asset-2", "Globex")
        assert out["lookup"]["persona"]["theo calden"]["resolution"]["rule"] == "observation"

    def test_an_empty_review_type_opens_nothing(self) -> None:
        http = self._reviewing()
        self._run(http, "asset-1", "Acme", review_type="")
        out = self._run(http, "asset-2", "Globex", review_type="")  # explicitly off
        assert http.reviews == [] and "merge_reviews" not in out
        assert out["lookup"]["persona"]["theo calden"]["resolution"]["outcome"] == "review"


def test_unset_optional_paths_send_nothing_rather_than_the_whole_source() -> None:
    """Live: ``startTimePath`` defaulted to "" and ``_walk(source, "")`` is the source, so
    the participant object was sent as ``startTime`` and the service refused it (400)."""
    http = FakeHttp()
    _run_preset(
        http, _programme("asset-1", _participant("Theo Calden", "SPEAKER_01", affiliation="Acme"))
    )
    (obs,) = http.resolves[0]["observations"]
    assert "startTime" not in obs and "endTime" not in obs
    assert obs.get("role") in (None, "")
    for value in obs.values():
        assert (
            not isinstance(value, dict)
            or value is obs.get("metadata")
            or value is obs.get("externalIds")
        )


def test_set_optional_paths_send_their_values() -> None:
    http = FakeHttp()
    config, data = _people(
        [{"name": "Theo Calden", "affiliation": "Acme", "start": "00:01:02.000", "role": "CEO"}],
        corroborateWith=["affiliation"],
        startTimePath="start",
        rolePath="role",
    )
    config["collect"][0]["resolver"] = "service"
    handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    (obs,) = http.resolves[0]["observations"]
    assert (obs["startTime"], obs["role"]) == ("00:01:02.000", "CEO")


class TestMergeReviewRouting:
    def _flagged(self, http, config_extra):
        config = dict(_PRESET)
        config.pop("mergeReviewType", None)
        config.update(config_extra)
        out = None
        for asset, aff in (("asset-1", "Acme"), ("asset-2", "Globex")):
            config["assetId"] = asset
            data = _programme(asset, _participant("Theo Calden", "SPEAKER_01", affiliation=aff))
            out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data)).data
        return out

    def test_a_queue_and_reviewers_can_be_named(self, monkeypatch) -> None:
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")
        http = TestMergeReviews()._reviewing()
        self._flagged(
            http, {"mergeReviewQueueId": "people-desk", "mergeReviewAssignees": ["u1", " "]}
        )
        (review,) = http.reviews
        assert (review["queueId"], review["assignees"]) == ("people-desk", ["u1"])
        assert "assignmentType" not in review and "teamId" not in review

    def test_a_team_setting_left_from_1_1_0_is_ignored(self, monkeypatch) -> None:
        """mergeReviewTeamId is gone; a stale config value must not reach the API, which
        would refuse the unknown field."""
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")
        http = TestMergeReviews()._reviewing()
        self._flagged(http, {"mergeReviewTeamId": "team-9"})
        (review,) = http.reviews
        assert "teamId" not in review and "queueId" not in review

    def test_a_refused_review_is_counted_not_fatal(self, monkeypatch) -> None:
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")

        class Refusing(FakeHttp):
            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/reviews"):
                    return FakeResponse(
                        {"error": {"code": "QUEUE_NOT_FOUND", "message": "Queue nope not found"}},
                        status_code=404,
                    )
                return super().post(url, json)

        out = self._flagged(Refusing(), {"mergeReviewQueueId": "nope"})
        assert out["merge_reviews"] == {"opened": 0, "already_open": 0, "refused": 1}

    def test_an_unavailable_review_service_retries_the_step(self, monkeypatch) -> None:
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://api.test")

        class Down(FakeHttp):
            def post(self, url, json=None):  # noqa: A002
                if url.endswith("/v1/reviews"):
                    return FakeResponse({"error": {"message": "down"}}, status_code=503)
                return super().post(url, json)

        with pytest.raises(NodeTransientError):
            self._flagged(Down(), {})
