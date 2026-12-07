"""Tests for classify-entities-web 1.2.0: 1.1.0's and 1.2.0's additions.

No test can reach AWS. Web search is a real ``bedrock-agentcore`` client built from
dummy credentials and wrapped in an activated ``botocore.stub.Stubber``, so every
request is validated against the real service model and an unqueued call raises. It is
always injected as ``ctx.web_search``; an autouse guard makes ``boto3.client`` (the
handler's own fallback) record and refuse, and fails the test if it was reached.
"""

from __future__ import annotations

import copy
import importlib.util
import itertools
import json
import logging
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
import handler as node  # noqa: E402
import pytest
from botocore.exceptions import UnknownServiceError
from botocore.stub import Stubber
from medialake_node_core import call_recorder  # noqa: E402
from medialake_node_core.errors import NodePermanentError  # noqa: E402
from medialake_node_core.models import ModelInvocationError, ModelsClient  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_VERSION_DIR = Path(__file__).resolve().parents[1]
_REPO = Path(__file__).resolve().parents[5]
MANIFEST = load_manifest(_VERSION_DIR / "node-manifest.json")
ENTITY_BASE = "https://api.example.test"
SEARCHED = datetime(2026, 11, 15, 8, 40, 12, tzinfo=UTC)
PUBLISHED = datetime(2026, 10, 2, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int, payload: Any = None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeHttp:
    """The Entity Service. ``search`` maps a query to its hits; ``entities`` maps an id to
    the entity ``GET /v1/entities/{id}`` returns. An unknown search returns no hits."""

    def __init__(self, *, search=None, entities=None, status=200, raise_on_get=False):
        self.search = dict(search or {})
        self.entities = dict(entities or {})
        self.status = status
        self.raise_on_get = raise_on_get
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, url, params=None, **_):
        self.calls.append((url, params))
        if self.raise_on_get:
            raise TimeoutError("simulated read timeout")
        if self.status != 200:
            return FakeResponse(self.status, {"error": {"message": "nope"}})
        if url == f"{ENTITY_BASE}/v1/entities":
            return FakeResponse(200, {"data": {"items": self.search.get(params["q"], [])}})
        prefix = f"{ENTITY_BASE}/v1/entities/"
        if url.startswith(prefix) and url[len(prefix) :] in self.entities:
            return FakeResponse(200, {"data": self.entities[url[len(prefix) :]]})
        return FakeResponse(404, {"error": {"message": "not found"}})


#: name -> (verdict, canonical_name, org_type)
DEFAULT_ANSWERS: dict[str, tuple[str, str, str]] = {
    "Dara Hartfeld": ("person", "Dara Hartfield", "none"),
    "Exampel Bank": ("organization", "Example Bank", "company"),
    "Examplecorp": ("organization", "Example Corp", "company"),
    "Robyn Halley": ("person", "Robyn Halley", "none"),
    "Exampel Holdings": ("organization", "Example Holdings", "company"),
}


def answer_from(table: dict[str, tuple], *, confidence: float = 0.92, urls=None):
    """A model answer: per candidate name, a verdict citing the first returned URL."""

    def answer(candidate: dict[str, Any]) -> dict[str, Any] | None:
        verdict, canonical, org_type = table[candidate["name"]]
        cited = (
            urls(candidate)
            if urls
            else [r["url"] for r in candidate["results"] if r.get("url")][:1]
        )
        return {
            "id": candidate["id"],
            "verdict": verdict,
            "canonical_name": canonical,
            "org_type": org_type,
            "confidence": confidence,
            "source_urls": cited,
            "reason": "The cited result names this entity.",
        }

    return answer


class FakeModels:
    def __init__(self, answer=None, *, raises=None, responses=None):
        self.answer = answer or answer_from(DEFAULT_ANSWERS)
        self.raises = raises
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    def invoke(self, model, input, *, mode="chat", prompt=None, **_):
        self.calls.append({"model": model, "input": input, "mode": mode, "prompt": prompt})
        if self.raises is not None:
            raise self.raises
        if self.responses:
            return self.responses.pop(0)
        candidates = json.loads(prompt["slots"]["candidates"])
        verdicts = [v for c in candidates if (v := self.answer(c)) is not None]
        return {
            "output": {"messages": [], "object": {"verdicts": verdicts}},
            "generation": {"modelId": "anthropic.claude-haiku-5-5"},
        }

    def candidates(self, call: int = 0) -> list[dict[str, Any]]:
        return json.loads(self.calls[call]["prompt"]["slots"]["candidates"])


def base_config(**overrides) -> dict[str, Any]:
    config = {
        "model": {
            "kind": "providerModel",
            "providerId": "bedrock",
            "providerModelId": "anthropic.claude-haiku-5-5",
            "region": "us-east-1",
        },
        "prompt": {"promptId": "prompt-web-classification", "alias": "latest"},
        "searchConcurrency": 1,
    }
    config.update(overrides)
    return config


@dataclass
class FakeCtx:
    web_search: Any
    config: dict = field(default_factory=base_config)
    http: FakeHttp = field(default_factory=FakeHttp)
    models: Any = field(default_factory=FakeModels)
    logger: Any = field(default_factory=lambda: logging.getLogger("test"))
    clock: Any = None
    recorded: list = field(default_factory=list)

    def record_model_invocation_from_result(self, result, *, prompt_id=None, prompt_alias=None):
        self.recorded.append({"prompt_id": prompt_id, "prompt_alias": prompt_alias})


@dataclass
class FakeInput:
    data: Any


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", ENTITY_BASE)
    monkeypatch.setattr(node, "_utcnow", lambda: SEARCHED)


@pytest.fixture(autouse=True)
def no_real_client(monkeypatch):
    """The handler builds its own client only when none is injected; here that never
    reaches AWS: ``boto3.client`` records the attempt and refuses."""
    attempts: list[tuple] = []

    def refuse(*args, **kwargs):
        attempts.append((args, kwargs))
        raise RuntimeError("test guard: the handler tried to build a real AWS client")

    monkeypatch.setattr(boto3, "client", refuse)
    yield attempts
    assert attempts == [], "the handler built its own boto3 client"


@pytest.fixture
def agentcore():
    """A real bedrock-agentcore client (dummy credentials) under an active Stubber."""
    client = boto3.session.Session().client(
        "bedrock-agentcore",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    stubber = Stubber(client)
    stubber.activate()
    yield client, stubber
    stubber.deactivate()


def text_of(query: str) -> str:
    return f"EXTRACT-TEXT {query} — body of the cited page, never stored"


def results_for(query: str, count: int = 2) -> list[dict[str, Any]]:
    slug = query.lower().replace(" ", "-")
    return [
        {
            "title": f"{query} — profile {n}",
            "url": f"https://news.example.com/{slug}/{n}",
            "text": f"{text_of(query)} #{n}",
            "publishedAt": PUBLISHED,
        }
        for n in range(1, count + 1)
    ]


def stub_search(stubber, query: str, results=None, *, max_results: int = 5):
    stubber.add_response(
        "invoke_web_search",
        {"results": results_for(query) if results is None else results},
        expected_params={
            "webSearchId": "web-search.v1",
            "searchQuery": query,
            "maxResults": max_results,
        },
    )


def stub_error(stubber, code: str, status: int = 400):
    stubber.add_client_error(
        "invoke_web_search", service_error_code=code, service_message=code, http_status_code=status
    )


def run(ctx, data):
    return getattr(node.handler, "__wrapped__", node.handler)(ctx, FakeInput(data=data)).data


def interview() -> dict[str, Any]:
    """One item with every slot, plus lists that must never be searched."""
    return {
        "items": [
            {
                "title": "Rates segment",
                "participants": [
                    {
                        "speaker_id": "spk_0",
                        "name": "Dara Hartfeld",
                        "name_as_spoken": "Dara Hartfeld",
                        "role": "Chief economist",
                        "affiliation": "Exampel Bank",
                    },
                    {"speaker_id": "spk_1", "name": "Speaker 1", "role": "Guest"},
                ],
                "mentioned_people": [
                    {
                        "name": "Examplecorp",
                        "name_as_spoken": "Example Corp",
                        "role": "",
                        "evidence_ids": ["ev-1", "ev-2"],
                        "speaker_id": "spk_0",
                    }
                ],
                "on_screen_speakers": [
                    {
                        "speaker_id": "spk_3",
                        "name": "Robyn Halley",
                        "name_on_screen": "ROBYN HALLEY",
                        "role": "Reporter",
                        "organization": "Example News",
                        "frame_count": 4,
                        "time": 12.5,
                    }
                ],
                "topics": [{"category": "Interest rates", "name": "Interest rates"}],
                "locations": [{"name": "Example City"}],
            }
        ],
        "on_screen_names": {"spk_3": {"name": "ROBYN HALLEY"}},
    }


QUERIES = [
    "Dara Hartfeld Exampel Bank",
    # 1.1.0: an affiliation of one participant is searched with that person's name.
    "Exampel Bank Dara Hartfeld",
    "Examplecorp",
    "Robyn Halley Example News",
]


def stub_interview(stubber):
    for query in QUERIES:
        stub_search(stubber, query)


def outcome(output, name):
    rows = [r for r in output["web_classification"]["outcomes"] if r["name"] == name]
    assert len(rows) == 1, output["web_classification"]["outcomes"]
    return rows[0]


# ---------------------------------------------------------------------------
# The SDK
# ---------------------------------------------------------------------------


class TestTheSdk:
    def test_the_service_model_has_invoke_web_search(self, agentcore):
        client, _ = agentcore
        assert "InvokeWebSearch" in client.meta.service_model.operation_names
        assert hasattr(client, "invoke_web_search")

    def test_the_handler_builds_an_adaptive_client_only_when_none_is_injected(
        self, monkeypatch, no_real_client
    ):
        built = {}

        def fake_client(service, config=None, **_):
            built["service"] = service
            built["config"] = config
            return object()  # no invoke_web_search: the guard below must catch it

        monkeypatch.setattr(boto3, "client", fake_client)
        ctx = FakeCtx(web_search=None)
        out = run(ctx, interview())
        assert built["service"] == "bedrock-agentcore"
        assert built["config"].retries == {"mode": "adaptive", "max_attempts": 6}
        assert built["config"].connect_timeout == 5
        assert built["config"].read_timeout == 20
        report = out["web_classification"]
        assert report["status"] == "degraded"
        assert report["degraded_reason"] == "sdk_missing_operation"


# ---------------------------------------------------------------------------
# Collection, grouping, query
# ---------------------------------------------------------------------------


class TestCollection:
    def test_every_slot_is_collected_and_searched_once(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        out = run(FakeCtx(web_search=client), interview())
        stubber.assert_no_pending_responses()
        rows = out["web_classification"]["outcomes"]
        assert [(r["name"], r["slots"], r["query"]) for r in rows] == [
            ("Dara Hartfeld", ["participant"], QUERIES[0]),
            ("Exampel Bank", ["affiliation"], QUERIES[1]),
            ("Examplecorp", ["mention"], QUERIES[2]),
            ("Robyn Halley", ["on_screen"], QUERIES[3]),
        ]
        assert out["web_classification"]["searched"] == 4

    def test_topics_locations_and_unnamed_speakers_are_never_searched(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        data = interview()
        data["items"][0]["mentioned_people"].append({"name": "unknown"})
        data["items"][0]["on_screen_speakers"].append({"name": "  ", "speaker_id": "spk_9"})
        data["items"][0]["participants"].append({"name": "SPK_2"})
        out = run(FakeCtx(web_search=client), data)
        # The Stubber holds exactly the four named queries; a fifth call would raise.
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert report["skipped_unnamed"] == 4  # Speaker 1, unknown, blank, SPK_2
        names = {r["name"] for r in report["outcomes"]}
        assert not names & {"Interest rates", "Example City", "Speaker 1", "unknown"}
        assert out["items"][0]["topics"] == interview()["items"][0]["topics"]
        assert out["items"][0]["locations"] == [{"name": "Example City"}]

    def test_an_interview_item_without_people_is_not_searched(self, agentcore):
        client, stubber = agentcore
        data = {"items": [{"title": "Interview", "topics": [{"category": "Rates"}]}]}
        out = run(FakeCtx(web_search=client), data)
        stubber.assert_no_pending_responses()
        assert out["web_classification"]["groups"] == 0
        assert out["web_classification"]["status"] == "ok"


class TestGrouping:
    def test_spellings_join_across_name_as_spoken_and_name_on_screen(self, agentcore):
        client, stubber = agentcore
        data = {
            "items": [
                {
                    "participants": [
                        {
                            "name": "Dara Hartfeld",
                            "name_as_spoken": "Dara Hartfeld",
                            "name_on_screen": "DARA HARTFIELD",
                            "role": "Chief economist",
                        }
                    ],
                    "mentioned_people": [{"name": "Dara Hartfield", "name_as_spoken": "Dara W"}],
                },
                {"on_screen_speakers": [{"name": "Dara W", "organization": "Example Bank"}]},
            ]
        }
        # Every spelling occurs once, none is captioned: the longer string is searched,
        # with the first most frequent context.
        stub_search(stubber, "Dara Hartfield Chief economist")
        models = FakeModels(answer_from({"Dara Hartfield": ("person", "Dara Hartfield", "none")}))
        out = run(FakeCtx(web_search=client, models=models), data)
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert report["groups"] == 1
        row = report["outcomes"][0]
        assert row["slots"] == ["participant", "mention", "on_screen"]
        candidate = models.candidates()[0]
        assert set(candidate["alternate_spellings"]) == {
            "Dara Hartfeld",
            "DARA HARTFIELD",
            "Dara W",
        }
        assert out["items"][0]["participants"][0]["name"] == "Dara Hartfield"
        assert out["items"][1]["on_screen_speakers"][0]["name"] == "Dara Hartfield"
        # The mention already had the canonical spelling: confirmed, not renamed.
        mention = out["items"][0]["mentioned_people"][0]
        assert "name_before_web" not in mention
        assert mention["web_classification"] == "person"
        assert report["renamed"] == 2
        assert report["confirmed"] == 1

    @staticmethod
    def _group_of(items):
        occurrences, _ = node._collect(items, node._settings(base_config()))
        (group,) = node._group(occurrences)
        return group

    def test_the_most_frequent_spelling_is_searched(self):
        group = self._group_of(
            [
                {"mentioned_people": [{"name": "Dara W", "name_as_spoken": "Dara Hartfield"}]},
                {"mentioned_people": [{"name": "Dara Hartfield"}]},
                {"mentioned_people": [{"name": "Dara W"}]},
            ]
        )
        assert group.name == "Dara W"

    def test_a_tie_goes_to_the_captioned_spelling_before_the_longer_one(self):
        group = self._group_of(
            [
                {
                    "participants": [{"name": "Dara Hartfield", "name_on_screen": "Dara Hartfeld"}],
                    "on_screen_speakers": [{"name": "Dara Hartfeld", "name_source": "lower_third"}],
                }
            ]
        )
        assert group.name == "Dara Hartfeld"

    def test_a_tie_without_a_caption_goes_to_the_longer_string(self):
        group = self._group_of(
            [
                {"mentioned_people": [{"name": "Dara W", "name_as_spoken": "Dara Hartfield"}]},
                {"mentioned_people": [{"name": "Dara Hartfield"}]},
            ]
        )
        assert group.name == "Dara Hartfield"


class TestQuery:
    def test_name_and_context_with_whitespace_and_control_characters_cleaned(self):
        assert node._query("Dara\tHartfeld", "Example\x00  Bank\n") == "Dara Hartfeld Example Bank"

    def test_a_long_context_is_cut_at_a_word_boundary(self):
        context = " ".join(["Departmentofexamples"] * 20)
        query = node._query("Dara Hartfeld", context)
        assert len(query) <= 200
        assert query.startswith("Dara Hartfeld Departmentofexamples")
        assert query.split(" ")[-1] == "Departmentofexamples"

    def test_a_name_over_200_characters_is_kept_without_a_search(self, agentcore):
        client, stubber = agentcore
        long_name = "Example " * 30
        out = run(
            FakeCtx(web_search=client),
            {"items": [{"mentioned_people": [{"name": long_name}]}]},
        )
        stubber.assert_no_pending_responses()
        row = out["web_classification"]["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("kept", "name_too_long")
        assert out["web_classification"]["kept"] == 1


# ---------------------------------------------------------------------------
# Reuse
# ---------------------------------------------------------------------------


def stored_entity(entity_id, name, classification, **metadata):
    return {
        "entityId": entity_id,
        "entityTypeId": "person" if classification == "person" else "organization",
        "name": name,
        "metadata": {
            "webClassification": classification,
            "webConfidence": 0.9,
            "webSources": [
                {"url": "https://news.example.com/stored", "title": "Stored profile"},
                {"url": "javascript:alert(1)", "title": "dropped"},
            ],
            "webSearchedAt": "2026-11-01T10:00:00Z",
            **metadata,
        },
    }


def mention_only(name="Dara Hartfeld", **extra):
    return {"items": [{"mentioned_people": [{"name": name, **extra}]}]}


class TestReuse:
    def test_an_exact_alias_hit_with_a_verdict_is_reused_and_not_searched(self, agentcore):
        client, stubber = agentcore
        http = FakeHttp(
            search={
                "Dara Hartfeld": [
                    {
                        "entityId": "ent-1",
                        "entityTypeId": "person",
                        "name": "Dara Hartfield",
                        "aliases": ["Dara Hartfeld"],
                    },
                    {"entityId": "ent-9", "entityTypeId": "person", "name": "Dara Hart"},
                ]
            },
            entities={"ent-1": stored_entity("ent-1", "Dara Hartfield", "person")},
        )
        models = FakeModels()
        out = run(FakeCtx(web_search=client, http=http, models=models), mention_only())
        stubber.assert_no_pending_responses()
        assert models.calls == []
        report = out["web_classification"]
        assert (report["reused"], report["searched"]) == (1, 0)
        row = report["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("reused", "renamed")
        assert row["query"] is None
        mention = out["items"][0]["mentioned_people"][0]
        assert mention["name"] == "Dara Hartfield"
        assert mention["name_before_web"] == "Dara Hartfeld"
        assert mention["web_sources"] == [
            {"url": "https://news.example.com/stored", "title": "Stored profile"}
        ]
        assert mention["web_searched_at"] == "2026-11-01T10:00:00Z"
        assert mention["web_confidence"] == 0.9
        # The search is not type-filtered, and the read uses the /v1 stage.
        assert http.calls[0] == (
            f"{ENTITY_BASE}/v1/entities",
            {"q": "Dara Hartfeld", "pageSize": "20"},
        )
        assert http.calls[1][0] == f"{ENTITY_BASE}/v1/entities/ent-1"

    def test_hits_that_disagree_are_searched(self, agentcore):
        client, stubber = agentcore
        http = FakeHttp(
            search={
                "Dara Hartfeld": [
                    {"entityId": "ent-1", "entityTypeId": "person", "name": "Dara Hartfeld"},
                    {"entityId": "ent-2", "entityTypeId": "organization", "name": "Dara Hartfeld"},
                ]
            },
            entities={
                "ent-1": stored_entity("ent-1", "Dara Hartfeld", "person"),
                "ent-2": stored_entity("ent-2", "Dara Hartfeld", "organization"),
            },
        )
        stub_search(stubber, "Dara Hartfeld")
        out = run(FakeCtx(web_search=client, http=http), mention_only())
        stubber.assert_no_pending_responses()
        assert out["web_classification"]["reused"] == 0
        assert out["web_classification"]["searched"] == 1

    def test_a_hit_without_valid_sources_does_not_count(self, agentcore):
        client, stubber = agentcore
        entity = stored_entity("ent-1", "Dara Hartfield", "person")
        entity["metadata"]["webSources"] = [{"url": "data:text/plain,x"}]
        http = FakeHttp(
            search={"Dara Hartfeld": [dict(entity, aliases=["Dara Hartfeld"])]},
            entities={"ent-1": entity},
        )
        stub_search(stubber, "Dara Hartfeld")
        out = run(FakeCtx(web_search=client, http=http), mention_only())
        stubber.assert_no_pending_responses()
        assert out["web_classification"]["searched"] == 1

    @pytest.mark.parametrize("failure", ["status", "timeout"])
    def test_a_failed_lookup_is_a_cache_miss_and_the_name_is_searched(
        self, agentcore, caplog, failure
    ):
        client, stubber = agentcore
        http = FakeHttp(status=503) if failure == "status" else FakeHttp(raise_on_get=True)
        stub_search(stubber, "Dara Hartfeld")
        caplog.set_level(logging.WARNING)
        out = run(FakeCtx(web_search=client, http=http), mention_only())
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert report["lookup_errors"] == 1
        assert report["searched"] == 1
        assert outcome(out, "Dara Hartfeld")["outcome"] == "applied"
        warnings = [r for r in caplog.records if "entity lookup failed" in r.getMessage()]
        assert len(warnings) == 1
        if failure == "status":
            assert warnings[0].status_code == 503

    @pytest.mark.parametrize(
        "payload",
        [["not", "an", "object"], {"data": ["x"]}, {"data": {"items": {"a": 1}}}],
        ids=["list-body", "list-data", "dict-items"],
    )
    def test_a_lookup_answer_of_the_wrong_shape_is_a_cache_miss(self, agentcore, payload):
        class OddHttp(FakeHttp):
            def get(self, url, params=None, **_):
                self.calls.append((url, params))
                return FakeResponse(200, payload)

        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        out = run(FakeCtx(web_search=client, http=OddHttp()), mention_only())
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert (report["lookup_errors"], report["searched"]) == (1, 1)
        assert outcome(out, "Dara Hartfeld")["outcome"] == "applied"

    def test_reuse_can_be_turned_off(self, agentcore):
        client, stubber = agentcore
        http = FakeHttp()
        stub_search(stubber, "Dara Hartfeld")
        run(
            FakeCtx(web_search=client, http=http, config=base_config(reuseExistingVerdicts=False)),
            mention_only(),
        )
        assert http.calls == []


# ---------------------------------------------------------------------------
# The slot matrix
# ---------------------------------------------------------------------------

NAME = "Exampel Holdings"


def analysis_for(slot: str) -> dict[str, Any]:
    if slot == "participant":
        item = {"participants": [{"speaker_id": "spk_0", "name": NAME, "role": "Guest"}]}
    elif slot == "affiliation":
        item = {"participants": [{"speaker_id": "spk_0", "name": "Speaker 1", "affiliation": NAME}]}
    elif slot == "mention":
        item = {"mentioned_people": [{"name": NAME, "role": "Owner", "evidence_ids": ["ev-1"]}]}
    else:
        item = {
            "on_screen_speakers": [{"speaker_id": "spk_4", "name": NAME, "name_on_screen": NAME}]
        }
    return {"items": [item]}


def query_for(slot: str) -> str:
    return {"participant": f"{NAME} Guest", "mention": f"{NAME} Owner"}.get(slot, NAME)


def run_slot(agentcore, slot, verdict):
    client, stubber = agentcore
    stub_search(stubber, query_for(slot))
    org_type = {"person": "none", "organization": "company", "brand": "brand"}[verdict]
    canonical = "Example Holdings"
    models = FakeModels(answer_from({NAME: (verdict, canonical, org_type)}))
    out = run(FakeCtx(web_search=client, models=models), analysis_for(slot))
    stubber.assert_no_pending_responses()
    return out, out["items"][0], out["web_classification"]


WEB_KEYS = {"web_type", "web_classification", "web_confidence", "web_sources", "web_searched_at"}


class TestSlotMatrix:
    def test_participant_person_is_renamed(self, agentcore):
        _, item, report = run_slot(agentcore, "participant", "person")
        p = item["participants"][0]
        assert (p["name"], p["name_before_web"], p["name_source"]) == (
            "Example Holdings",
            NAME,
            "web_search",
        )
        assert p["web_type"] == "person"
        assert p["web_classification"] == "person"
        assert "web_org_type" not in p
        assert p["role"] == "Guest"
        assert report["outcomes"][0]["outcome"] == "applied"

    @pytest.mark.parametrize("verdict", ["organization", "brand"])
    def test_participant_organisation_is_kept(self, agentcore, verdict):
        """1.2.0: the company name leaves the voice; 1.1.0 kept it as a person."""
        _, item, report = run_slot(agentcore, "participant", verdict)
        p = item["participants"][0]
        assert p == {
            "speaker_id": "spk_0",
            "name": None,
            "name_before_web": NAME,
            "web_type": "organization",
            "web_outcome": "slot_not_allowed",
            "role": "Guest",
        }
        assert report["participants_unnamed"] == 1
        assert (report["outcomes"][0]["outcome"], report["outcomes"][0]["reason"]) == (
            "kept",
            "slot_not_allowed",
        )
        assert report["kept"] == 1

    def test_affiliation_person_is_kept(self, agentcore):
        _, item, report = run_slot(agentcore, "affiliation", "person")
        assert item["participants"][0]["affiliation"] == NAME
        assert not any(k.startswith("affiliation_") for k in item["participants"][0])
        assert report["outcomes"][0]["reason"] == "slot_not_allowed"

    @pytest.mark.parametrize(
        ("verdict", "org_type"), [("organization", "company"), ("brand", "brand")]
    )
    def test_affiliation_organisation_is_renamed_with_its_org_type(
        self, agentcore, verdict, org_type
    ):
        _, item, report = run_slot(agentcore, "affiliation", verdict)
        p = item["participants"][0]
        assert p["affiliation"] == "Example Holdings"
        assert p["affiliation_before_web"] == NAME
        assert p["affiliation_org_type"] == org_type
        assert p["affiliation_web_classification"] == verdict
        assert p["affiliation_web_confidence"] == 0.92
        assert p["affiliation_web_sources"][0]["url"].startswith("https://news.example.com/")
        assert p["affiliation_web_searched_at"] == "2026-11-15T08:40:12Z"
        assert "affiliation_name_source" not in p
        assert p["name"] == "Speaker 1"  # the speaker is untouched
        assert report["renamed"] == 1

    @pytest.mark.parametrize("slot", ["mention", "on_screen"])
    def test_mention_and_on_screen_person_are_renamed_in_place(self, agentcore, slot):
        _, item, report = run_slot(agentcore, slot, "person")
        key = "mentioned_people" if slot == "mention" else "on_screen_speakers"
        entry = item[key][0]
        assert entry["name"] == "Example Holdings"
        assert entry["web_type"] == "person"
        assert item["mentioned_organizations"] == []
        assert report["retyped"] == 0

    @pytest.mark.parametrize("slot", ["mention", "on_screen"])
    @pytest.mark.parametrize(
        ("verdict", "org_type"), [("organization", "company"), ("brand", "brand")]
    )
    def test_mention_and_on_screen_organisation_move(self, agentcore, slot, verdict, org_type):
        _, item, report = run_slot(agentcore, slot, verdict)
        key = "mentioned_people" if slot == "mention" else "on_screen_speakers"
        assert item[key] == []
        (moved,) = item["mentioned_organizations"]
        assert moved["name"] == "Example Holdings"
        # 1.2.0: an on-screen entry's name_on_screen already holds the old name.
        assert moved.get("name_before_web") == (NAME if slot == "mention" else None)
        assert moved["web_type"] == "organization"
        assert moved["web_org_type"] == org_type
        assert moved["web_classification"] == verdict
        assert moved["moved_from"] == key
        assert (report["retyped"], report["renamed"]) == (1, 1)


class TestApplication:
    def test_the_interview_is_rewritten_by_the_matrix(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        out = run(FakeCtx(web_search=client), interview())
        item = out["items"][0]
        dara = item["participants"][0]
        assert dara["name"] == "Dara Hartfield"
        assert dara["affiliation"] == "Example Bank"
        assert dara["affiliation_org_type"] == "company"
        assert dara["role"] == "Chief economist"
        assert item["mentioned_people"] == []
        assert [o["name"] for o in item["mentioned_organizations"]] == ["Example Corp"]
        robin = item["on_screen_speakers"][0]
        assert robin["name"] == "Robyn Halley" and "name_before_web" not in robin
        assert robin["web_sources"] == [
            {
                "url": "https://news.example.com/robyn-halley-example-news/1",
                "title": "Robyn Halley Example News — profile 1",
                "publishedAt": "2026-10-02T00:00:00Z",
            }
        ]
        report = out["web_classification"]
        assert report["status"] == "ok"
        assert (report["renamed"], report["confirmed"], report["retyped"]) == (3, 1, 1)
        assert report["outcomes_truncated"] is False
        assert out["on_screen_names"] == interview()["on_screen_names"]

    def test_a_moved_entry_keeps_every_original_field(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        original = interview()["items"][0]["mentioned_people"][0]
        out = run(FakeCtx(web_search=client), interview())
        (moved,) = out["items"][0]["mentioned_organizations"]
        for key in ("role", "evidence_ids", "name_as_spoken", "speaker_id"):
            assert moved[key] == original[key]
        assert moved["moved_from"] == "mentioned_people"
        assert moved["name_before_web"] == "Examplecorp"

    def test_a_moved_on_screen_entry_keeps_name_on_screen(self, agentcore):
        _, item, _ = run_slot(agentcore, "on_screen", "organization")
        moved = item["mentioned_organizations"][0]
        assert moved["name_on_screen"] == NAME
        assert moved["speaker_id"] == "spk_4"

    def test_the_input_is_not_mutated(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        data = interview()
        run(FakeCtx(web_search=client), data)
        assert data == interview()

    def test_the_classifier_request(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        ctx = FakeCtx(web_search=client)
        run(ctx, interview())
        (call,) = ctx.models.calls
        assert call["input"] == {"maxTokens": 8000, "reasoning": {"effort": "low"}}
        assert call["mode"] == "chat"
        assert call["prompt"]["type"] == "prompt_service"
        assert call["prompt"]["promptRef"] == {
            "promptId": "prompt-web-classification",
            "alias": "latest",
        }
        candidates = ctx.models.candidates()
        assert [c["id"] for c in candidates] == ["c1", "c2", "c3", "c4"]
        assert candidates[0]["role"] == "Chief economist"
        assert candidates[0]["affiliation"] == "Exampel Bank"
        assert candidates[0]["results"][0]["published_at"] == "2026-10-02T00:00:00Z"
        assert ctx.recorded == [
            {"prompt_id": "prompt-web-classification", "prompt_alias": "latest"}
        ]

    def test_effort_none_sends_no_reasoning_and_batches_split(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        ctx = FakeCtx(
            web_search=client, config=base_config(reasoningEffort="none", classifyBatchSize=3)
        )
        out = run(ctx, interview())
        assert [c["input"] for c in ctx.models.calls] == [{"maxTokens": 8000}] * 2
        assert [len(ctx.models.candidates(i)) for i in range(2)] == [3, 1]
        assert out["web_classification"]["classifier_calls"] == 2

    def test_searches_run_in_parallel_with_one_shared_client(self):
        class Routing:
            def __init__(self):
                self.queries = []

            def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
                self.queries.append(searchQuery)
                return {"results": results_for(searchQuery)}

        client = Routing()
        out = run(FakeCtx(web_search=client, config=base_config(searchConcurrency=3)), interview())
        assert sorted(client.queries) == sorted(QUERIES)
        assert out["web_classification"]["searched"] == 4
        assert {r["outcome"] for r in out["web_classification"]["outcomes"]} == {"applied"}


# ---------------------------------------------------------------------------
# Validation rules and invented URLs
# ---------------------------------------------------------------------------


def single_mention_run(agentcore, answer, *, config=None, results=None):
    client, stubber = agentcore
    stub_search(stubber, "Dara Hartfeld", results)
    models = FakeModels(answer)
    out = run(
        FakeCtx(web_search=client, models=models, config=config or base_config()),
        mention_only(),
    )
    stubber.assert_no_pending_responses()
    return out, out["items"][0]["mentioned_people"][0], out["web_classification"]


def fixed(**verdict):
    def answer(candidate):
        base = {
            "id": candidate["id"],
            "verdict": "person",
            "canonical_name": "Dara Hartfield",
            "org_type": "none",
            "confidence": 0.9,
            "source_urls": [candidate["results"][0].get("url")],
            "reason": "r",
        }
        base.update(verdict)
        return base

    return answer


class TestValidation:
    @pytest.mark.parametrize(
        "bad",
        [
            {"verdict": "celebrity"},
            {"confidence": 1.5},
            {"confidence": "0.9"},
            {"confidence": True},
            {"canonical_name": ""},
            {"canonical_name": "Dara\nHartfield"},
            {"canonical_name": "D" * 201},
            {"org_type": "startup"},
        ],
    )
    def test_rule_1_a_bad_shape_is_an_invalid_verdict(self, agentcore, bad):
        out, mention, report = single_mention_run(agentcore, fixed(**bad))
        assert mention["name"] == "Dara Hartfeld"
        row = report["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("errored", "invalid_verdict")
        assert report["errored"] == 1

    def test_rule_1_a_candidate_with_no_verdict_is_invalid(self, agentcore):
        out, mention, report = single_mention_run(agentcore, lambda c: None)
        assert report["outcomes"][0]["reason"] == "invalid_verdict"

    def test_rule_1_a_verdict_for_an_unknown_id_is_ignored(self, agentcore):
        out, mention, report = single_mention_run(agentcore, fixed(id="c9"))
        assert report["outcomes"][0]["reason"] == "invalid_verdict"

    @pytest.mark.parametrize("verdict", ["ambiguous", "not_found"])
    def test_rule_2_ambiguous_and_not_found_keep_the_name(self, agentcore, verdict):
        out, mention, report = single_mention_run(agentcore, fixed(verdict=verdict, source_urls=[]))
        assert mention == {"name": "Dara Hartfeld"}
        assert (report["outcomes"][0]["outcome"], report["outcomes"][0]["reason"]) == (
            "kept",
            verdict,
        )

    def test_rule_3_low_confidence_keeps_the_name(self, agentcore):
        out, mention, report = single_mention_run(agentcore, fixed(confidence=0.69))
        assert mention == {"name": "Dara Hartfeld"}
        assert report["outcomes"][0]["reason"] == "low_confidence"
        assert report["kept"] == 1

    def test_rule_4_an_invented_url_is_dropped_and_none_left_keeps_the_name(self, agentcore):
        out, mention, report = single_mention_run(
            agentcore, fixed(source_urls=["https://invented.example.org/dara"])
        )
        assert mention == {"name": "Dara Hartfeld"}
        row = report["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("kept", "no_valid_citation")
        assert row["source_urls"] == []

    def test_rule_4_only_returned_urls_survive_in_rank_order(self, agentcore):
        returned = results_for("Dara Hartfeld", count=3)
        cited = [
            returned[2]["url"],
            "https://invented.example.org/dara",
            returned[0]["url"],
            returned[0]["url"],
        ]
        out, mention, report = single_mention_run(
            agentcore,
            fixed(source_urls=cited),
            results=returned,
            config=base_config(maxSourcesPerEntity=2),
        )
        assert [s["url"] for s in mention["web_sources"]] == [
            returned[0]["url"],
            returned[2]["url"],
        ]
        assert mention["web_sources"][0]["title"] == returned[0]["title"]

    def test_rule_4_a_result_without_a_url_can_never_be_cited(self, agentcore):
        no_url = [{"title": "Untitled", "text": text_of("Dara Hartfeld")}]
        out, mention, report = single_mention_run(
            agentcore, fixed(source_urls=["None", ""]), results=no_url
        )
        assert report["outcomes"][0]["reason"] == "no_valid_citation"

    def test_rule_5_the_guard_refuses_a_rename_too_far_and_counts_it_twice(self, agentcore):
        out, mention, report = single_mention_run(
            agentcore, fixed(canonical_name="Morgan Castellanos")
        )
        assert mention == {"name": "Dara Hartfeld"}
        row = report["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("kept", "rename_too_far")
        assert report["kept"] == 1
        assert report["kept_similarity"] == 1

    def test_rule_5_a_shared_word_passes_the_guard(self, agentcore):
        out, mention, report = single_mention_run(agentcore, fixed(canonical_name="Dara Okafor"))
        assert mention["name"] == "Dara Okafor"
        assert report["kept_similarity"] == 0

    def test_rule_5_the_threshold_is_configurable(self, agentcore):
        out, mention, report = single_mention_run(
            agentcore,
            fixed(canonical_name="Dora Hartfold"),
            config=base_config(minRenameSimilarity=0.95),
        )
        # "dona"/"whitfold" share no 3-letter word with "dara hartfeld"; ratio < 0.95.
        assert report["outcomes"][0]["reason"] == "rename_too_far"

    def test_the_rules_run_in_order(self, agentcore):
        # Low confidence AND an invented URL AND a far rename: rule 3 decides.
        out, mention, report = single_mention_run(
            agentcore,
            fixed(
                confidence=0.1, source_urls=["https://invented.example.org"], canonical_name="Zed"
            ),
        )
        assert report["outcomes"][0]["reason"] == "low_confidence"
        assert report["kept_similarity"] == 0

    def test_a_case_only_change_is_a_rename(self, agentcore):
        out, mention, report = single_mention_run(agentcore, fixed(canonical_name="dara hartfeld"))
        assert mention["name"] == "dara hartfeld"
        assert mention["name_before_web"] == "Dara Hartfeld"
        assert report["renamed"] == 1


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


def errors(caplog):
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


class TestSearchFailures:
    @pytest.mark.parametrize(
        "code",
        [
            "ValidationException",
            "ThrottlingException",
            "ServiceUnavailableException",
            "InternalServerException",
        ],
    )
    def test_a_per_group_search_error_keeps_the_name(self, agentcore, caplog, code):
        client, stubber = agentcore
        stub_error(stubber, code)
        stub_search(stubber, "Robyn Halley")
        caplog.set_level(logging.WARNING)
        data = mention_only()
        data["items"][0]["mentioned_people"].append({"name": "Robyn Halley"})
        models = FakeModels(answer_from({"Robyn Halley": ("person", "Robyn Halley", "none")}))
        out = run(FakeCtx(web_search=client, models=models), data)
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        # 1.2.0: a name left unchecked makes the run partial.
        assert report["status"] == "partial"
        assert report["errored_reasons"] == {"search_error": 1}
        assert out["items"][0]["mentioned_people"][0] == {"name": "Dara Hartfeld"}
        assert outcome(out, "Dara Hartfeld")["reason"] == "search_error"
        assert outcome(out, "Robyn Halley")["outcome"] == "applied"
        assert report["errored"] == 1
        warning = next(r for r in caplog.records if "web search failed" in r.getMessage())
        assert (warning.error_code, warning.group_ordinal) == (code, 1)
        assert errors(caplog) == []

    @pytest.mark.parametrize(
        ("code", "reason"),
        [
            ("AccessDeniedException", "access_denied"),
            ("ResourceNotFoundException", "tool_not_found"),
        ],
    )
    def test_a_configuration_fault_opens_the_circuit(self, agentcore, caplog, code, reason):
        client, stubber = agentcore
        calls = []
        # before-parameter-build fires ahead of the Stubber's before-call answer.
        client.meta.events.register(
            "before-parameter-build.bedrock-agentcore.InvokeWebSearch",
            lambda **kw: calls.append(1),
        )
        stub_error(stubber, code, 403)
        caplog.set_level(logging.INFO)
        out = run(FakeCtx(web_search=client, config=base_config(searchConcurrency=2)), interview())
        stubber.assert_no_pending_responses()
        assert len(calls) == 1
        report = out["web_classification"]
        assert (report["status"], report["degraded_reason"]) == ("degraded", reason)
        assert report["searched"] == 1
        assert {(r["outcome"], r["reason"]) for r in report["outcomes"]} == {
            ("errored", "web_search_unavailable")
        }
        assert report["errored"] == 4
        # Every name is unchanged.
        expected = interview()
        for item in expected["items"]:
            item["mentioned_organizations"] = []
        assert out["items"] == expected["items"]
        (record,) = errors(caplog)
        assert code in record.getMessage()
        assert "Remedy" in record.getMessage()

    def test_access_denied_logs_the_grant_remedy(self, agentcore, caplog):
        client, stubber = agentcore
        stub_error(stubber, "AccessDeniedException", 403)
        caplog.set_level(logging.ERROR)
        run(FakeCtx(web_search=client), mention_only())
        (record,) = errors(caplog)
        assert "bedrock-agentcore:InvokeWebSearch" in record.getMessage()
        assert "permissions boundary" in record.getMessage()

    def test_a_client_without_the_operation_degrades_without_a_call(self, caplog):
        class OldSdk:
            pass

        caplog.set_level(logging.ERROR)
        models = FakeModels()
        out = run(FakeCtx(web_search=OldSdk(), models=models), interview())
        report = out["web_classification"]
        assert (report["status"], report["degraded_reason"]) == (
            "degraded",
            "sdk_missing_operation",
        )
        assert report["searched"] == 0
        assert models.calls == []
        (record,) = errors(caplog)
        assert "redeploy layers" in record.getMessage()

    @pytest.mark.parametrize(
        "failure",
        [
            UnknownServiceError(service_name="bedrock-agentcore", known_service_names=["s3"]),
            RuntimeError("simulated construction fault"),
        ],
        ids=["unknown-service", "other"],
    )
    def test_a_client_that_cannot_be_built_degrades(self, monkeypatch, caplog, failure):
        def broken_client(*_args, **_kwargs):
            raise failure

        monkeypatch.setattr(boto3, "client", broken_client)
        caplog.set_level(logging.ERROR)
        models = FakeModels()
        out = run(FakeCtx(web_search=None, models=models), interview())
        report = out["web_classification"]
        assert (report["status"], report["degraded_reason"]) == (
            "degraded",
            "sdk_missing_operation",
        )
        assert report["searched"] == 0
        assert models.calls == []
        (record,) = errors(caplog)
        assert "redeploy layers" in record.getMessage()

    def test_empty_results_keep_the_name_without_a_classifier_call(self, agentcore):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld", results=[])
        models = FakeModels()
        out = run(FakeCtx(web_search=client, models=models), mention_only())
        assert models.calls == []
        row = out["web_classification"]["outcomes"][0]
        assert (row["outcome"], row["reason"]) == ("kept", "no_results")


class TestClassifierFailures:
    def test_no_models_client_degrades_and_searches_nothing(self, agentcore, caplog):
        client, stubber = agentcore
        caplog.set_level(logging.ERROR)
        out = run(FakeCtx(web_search=client, models=None), interview())
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert (report["status"], report["degraded_reason"]) == ("degraded", "models_unavailable")
        assert {r["reason"] for r in report["outcomes"]} == {"classify_error"}
        assert report["searched"] == 0
        assert len(errors(caplog)) == 1

    @pytest.mark.parametrize(
        "exc",
        [
            ModelInvocationError("provider failed", code="MODELS-500", status_code=502),
            TimeoutError("read timed out"),
        ],
    )
    def test_a_failed_batch_keeps_its_names(self, agentcore, caplog, exc):
        client, stubber = agentcore
        stub_interview(stubber)
        caplog.set_level(logging.WARNING)
        out = run(FakeCtx(web_search=client, models=FakeModels(raises=exc)), interview())
        report = out["web_classification"]
        # 1.2.0: partial, and a non-403 failure is never retried.
        assert report["status"] == "partial"
        assert report["errored_reasons"] == {"classify_error": report["errored"]}
        assert report["classifier_calls"] == 1
        assert {r["reason"] for r in report["outcomes"]} == {"classify_error"}
        assert out["items"][0]["participants"][0]["name"] == "Dara Hartfeld"
        warning = next(r for r in caplog.records if "classifier call failed" in r.getMessage())
        assert warning.batch_ordinal == 1
        assert errors(caplog) == []

    def test_an_unparseable_answer_is_an_invalid_verdict(self, agentcore, caplog):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        caplog.set_level(logging.WARNING)
        bad = {"output": {"messages": [{"role": "assistant", "content": "not json"}]}}
        # 1.3.0: the unanswered group is asked once more, and the second
        # unparseable answer ends it invalid_verdict.
        models = FakeModels(responses=[bad, copy.deepcopy(bad)])
        out = run(FakeCtx(web_search=client, models=models), mention_only())
        assert out["web_classification"]["outcomes"][0]["reason"] == "invalid_verdict"
        assert len([r for r in caplog.records if "failed validation" in r.getMessage()]) == 2
        assert out["web_classification"]["classifier_calls"] == 2

    def test_a_json_message_is_read_when_there_is_no_object(self, agentcore):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        url = results_for("Dara Hartfeld")[0]["url"]
        verdicts = {
            "verdicts": [
                {
                    "id": "c1",
                    "verdict": "person",
                    "canonical_name": "Dara Hartfield",
                    "org_type": "none",
                    "confidence": 0.9,
                    "source_urls": [url],
                    "reason": "r",
                    # 1.3.0: a text answer is checked against the whole verdict schema.
                    "same_subject": True,
                    "excluded_results": [],
                }
            ]
        }
        models = FakeModels(
            responses=[
                {
                    "output": {
                        "messages": [{"content": "```json\n" + json.dumps(verdicts) + "\n```"}]
                    }
                }
            ]
        )
        out = run(FakeCtx(web_search=client, models=models), mention_only())
        assert out["items"][0]["mentioned_people"][0]["name"] == "Dara Hartfield"
        assert out["web_classification"]["classifier_calls"] == 1

    def test_a_schema_violation_invalidates_only_that_entry(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        models = FakeModels()
        first = models.invoke  # build a normal answer, then mark entry 0 as violating

        def invoke(*args, **kwargs):
            result = first(*args, **kwargs)
            result["diagnostics"] = {
                "schemaViolations": [{"path": "/verdicts/0/confidence", "message": "bad"}]
            }
            return result

        models.invoke = invoke
        out = run(FakeCtx(web_search=client, models=models), interview())
        assert outcome(out, "Dara Hartfeld")["reason"] == "invalid_verdict"
        assert outcome(out, "Robyn Halley")["outcome"] == "applied"


class TestTimeBudget:
    def test_names_past_the_budget_keep_their_value(self, agentcore, caplog):
        client, stubber = agentcore
        stub_search(stubber, QUERIES[0])
        stub_search(stubber, QUERIES[1])
        # start, search 1, search 2, search 3 (over), search 4 (over), classify (over)
        ticks = itertools.chain([0, 10, 20], itertools.repeat(10_000))
        caplog.set_level(logging.WARNING)
        models = FakeModels()
        ctx = FakeCtx(
            web_search=client,
            models=models,
            config=base_config(reuseExistingVerdicts=False, timeBudgetSeconds=60),
            clock=lambda: next(ticks),
        )
        out = run(ctx, interview())
        stubber.assert_no_pending_responses()
        report = out["web_classification"]
        assert report["searched"] == 2
        assert outcome(out, "Examplecorp")["reason"] == "time_budget"
        assert outcome(out, "Robyn Halley")["reason"] == "time_budget"
        assert report["errored"] == 4  # the two searched groups miss the classifier too
        assert models.calls == []
        assert len([r for r in caplog.records if "time budget" in r.getMessage()]) == 1
        # 1.2.0: four names were not checked.
        assert report["status"] == "partial"
        assert report["errored_reasons"] == {"time_budget": 4}

    def test_the_module_clock_is_the_default(self, agentcore, monkeypatch):
        client, stubber = agentcore
        ticks = itertools.chain([0], itertools.repeat(10_000))
        monkeypatch.setattr(node, "_now", lambda: next(ticks))
        out = run(
            FakeCtx(web_search=client, config=base_config(reuseExistingVerdicts=False)),
            mention_only(),
        )
        stubber.assert_no_pending_responses()
        assert out["web_classification"]["outcomes"][0]["reason"] == "time_budget"


class TestWiringFaults:
    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("maxTokens", 512),
            ("maxResults", 11),
            ("classifyBatchSize", 0),
            ("searchConcurrency", 6),
            ("minConfidence", 1.2),
            ("minRenameSimilarity", -0.1),
            ("maxSourcesPerEntity", 4),
            ("timeBudgetSeconds", 600),
            ("maxResults", 2.5),
            ("reasoningEffort", "max"),
            ("reuseExistingVerdicts", "maybe"),
        ],
    )
    def test_an_out_of_range_parameter_is_permanent_and_named(self, agentcore, name, value):
        client, _ = agentcore
        with pytest.raises(NodePermanentError, match=name):
            run(FakeCtx(web_search=client, config=base_config(**{name: value})), interview())

    @pytest.mark.parametrize("data", [None, "text", {"analysis": "x"}])
    def test_no_analysis_object_is_permanent(self, agentcore, data):
        client, _ = agentcore
        with pytest.raises(NodePermanentError, match="no analysis object"):
            run(FakeCtx(web_search=client, config=base_config(analysisPath="analysis")), data)

    def test_a_missing_prompt_is_permanent(self, agentcore):
        client, _ = agentcore
        with pytest.raises(NodePermanentError, match="prompt"):
            run(FakeCtx(web_search=client, config=base_config(prompt={})), interview())

    def test_empty_items_are_skipped(self, agentcore):
        client, _ = agentcore
        out = run(FakeCtx(web_search=client), {"items": [], "other": 1})
        assert out["web_classification"]["status"] == "skipped"
        assert out["other"] == 1

    def test_a_nested_analysis_path_is_honoured(self, agentcore):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        out = run(
            FakeCtx(web_search=client, config=base_config(analysisPath="analysis")),
            {"analysis": mention_only()},
        )
        assert out["analysis"]["items"][0]["mentioned_people"][0]["name"] == "Dara Hartfield"
        assert out["web_classification"]["searched"] == 1


# ---------------------------------------------------------------------------
# Data handling, logs and the declared output
# ---------------------------------------------------------------------------


class TestNoStoredExtracts:
    def test_result_text_never_reaches_the_output_or_a_log(self, agentcore, caplog):
        client, stubber = agentcore
        stub_interview(stubber)
        caplog.set_level(logging.DEBUG)
        models = FakeModels()
        out = run(FakeCtx(web_search=client, models=models), interview())
        # It did reach the classifier — that is the one place it may go.
        assert "EXTRACT-TEXT" in models.calls[0]["prompt"]["slots"]["candidates"]
        assert "EXTRACT-TEXT" not in json.dumps(out, default=str)
        for record in caplog.records:
            assert "EXTRACT-TEXT" not in record.getMessage()
            assert "EXTRACT-TEXT" not in json.dumps(vars(record), default=str)

    @staticmethod
    def _models_client() -> ModelsClient:
        """A real Models client, so its call is recorded the way it is in a step."""
        answer = answer_from(DEFAULT_ANSWERS)

        class Response:
            status_code = 200
            headers: dict[str, str] = {}

            def __init__(self, data):
                self._data = data

            def json(self):
                return self._data

        def request_fn(_method, _url, *, data, **_):
            candidates = json.loads(json.loads(data)["prompt"]["slots"]["candidates"])
            verdicts = [answer(c) for c in candidates]
            return Response({"data": {"output": {"object": {"verdicts": verdicts}}}})

        client = ModelsClient(
            base_url="https://models.example.test",
            tenant_id="t",
            correlation_id="c",
            request_fn=request_fn,
        )
        client._signed_headers = lambda *a, **k: {"Content-Type": "application/json"}
        return client

    @pytest.fixture
    def recording(self, monkeypatch):
        monkeypatch.delenv("MEDIALAKE_RECORD_CALLS", raising=False)
        call_recorder.stop()
        call_recorder.start()
        yield
        call_recorder.stop()

    def test_the_recorded_calls_keep_no_result_text(self, agentcore, recording):
        client, stubber = agentcore
        stub_interview(stubber)
        out = run(FakeCtx(web_search=client, models=self._models_client()), interview())
        document = call_recorder.stop()
        assert out["web_classification"]["renamed"] > 0  # the classifier answer was used
        dumped = json.dumps(document, ensure_ascii=False)
        assert "EXTRACT-TEXT" not in dumped
        searches = [c for c in document["calls"] if c["operation"] == "InvokeWebSearch"]
        assert [c["request"]["searchQuery"] for c in searches] == QUERIES
        first = searches[0]["response"]["results"][0]
        assert first["url"] == "https://news.example.com/dara-hartfeld-exampel-bank/1"
        assert first["text"] == f"<web result text omitted, {len(text_of(QUERIES[0])) + 3} chars>"
        (classifier,) = [c for c in document["calls"] if c["kind"] == "models"]
        sent = json.loads(classifier["request"]["body"]["prompt"]["slots"]["candidates"])
        assert sent[0]["results"][0]["url"] == first["url"]
        assert sent[0]["results"][0]["text"].startswith("<web result text omitted")

    def test_a_layer_without_the_recorder_filter_does_not_search(
        self, agentcore, recording, monkeypatch, caplog
    ):
        client, _ = agentcore  # nothing queued: a search would fail the stubber
        monkeypatch.delattr(call_recorder, "add_filter")
        caplog.set_level(logging.ERROR)
        models = FakeModels()
        out = run(FakeCtx(web_search=client, models=models), interview())
        report = out["web_classification"]
        assert (report["status"], report["degraded_reason"], report["searched"]) == (
            "degraded",
            "sdk_missing_operation",
            0,
        )
        assert models.calls == []
        (record,) = errors(caplog)
        assert "call_recorder.add_filter" in record.getMessage()
        assert "EXTRACT-TEXT" not in json.dumps(call_recorder.stop())

    def test_the_completion_log_carries_counters_only(self, agentcore, caplog):
        client, stubber = agentcore
        stub_interview(stubber)
        caplog.set_level(logging.INFO)
        run(FakeCtx(web_search=client), interview())
        (record,) = [
            r for r in caplog.records if r.getMessage() == "CLASSIFY_ENTITIES_WEB_COMPLETED"
        ]
        assert record.levelno == logging.INFO
        assert record.web_kept_similarity == 0
        assert record.web_groups == 4
        assert record.web_status == "ok"
        dumped = json.dumps(vars(record), default=str)
        for leaked in ("Dara", "Example", "https://", "Exampel"):
            assert leaked not in dumped


class TestDeclaredOutput:
    def test_a_full_run_matches_the_manifest(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        out = run(FakeCtx(web_search=client), interview())
        assert_output_matches_manifest(out, MANIFEST, handle="analysis")

    def test_a_degraded_run_matches_the_manifest(self):
        out = run(FakeCtx(web_search=object()), interview())
        assert_output_matches_manifest(out, MANIFEST, handle="analysis")

    def test_the_report_carries_every_counter(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        report = run(FakeCtx(web_search=client), interview())["web_classification"]
        declared = {
            p.split(".", 1)[1]
            for p in (
                f["path"]
                for h in MANIFEST["connections"]["outputs"]
                for f in h.get("output_schema") or []
            )
            if p.startswith("web_classification.")
        }
        assert set(report) == declared
        assert report["model"] == "anthropic.claude-haiku-5-5"
        assert report["prompt_id"] == "prompt-web-classification"
        assert report["searched_at"] == "2026-11-15T08:40:12Z"

    def test_outcomes_are_capped_at_200(self):
        class Empty:
            def invoke_web_search(self, **_):
                return {"results": []}

        data = {
            "items": [
                {"mentioned_people": [{"name": f"Example Person {n:03d}"} for n in range(205)]}
            ]
        }
        report = run(FakeCtx(web_search=Empty(), config=base_config(searchConcurrency=5)), data)[
            "web_classification"
        ]
        assert report["groups"] == 205
        assert len(report["outcomes"]) == 200
        assert report["outcomes_truncated"] is True
        assert report["kept"] == 205


# ---------------------------------------------------------------------------
# End to end with the real collect-entities 1.2.0 projection
# ---------------------------------------------------------------------------

_WEB_METADATA = {
    "webClassification": "web_classification",
    "webConfidence": "web_confidence",
    "webSources": "web_sources",
    "webSearchedAt": "web_searched_at",
}
_PERSON_KEYS = ("persona", "mentionedPersona", "onScreenSpeaker")
MENTIONED_ORGANIZATION_SPEC = {
    "key": "mentionedOrganization",
    "entityTypeId": "organization",
    "itemsPath": "mentioned_organizations",
    "namePath": "name",
    "aliasPaths": ["name_before_web", "name_as_spoken", "name_on_screen"],
    "metadataPaths": {"orgType": "web_org_type", **_WEB_METADATA},
    "excludeMatching": {"itemsPath": "participants", "namePath": "affiliation"},
    "assetEdge": {"relationshipType": "mentions"},
}


def web_verified_specs() -> list[dict[str, Any]]:
    """The routed pipeline's collect specs with the web-verification additions."""
    routed = _REPO / (
        "extensions/templates/resources/pipelines/news-interview-lower-third-routed-pipeline/"
        "1.0.0/body.json"
    )
    body = json.loads(routed.read_text(encoding="utf-8"))
    (collect,) = [n for n in body["nodes"] if n["instanceId"] == "n_collect_entities"]
    specs = json.loads(json.dumps(collect["configuration"]["collect"]))
    out = []
    for spec in specs:
        if spec["key"] in _PERSON_KEYS:
            spec["aliasPaths"] = [*spec.get("aliasPaths", []), "name_before_web"]
            spec["metadataPaths"] = {**spec.get("metadataPaths", {}), **_WEB_METADATA}
        if spec["key"] == "organization":
            spec["aliasPaths"] = ["affiliation_before_web"]
            spec["metadataPaths"] = {
                "orgType": "affiliation_org_type",
                **{k: f"affiliation_{v}" for k, v in _WEB_METADATA.items()},
            }
        if spec["key"] == "location":
            out.append(MENTIONED_ORGANIZATION_SPEC)
        out.append(spec)
    return out


def _load_collect_entities():
    path = _REPO / "extensions/nodes/collect-entities/1.0.0/src/handler.py"
    spec = importlib.util.spec_from_file_location("_collect_entities_1_0_0", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_collect_entities_1_0_0"] = module
    spec.loader.exec_module(module)
    return module


class TestCollectEntitiesProjection:
    def test_collect_entities_turns_the_web_fields_into_aliases_and_metadata(self, agentcore):
        client, stubber = agentcore
        stub_interview(stubber)
        out = run(FakeCtx(web_search=client), interview())
        collect = _load_collect_entities()
        specs = {s["key"]: s for s in web_verified_specs()}
        item = out["items"][0]
        extra = {"assetId": "asset-1"}

        person = collect._build_candidate(specs["persona"], item["participants"][0], extra)
        assert person["name"] == "Dara Hartfield"
        assert "Dara Hartfeld" in person["aliases"]
        assert person["metadata"]["webClassification"] == "person"
        assert person["metadata"]["webConfidence"] == 0.92
        assert person["metadata"]["webSources"][0]["url"].startswith("https://news.example.com/")
        assert person["metadata"]["webSearchedAt"] == "2026-11-15T08:40:12Z"

        org = collect._build_candidate(specs["organization"], item["participants"][0], extra)
        assert org["name"] == "Example Bank"
        assert org["aliases"] == ["Exampel Bank"]
        assert org["metadata"]["orgType"] == "company"
        assert org["metadata"]["webClassification"] == "organization"
        assert set(org["metadata"]) == {"orgType", *_WEB_METADATA}

        moved = collect._build_candidate(
            specs["mentionedOrganization"], item["mentioned_organizations"][0], extra
        )
        assert moved["name"] == "Example Corp"
        assert moved["aliases"] == ["Examplecorp"]  # name_as_spoken equals the new name
        assert moved["metadata"]["orgType"] == "company"
        assert moved["metadata"]["webClassification"] == "organization"

        screen = collect._build_candidate(
            specs["onScreenSpeaker"], item["on_screen_speakers"][0], extra
        )
        assert screen["name"] == "Robyn Halley"
        assert screen["aliases"] == ["ROBYN HALLEY"]
        assert screen["metadata"]["webClassification"] == "person"

    def test_the_specs_match_the_shipped_web_verified_body(self):
        body_path = _REPO / (
            "extensions/templates/resources/pipelines/"
            "news-interview-lower-third-agentcore-pipeline/1.0.0/body.json"
        )
        if not body_path.is_file():
            pytest.skip("the web-verified body ships in a later commit")
        body = json.loads(body_path.read_text(encoding="utf-8"))
        (collect,) = [n for n in body["nodes"] if n["instanceId"] == "n_collect_entities"]
        assert collect["configuration"]["collect"] == web_verified_specs()


# ---------------------------------------------------------------------------
# 1.1.0 — a name card's organisation is locked
# ---------------------------------------------------------------------------

_AFFILIATIONS = Path(__file__).resolve().parent / "fixtures" / "sample_evening_affiliations.json"

#: A recorded classifier reason for the "Dock Solutions" verdict. It is the model's
#: prose, not search-result text.
ROW_23_REASON = (
    "Results describe Dock Solutions, LLC, a drilling and blasting company, and a rock "
    "breaker seller; these are companies with the same name, so the match to the "
    "affiliation is uncertain."
)


def sample_evening() -> dict[str, Any]:
    """Items 1 and 9 of the example programme as merge-onscreen-names writes them."""
    fixture = json.loads(_AFFILIATIONS.read_text())
    return {"items": [{"participants": it["participants"]} for it in fixture["items"]]}


class Routing:
    """A web search client that answers every query with neutral example.com pages."""

    def __init__(self):
        self.queries: list[str] = []

    def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
        self.queries.append(searchQuery)
        return {"results": results_for(searchQuery)}


def verdicts(table: dict[str, tuple], *, reason="The cited result names this entity."):
    """name -> (verdict, canonical, org_type); any other name is not_found."""

    def answer(candidate):
        verdict, canonical, org_type = table.get(candidate["name"], ("not_found", "", "none"))
        return {
            "id": candidate["id"],
            "verdict": verdict,
            "canonical_name": canonical or None,
            "org_type": org_type,
            "confidence": 0.8,
            "source_urls": [r["url"] for r in candidate["results"] if r.get("url")][:2],
            "reason": reason,
        }

    return answer


def dahlin(out) -> dict[str, Any]:
    return next(p for p in out["items"][1]["participants"] if p.get("speaker_id") == "SPEAKER_11")


def run_b2(answer, *, config=None, http=None, data=None):
    client = Routing()
    models = FakeModels(answer)
    ctx = FakeCtx(
        web_search=client,
        models=models,
        config=config or base_config(),
        http=http or FakeHttp(),
    )
    out = run(ctx, data or sample_evening())
    return out, client, models


class TestTheFixture:
    def test_it_holds_no_search_text(self):
        """Names, roles, affiliations and card fields only: no URL, result or web field."""
        allowed = {
            "speaker_id",
            "name",
            "role",
            "affiliation",
            "affiliation_as_spoken",
            "affiliation_source",
            "on_screen_organization",
            "name_on_screen_verified",
        }
        fixture = json.loads(_AFFILIATIONS.read_text())
        for item in fixture["items"]:
            assert set(item) == {"item_index", "kind", "participants"}
            for p in item["participants"]:
                assert set(p) <= allowed, set(p) - allowed
        assert "://" not in _AFFILIATIONS.read_text()

    def test_it_is_what_merge_1_4_0_writes(self):
        p = dahlin(sample_evening())
        assert (p["affiliation"], p["affiliation_as_spoken"], p["affiliation_source"]) == (
            "Dokk Solutions",
            "Dock Solutions",
            "lower_third",
        )


class TestQueryContext:
    def test_a_one_person_affiliation_is_searched_with_the_person(self):
        out, client, _ = run_b2(verdicts({}))
        assert "Dokk Solutions Karin Dahlin" in client.queries
        assert "Republican Market Square Partnership Sandra Whitlock" in client.queries
        assert outcome(out, "Dokk Solutions")["query"] == "Dokk Solutions Karin Dahlin"

    def test_a_shared_affiliation_keeps_its_bare_name(self):
        out, client, _ = run_b2(verdicts({}))
        assert "Northwind" in client.queries
        assert outcome(out, "Northwind")["query"] == "Northwind"

    def test_the_spoken_spelling_is_never_searched(self):
        _, client, models = run_b2(verdicts({}))
        assert not any(q.startswith("Dock Solutions") for q in client.queries)
        candidate = next(
            c
            for call in range(len(models.calls))
            for c in models.candidates(call)
            if c["name"] == "Dokk Solutions"
        )
        assert candidate["alternate_spellings"] == ["Dock Solutions"]

    def test_the_locked_spelling_is_the_search_name_whatever_the_counts(self):
        data = sample_evening()
        # Two other people say "Dock Solutions" (unlocked): the card still names it.
        for name in ("Guest One", "Guest Two"):
            data["items"][1]["participants"].append(
                {"speaker_id": name, "name": name, "affiliation": "Dock Solutions"}
            )
        out, client, _ = run_b2(verdicts({}), data=data)
        row = outcome(out, "Dokk Solutions")
        assert row["query"] == "Dokk Solutions"
        assert not any(q.startswith("Dock Solutions") for q in client.queries)

    def test_a_speaker_label_is_no_context(self):
        data = {"items": [{"participants": [{"name": "Speaker 1", "affiliation": "Acme"}]}]}
        _, client, _ = run_b2(verdicts({}), data=data)
        assert client.queries == ["Acme"]


class TestTheLock:
    def test_a_case_only_canonical_is_taken_with_its_sources(self):
        out, _, _ = run_b2(
            verdicts({"Dokk Solutions": ("organization", "DOKK Solutions", "company")})
        )
        p = dahlin(out)
        assert p["affiliation"] == "DOKK Solutions"
        assert p["affiliation_before_web"] == "Dokk Solutions"
        assert p["affiliation_org_type"] == "company"
        assert [s["url"] for s in p["affiliation_web_sources"]] == [
            "https://news.example.com/dokk-solutions-karin-dahlin/1",
            "https://news.example.com/dokk-solutions-karin-dahlin/2",
        ]
        assert outcome(out, "Dokk Solutions")["reason"] == "renamed"

    def test_the_homonym_is_refused_and_nothing_is_written(self):
        out, _, _ = run_b2(
            verdicts({"Dokk Solutions": ("organization", "Dock Solutions", "company")})
        )
        p = dahlin(out)
        assert p["affiliation"] == "Dokk Solutions"
        assert not any(k.startswith("affiliation_web") or k == "affiliation_org_type" for k in p)
        assert "affiliation_before_web" not in p
        row = outcome(out, "Dokk Solutions")
        assert (row["outcome"], row["reason"], row["source_urls"]) == (
            "kept",
            "ocr_name_differs",
            [],
        )
        report = out["web_classification"]
        assert report["kept_ocr"] == 1
        assert report["kept"] >= 1

    def test_a_legal_form_adds_sources_but_keeps_the_card_letters(self):
        out, _, _ = run_b2(
            verdicts({"Dokk Solutions": ("organization", "DOKK Solutions LLC", "company")})
        )
        p = dahlin(out)
        assert p["affiliation"] == "Dokk Solutions"
        assert "affiliation_before_web" not in p
        assert p["affiliation_org_type"] == "company"
        assert p["affiliation_web_classification"] == "organization"
        assert len(p["affiliation_web_sources"]) == 2
        assert outcome(out, "Dokk Solutions")["reason"] == "confirmed"

    def test_a_filled_affiliation_is_locked_too(self):
        out, _, _ = run_b2(
            verdicts(
                {
                    "Republican Market Square Partnership": (
                        "organization",
                        "Republican Market Square Caucus",
                        "political_party",
                    )
                }
            )
        )
        sandra = out["items"][1]["participants"][0]
        assert sandra["affiliation"] == "Republican Market Square Partnership"
        assert outcome(out, "Republican Market Square Partnership")["reason"] == "ocr_name_differs"

    def test_an_unlocked_affiliation_is_renamed_as_in_1_0_0(self):
        data = sample_evening()
        p = dahlin(data)
        p.pop("affiliation_source")
        p.pop("affiliation_as_spoken")
        p["affiliation"] = "Dock Solutions"
        out, client, _ = run_b2(
            verdicts({"Dock Solutions": ("organization", "Docks Solutions Group", "company")}),
            data=data,
        )
        assert "Dock Solutions Karin Dahlin" in client.queries
        p = dahlin(out)
        assert p["affiliation"] == "Docks Solutions Group"
        assert p["affiliation_before_web"] == "Dock Solutions"

    def test_an_unlocked_occurrence_in_a_locked_group_is_renamed(self):
        data = sample_evening()
        data["items"][1]["participants"].append(
            {"speaker_id": "X", "name": "Other Person", "affiliation": "Dock Solutions"}
        )
        out, _, _ = run_b2(
            verdicts({"Dokk Solutions": ("organization", "DOKK Solutions", "company")}), data=data
        )
        other = out["items"][1]["participants"][-1]
        assert other["affiliation"] == "DOKK Solutions"
        assert other["affiliation_before_web"] == "Dock Solutions"
        assert dahlin(out)["affiliation"] == "DOKK Solutions"

    def test_the_northwind_affiliation_is_unaffected(self):
        out, _, _ = run_b2(
            verdicts({"Northwind": ("organization", "Northwind Holdings", "company")})
        )
        scarlet = out["items"][0]["participants"][2]
        assert scarlet["affiliation"] == "Northwind Holdings"
        assert scarlet["affiliation_before_web"] == "Northwind"

    @pytest.mark.parametrize(
        ("a", "b", "same"),
        [
            ("Dokk Solutions", "DOKK SOLUTIONS", True),
            ("Dokk Solutions", "DOKK Solutions, LLC", True),
            ("Dokk Solutions", "Dokk Solutions Inc.", True),
            ("Dokk Solutions", "Dock Solutions", False),
            ("Dokk Solutions", "Dokk Solutions Group", False),
            ("Co", "Co", True),
        ],
    )
    def test_the_organisation_key(self, a, b, same):
        assert (node._org_key(a) == node._org_key(b)) is same


class TestUncertainty:
    def test_the_real_row_23_reason_is_refused(self):
        out, _, _ = run_b2(
            verdicts(
                {"Dokk Solutions": ("organization", "DOKK Solutions", "company")},
                reason=ROW_23_REASON,
            )
        )
        p = dahlin(out)
        assert p["affiliation"] == "Dokk Solutions"
        assert "affiliation_web_sources" not in p
        row = outcome(out, "Dokk Solutions")
        assert (row["outcome"], row["reason"]) == ("kept", "uncertain_reason")
        assert out["web_classification"]["kept_uncertain"] >= 1

    def test_switched_off_the_verdict_is_judged_as_in_1_0_0(self):
        out, _, _ = run_b2(
            verdicts(
                {"Dokk Solutions": ("organization", "DOKK Solutions", "company")},
                reason=ROW_23_REASON,
            ),
            config=base_config(rejectUncertainVerdicts=False),
        )
        assert dahlin(out)["affiliation"] == "DOKK Solutions"
        assert out["web_classification"]["kept_uncertain"] == 0

    @pytest.mark.parametrize(
        "reason",
        [
            "Uncertainty remains about the match.",
            "It is UNCLEAR which company is meant.",
            "The match is uncertain.",
            # 1.2.0: moved from the not-caught list below.
            "The results describe a different person with the same name.",
        ],
    )
    def test_the_marker_words(self, reason):
        assert node._uncertain({"reason": reason})

    @pytest.mark.parametrize(
        "reason",
        [
            "The cited page is unrelated to the candidate.",
            "The spelling is not supported by the results.",
            "Certainly the same organisation.",
            None,
            42,
        ],
    )
    def test_correct_verdicts_are_not_caught(self, reason):
        assert not node._uncertain({"reason": reason})

    def test_a_wrong_value_is_fatal(self):
        with pytest.raises(NodePermanentError, match="rejectUncertainVerdicts"):
            run_b2(verdicts({}), config=base_config(rejectUncertainVerdicts="maybe"))


class TestReuseOfALockedGroup:
    def _http(self, name, aliases):
        return FakeHttp(
            search={
                "Dokk Solutions": [
                    {
                        "entityId": "ent-org",
                        "entityTypeId": "organization",
                        "name": name,
                        "aliases": aliases,
                    }
                ]
            },
            entities={"ent-org": stored_entity("ent-org", name, "organization")},
        )

    def test_the_misspelt_entity_of_an_earlier_run_is_not_reused(self):
        http = self._http("Dock Solutions", [])
        out, client, _ = run_b2(verdicts({}), http=http)
        assert outcome(out, "Dokk Solutions")["outcome"] != "reused"
        assert "Dokk Solutions Karin Dahlin" in client.queries
        looked_up = [c[1]["q"] for c in http.calls if c[1] and "q" in c[1]]
        assert "Dokk Solutions" in looked_up
        assert "Dock Solutions" not in looked_up

    def test_an_alias_match_named_as_another_body_is_not_reused(self):
        http = self._http("Dock Solutions", ["Dokk Solutions"])
        out, client, _ = run_b2(verdicts({}), http=http)
        assert outcome(out, "Dokk Solutions")["outcome"] != "reused"
        assert "Dokk Solutions Karin Dahlin" in client.queries

    def test_an_entity_named_as_the_card_is_reused(self):
        http = self._http("DOKK Solutions", ["Dock Solutions"])
        out, client, _ = run_b2(verdicts({}), http=http)
        row = outcome(out, "Dokk Solutions")
        assert row["outcome"] == "reused"
        assert not any(q.startswith("Dokk Solutions") for q in client.queries)
        assert dahlin(out)["affiliation"] == "DOKK Solutions"


# ===========================================================================
# 1.2.0 — card names, titles, the WAF, the size budget, spoken
# organisations, wider doubt, same-subject citations
# ===========================================================================

_FIXTURES = Path(__file__).resolve().parent / "fixtures"


def rv_people() -> dict[str, Any]:
    fixture = json.loads((_FIXTURES / "rv_people.json").read_text())
    return {"items": fixture["items"]}


def run_with(answer=None, *, data, config=None, http=None, models=None, client=None, clock=None):
    client = client or Routing()
    models = models or FakeModels(answer)
    ctx = FakeCtx(
        web_search=client,
        models=models,
        config=config or base_config(),
        http=http or FakeHttp(),
        clock=clock,
    )
    return run(ctx, data), client, models


def hailey(out) -> dict[str, Any]:
    return out["items"][0]["participants"][0]


def candidate_named(models, name) -> dict[str, Any]:
    return next(
        c for call in range(len(models.calls)) for c in models.candidates(call) if c["name"] == name
    )


class TestTheTwoSpeakerFixture:
    def test_it_holds_no_search_text(self):
        text = (_FIXTURES / "rv_people.json").read_text()
        assert "://" not in text and "web_" not in text

    def test_hailey_is_name_locked(self):
        p = hailey(rv_people())
        assert (p["name"], p["name_source"], p["name_on_screen_verified"]) == (
            "Hailey Reinz",
            "lower_third",
            True,
        )


class TestCardLock:
    def test_the_card_spelling_is_searched_and_the_asr_one_is_not_shown(self):
        _, client, models = run_with(verdicts({}), data=rv_people())
        assert "Hailey Reinz" in client.queries
        assert not any(q.startswith("Haylee") for q in client.queries)
        assert candidate_named(models, "Hailey Reinz")["alternate_spellings"] == ["HAILEY REINZ"]
        assert candidate_named(models, "Kacie Brand")["alternate_spellings"] == ["Sen. Kacie Brand"]

    def test_a_verdict_for_the_asr_spelling_is_refused(self):
        out, _, _ = run_with(
            verdicts({"Hailey Reinz": ("person", "Haylee Ryons", "none")}), data=rv_people()
        )
        p = hailey(out)
        assert p["name"] == "Hailey Reinz"
        assert not any(k.startswith("web_") for k in p)
        assert "name_before_web" not in p
        row = outcome(out, "Hailey Reinz")
        assert (row["outcome"], row["reason"], row["source_urls"]) == (
            "kept",
            "card_name_differs",
            [],
        )
        assert out["web_classification"]["kept_card"] == 1

    def test_the_card_spelling_is_confirmed_with_sources(self):
        out, _, _ = run_with(
            verdicts({"Hailey Reinz": ("person", "Hailey Reinz", "none")}), data=rv_people()
        )
        p = hailey(out)
        assert p["name"] == "Hailey Reinz"
        assert p["name_source"] == "lower_third"
        assert p["web_classification"] == "person"
        assert len(p["web_sources"]) == 2
        assert outcome(out, "Hailey Reinz")["reason"] == "confirmed"

    def test_a_letter_case_change_is_the_only_rename(self):
        out, _, _ = run_with(
            verdicts({"Hailey Reinz": ("person", "HAILEY REINZ", "none")}), data=rv_people()
        )
        p = hailey(out)
        assert p["name"] == "HAILEY REINZ"
        assert p["name_source"] == "lower_third"
        # The replaced value equals name_on_screen after case folding: no second alias.
        assert "name_before_web" not in p
        assert outcome(out, "Hailey Reinz")["reason"] == "renamed"

    def test_the_full_name_adds_sources_and_keeps_the_card_name(self):
        out, _, _ = run_with(
            verdicts({"Kacie Brand": ("person", "Kacie Boyle Brand", "none")}), data=rv_people()
        )
        brand = out["items"][1]["participants"][0]
        assert brand["name"] == "Kacie Brand"
        assert len(brand["web_sources"]) == 2
        assert outcome(out, "Kacie Brand")["reason"] == "confirmed"

    @pytest.mark.parametrize(
        ("answer", "outcome_kind"),
        [
            (verdicts({"Hailey Reinz": ("person", "Hailey Reinz", "none")}), "applied"),
            (verdicts({"Hailey Reinz": ("person", "Haylee Ryons", "none")}), "kept"),
            (None, "errored"),
        ],
        ids=["applied", "kept", "errored"],
    )
    def test_an_unlocked_asr_mention_takes_the_card_name(self, answer, outcome_kind):
        data = rv_people()
        data["items"][0]["mentioned_people"].append({"name": "Haylee Ryons"})
        models = (
            FakeModels(raises=ModelInvocationError("boom", status_code=500))
            if answer is None
            else None
        )
        out, _, _ = run_with(answer, data=data, models=models)
        mention = out["items"][0]["mentioned_people"][-1]
        assert mention["name"] == "Hailey Reinz"
        assert mention["name_before_web"] == "Haylee Ryons"
        assert mention["name_source"] == "lower_third"
        assert outcome(out, "Hailey Reinz")["outcome"] == outcome_kind
        assert hailey(out)["name"] == "Hailey Reinz"

    def test_an_earlier_asr_entity_is_not_reused(self):
        http = FakeHttp(
            search={
                "Hailey Reinz": [
                    {
                        "entityId": "ent-k",
                        "entityTypeId": "person",
                        "name": "Haylee Ryons",
                        "aliases": ["Hailey Reinz"],
                    }
                ]
            },
            entities={"ent-k": stored_entity("ent-k", "Haylee Ryons", "person")},
        )
        out, client, _ = run_with(verdicts({}), data=rv_people(), http=http)
        assert outcome(out, "Hailey Reinz")["outcome"] != "reused"
        assert "Hailey Reinz" in client.queries

    def test_switched_off_it_is_1_1_0(self):
        out, _, models = run_with(
            verdicts({"Hailey Reinz": ("person", "Haylee Ryons", "none")}),
            data=rv_people(),
            config=base_config(lockCardNames=False),
        )
        p = hailey(out)
        assert (p["name"], p["name_source"]) == ("Haylee Ryons", "web_search")
        assert "Haylee Ryons" in candidate_named(models, "Hailey Reinz")["alternate_spellings"]

    def test_a_card_verified_participant_is_never_cleared(self):
        out, _, _ = run_with(
            verdicts({"Hailey Reinz": ("organization", "Hailey Reinz", "company")}),
            data=rv_people(),
        )
        assert hailey(out)["name"] == "Hailey Reinz"
        assert out["web_classification"]["participants_unnamed"] == 0


class TestTitlesAndAliases:
    def test_a_title_leaves_the_web_name(self):
        data = mention_only("Ty Suton")
        out, _, _ = run_with(
            verdicts({"Ty Suton": ("person", "Sen. Ty Sutton", "none")}), data=data
        )
        entry = out["items"][0]["mentioned_people"][0]
        assert (entry["name"], entry["name_before_web"]) == ("Ty Sutton", "Ty Suton")

    def test_removing_only_a_title_is_a_rename(self):
        data = mention_only("Sen. Ty Sutton")
        out, _, _ = run_with(
            verdicts({"Sen. Ty Sutton": ("person", "Ty Sutton", "none")}), data=data
        )
        entry = out["items"][0]["mentioned_people"][0]
        assert (entry["name"], entry["name_before_web"]) == ("Ty Sutton", "Sen. Ty Sutton")

    def test_the_vance_alias_is_stored_once(self):
        out, _, _ = run_with(
            verdicts({"R.T. Kessler": ("person", "RT Kessler", "none")}), data=rv_people()
        )
        kessler = out["items"][0]["mentioned_people"][0]
        assert kessler["name"] == "RT Kessler"
        assert kessler["name_as_spoken"] == "R.T. Kessler"
        assert "name_before_web" not in kessler

    def test_an_old_name_in_no_other_alias_field_is_kept(self):
        out, _, _ = run_with(
            verdicts({"Dara Hartfeld": ("person", "Dara Hartfield", "none")}), data=mention_only()
        )
        assert out["items"][0]["mentioned_people"][0]["name_before_web"] == "Dara Hartfeld"

    def test_an_affiliation_alias_is_not_repeated(self):
        data = sample_evening()
        p = dahlin(data)
        p.pop("affiliation_source")
        out, _, _ = run_with(
            verdicts({"Dokk Solutions": ("organization", "Dokk Solutions Group", "company")}),
            data={"items": [{"participants": [{**p, "affiliation_as_spoken": "Dokk Solutions"}]}]},
        )
        assert out["items"][0]["participants"][0]["affiliation"] == "Dokk Solutions Group"
        assert "affiliation_before_web" not in out["items"][0]["participants"][0]

    def test_the_title_rules_are_the_merges(self):
        path = (
            _REPO / "extensions" / "nodes" / "merge-onscreen-names" / "1.0.0" / "src" / "handler.py"
        )
        spec = importlib.util.spec_from_file_location("merge_onscreen_names_for_classify", path)
        merge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(merge)
        assert node._HONORIFICS == merge._HONORIFICS
        assert node._TITLE_WORDS == merge._TITLE_WORDS
        assert node._GLUED_TITLE.pattern == merge._GLUED_TITLE.pattern
        for name in (
            "Rep.Bryce Donnelly",
            "SEN.KACIE BRAND",
            "Sen. Warner",
            "Speaker Dale Hendry",
            "Judge Reinholt",
            "Mayor Addison",
            "JUDGE",
            "Lt. Gov. Jane Doe",
            "Vice President Marguerite Okoye",
            "Mary Major",
            "Drew Barrington",
            "Revis",
            "R.T. Kessler",
        ):
            assert node._split_title(name) == merge._split_title(
                name, merge._HONORIFICS, merge._TITLE_WORDS
            ), name


class TestNeutralizer:
    @pytest.mark.parametrize(
        "text",
        [
            "see ../../etc/passwd here",
            r"open ..\..\windows\win.ini now",
            "a %2e%2e%2f b",
            "a %252e%252e%255c b",
            "x ....// y",
            "z \uff0e\uff0e\uff0f w",
            "q .. / r",
            "%C0%AE%C0%AE%C0%AF s",
        ],
    )
    def test_no_dot_run_followed_by_a_separator_is_left(self, text):
        assert not node._TRAVERSAL.search(node._neutralize(text))

    def test_system_file_names_lose_their_separator(self):
        assert node._neutralize("etc/passwd") == "etc passwd"
        assert node._neutralize("C:\\boot.ini") == "C:\\boot ini"
        assert "etc passwd" in node._neutralize("../../etc/passwd")

    @pytest.mark.parametrize(
        "text",
        [
            "Rates and/or yields rose 24/7 in the U.S. economy... analysts said",
            "A page with a link ](https://example.com/a/b) and a path a/b/c",
            "",
        ],
    )
    def test_prose_is_unchanged(self, text):
        assert node._neutralize(text) == text

    def test_the_request_holds_the_neutralised_text_and_it_is_counted(self):
        class Traversal:
            queries: list = []

            def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
                return {
                    "results": [
                        {
                            "title": "Profile ../../",
                            "url": "https://news.example.com/a",
                            "text": "Dara Hartfeld bio, see ](../../etc/passwd) for more",
                        },
                        {"title": "Clean", "url": "https://news.example.com/b", "text": "clean"},
                    ]
                }

        out, _, models = run_with(
            verdicts({"Dara Hartfeld": ("person", "Dara Hartfield", "none")}),
            data=mention_only(),
            client=Traversal(),
        )
        slot = models.calls[0]["prompt"]["slots"]["candidates"]
        assert "../" not in slot and "etc/passwd" not in slot
        assert "Dara Hartfeld bio" in slot
        assert out["web_classification"]["snippets_neutralized"] == 1


class Waf(FakeModels):
    """The Models API behind a WAF: a 403 whenever the request body holds ``marker``."""

    def __init__(self, marker="BLOCKME", *, on_call=None, **kw):
        super().__init__(verdicts({}, reason="The cited result names this entity."), **kw)
        self.marker = marker
        self.on_call = on_call

    def invoke(self, model, input, *, mode="chat", prompt=None, **kw):
        if self.on_call:
            self.on_call()
        if self.marker in prompt["slots"]["candidates"]:
            self.calls.append({"model": model, "input": input, "mode": mode, "prompt": prompt})
            raise ModelInvocationError("Models Service returned status 403", status_code=403)
        return super().invoke(model, input, mode=mode, prompt=prompt, **kw)


class Marked:
    """A web search client: the query ``marked`` gets the marker in its text (and title)."""

    def __init__(self, marked, *, in_title=False):
        self.marked = marked
        self.in_title = in_title
        self.queries: list[str] = []

    def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
        self.queries.append(searchQuery)
        results = results_for(searchQuery)
        if searchQuery in self.marked:
            for r in results:
                r["text"] += " BLOCKME"
                if self.in_title:
                    r["title"] += " BLOCKME"
        return {"results": results}


_FIVE = ["Person Alpha", "Person Bravo", "Person Charlie", "Person Delta", "Person Echo"]


def five(names=_FIVE):
    return {"items": [{"mentioned_people": [{"name": n} for n in names]}]}


def all_found(candidate):
    return {
        "id": candidate["id"],
        "verdict": "person",
        "canonical_name": candidate["name"],
        "org_type": "none",
        "confidence": 0.9,
        "source_urls": [r["url"] for r in candidate["results"]][:1],
        "reason": "The cited result names this entity.",
    }


class TestBlockedBatches:
    def test_split_then_titles_recovers_the_marked_half(self, caplog):
        models = Waf()
        models.answer = all_found
        caplog.set_level(logging.WARNING)
        out, _, _ = run_with(data=five(), models=models, client=Marked({"Person Charlie"}))
        report = out["web_classification"]
        assert len(models.calls) == 4
        assert report["classifier_calls"] == 4
        assert report["classifier_blocked"] == 2
        assert report["classified_from_titles"] == 3
        assert report["status"] == "ok"
        assert report["errored"] == 0
        # The batch, the marked half, its titles-only retry, the other half.
        sizes = [len(models.candidates(i)) for i in range(4)]
        assert sizes == [5, 3, 3, 2]
        assert all("text" not in r for c in models.candidates(2) for r in c["results"])
        for name in _FIVE[:3]:
            assert outcome(out, name)["evidence"] == "titles"
        for name in _FIVE[3:]:
            assert outcome(out, name)["evidence"] == "results"
        blocked = [r for r in caplog.records if "classifier call blocked" in r.getMessage()]
        assert [(r.status_code, r.batch_ordinal, r.attempt) for r in blocked] == [
            (403, 1, "batch"),
            (403, 1, "half"),
        ]
        for r in blocked:
            assert "Person" not in r.getMessage()

    def test_a_blocked_titles_call_errors_its_groups_and_the_run_is_partial(self):
        models = Waf()
        models.answer = all_found
        out, _, _ = run_with(
            data=five(), models=models, client=Marked({"Person Charlie"}, in_title=True)
        )
        report = out["web_classification"]
        assert report["classifier_blocked"] == 3
        assert report["status"] == "partial"
        assert report["degraded_reason"] is None
        assert report["errored_reasons"] == {"classify_blocked": 3}
        for name in _FIVE[:3]:
            assert outcome(out, name)["reason"] == "classify_blocked"
        assert outcome(out, "Person Delta")["outcome"] == "applied"

    def test_a_batch_of_one_skips_the_split(self):
        models = Waf()
        models.answer = all_found
        out, _, _ = run_with(
            data=five(["Person Charlie"]), models=models, client=Marked({"Person Charlie"})
        )
        assert len(models.calls) == 2
        assert outcome(out, "Person Charlie")["evidence"] == "titles"

    def test_a_500_is_not_retried(self):
        models = FakeModels(raises=ModelInvocationError("boom", status_code=500))
        out, _, _ = run_with(data=five(), models=models)
        assert len(models.calls) == 1
        assert out["web_classification"]["errored_reasons"] == {"classify_error": 5}
        assert out["web_classification"]["classifier_blocked"] == 0

    def test_switched_off_one_attempt_reported_partial(self):
        models = Waf()
        out, _, _ = run_with(
            data=five(),
            models=models,
            client=Marked({"Person Charlie"}),
            config=base_config(retryBlockedBatches=False),
        )
        report = out["web_classification"]
        assert len(models.calls) == 1
        assert report["status"] == "partial"
        assert report["errored_reasons"] == {"classify_error": 5}

    def test_the_time_budget_stops_the_retries(self):
        state = {"t": 0}
        models = Waf(on_call=lambda: state.update(t=10_000))
        out, _, _ = run_with(
            data=five(),
            models=models,
            client=Marked({"Person Charlie"}),
            clock=lambda: state["t"],
            config=base_config(reuseExistingVerdicts=False),
        )
        assert len(models.calls) == 1
        assert out["web_classification"]["errored_reasons"] == {"time_budget": 5}


class Long:
    """A web search client with five long results per query."""

    def __init__(self, chars=600, title=""):
        self.chars = chars
        self.title = title
        self.queries: list[str] = []

    def invoke_web_search(self, *, webSearchId, searchQuery, maxResults):
        self.queries.append(searchQuery)
        slug = searchQuery.lower().replace(" ", "-")
        return {
            "results": [
                {
                    "title": f"{searchQuery} {self.title}profile {n}",
                    "url": f"https://news.example.com/{slug}/{n}",
                    "text": ("word " * self.chars)[: self.chars],
                }
                for n in range(1, maxResults + 1)
            ]
        }


def _sent_bytes(call) -> int:
    return node._body_bytes(
        {
            "model": call["model"],
            "input": call["input"],
            "mode": call["mode"],
            "prompt": call["prompt"],
        }
    )


class TestRequestSize:
    def test_no_request_exceeds_the_budget(self):
        names = [f"Example Person {n:02d}" for n in range(28)]
        models = FakeModels(all_found)
        out, _, _ = run_with(
            data=five(names), models=models, client=Long(), config=base_config(snippetChars=600)
        )
        assert all(_sent_bytes(c) + 768 <= 8192 for c in models.calls)
        report = out["web_classification"]
        assert report["max_request_bytes"] == max(_sent_bytes(c) for c in models.calls)
        assert report["errored"] == 0

    def test_the_default_snippet_is_cut_at_a_word(self):
        models = FakeModels(all_found)
        run_with(data=mention_only("Example Person"), models=models, client=Long())
        texts = [r["text"] for c in models.candidates(0) for r in c["results"]]
        assert all(len(t) <= 350 and t.endswith("word") for t in texts)

    def test_an_oversize_group_is_shortened_then_sent_with_titles(self):
        models = FakeModels(all_found)
        out, _, _ = run_with(
            data=mention_only("Example Person"),
            models=models,
            client=Long(title="x" * 250 + " "),
            config=base_config(maxRequestBytes=4096, snippetChars=600),
        )
        report = out["web_classification"]
        assert report["snippets_shortened"] == 1
        sent = models.candidates(0)[0]["results"]
        assert all(len(r.get("text", "")) < 600 for r in sent)
        assert _sent_bytes(models.calls[0]) + 768 <= 4096 or all("text" not in r for r in sent)

    def test_titles_only_when_it_cannot_fit(self):
        models = FakeModels(all_found)
        out, _, _ = run_with(
            data=mention_only("Example Person"),
            models=models,
            client=Long(title="y" * 290 + " "),
            config=base_config(maxRequestBytes=4096, snippetChars=600, maxResults=10),
        )
        assert all("text" not in r for r in models.candidates(0)[0]["results"])
        assert outcome(out, "Example Person")["evidence"] == "titles"

    def test_snippet_chars_zero_sends_titles_only(self):
        models = FakeModels(all_found)
        out, _, _ = run_with(
            data=mention_only("Example Person"),
            models=models,
            client=Long(),
            config=base_config(snippetChars=0),
        )
        assert all("text" not in r for r in models.candidates(0)[0]["results"])
        assert outcome(out, "Example Person")["evidence"] == "titles"
        assert out["web_classification"]["snippets_shortened"] == 0

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("snippetChars", 601),
            ("maxRequestBytes", 1000),
            ("maxOrganizationSearches", 51),
            ("lockCardNames", "maybe"),
            ("retryBlockedBatches", 3),
        ],
    )
    def test_a_parameter_out_of_bounds_is_fatal(self, key, value):
        with pytest.raises(NodePermanentError, match=key):
            run_with(data=mention_only(), config=base_config(**{key: value}))


def spoken_orgs(*names, extra=None):
    item = {"mentioned_organizations": [{"name": n, "name_as_spoken": n} for n in names]}
    item.update(extra or {})
    return {"items": [item]}


class TestSpokenOrganisations:
    def test_an_organisation_verdict_is_applied_in_place(self):
        out, client, _ = run_with(
            verdicts({"Exampel Holdings": ("organization", "Example Holdings", "company")}),
            data=spoken_orgs("Exampel Holdings"),
        )
        (entry,) = out["items"][0]["mentioned_organizations"]
        assert entry["name"] == "Example Holdings"
        assert entry["web_org_type"] == "company"
        assert entry["web_type"] == "organization"
        assert "moved_from" not in entry
        assert out["web_classification"]["retyped"] == 0
        assert client.queries == ["Exampel Holdings"]

    def test_a_person_verdict_never_makes_it_a_person(self):
        out, _, _ = run_with(
            verdicts({"Nvidia": ("person", "Nvidia", "none")}), data=spoken_orgs("Nvidia")
        )
        assert out["items"][0]["mentioned_organizations"][0]["name"] == "Nvidia"
        assert outcome(out, "Nvidia")["reason"] == "slot_not_allowed"

    def test_a_spelling_shared_with_a_card_affiliation_is_locked(self):
        data = sample_evening()
        data["items"][1]["mentioned_organizations"] = [
            {"name": "Dock Solutions", "name_as_spoken": "Dock Solutions"}
        ]
        out, _, _ = run_with(
            verdicts({"Dokk Solutions": ("organization", "Dock Solutions", "company")}), data=data
        )
        assert outcome(out, "Dokk Solutions")["reason"] == "ocr_name_differs"
        assert out["items"][1]["mentioned_organizations"][0]["name"] == "Dock Solutions"
        assert dahlin(out)["affiliation"] == "Dokk Solutions"

    def test_at_most_twelve_are_searched_the_most_mentioned_first(self):
        names = [f"Org {n:02d}" for n in range(1, 16)]
        data = spoken_orgs(*names)
        data["items"].append(spoken_orgs("Org 15", "Org 15")["items"][0])
        out, client, _ = run_with(verdicts({}), data=data)
        report = out["web_classification"]
        assert len(client.queries) == 12
        assert "Org 15" in client.queries
        assert report["kept_cap"] == 3
        assert {r["name"] for r in report["outcomes"] if r["reason"] == "over_cap"} == {
            "Org 12",
            "Org 13",
            "Org 14",
        }

    def test_a_reused_group_does_not_count(self):
        names = [f"Org {n:02d}" for n in range(1, 16)]
        http = FakeHttp(
            search={
                "Org 01": [
                    {
                        "entityId": "e1",
                        "entityTypeId": "organization",
                        "name": "Org 01",
                        "aliases": [],
                    }
                ]
            },
            entities={"e1": stored_entity("e1", "Org 01", "organization", orgType="company")},
        )
        out, client, _ = run_with(verdicts({}), data=spoken_orgs(*names), http=http)
        assert outcome(out, "Org 01")["outcome"] == "reused"
        assert len(client.queries) == 12
        assert out["web_classification"]["kept_cap"] == 2

    def test_a_group_with_a_person_slot_is_never_capped(self):
        data = spoken_orgs(extra={"mentioned_people": [{"name": "Org X"}]})
        data["items"][0]["mentioned_organizations"] = [{"name": "Org X"}]
        out, client, _ = run_with(
            verdicts({}), data=data, config=base_config(maxOrganizationSearches=0)
        )
        assert client.queries == ["Org X"]
        assert out["web_classification"]["kept_cap"] == 0

    def test_zero_turns_spoken_organisation_checks_off(self):
        out, client, _ = run_with(
            verdicts({}), data=spoken_orgs("Apple"), config=base_config(maxOrganizationSearches=0)
        )
        assert client.queries == []
        assert outcome(out, "Apple")["reason"] == "over_cap"


class TestCompanyAsSpeaker:
    def test_a_mixed_group_reports_the_skipped_participant(self):
        data = {
            "items": [
                {
                    "participants": [{"speaker_id": "SPEAKER_05", "name": "Nvidia"}],
                    "mentioned_people": [{"name": "Nvidia"}],
                }
            ]
        }
        out, _, _ = run_with(verdicts({"Nvidia": ("brand", "Nvidia", "brand")}), data=data)
        p = out["items"][0]["participants"][0]
        assert (p["name"], p["name_before_web"], p["web_outcome"]) == (
            None,
            "Nvidia",
            "slot_not_allowed",
        )
        row = outcome(out, "Nvidia")
        assert (row["outcome"], row["skipped_slots"]) == ("applied", {"participant": 1})
        assert out["items"][0]["mentioned_organizations"][0]["web_org_type"] == "brand"
        assert out["web_classification"]["participants_unnamed"] == 1


_PHRASES = [
    "uncertain",
    "uncertainty",
    "unclear",
    "not necessarily",
    "may refer to",
    "may or may not be",
    "may or may not refer to",
    "might refer to",
    "could refer to",
    "cannot confirm",
    "can't confirm",
    "can\u2019t confirm",
    "cannot be confirmed",
    "unable to confirm",
    "not confirmed",
    "possibly",
    "with the same name",
    "share the same name",
    "sharing the same name",
    "of the same name",
    "same-name",
    "homonym",
    "homonyms",
    "namesake",
    "namesakes",
]


class TestWiderDoubt:
    def test_the_classifier_reasons_refuse_exactly_the_two_wrong_confirmations(self):
        fixture = json.loads((_FIXTURES / "classifier_reasons.json").read_text())
        reasons = fixture["reasons"]
        assert len(reasons) == 53
        refused = [r["canonical_name"] for r in reasons if node._uncertain({"reason": r["reason"]})]
        assert refused == ["Dock Solutions", "Priti Mehra"]
        for r in reasons:
            assert node._uncertain({"reason": r["reason"]}) is r["refused"], r["canonical_name"]

    @pytest.mark.parametrize("phrase", _PHRASES)
    def test_every_phrase(self, phrase):
        assert node._uncertain({"reason": f"The results {phrase.upper()} the guest."})

    @pytest.mark.parametrize("name", ["Mitchell Feldon", "Tom Bertrand", "Tessa Holden"])
    def test_excluding_one_other_result_is_not_doubt(self, name):
        fixture = json.loads((_FIXTURES / "classifier_reasons.json").read_text())
        reason = next(r["reason"] for r in fixture["reasons"] if r["canonical_name"] == name)
        assert not node._uncertain({"reason": reason})


def subject_answer(**fields):
    def answer(candidate):
        verdict = all_found(candidate)
        verdict["source_urls"] = [r["url"] for r in candidate["results"]]
        verdict.update(fields)
        return verdict

    return answer


class TestSameSubject:
    def test_mixed_subjects_are_kept(self):
        out, _, _ = run_with(subject_answer(same_subject=False), data=mention_only())
        row = outcome(out, "Dara Hartfeld")
        assert (row["outcome"], row["reason"]) == ("kept", "mixed_subjects")
        assert out["web_classification"]["kept_mixed"] == 1
        assert "web_sources" not in out["items"][0]["mentioned_people"][0]

    def test_an_excluded_result_is_not_cited(self):
        out, _, _ = run_with(
            subject_answer(same_subject=True, excluded_results=[1]), data=mention_only()
        )
        sources = out["items"][0]["mentioned_people"][0]["web_sources"]
        assert [s["url"] for s in sources] == ["https://news.example.com/dara-hartfeld/2"]

    def test_excluding_every_cited_result_leaves_no_citation(self):
        out, _, _ = run_with(subject_answer(excluded_results=[1, 2]), data=mention_only())
        assert outcome(out, "Dara Hartfeld")["reason"] == "no_valid_citation"

    @pytest.mark.parametrize(
        "fields",
        [
            {"same_subject": "yes"},
            {"excluded_results": "1"},
            {"excluded_results": [0]},
            {"excluded_results": [True]},
            {"excluded_results": list(range(1, 12))},
        ],
    )
    def test_a_malformed_field_is_an_invalid_verdict(self, fields):
        out, _, _ = run_with(subject_answer(**fields), data=mention_only())
        assert outcome(out, "Dara Hartfeld")["reason"] == "invalid_verdict"
        assert out["web_classification"]["status"] == "partial"


# ===========================================================================
# 1.3.0 — text answers checked here, incomplete answers asked again, orgType
# ===========================================================================

_SUNRISE = json.loads((_FIXTURES / "sample_show_classifier_answers.json").read_text())

# 1.3.1: a recorded classifier call sent [ECB, Mara Daley] and answered ECB only; the
# re-ask of Mara Daley alone answered with this text: a correct verdict in a bare array.
_MARA_DALEY_URLS = [
    "https://en.wikipedia.org/wiki/Mara_C._Daley",
    "https://ref.example.org/9c5e57324e",
    "https://ref.example.org/68163a389b",
    "https://ref.example.org/6abef9bda3",
    "https://en.wikipedia.org/wiki/Mara_C._Daley",
]
_ECB_URLS = [
    "https://ref.example.org/168b70f6ca",
    "https://ref.example.org/b41ae0a2cd",
    "https://ref.example.org/259c63381e",
    "https://ref.example.org/7ce3acc18a",
    "https://ref.example.org/c5ab52c942",
]
_ECB_ANSWER = (
    '{"verdicts":[{"id":"c1","verdict":"organization","canonical_name":"ECB",'
    '"org_type":"government","confidence":0.9,"source_urls":["https://ref.example.org/'
    '168b70f6ca","https://ref.example.org/c5ab52c942"],"reason":"Results from the '
    "central bank's own site show the European Central Bank, "
    'the institution Clarisse Valdermoor leads, so ECB names the central bank.",'
    '"same_subject":true,"excluded_results":[]}]}'
)
_MARA_DALEY_RE_ASK = (
    '[{"id":"c1","verdict":"person","canonical_name":"Mara Daley","org_type":"none",'
    '"confidence":0.95,"source_urls":["https://en.wikipedia.org/wiki/Mara_C._Daley",'
    '"https://ref.example.org/9c5e57324e",'
    '"https://ref.example.org/68163a389b"],"reason":"Results consistently describe '
    "Mara C. Daley, economist and "
    'President of the Federal Reserve Bank of San Francisco, matching the Fed context.",'
    '"same_subject":true,"excluded_results":[]}]'
)


def _text_result(verdicts: Any) -> dict[str, Any]:
    """An answer as prompt 2.0.0 returns it: text, no object."""
    content = verdicts if isinstance(verdicts, str) else json.dumps({"verdicts": verdicts})
    return {"output": {"messages": [{"role": "assistant", "content": content}], "toolCalls": []}}


def _object_result(verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    """An answer as prompt 1.1.0 returned it under its contract."""
    return {"output": {"messages": [], "object": {"verdicts": verdicts}}}


def _full(**verdict: Any) -> dict[str, Any]:
    base = {
        "id": "c1",
        "verdict": "person",
        "canonical_name": "Dara Hartfield",
        "org_type": "none",
        "confidence": 0.9,
        "source_urls": ["https://example.test/a"],
        "reason": "The cited result names this person.",
        "same_subject": True,
        "excluded_results": [],
    }
    base.update(verdict)
    return base


class TestTextAnswers:
    """Prompt 2.0.0 declares no output contract, so nothing upstream checks the JSON."""

    def test_a_complete_entry_passes(self):
        verdicts, bad = node._read_answer(_text_result([_full()]))
        assert verdicts == [_full()] and bad == set()

    @pytest.mark.parametrize(
        "change",
        [
            {"same_subject": None},
            {"excluded_results": [0]},
            {"verdict": "company"},
            {"org_type": "firm"},
            {"id": "c" * 17},
            {"confidence": "0.9"},
            {"confidence": True},
            {"source_urls": ["a", "b", "c", "d"]},
            {"reason": "r" * 301},
            {"note": "an extra key"},
        ],
    )
    def test_an_entry_that_breaks_the_schema_is_dropped(self, change):
        entry = {**_full(), **change}
        verdicts, bad = node._read_answer(
            _text_result([entry, _full(id="c2", canonical_name="Robyn Halley")])
        )
        assert bad == {0}
        assert len(verdicts) == 2

    @pytest.mark.parametrize("field", node._VERDICT_REQUIRED)
    def test_every_required_field_is_required(self, field):
        entry = {k: v for k, v in _full().items() if k != field}
        assert node._read_answer(_text_result([entry]))[1] == {0}

    @pytest.mark.parametrize(
        "content",
        [
            "not json",
            json.dumps({"verdicts": [_full()], "note": "x"}),
            json.dumps({"verdicts": [_full(id=f"c{i}") for i in range(11)]}),
            # 1.3.1: a bare array is read only when it holds one to ten objects.
            json.dumps([]),
            json.dumps(["c1"]),
            json.dumps([_full(), "c2"]),
            json.dumps([[_full()]]),
            json.dumps([_full(id=f"c{i}") for i in range(11)]),
            json.dumps({"verdicts": [_full()], "verdict": "person"}),
        ],
    )
    def test_an_answer_that_is_not_the_object_is_not_read(self, content):
        assert node._read_answer(_text_result(content)) == (None, set())

    def test_the_sample_show_re_ask_bare_array_is_read(self):
        """1.3.1: a re-ask of Mara Daley alone answered [{...}], with no wrapper."""
        verdicts, bad = node._read_answer(_text_result(_MARA_DALEY_RE_ASK))
        assert bad == set()
        assert [(v["id"], v["verdict"], v["canonical_name"]) for v in verdicts] == [
            ("c1", "person", "Mara Daley")
        ]

    def test_a_fenced_bare_array_is_read(self):
        content = "```json\n" + json.dumps([_full()]) + "\n```"
        assert node._read_answer(_text_result(content)) == ([_full()], set())

    def test_an_entry_of_a_bare_array_that_breaks_the_schema_is_dropped(self):
        entry = {**_full(), "note": "an extra key"}
        content = json.dumps([entry, _full(id="c2", canonical_name="Robyn Halley")])
        verdicts, bad = node._read_answer(_text_result(content))
        assert bad == {0}
        assert len(verdicts) == 2

    def test_prose_around_the_object_is_tolerated(self):
        content = "Here it is:\n" + json.dumps({"verdicts": [_full()]}) + "\nDone."
        assert node._read_answer(_text_result(content)) == ([_full()], set())

    def test_an_object_answer_is_read_as_before(self):
        result = _object_result([{"id": "c1", "verdict": "person"}])
        result["diagnostics"] = {"schemaViolations": [{"path": "/verdicts/0/confidence"}]}
        verdicts, bad = node._read_answer(result)
        assert verdicts == [{"id": "c1", "verdict": "person"}] and bad == {0}


class TestPlaceholders:
    def test_every_placeholder_of_the_sample_show_run_is_recognised(self):
        """14 of 24 example calls answered with one placeholder; the 10 others are answers."""
        flagged = [
            call["call"]
            for call in _SUNRISE["calls"]
            if any(node._placeholder(v) for v in call["verdicts"])
        ]
        assert flagged == [1, 2, 3, 4, 5, 7, 8, 9, 13, 14, 15, 17, 18, 22]
        complete = [c for c in _SUNRISE["calls"] if c["call"] not in flagged]
        assert all(len(c["verdicts"]) == len(c["candidates"]) for c in complete)
        assert {c["finish_reason"] for c in _SUNRISE["calls"]} == {"stop"}
        assert max(c["output_tokens"] for c in _SUNRISE["calls"] if c["call"] in flagged) <= 88

    def test_no_real_reason_is_a_placeholder(self):
        reasons = [r if isinstance(r, str) else r["reason"] for r in _CLASSIFIER_REASONS_LIST()]
        for reason in reasons:
            assert not node._placeholder({"reason": reason, "confidence": 0, "source_urls": []}), (
                reason
            )

    def test_a_not_found_with_a_reason_is_an_answer(self):
        verdict = _full(verdict="not_found", confidence=0, source_urls=[])
        assert not node._placeholder(verdict)


def _CLASSIFIER_REASONS_LIST() -> list[Any]:
    return json.loads((_FIXTURES / "classifier_reasons.json").read_text())["reasons"]


class _Budget:
    def over_budget(self) -> bool:
        return False


class _Replay:
    """Answers in order; records the candidates of every call."""

    def __init__(self, answers: list[dict[str, Any]]):
        self.answers = list(answers)
        self.calls: list[list[dict[str, Any]]] = []

    def invoke(self, model, input, *, mode="chat", prompt=None, **_):
        self.calls.append(json.loads(prompt["slots"]["candidates"]))
        return copy.deepcopy(self.answers.pop(0))


def _real_group(candidate: dict[str, Any], ordinal: int):
    occurrences = [
        node._Occurrence(
            slot=slot,
            entry={},
            item={},
            list_key="items",
            name=candidate["name"],
            alternates=list(candidate.get("alternate_spellings") or []),
            role=candidate.get("role"),
            affiliation=candidate.get("affiliation"),
        )
        for slot in candidate["slots"]
    ]
    group = node._Group(ordinal, occurrences)
    # Only the number and URL are kept; the title here is the host, never the page's.
    group.results = [
        {"n": r["n"], "url": r["url"], "title": urlparse(r["url"] or "").hostname}
        for r in candidate["results"]
    ]
    group.searched_at = "2026-11-18T07:13:00Z"
    return group


def _synthetic_answer(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """SYNTHETIC complete verdicts for a retry: the recorded calls were never retried."""
    out = []
    for cid, c in candidates:
        org = "organization" in c["slots"] or "affiliation" in c["slots"]
        url = next(r["url"] for r in c["results"] if r["url"])
        out.append(
            _full(
                id=cid,
                verdict="organization" if org else "person",
                canonical_name=c["name"],
                org_type="company" if org else "none",
                source_urls=[url],
                reason="Synthetic retry answer: the cited result names this entity.",
            )
        )
    return out


def _run_call(call: dict[str, Any], *, retry: bool, retry_answer=None):
    """One recorded classifier call through _answer, then validation per group."""
    s = node._settings(base_config(retryIncompleteAnswers=retry))
    groups = [_real_group(c, i) for i, c in enumerate(call["candidates"])]
    batch = [(g, s["snippet_chars"]) for g in groups]
    answers = [_object_result(copy.deepcopy(call["verdicts"]))]
    if retry_answer is not None:
        answers.append(retry_answer(call))
    models = _Replay(answers)
    ctx = FakeCtx(web_search=None, models=models)
    report = node._new_report(s)
    node._answer(ctx, batch, s, {"maxTokens": 8000}, _Budget(), report, 1, "batch")
    outcomes = []
    for group in groups:
        applied = None if group.outcome else node._validate(group, s, report)
        outcomes.append(
            (group.name, "applied" if applied else group.outcome, group.reason, applied)
        )
    return outcomes, report, models


def _unanswered_candidates(call, models_calls_index=1):
    return [(c["id"], c) for c in call["candidates"]]


class TestIncompleteAnswers:
    """24 example classifier answers."""

    def test_without_the_retry_the_1_2_0_outcome_is_reproduced(self):
        reasons = Counter()
        for call in _SUNRISE["calls"]:
            outcomes, report, models = _run_call(call, retry=False)
            reasons.update(reason for _n, outcome, reason, _a in outcomes if outcome != "applied")
            assert len(models.calls) == 1
        assert reasons["invalid_verdict"] == 25
        assert reasons["low_confidence"] == 3

    def test_with_the_retry_every_unanswered_group_is_asked_once_more(self):
        incomplete = retried = recovered = 0
        for call in _SUNRISE["calls"]:

            def answer(c):
                pairs = [(f"c{i + 1}", cand) for i, cand in enumerate(c["candidates"])]
                return _text_result(_synthetic_answer(pairs))

            outcomes, report, models = _run_call(call, retry=True, retry_answer=answer)
            incomplete += report["classifier_incomplete"]
            recovered += report["classified_on_retry"]
            if len(models.calls) == 2:
                retried += 1
                # The retry carries exactly the unanswered groups.
                assert [c["name"] for c in models.calls[1]] == [
                    c["name"] for c in call["candidates"]
                ]
            assert not [o for o in outcomes if o[2] == "invalid_verdict"]
        assert incomplete == retried == 14
        assert recovered == 28

    def test_the_valdermoor_and_netflix_batch_recovers_with_the_real_replay(self):
        """Call 2, retried with replay R3's answer."""
        call = next(c for c in _SUNRISE["calls"] if c["call"] == 2)
        replay = _SUNRISE["replays_of_call_2"]["r3"]["verdicts"]
        outcomes, report, _ = _run_call(
            call, retry=True, retry_answer=lambda _c: _text_result(replay)
        )
        by_name = {name: (outcome, applied) for name, outcome, _r, applied in outcomes}
        assert by_name["Clarisse Valdermoor"][0] == "applied"
        assert by_name["Netflix"][0] == "applied"
        assert node._org_type(by_name["Netflix"][1]) == "company"
        assert report["classified_on_retry"] == 2

    def test_a_placeholder_retry_ends_invalid_verdict_with_no_third_call(self):
        call = next(c for c in _SUNRISE["calls"] if c["call"] == 2)
        outcomes, report, models = _run_call(
            call, retry=True, retry_answer=lambda c: _object_result(copy.deepcopy(c["verdicts"]))
        )
        assert [o[2] for o in outcomes] == ["invalid_verdict", "invalid_verdict"]
        assert len(models.calls) == 2
        assert report["classifier_incomplete"] == 1
        assert report["classified_on_retry"] == 0

    def test_an_x_placeholder_is_retried_rather_than_kept_low_confidence(self):
        call = next(c for c in _SUNRISE["calls"] if c["call"] == 3)  # Tessa Holden
        outcomes, _, models = _run_call(
            call, retry=True, retry_answer=lambda c: _object_result(copy.deepcopy(c["verdicts"]))
        )
        assert len(models.calls[1]) == 2
        assert [o[2] for o in outcomes] == ["invalid_verdict", "invalid_verdict"]

    def test_a_complete_answer_makes_one_call(self):
        call = next(c for c in _SUNRISE["calls"] if c["call"] == 6)
        _outcomes, report, models = _run_call(call, retry=True)
        assert len(models.calls) == 1
        assert report["classifier_incomplete"] == 0

    def test_a_failed_retry_ends_invalid_verdict(self):
        call = next(c for c in _SUNRISE["calls"] if c["call"] == 2)
        s = node._settings(base_config())
        groups = [_real_group(c, i) for i, c in enumerate(call["candidates"])]

        class Once(_Replay):
            def invoke(self, *args, **kwargs):
                if self.calls:
                    self.calls.append([])
                    raise RuntimeError("timeout")
                return super().invoke(*args, **kwargs)

        models = Once([_object_result(copy.deepcopy(call["verdicts"]))])
        report = node._new_report(s)
        node._answer(
            FakeCtx(web_search=None, models=models),
            [(g, s["snippet_chars"]) for g in groups],
            s,
            {"maxTokens": 8000},
            _Budget(),
            report,
            1,
            "batch",
        )
        assert [(g.outcome, g.reason) for g in groups] == [("errored", "invalid_verdict")] * 2

    def test_the_whole_node_retries_and_reports(self, agentcore):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        placeholder = _full(id="", canonical_name="", confidence=0, source_urls=[], reason="")
        models = FakeModels(responses=[_object_result([placeholder])])
        out = run(FakeCtx(web_search=client, models=models), mention_only())
        report = out["web_classification"]
        assert report["classifier_calls"] == 2
        assert report["classifier_incomplete"] == 1
        assert report["classified_on_retry"] == 1
        assert out["items"][0]["mentioned_people"][0]["name"] == "Dara Hartfield"
        assert len(models.calls) == 2

    def test_retry_off_is_one_call(self, agentcore):
        client, stubber = agentcore
        stub_search(stubber, "Dara Hartfeld")
        placeholder = _full(id="", canonical_name="", confidence=0, source_urls=[], reason="")
        models = FakeModels(responses=[_object_result([placeholder])])
        ctx = FakeCtx(
            web_search=client, models=models, config=base_config(retryIncompleteAnswers=False)
        )
        out = run(ctx, mention_only())
        report = out["web_classification"]
        assert report["classifier_calls"] == 1
        assert report["classifier_incomplete"] == 1
        assert outcome(out, "Dara Hartfeld")["reason"] == "invalid_verdict"

    def test_a_malformed_flag_is_fatal(self):
        with pytest.raises(NodePermanentError, match="retryIncompleteAnswers"):
            run_with(data=mention_only(), config=base_config(retryIncompleteAnswers="yes"))


class TestAnOrganisationAlwaysHasAType:
    @pytest.mark.parametrize(
        ("verdict", "org_type", "expected"),
        [
            ("organization", "company", "company"),
            ("organization", "none", "other"),
            ("organization", None, "other"),
            ("organization", "", "other"),
            ("brand", "none", "brand"),
        ],
    )
    def test_the_mapping(self, verdict, org_type, expected):
        assert node._org_type({"verdict": verdict, "org_type": org_type}) == expected

    def test_a_spoken_organisation_judged_with_none_writes_other(self):
        out, _client, _ = run_with(
            verdicts({"Exampel Holdings": ("organization", "Example Holdings", "none")}),
            data=spoken_orgs("Exampel Holdings"),
        )
        (entry,) = out["items"][0]["mentioned_organizations"]
        assert entry["web_org_type"] == "other"


class TestBareArrayAnswers:
    """1.3.1: an example re-ask of Mara Daley, replayed."""

    @staticmethod
    def _call_10(retry_answer: str):
        ecb = {
            "name": "ECB",
            "slots": ["affiliation"],
            "results": [{"n": n, "url": u} for n, u in enumerate(_ECB_URLS, start=1)],
        }
        daly = {
            "name": "Mara Daley",
            "slots": ["mention"],
            "affiliation": "Fed",
            "results": [{"n": n, "url": u} for n, u in enumerate(_MARA_DALEY_URLS, start=1)],
        }
        s = node._settings(base_config())
        groups = [_real_group(c, i) for i, c in enumerate([ecb, daly])]
        models = _Replay([_text_result(_ECB_ANSWER), _text_result(retry_answer)])
        report = node._new_report(s)
        node._answer(
            FakeCtx(web_search=None, models=models),
            [(g, s["snippet_chars"]) for g in groups],
            s,
            {"maxTokens": 8000},
            _Budget(),
            report,
            10,
            "batch",
        )
        applied = {
            g.name: (None if g.outcome else node._validate(g, s, report), g.reason) for g in groups
        }
        return applied, report, models

    def test_the_re_ask_verdict_is_applied(self):
        applied, report, models = self._call_10(_MARA_DALEY_RE_ASK)
        assert [c["name"] for c in models.calls[1]] == ["Mara Daley"]
        verdict, reason = applied["Mara Daley"]
        assert reason != "invalid_verdict"
        assert (verdict["verdict"], verdict["canonical_name"]) == ("person", "Mara Daley")
        assert applied["ECB"][0]["canonical_name"] == "ECB"
        assert report["classifier_incomplete"] == 1
        assert report["classified_on_retry"] == 1

    def test_an_empty_array_re_ask_still_ends_invalid_verdict(self):
        applied, report, _ = self._call_10("[]")
        assert applied["Mara Daley"] == (None, "invalid_verdict")
        assert report["classified_on_retry"] == 0

    def test_a_bare_array_citing_another_candidates_results_is_still_refused(self):
        foreign = json.loads(_MARA_DALEY_RE_ASK)
        foreign[0]["source_urls"] = [_ECB_URLS[0]]
        applied, _, _ = self._call_10(json.dumps(foreign))
        assert applied["Mara Daley"] == (None, "no_valid_citation")

    def test_a_bare_array_with_mixed_subjects_is_still_kept(self):
        mixed = json.loads(_MARA_DALEY_RE_ASK)
        mixed[0]["same_subject"] = False
        applied, _, _ = self._call_10(json.dumps(mixed))
        assert applied["Mara Daley"] == (None, "mixed_subjects")

    def test_a_bare_array_placeholder_still_ends_invalid_verdict(self):
        placeholder = _full(id="c1", canonical_name="", confidence=0, source_urls=[], reason="")
        applied, report, _ = self._call_10(json.dumps([placeholder]))
        assert applied["Mara Daley"] == (None, "invalid_verdict")
        assert report["classified_on_retry"] == 0
