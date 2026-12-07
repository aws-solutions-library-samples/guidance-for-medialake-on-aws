"""Tests for the shared AgentCore Web Search client."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from medialake_node_core import call_recorder
from medialake_node_core.web_search import (
    WEB_SEARCH_ID,
    SearchResult,
    WebSearchClient,
    activate,
    citations,
    clean_domains,
    neutralize,
    without_result_text,
)


class ClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeAgentCore:
    def __init__(self, results=None, error: str | None = None) -> None:
        self.calls: list[dict] = []
        self.results = (
            results
            if results is not None
            else [
                {
                    "title": "Jerold Powers - Federal Reserve",
                    "url": "https://www.federalreserve.gov/aboutthefed/bios/board/powers.htm",
                    "text": "Jerold H. Powers first took office as Chair of the Board of Governors...",
                    "publishedAt": datetime(2024, 5, 1, tzinfo=UTC),
                },
                {"title": "No URL", "url": "ftp://x", "text": "t"},
            ]
        )
        self.error = error

    def invoke_web_search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise ClientError(self.error)
        return {"results": self.results}


class TestSearch:
    def test_call_shape_and_results(self):
        fake = FakeAgentCore()
        out = WebSearchClient(client=fake, max_results=3).search("  Jerold   Powers ")
        assert fake.calls == [
            {"webSearchId": WEB_SEARCH_ID, "searchQuery": "Jerold Powers", "maxResults": 3}
        ]
        assert out.status == "ok"
        first, second = out.results
        assert first.domain == "federalreserve.gov"
        assert first.published_at == "2024-05-01T00:00:00Z"
        assert second.url is None and second.domain is None

    def test_filters(self):
        fake = FakeAgentCore()
        client = WebSearchClient(
            client=fake,
            include_domains=["https://www.Reuters.com/x", "apnews.com"],
            exclude_domains=["example.com"],
            published_after="2024-01-01",
            published_before="2024-12-31T23:59:59Z",
        )
        client.search("q")
        filters = fake.calls[0]["filters"]
        assert filters["domainFilter"] == {
            "include": ["reuters.com", "apnews.com"],
            "exclude": ["example.com"],
        }
        assert filters["publishedDateFilter"]["publishedAfter"] == datetime(2024, 1, 1, tzinfo=UTC)

    def test_query_is_cut_to_the_service_limit(self):
        fake = FakeAgentCore()
        WebSearchClient(client=fake).search("x" * 500)
        assert len(fake.calls[0]["searchQuery"]) == 200

    def test_empty_query_is_not_sent(self):
        fake = FakeAgentCore()
        assert WebSearchClient(client=fake).search("  ").error == "empty_query"
        assert fake.calls == []

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"max_results": 0}, "max_results"),
            ({"max_results": 26}, "max_results"),
            ({"include_domains": ["not a domain"]}, "includeDomains"),
            ({"exclude_domains": [f"d{i}.com" for i in range(101)]}, "at most 100"),
            ({"published_after": "yesterday"}, "publishedAfter"),
            ({"published_after": "2025-01-01", "published_before": "2024-01-01"}, "later"),
        ],
    )
    def test_bad_settings(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            WebSearchClient(client=FakeAgentCore(), **kwargs)


class TestFaults:
    def test_a_config_fault_opens_the_breaker(self):
        fake = FakeAgentCore(error="AccessDeniedException")
        client = WebSearchClient(client=fake)
        a, b = client.search("a"), client.search("b")
        assert a.error == "web_search_unavailable" and a.error_code == "AccessDeniedException"
        assert b.error == "web_search_unavailable"
        assert len(fake.calls) == 1
        assert client.degraded[0] == "access_denied"

    def test_a_query_fault_fails_only_that_query(self):
        fake = FakeAgentCore(error="ThrottlingException")
        client = WebSearchClient(client=fake)
        assert client.search("a").error == "throttled"
        assert client.search("b").error == "throttled"
        assert client.degraded is None and len(fake.calls) == 2

    def test_sdk_without_the_operation(self):
        client = WebSearchClient(client=object())
        assert client.search("a").error == "web_search_unavailable"
        assert client.degraded[0] == "sdk_missing_operation"

    def test_time_budget(self):
        ticks = iter([0.0, 0.0, 100.0])
        client = WebSearchClient(
            client=FakeAgentCore(), time_budget_seconds=10, clock=lambda: next(ticks)
        )
        assert client.search("a").status == "ok"
        assert client.search("b").error == "time_budget"

    def test_search_many_keeps_order(self):
        fake = FakeAgentCore()
        outs = WebSearchClient(client=fake).search_many(["a", "b", "c"], concurrency=3)
        assert [o.query for o in outs] == ["a", "b", "c"]
        with pytest.raises(ValueError):
            WebSearchClient(client=fake).search_many(["a"], concurrency=11)


class TestNoStoredText:
    def test_citations_carry_no_text(self):
        result = SearchResult(1, "https://a.example/x", "T", None, "a.example", text="secret")
        assert citations([result]) == [
            {
                "rank": 1,
                "url": "https://a.example/x",
                "title": "T",
                "publishedAt": None,
                "domain": "a.example",
            }
        ]
        assert "secret" not in repr(result)

    def test_recorded_calls_lose_the_text(self):
        entry = {
            "kind": "aws",
            "operation": "InvokeWebSearch",
            "response": {"results": [{"url": "u", "text": "secret words"}]},
        }
        assert without_result_text(entry)["response"]["results"][0]["text"] == (
            "<web result text omitted, 12 chars>"
        )
        other = {"kind": "aws", "operation": "GetObject", "response": {"results": [{"text": "x"}]}}
        assert without_result_text(other)["response"]["results"][0]["text"] == "x"

    def test_activate_filters_the_live_recording(self, monkeypatch):
        monkeypatch.setenv("MEDIALAKE_RECORD_CALLS", "on")
        call_recorder.start()
        try:
            activate()
            call_recorder.record(
                kind="aws",
                target="bedrock-agentcore",
                operation="InvokeWebSearch",
                request={"searchQuery": "q"},
                response={"results": [{"url": "u", "text": "secret words"}]},
                status="ok",
                duration_ms=1,
            )
        finally:
            document = call_recorder.stop()
        assert "secret words" not in str(document)


class TestNeutralize:
    def test_traversal_and_system_files(self):
        assert "../" not in neutralize("see ../../etc/passwd here")
        assert "etc passwd" in neutralize("etc/passwd")
        assert neutralize("plain text") == "plain text"

    def test_domains_are_normalised(self):
        assert clean_domains(["WWW.BBC.co.uk", "bbc.co.uk."], "d") == ["bbc.co.uk"]
