"""Unit tests for the collect-entities node handler (1.0.0).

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

import json
import logging
import os
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler
from medialake_node_core.entity_batch import EntityBatchFailed, EntityBatchIncomplete
from medialake_node_core.errors import NodePermanentError
from node_middleware import NodeContext, NodeInput


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeHttp:
    """Records calls and replays search results by query string."""

    def __init__(
        self,
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        asset_links: list[tuple[str, str]] | None = None,
    ) -> None:
        self.search_results = search_results or {}
        #: (relationship_type, entity_id) pairs the asset already carries.
        self.asset_links = asset_links or []
        self.gets: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.batches: list[dict[str, Any]] = []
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
        items = self.search_results.get((params or {}).get("q", ""), [])
        return FakeResponse({"data": {"items": items}})

    def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        """``POST /v1/entities/batch``. Each operation is recorded the way the old
        per-call routes were (``posts`` for creates and links, ``edges`` for links), with
        the batch's ``run`` shown as the body's ``producedBy`` (the service stamps every
        operation of a batch with it), so the assertions read the same."""
        body = json or {}
        assert url.endswith("/v1/entities/batch"), url
        self.batches.append(body)
        results = [self._apply(op, body.get("run")) for op in body["operations"]]
        return FakeResponse({"data": {"batchId": body["batchId"], "results": results}})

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


_PRESET = json.loads(
    (Path(__file__).resolve().parents[1] / "presets" / "news-interview.json").read_text()
)["configuration"]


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
    log = logging.getLogger("test-collect-entities")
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
        node_id="collect-entities",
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
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
            "topics": [{"category": "Politics", "description": "a"}],
            "locations": [],
        },
        {
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
            "topics": [{"category": "Politics", "description": "b"}],
            "locations": [],
        },
        {
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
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
    hour. A handle claimed by "Kaylee Lyons" and "Kaylee" is still one voice."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Kaylee Lyons", "SPEAKER_01"),
                _participant("Kaylee", "SPEAKER_01"),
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
            "participants": [_participant("Wendy Benjaminson", "SPEAKER_00")],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Sarah Chamberlain", "SPEAKER_00")],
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
    assert set(personas) == {"Wendy Benjaminson", "Sarah Chamberlain"}
    # Both people are KEPT: a contested handle changes which person holds it,
    # never whether they appear in the programme. Neither is linked to the asset
    # here — participation is an interview-level edge written by the per-interview
    # materialize step, so this shared pre-pass writes no asset edge.
    assert http.edges == []
    # The handle goes to the first claimant; the second keeps no contested id.
    assert personas["Wendy Benjaminson"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_00"}
    assert personas["Sarah Chamberlain"]["externalIds"] == {}
    assert out.data["conflicts"] == [
        {
            "key": "persona",
            "external_id": "asset-1:SPEAKER_00",
            "held_by": "wendy benjaminson",
            "also_claimed_by": "Sarah Chamberlain",
        }
    ]
    # Still addressable by name, so a downstream edge can reach it.
    assert out.data["lookup"]["persona"]["sarah chamberlain"]["entity_id"]


def test_an_existing_entity_is_matched_on_exact_external_id() -> None:
    http = FakeHttp(
        search_results={
            "asset-1:SPEAKER_07": [
                {
                    "entityId": "ent-existing",
                    "entityTypeId": "person",
                    "name": "Francine Lacqua",
                    "externalIds": {"medialake:voice": "asset-1:SPEAKER_07"},
                }
            ]
        }
    )
    interviews = [
        {
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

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
        "name": "Francine Lacqua",
        "matched": True,
        "unverified": False,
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
            "participants": [_participant("Anna Wren", "SPEAKER_03", affiliation="Northwind")],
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
                _participant("Joe Matthew", "SPEAKER_10"),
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
    assert [p["body"]["name"] for p in personas] == ["Joe Matthew"]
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
                _participant("Brett Bruen", "SPEAKER_11", spoken="Brett Brun", corrected=True),
                _participant("Michael Zeldin", "SPEAKER_06"),
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    by_name = {p["body"]["name"]: p["body"] for p in http.posts if p["body"].get("entityTypeId")}
    assert by_name["Brett Bruen"]["aliases"] == ["Brett Brun"]
    # A bare `person` carries no governed verificationState (that is set only via the
    # Entity Service's transition routes). The re-spelling provenance rides as a
    # free-text note on the entity metadata, and the run marks the lookup unverified.
    assert (
        "not present in the transcript"
        in by_name["Brett Bruen"]["metadata"]["description"].casefold()
    )
    # An uncorrected name carries no such note.
    assert "description" not in by_name["Michael Zeldin"]["metadata"]
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_11"]["unverified"] is True
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_06"]["unverified"] is False


def test_lookup_is_addressable_by_external_id_and_by_name() -> None:
    """The per-item step downstream holds one or the other, and must not have to
    re-implement this node's identity rule to resolve an endpoint."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Justina Lee", "SPEAKER_06", affiliation="Northwind")],
            "topics": [{"category": "Economy, business and finance", "description": "x"}],
            "locations": [{"name": "London", "evidence_sentence_id": 3, "quote": "q"}],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    lookup = out.data["lookup"]

    assert lookup["persona"]["asset-1:SPEAKER_06"]["entity_id"]
    assert (
        lookup["persona"]["justina lee"]["entity_id"]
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
                    "people": [{"name": "Elise Stefanik"}],
                    "subjects": [{"category": "Politics"}],
                },
                {
                    "people": [{"name": "Elise Stefanik"}],
                    "subjects": [{"category": "Politics"}],
                },
            ]
        },
    }
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=data))

    assert out.data["created"] == 2
    assert out.data["lookup"]["persona"]["elise stefanik"]["entity_id"]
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
    for word in ("interview", "diariz", "bloomberg", "speaker", "topic", "persona"):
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
    same = _participant("Joe Matthew", "SPEAKER_10")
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


def test_an_alias_never_binds_a_handle_to_a_person_holding_another() -> None:
    """An alias match is exact equality, but in 1.4.0 it never overrides the primary key.

    Asset 1 keeps the transcription's verbatim rendering ("Brett Brun") as an alias,
    and this run arrives with that rendering as its name: the alias comparison finds
    the pair. The person already holds a different ``medialake:voice`` handle, though,
    and 1.4.0's name fallback never accepts an entity holding another value for the
    candidate's primary key (release notes; a missed id search must not bind one
    speaker to another's person by name). So the candidate is resolved on its own.
    """
    existing = {
        "entityId": "ent-from-asset-1",
        "entityTypeId": "person",
        "name": "Brett Bruen",
        "aliases": ["Brett Brun"],
        "externalIds": {"medialake:voice": "asset-1:SPEAKER_11"},
    }
    http = FakeHttp(search_results={"Brett Brun": [existing]})
    interviews = [
        {
            "participants": [_participant("Brett Brun", "SPEAKER_07")],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    creates = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert [c["body"]["externalIds"]["medialake:voice"] for c in creates] == ["asset-1:SPEAKER_07"]
    assert out.data["lookup"]["persona"]["asset-1:SPEAKER_07"]["entity_id"] != "ent-from-asset-1"


def test_search_widens_to_aliases_only_after_id_and_name_miss() -> None:
    """Order matters: the strongest key first, and no extra call once matched."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Kailey Leinz", "SPEAKER_01", spoken="Kaylee Lyons")],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))

    persona_queries = [g["params"]["q"] for g in http.gets if g["params"].get("type") == "person"]
    assert persona_queries == ["asset-1:SPEAKER_01", "Kailey Leinz", "Kaylee Lyons"]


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
        "name": "Joe Matthew",
        "externalIds": {"medialake:voice": "asset-1:SPEAKER_10"},
    }
    http = FakeHttp(
        search_results={"asset-1:SPEAKER_10": [existing]},
        asset_links=[("appearsIn", "ent-known")],
    )
    interviews = [
        {
            "participants": [_participant("Joe Matthew", "SPEAKER_10")],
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
                _participant("Francine Lacqua", "SPEAKER_07"),
                _participant("Chad Thomas", "SPEAKER_00"),
            ],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Justina Lee", "SPEAKER_06")],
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
            "mentioned_people": [{"name": "Mike Johnson"}],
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
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
            "mentioned_people": [
                {"name": "Francine Lacqua", "name_as_spoken": "Francine"},
                {"name": "J.D. Vance", "name_as_spoken": "J.D. Vance"},
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Francine Lacqua", "J.D. Vance"]
    assert out.data["skipped_excluded"] == 1

    # The presenter keeps the speaker handle; the mention contributed nothing.
    lacqua = next(p for p in http.posts if p["body"].get("name") == "Francine Lacqua")
    assert lacqua["body"]["externalIds"] == {"medialake:voice": "asset-1:SPEAKER_07"}

    # Exactly one asset -> mentions edge is written, for the genuine mention
    # (J.D. Vance = ent-2). The excluded presenter, being a participant, is NOT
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
            "participants": [_participant("Kailey Leinz", "SPEAKER_04")],
            "mentioned_people": [],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Joe Mathieu", "SPEAKER_10")],
            "mentioned_people": [{"name": "Kailey Leinz"}, {"name": "Mike Johnson"}],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    assert out.data["skipped_excluded"] == 1
    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Kailey Leinz", "Joe Mathieu", "Mike Johnson"]
    # Kailey Leinz is excluded from the mention list (she speaks elsewhere), so
    # only Mike Johnson (ent-3) is a genuine mention — and he gets an asset ->
    # mentions edge here in the shared pre-pass. Kailey does not: as a participant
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
        "Chad Thomas",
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
            "participants": [_participant("Chad Thomas", "SPEAKER_00", affiliation="Northwind")],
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
            "participants": [_participant("Francine Lacqua", "SPEAKER_07")],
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
            "participants": [_participant("Chad Thomas", "SPEAKER_00", affiliation="Northwind")],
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
    # 1.5.1: only the outgoing side is asked for; a hub's incoming links stay unread.
    reads = [g for g in http.gets if g["url"].endswith("/ent-1/relationships")]
    assert reads == [
        {
            "url": "https://api.test/v1/entities/ent-1/relationships",
            "params": {"direction": "outgoing", "pageSize": "500"},
        }
    ]


def test_incoming_rows_from_a_service_ignoring_direction_are_not_existing_edges() -> None:
    """A service that predates ``direction`` answers both sides: an incoming link of the
    same type and counterpart is not this entity's edge, so the edge is still posted."""

    class BothSides(FakeHttp):
        def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
            if url.endswith("/ent-1/relationships"):
                self.gets.append({"url": url, "params": params or {}})
                return FakeResponse(
                    {
                        "data": {
                            "items": [
                                {
                                    "relationshipType": "affiliated-with",
                                    "sourceId": "ent-2",
                                    "targetId": "ent-1",
                                }
                            ]
                        }
                    }
                )
            return super().get(url, params)

    http = BothSides()
    segments = [
        {
            "participants": [
                _participant("Dana Whitfield", "SPEAKER_00", affiliation="Example News")
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    assert out.data["entity_edges_existing"] == 0
    assert out.data["entity_edges"] == 1


def test_every_page_of_an_entitys_outgoing_links_is_read() -> None:
    """The Entity Service pages an entity's links (1.5.2); the existing affiliation is on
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
    """Diarization split Jamie Dimon into SPEAKER_00 and SPEAKER_01 on a test deployment, and the node
    created two person entities one second apart — the second before the index could
    return the first to the name search. The name already resolved in this run decides."""
    http = FakeHttp()
    interviews = [
        {
            "participants": [_participant("Jamie Dimon", "SPEAKER_00")],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Jamie Dimon", "SPEAKER_01")],
            "topics": [],
            "locations": [],
        },
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert [p["body"]["name"] for p in personas] == ["Jamie Dimon"]


def test_two_different_names_on_two_handles_stay_two_people() -> None:
    http = FakeHttp()
    interviews = [
        {
            "participants": [
                _participant("Jamie Dimon", "SPEAKER_00"),
                _participant("Emily Chang", "SPEAKER_01"),
            ],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(interviews)))
    personas = [p for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert sorted(p["body"]["name"] for p in personas) == ["Emily Chang", "Jamie Dimon"]


def test_every_link_carries_the_same_produced_by_as_the_entities() -> None:
    """An asset->entity edge and an entity->entity edge are this run's work, from the
    same calls that named their ends — stamped like the entities (1.1.1). On a test deployment
    the asset 'mentions' links were the one unstamped artefact a run left."""
    http = FakeHttp()
    ctx = _ctx(http, _preset_with_asset_edge())
    ctx.node_run_id = "nr-collect"
    interviews = [
        {"participants": [_participant("Joe Matthew", "SPEAKER_10")], "topics": [], "locations": []}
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

    The host spoke as "Joe Matthew"; the lower-third caption read "JOE MATHIEU", so
    merge-onscreen-names corrected the PARTICIPANT to "Joe Mathieu" and kept the
    spoken form as an alias. The programme opening named him aloud, so the
    extraction also listed "Joe Matthew" among the mentions. Names alone did not
    match, the mention resolved to the host through his alias, and he gained a
    "mentions" edge on his own show.
    """
    http = FakeHttp()
    segments = [
        {
            "participants": [],
            "mentioned_people": [{"name": "Joe Matthew", "name_as_spoken": "Joe Matthew"}],
            "topics": [],
            "locations": [],
        },
        {
            "participants": [_participant("Joe Mathieu", "SPEAKER_11", spoken="Joe Matthew")],
            "mentioned_people": [],
            "topics": [],
            "locations": [],
        },
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    personas = [p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"]
    assert personas == ["Joe Mathieu"]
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
        "name": "Joe Mathieu",
        "aliases": ["Joe Matthew", "Joey M."],
        "externalIds": {},
    }
    http = FakeHttp(search_results={"Joe Mathieu": [host], "Joey M.": [host]})
    segments = [
        {
            "participants": [_participant("Joe Mathieu", "SPEAKER_11")],
            "mentioned_people": [
                {"name": "Joey M.", "name_as_spoken": "Joey M."},
                {"name": "Mike Johnson", "name_as_spoken": "Mike Johnson"},
            ],
            "topics": [],
            "locations": [],
        }
    ]
    out = handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))

    mention_targets = [
        e["body"]["targetEntityId"]
        for e in http.edges
        if e["body"]["relationshipType"] == "mentions"
    ]
    assert "ent-host" not in mention_targets
    assert len(mention_targets) == 1  # Mike Johnson still gets his edge
    assert out.data["skipped_excluded"] == 1
    assert out.data["lookup"]["mentionedPersona"]["joey m."]["entity_id"] == "ent-host"


def test_an_organization_sharing_the_participant_list_is_not_an_exclusion_source() -> None:
    """The organization spec also walks ``participants``; its ids must never be
    treated as people the mention list should defer to."""
    http = FakeHttp()
    segments = [
        {
            "participants": [_participant("Jane Harman", "SPEAKER_03", affiliation="Northwind")],
            "mentioned_people": [{"name": "Northwind", "name_as_spoken": "Northwind"}],
            "topics": [],
            "locations": [],
        }
    ]
    handler.__wrapped__(_ctx(http, dict(_PRESET)), NodeInput(data=_analysis(segments)))
    names = {p["body"]["name"] for p in http.posts if p["body"].get("entityTypeId") == "person"}
    assert "Northwind" in names


# ---------------------------------------------------------------------------
# 1.1.0 — extra external ids written beside the primary one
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
    what happened to Reid Scott while Elyse Levesque (a rarer name) got her portrait. A
    stated `wikidata:Q…` external id short-circuits that node's three identity gates,
    and the provider hands the QID over on every recognised face. So the pipeline can
    state the identity instead of making the portrait node guess at it.
    """

    def test_the_extra_id_is_written_beside_the_primary(self) -> None:
        http = FakeHttp()
        handler.__wrapped__(
            _ctx(http, _celebrity_spec()),
            NodeInput(data={"named_clusters": [_named("Reid Scott", "3AE9xu9k", "Q2139900")]}),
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
                        _named("Reid Scott", "3AE9xu9k", "Q2139900"),
                        {
                            "cluster_id": "cl-0001",
                            "name": "Reid Scott",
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
            NodeInput(data={"named_clusters": [_named("Reid Scott", "3AE9xu9k", "Q2139900")]}),
        )
        assert_output_matches_manifest(result.data, _MANIFEST, label="collected")

    def test_a_run_that_collected_nobody_emits_the_same_shape(self) -> None:
        """An asset with no recognised figures is a legitimate result under
        `failOnEmpty: false`, and the output must not change shape for it."""
        http = FakeHttp()
        result = handler.__wrapped__(
            _ctx(http, _celebrity_spec()), NodeInput(data={"named_clusters": []})
        )
        assert result.data["created"] == 0
        assert_output_matches_manifest(result.data, _MANIFEST, label="empty")


# ---------------------------------------------------------------------------
# 1.2.1 — writes go through the entity batch client
# ---------------------------------------------------------------------------


def _many_people(count: int) -> tuple[dict[str, Any], dict[str, Any]]:
    config = {
        "listPath": "i",
        "collect": [
            {
                "key": "person",
                "entityTypeId": "person",
                "namePath": "n",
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
        "collect": [{"key": "person", "entityTypeId": "person", "namePath": "n"}],
    }
    http = FakeHttp(
        search_results={"Ann": [{"entityId": "e-1", "name": "Ann", "entityTypeId": "person"}]}
    )
    handler.__wrapped__(_run_ctx(http, config), NodeInput(data={"i": [{"n": "Ann"}]}))
    assert http.batches == []
