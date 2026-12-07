"""Unit tests for the find-match-entity pipeline node.

Tests:
(a) GET /v1/entities with q/type/pageSize params
(b) match precedence: external_id > exact name > alias; search rank never trusted
(c) case-insensitive name/alias verification
(d) unmatched → matched=False, empty entity_id
(e) sourcePath resolution for name and external id value
(f) missing entityTypeId / nothing-to-match-on → ValueError
(g) non-2xx search → RuntimeError
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _candidate(
    entity_id: str, name: str, aliases: list[str] | None = None, ids: dict | None = None
) -> dict:
    return {
        "entityId": entity_id,
        "entityTypeId": "person",
        "name": name,
        "aliases": aliases or [],
        "externalIds": ids or {},
    }


def _search_body(items: list[dict]) -> dict:
    return {"data": {"items": items, "pagination": {"nextCursor": None}}}


@dataclass
class FakeHttpResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


@dataclass
class FakeHttpClient:
    response: FakeHttpResponse = field(
        default_factory=lambda: FakeHttpResponse(200, _search_body([]))
    )
    get_calls: list = field(default_factory=list)

    def get(self, endpoint: str, params: dict | None = None, **kwargs: Any) -> FakeHttpResponse:
        self.get_calls.append({"endpoint": endpoint, "params": params, **kwargs})
        return self.response


@dataclass
class FakeNodeContext:
    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "find-match-entity"
    instance_id: str = "n_find_match"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-22"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


@pytest.fixture(autouse=True)
def _service_urls(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://entity-service.test")


def make_ctx(config: dict, http=None) -> FakeNodeContext:
    return FakeNodeContext(http=http or FakeHttpClient(), config=config, logger=MagicMock())


# ---------------------------------------------------------------------------
# (a) the search call
# ---------------------------------------------------------------------------


class TestSearchCall:
    def test_gets_entities_with_params(self):
        http = FakeHttpClient()
        ctx = make_ctx({"entityTypeId": "person", "name": "Ada"}, http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        call = http.get_calls[0]
        assert call["endpoint"] == "https://entity-service.test/v1/entities"
        assert call["params"] == {"q": "Ada", "type": "person", "pageSize": "25"}

    def test_external_id_value_is_search_term(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "entityTypeId": "person",
                "externalIdKey": "tmdb",
                "externalIdValue": "42",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        assert http.get_calls[0]["params"]["q"] == "42"


# ---------------------------------------------------------------------------
# (b)/(c) verification
# ---------------------------------------------------------------------------


class TestVerification:
    def test_external_id_beats_name(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(
                200,
                _search_body(
                    [
                        _candidate("entity-1", "Ada Lovelace"),
                        _candidate("entity-2", "Someone Else", ids={"tmdb": "42"}),
                    ]
                ),
            )
        )
        ctx = make_ctx(
            {
                "entityTypeId": "person",
                "name": "Ada Lovelace",
                "externalIdKey": "tmdb",
                "externalIdValue": "42",
            },
            http=http,
        )
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["result"]["matched_by"] == "external_id"
        assert out.data["entity_id"] == "entity-2"

    def test_exact_name_case_insensitive(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(200, _search_body([_candidate("entity-1", "ADA LOVELACE")]))
        )
        ctx = make_ctx({"entityTypeId": "person", "name": "ada lovelace"}, http=http)
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["matched"] is True
        assert out.data["result"]["matched_by"] == "name"

    def test_alias_match(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(
                200,
                _search_body([_candidate("entity-1", "Augusta King", aliases=["Ada Lovelace"])]),
            )
        )
        ctx = make_ctx({"entityTypeId": "person", "name": "Ada Lovelace"}, http=http)
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["result"]["matched_by"] == "alias"

    def test_search_rank_alone_never_matches(self):
        """A returned candidate that fails exact verification is NOT a match."""
        http = FakeHttpClient(
            response=FakeHttpResponse(200, _search_body([_candidate("entity-1", "Ada L.")]))
        )
        ctx = make_ctx({"entityTypeId": "person", "name": "Ada Lovelace"}, http=http)
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["matched"] is False
        assert out.data["entity_id"] == ""
        assert out.data["result"]["matched_by"] is None


# ---------------------------------------------------------------------------
# (d) unmatched shape
# ---------------------------------------------------------------------------


class TestUnmatched:
    def test_unmatched_result_block(self):
        ctx = make_ctx({"entityTypeId": "person", "name": "Nobody"})
        out = handler.__wrapped__(ctx, FakeNodeInput())
        result = out.data["result"]
        assert result == {
            "matched": False,
            "entity_id": "",
            "matched_by": None,
            "entity": {},
            "query": "Nobody",
            "entity_type_id": "person",
        }


# ---------------------------------------------------------------------------
# (e) sourcePath resolution
# ---------------------------------------------------------------------------


class TestSourcePaths:
    def test_name_source_path_wins(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "entityTypeId": "person",
                "name": "Static",
                "nameSourcePath": "found.name",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"found": {"name": "Dynamic"}}))
        assert http.get_calls[0]["params"]["q"] == "Dynamic"

    def test_external_id_source_path_numeric_tolerated(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "entityTypeId": "person",
                "externalIdKey": "tmdb",
                "externalIdValueSourcePath": "lookup.id",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"lookup": {"id": 42}}))
        assert http.get_calls[0]["params"]["q"] == "42"


# ---------------------------------------------------------------------------
# (f)/(g) errors
# ---------------------------------------------------------------------------


class TestErrors:
    def test_missing_entity_type_raises(self):
        ctx = make_ctx({"name": "Ada"})
        with pytest.raises(ValueError, match="entityTypeId"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_nothing_to_match_on_raises(self):
        ctx = make_ctx({"entityTypeId": "person"})
        with pytest.raises(ValueError, match="Nothing to match on"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_search_failure_raises(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(503, {"error": {"message": "search unavailable"}})
        )
        ctx = make_ctx({"entityTypeId": "person", "name": "Ada"}, http=http)
        with pytest.raises(RuntimeError, match="search unavailable"):
            handler.__wrapped__(ctx, FakeNodeInput())


# ---------------------------------------------------------------------------
# 1.1.0 — scored mode and Map chunks
# ---------------------------------------------------------------------------

from node_middleware import NodeContractError  # noqa: E402


@dataclass
class IndexHttp:
    """A fake search: returns every indexed entity whose name or alias contains a query word."""

    index: list = field(default_factory=list)
    get_calls: list = field(default_factory=list)

    def get(self, endpoint: str, params: dict | None = None, **kwargs: Any):
        self.get_calls.append(params)
        words = set(params["q"].casefold().replace(".", " ").split())
        hits = [
            e
            for e in self.index
            if words & set(" ".join([e["name"], *e.get("aliases", [])]).casefold().split())
        ]
        return FakeHttpResponse(200, _search_body(hits))


PRYCE = {
    "entityId": "e-pryce",
    "entityTypeId": "person",
    "name": "Gareth Pryce",
    "aliases": [],
    "metadata": {"profile": {"affiliation": "Federal Reserve"}},
}
FED = {
    "entityId": "e-fed",
    "entityTypeId": "organization",
    "name": "Federal Reserve",
    "aliases": ["Fed"],
}
NORTHWIND_RESEARCH = {
    "entityId": "e-be",
    "entityTypeId": "organization",
    "name": "Northwind Research",
}


def _scored(config, data, index):
    http = IndexHttp(index=index)
    ctx = FakeNodeContext(http=http, config={"mode": "scored", **config}, logger=MagicMock())
    return handler.__wrapped__(ctx, FakeNodeInput(data=data)).data, http


class TestScored:
    def test_alias_exact_links(self):
        out, _ = _scored({"entityTypeId": "organization", "name": "Fed"}, {}, [FED])
        r = out["result"]
        assert out["decision"] == "link" and r["entity_id"] == "e-fed"
        assert r["resolution"] == {"outcome": "matched_exact", "resolved": True}

    def test_initial_finds_and_reviews_via_surname_search(self):
        """'G. Pryce' is found through the surname query and, uncorroborated, goes to review."""
        out, http = _scored({"entityTypeId": "person", "name": "G. Pryce"}, {}, [PRYCE])
        r = out["result"]
        assert out["decision"] == "review"
        assert r["candidate_id"] == "e-pryce" and r["entity_id"] == ""
        assert r["resolution"] == {"outcome": "review", "resolved": False}
        assert any(c["q"] == "pryce" for c in http.get_calls)

    def test_exact_person_name_without_corroboration_is_review_not_link(self):
        out, _ = _scored({"entityTypeId": "person", "name": "Gareth Pryce"}, {}, [PRYCE])
        assert out["decision"] == "review"
        assert "capped:uncorroborated" in out["result"]["candidates"][0]["reasons"]

    def test_corroborated_person_links_fuzzily(self):
        out, _ = _scored(
            {"entityTypeId": "person", "nameSourcePath": "n", "corroborateWith": ["affiliation"]},
            {"n": "Gareth H. Pryce", "affiliation": "Federal Reserve"},
            [PRYCE],
        )
        assert out["decision"] == "link"
        assert out["result"]["resolution"]["outcome"] == "matched_fuzzy"

    def test_subset_name_does_not_link(self):
        out, _ = _scored(
            {"entityTypeId": "organization", "name": "Northwind"}, {}, [NORTHWIND_RESEARCH]
        )
        assert out["decision"] == "create"
        assert out["result"]["resolution"] == {"outcome": None, "resolved": False}

    def test_other_types_are_ignored(self):
        out, _ = _scored({"entityTypeId": "person", "name": "Federal Reserve"}, {}, [FED])
        assert out["decision"] == "create"

    def test_thresholds_are_configurable_and_validated(self):
        out, _ = _scored(
            {
                "entityTypeId": "person",
                "name": "G. Pryce",
                "linkThreshold": 0.8,
                "reviewThreshold": 0.5,
                "resolution": "resolve",
            },
            {},
            [PRYCE],
        )
        assert out["decision"] == "link"
        with pytest.raises(NodeContractError, match="reviewThreshold"):
            _scored(
                {
                    "entityTypeId": "person",
                    "name": "x",
                    "linkThreshold": 0.5,
                    "reviewThreshold": 0.9,
                },
                {},
                [],
            )

    def test_queries_are_bounded_and_unique(self):
        _, http = _scored(
            {"entityTypeId": "person", "nameSourcePath": "n", "aliasesSourcePath": "a"},
            {
                "n": "Gareth Pryce",
                "a": ["Gary Pryce", "gareth pryce", "Chair Pryce", "G. Pryce"],
            },
            [PRYCE],
        )
        queries = [c["q"] for c in http.get_calls]
        assert len(queries) <= 4 and len({q.casefold() for q in queries}) == len(queries)

    def test_exact_mode_output_is_unchanged(self):
        http = IndexHttp(index=[FED])
        ctx = FakeNodeContext(
            http=http, config={"entityTypeId": "organization", "name": "Fed"}, logger=MagicMock()
        )
        out = handler.__wrapped__(ctx, FakeNodeInput()).data
        assert "decision" not in out and "decision" not in out["result"]
        assert out["matched"] is True and out["result"]["matched_by"] == "alias"


class TestChunk:
    def _ctx(self, config, index):
        ctx = FakeNodeContext(http=IndexHttp(index=index), config=config, logger=MagicMock())
        ctx.map_block = {"manifest_uri": "s3://b/m/manifest.json"}
        ctx.chunk_index = 0
        return ctx

    def test_every_item_is_matched_in_order(self):
        ctx = self._ctx(
            {"mode": "scored", "entityTypeId": "organization", "nameSourcePath": "name"}, [FED]
        )
        out = handler.__wrapped__(
            ctx, FakeNodeInput(data={"items": [{"name": "Fed"}, {"name": ""}, {"name": "Acme"}]})
        ).data
        assert [r["decision"] for r in out["results"]] == ["link", "create", "create"]
        assert out["results"][1]["resolution"]["outcome"] == "skipped"
        assert out["counts"] == {"link": 1, "create": 2}

    def test_oversized_chunk_is_refused(self):
        ctx = self._ctx({"entityTypeId": "organization", "nameSourcePath": "name"}, [])
        with pytest.raises(NodeContractError, match="items per chunk"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"items": [{"name": "x"}] * 26}))
