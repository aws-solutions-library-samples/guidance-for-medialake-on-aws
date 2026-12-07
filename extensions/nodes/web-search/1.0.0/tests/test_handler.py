"""Web Search: query sources, options, answers, failures, no stored text, the contract."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())

SECRET = "the full article text that must never be stored"


class ClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeAgentCore:
    def __init__(self, error: str | None = None, per_query=None) -> None:
        self.calls: list[dict] = []
        self.error = error
        self.per_query = per_query or {}

    def invoke_web_search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise ClientError(self.error)
        q = kwargs["searchQuery"]
        if q in self.per_query:
            raise ClientError(self.per_query[q])
        return {
            "results": [
                {
                    "title": f"About {q}",
                    "url": f"https://www.example.org/{q.replace(' ', '-')}",
                    "text": SECRET,
                    "publishedAt": "2024-05-01T10:00:00Z",
                }
            ]
        }


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "web-search"
    instance_id: str = "n_web"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    models: Any = None
    map_block: Any = None
    chunk_index: Any = None


@pytest.fixture()
def agentcore(monkeypatch):
    fake = FakeAgentCore()
    monkeypatch.setattr(h, "_client_factory", lambda: fake)
    return fake


def _search(data=None, **config):
    out = _run(FakeCtx(config=config), NodeInput(data=data or {}))
    assert out.status != "failed"
    return out.data


class TestQueries:
    def test_static_query(self, agentcore):
        out = _search(query="Federal Reserve chair")
        (row,) = out["results"]
        assert row["query"] == "Federal Reserve chair" and row["status"] == "ok"
        assert row["results"] == [
            {
                "rank": 1,
                "url": "https://www.example.org/Federal-Reserve-chair",
                "title": "About Federal Reserve chair",
                "publishedAt": "2024-05-01T10:00:00Z",
                "domain": "example.org",
            }
        ]

    def test_queries_path_list_and_dedupe(self, agentcore):
        out = _search({"q": ["Acme", "acme ", "Globex"]}, queriesPath="q")
        assert [c["searchQuery"] for c in agentcore.calls] == ["Acme", "Globex"]
        assert out["results"][0] is out["results"][1]
        assert out["web_search"]["distinct"] == 2 and out["web_search"]["queries"] == 3

    def test_template_over_items_with_an_empty_item(self, agentcore):
        items = [{"name": "Gareth Pryce", "org": "Fed"}, {"name": "", "org": ""}, {"name": "Ann"}]
        out = _search({"people": items}, queryTemplate="{name} {org}", itemsPath="people")
        assert [c["searchQuery"] for c in agentcore.calls] == ["Gareth Pryce Fed", "Ann"]
        assert out["results"][1] is None

    def test_map_chunk_uses_the_chunk_items(self, agentcore):
        ctx = FakeCtx(
            config={"queryTemplate": "{name}"},
            map_block={"manifest_uri": "s3://b/m/manifest.json"},
            chunk_index=0,
        )
        out = _run(ctx, NodeInput(data={"items": [{"name": "A"}, {"name": "B"}]})).data
        assert [r["query"] for r in out["results"]] == ["A", "B"]

    def test_options_reach_the_call(self, agentcore):
        _search(
            query="q",
            maxResults=10,
            includeDomains=["reuters.com"],
            excludeDomains="example.com, foo.org",
            publishedAfter="2024-01-01",
        )
        call = agentcore.calls[0]
        assert call["maxResults"] == 10
        assert call["filters"]["domainFilter"] == {
            "include": ["reuters.com"],
            "exclude": ["example.com", "foo.org"],
        }
        assert "publishedAfter" in call["filters"]["publishedDateFilter"]


class TestFailures:
    def test_config_fault_degrades_without_failing(self, monkeypatch):
        fake = FakeAgentCore(error="AccessDeniedException")
        monkeypatch.setattr(h, "_client_factory", lambda: fake)
        out = _search({"q": ["a", "b"]}, queriesPath="q")
        assert out["web_search"]["status"] == "degraded"
        assert out["web_search"]["degraded_reason"] == "access_denied"
        assert len(fake.calls) == 1
        assert [r["error"] for r in out["results"]] == ["web_search_unavailable"] * 2

    def test_one_failed_query_is_partial(self, monkeypatch):
        fake = FakeAgentCore(per_query={"b": "ThrottlingException"})
        monkeypatch.setattr(h, "_client_factory", lambda: fake)
        out = _search({"q": ["a", "b"]}, queriesPath="q")
        assert out["web_search"]["status"] == "partial"
        assert out["results"][1]["error"] == "throttled"
        assert out["results"][0]["status"] == "ok"

    @pytest.mark.parametrize(
        ("config", "data", "message"),
        [
            ({}, {}, "set Query"),
            ({"queriesPath": "q"}, {"q": {"a": 1}}, "Queries Path"),
            ({"queryTemplate": "{n}", "itemsPath": "x"}, {"x": "nope"}, "Items Path"),
            ({"query": "q", "includeDomains": ["not a domain"]}, {}, "includeDomains"),
            (
                {"query": "q", "publishedAfter": "2025-01-01", "publishedBefore": "2024-01-01"},
                {},
                "later",
            ),
            ({"query": "q", "maxResults": 30}, {}, "maxResults"),
            ({"query": "q", "answer": True}, {}, "Answer needs"),
        ],
    )
    def test_settings_that_cannot_work_fail(self, agentcore, config, data, message):
        with pytest.raises(NodeContractError, match=message):
            _run(FakeCtx(config=config), NodeInput(data=data))

    def test_too_many_queries(self, agentcore, monkeypatch):
        monkeypatch.setattr(h, "MAX_QUERIES", 2)
        with pytest.raises(NodeContractError, match="Map Items"):
            _search({"q": ["a", "b", "c"]}, queriesPath="q")

    def test_chunk_needs_a_template(self, agentcore):
        ctx = FakeCtx(config={"query": "x"}, map_block={"manifest_uri": "m"}, chunk_index=0)
        with pytest.raises(NodeContractError, match="Query Template"):
            _run(ctx, NodeInput(data={"items": [{}]}))


class TestAnswer:
    def _models(self, output):
        models = MagicMock()
        models.invoke.return_value = {"output": output}
        return models

    def test_answer_from_text_and_the_text_goes_only_to_the_model(self, agentcore):
        models = self._models({"messages": [{"content": "Gareth Pryce chairs the Fed."}]})
        ctx = FakeCtx(
            config={
                "query": "Fed chair",
                "answer": True,
                "model": {"kind": "alias", "aliasId": "chat"},
                "prompt": {"promptId": "p-answer"},
                "reasoningEffort": "low",
            },
            models=models,
        )
        out = _run(ctx, NodeInput(data={})).data
        assert out["results"][0]["answer"] == "Gareth Pryce chairs the Fed."
        kwargs = models.invoke.call_args.kwargs
        assert kwargs["input"] == {"maxTokens": 2000, "reasoning": {"effort": "low"}}
        assert kwargs["prompt"]["promptRef"] == {"promptId": "p-answer", "alias": "latest"}
        sent = json.loads(kwargs["prompt"]["slots"]["results"])
        assert sent[0]["text"] == SECRET
        assert SECRET not in json.dumps(out)

    def test_structured_answer(self, agentcore):
        models = self._models({"object": {"person": True}})
        ctx = FakeCtx(
            config={"query": "q", "answer": True, "model": "m", "prompt": {"promptId": "p"}},
            models=models,
        )
        assert _run(ctx, NodeInput(data={})).data["results"][0]["answer"] == {"person": True}

    def test_a_failed_answer_keeps_the_citations(self, agentcore):
        models = MagicMock()
        models.invoke.side_effect = RuntimeError("boom")
        ctx = FakeCtx(
            config={"query": "q", "answer": True, "model": "m", "prompt": {"promptId": "p"}},
            models=models,
        )
        row = _run(ctx, NodeInput(data={})).data["results"][0]
        assert row["error"] == "answer_error" and row["results"]


class TestNoStoredText:
    def test_output_never_carries_result_text(self, agentcore):
        out = _search({"q": ["a", "b"]}, queriesPath="q")
        assert SECRET not in json.dumps(out)

    def test_recorded_calls_never_carry_result_text(self, agentcore, monkeypatch):
        from medialake_node_core import call_recorder

        monkeypatch.setenv("MEDIALAKE_RECORD_CALLS", "on")
        call_recorder.start()
        try:
            _search(query="q")
            call_recorder.record(
                kind="aws",
                target="bedrock-agentcore",
                operation="InvokeWebSearch",
                request={"searchQuery": "q"},
                response={"results": [{"text": SECRET}]},
                status="ok",
                duration_ms=1,
            )
        finally:
            document = call_recorder.stop()
        assert SECRET not in json.dumps(document)


class TestContract:
    def test_output_matches_the_manifest(self, agentcore):
        assert_output_matches_manifest(_search(query="q"), _MANIFEST)

    def test_declarations(self):
        assert _MANIFEST["write_scope"] == "read_only" and _MANIFEST["map_compatible"] is True
