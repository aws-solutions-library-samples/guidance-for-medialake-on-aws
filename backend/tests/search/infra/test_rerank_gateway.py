"""The rerank seam: bounded, batched, and never raising.

Every test here is about a FAILURE being survivable and NAMED. The fused order is already a
good answer, so there is no rerank failure worth failing a search over — which means the only
way this module can be wrong is by raising, by returning a partial result, or by mapping a
score onto the wrong row.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.rerank import RerankSkipReason
from infra import rerank_gateway
from infra.rerank_gateway import (
    MAX_CONCURRENT_BATCHES,
    RERANK_BATCH_SIZE,
    score_documents,
)

from shared_utilities import service_urls

#: The ONE base URL every service seam here reads. Not a `MODELS_SERVICE_*` variable of the
#: gateway's own — two names for one URL is two things to keep in step.
BASE_URL_ENV = service_urls.BASE_URL_ENV

_MODEL = "mdl-rerank-1"
_SIGNED = "infra.sigv4.signed_request"


@pytest.fixture(autouse=True)
def base_url(monkeypatch):
    # WITH the `/v1` stage, because that is what `PLATFORM_API_BASE_URL` actually carries in
    # deployment. A stage-less fixture would let a hand-built `/v1/...` path pass here and
    # produce `/v1/v1/...` in production — an unmatched route, answered 403 before the
    # authorizer runs, which a fail-closed gateway reports as "the model is unavailable".
    monkeypatch.setenv(BASE_URL_ENV, "https://api.example.test/v1")
    # The resolved URL is cached for the life of the container, so a test that changes the
    # variable has to clear it or it reads the previous test's value.
    monkeypatch.setattr(service_urls, "_resolved_base_url", "", raising=False)


def _response(payload, status: int = 200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    return response


def _docs(count: int, *, first: int = 0):
    return [(first + i, f"document {first + i}") for i in range(count)]


def _call(documents, *, timeout_ms: int = 2000):
    return score_documents(
        query="dividend",
        documents=documents,
        model_ref=_MODEL,
        tenant_id="t-1",
        timeout_ms=timeout_ms,
    )


class TestTheScoresMapOntoTheCallersRowIndices:
    def test_an_index_bearing_response_is_read_by_its_own_index(self):
        """Rerank APIs commonly return results SORTED BY SCORE, so reading a sorted response
        positionally would assign the best score to the first document sent."""
        payload = {
            "data": {
                "results": [
                    {"index": 2, "relevanceScore": 0.9},
                    {"index": 0, "relevanceScore": 0.1},
                ]
            }
        }
        with patch(_SIGNED, return_value=_response(payload)):
            result = _call([(10, "a"), (11, "b"), (12, "c")])
        assert result.ok is True
        assert result.scores == {12: 0.9, 10: 0.1}

    def test_a_bare_score_list_is_read_positionally(self):
        with patch(_SIGNED, return_value=_response({"scores": [0.1, 0.2]})):
            result = _call([(7, "a"), (8, "b")])
        assert result.scores == {7: 0.1, 8: 0.2}

    def test_the_callers_indices_survive_batching(self):
        """Keyed by the index the CALLER supplied, never by position in a batch — a batch's
        position is meaningless outside it, and mapping through it is how a score lands on the
        wrong row."""
        documents = _docs(RERANK_BATCH_SIZE + 3, first=100)

        def _answer(_method, _url, **kwargs):
            sent = json.loads(kwargs["body"])["documents"]
            return _response({"scores": [0.5] * len(sent)})

        with patch(_SIGNED, side_effect=_answer):
            result = _call(documents)

        assert set(result.scores) == {index for index, _text in documents}

    def test_a_result_naming_a_document_outside_the_batch_is_dropped(self):
        """Dropped rather than clamped: clamping attributes one document's score to another,
        and a wrong score is worse than a missing one — a missing score leaves the row where
        fusion put it."""
        payload = {"results": [{"index": 99, "relevanceScore": 0.9}, {"index": 0, "score": 0.4}]}
        with patch(_SIGNED, return_value=_response(payload)):
            result = _call([(5, "a")])
        assert result.scores == {5: 0.4}

    def test_a_non_numeric_score_is_skipped(self):
        payload = {"results": [{"index": 0, "score": "high"}, {"index": 1, "score": 0.4}]}
        with patch(_SIGNED, return_value=_response(payload)):
            result = _call([(0, "a"), (1, "b")])
        assert result.scores == {1: 0.4}

    def test_a_boolean_is_not_a_score(self):
        """`True` is an `int` in Python, so it would arrive as 1.0 — a top score for a
        response that carried no number at all."""
        with patch(_SIGNED, return_value=_response({"scores": [True]})):
            result = _call([(0, "a")])
        assert result.ok is False


class TestEveryFailureIsNamedAndSurvivable:
    def test_no_documents_is_named_not_an_error(self):
        assert _call([]).reason == RerankSkipReason.NO_RENDERABLE_ROWS

    def test_an_unconfigured_models_url_is_a_posture_not_an_outage(self, monkeypatch):
        """A deployment nobody configured a Models Service for. It must not look like a
        transient failure worth retrying."""
        monkeypatch.delenv(BASE_URL_ENV, raising=False)
        monkeypatch.setattr(service_urls, "_resolved_base_url", "", raising=False)
        result = _call(_docs(2))
        assert result.ok is False
        assert "base URL" in result.detail

    def test_a_transport_failure_returns_a_reason_and_does_not_raise(self):
        with patch(_SIGNED, side_effect=OSError("connection reset")):
            result = _call(_docs(2))
        assert result.ok is False
        assert result.reason == RerankSkipReason.MODEL_ERROR

    @pytest.mark.parametrize("status", [400, 403, 410, 422, 500, 503])
    def test_a_non_2xx_returns_a_reason_and_does_not_raise(self, status):
        with patch(_SIGNED, return_value=_response({}, status=status)):
            result = _call(_docs(2))
        assert result.ok is False
        assert result.reason == RerankSkipReason.MODEL_ERROR

    def test_an_unparseable_body_is_survivable(self):
        response = MagicMock()
        response.status_code = 200
        response.json.side_effect = ValueError("not json")
        with patch(_SIGNED, return_value=response):
            assert _call(_docs(2)).ok is False

    def test_a_response_with_no_results_array_is_survivable(self):
        with patch(_SIGNED, return_value=_response({"data": {"nope": []}})):
            assert _call(_docs(2)).ok is False

    def test_a_response_with_no_usable_scores_is_survivable(self):
        with patch(_SIGNED, return_value=_response({"results": [{"index": 0}]})):
            assert _call(_docs(1)).ok is False


class TestTheStageFailsWholeRatherThanPartially:
    def test_one_failed_batch_discards_the_scores_that_did_return(self):
        """A partially scored window reorders the rows that happened to succeed and leaves the
        others behind them — a reordering by which request got unlucky, wearing the model's
        name."""
        calls = {"n": 0}

        def _answer(_method, _url, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                return _response({}, status=500)
            sent = json.loads(kwargs["body"])["documents"]
            return _response({"scores": [0.5] * len(sent)})

        with patch(_SIGNED, side_effect=_answer):
            result = _call(_docs(RERANK_BATCH_SIZE * 2))

        assert result.ok is False
        assert result.scores == {}
        assert result.reason == RerankSkipReason.MODEL_ERROR


class TestTheBudgetIsOnTheStage:
    def test_a_zero_budget_does_not_call_the_model(self):
        """The publish gate refuses a zero timeout, so this is the belt-and-braces path — and
        a stage with no budget must not spend a round trip discovering it."""
        with patch(_SIGNED) as signed:
            result = _call(_docs(4), timeout_ms=0)
        assert result.ok is False
        assert signed.call_count == 0

    def test_exceeding_the_budget_is_named_as_a_timeout_not_a_model_error(self):
        """Different remedies: a timeout means look at latency or raise the budget, a model
        error means look at the provider."""
        import concurrent.futures

        with (
            patch(_SIGNED, return_value=_response({"scores": [0.1]})),
            patch.object(
                rerank_gateway.concurrent.futures,
                "as_completed",
                side_effect=concurrent.futures.TimeoutError,
            ),
        ):
            result = _call(_docs(2))

        assert result.ok is False
        assert result.reason == RerankSkipReason.TIMED_OUT
        assert "2000ms" in result.detail

    def test_a_timeout_reports_the_elapsed_time(self):
        """So an operator can see whether the budget was nearly enough or nowhere near."""
        import concurrent.futures

        with (
            patch(_SIGNED, return_value=_response({"scores": [0.1]})),
            patch.object(
                rerank_gateway.concurrent.futures,
                "as_completed",
                side_effect=concurrent.futures.TimeoutError,
            ),
        ):
            result = _call(_docs(2))
        assert result.elapsed_ms >= 0


class TestBatchingIsBounded:
    def test_documents_are_split_at_the_batch_size(self):
        with patch(_SIGNED, return_value=_response({"scores": [0.5] * RERANK_BATCH_SIZE})) as s:
            _call(_docs(RERANK_BATCH_SIZE * 3))
        assert s.call_count == 3

    def test_a_single_short_batch_is_one_call(self):
        with patch(_SIGNED, return_value=_response({"scores": [0.5, 0.5]})) as s:
            _call(_docs(2))
        assert s.call_count == 1

    def test_concurrency_is_capped(self):
        """Bounded because the work is I/O-bound on ~1 vCPU: more sockets buys nothing and
        starts competing with the connection pool the retrieval fan-out is using. It also caps
        the burst one deep search puts on a SHARED service."""
        assert 1 <= MAX_CONCURRENT_BATCHES <= 8

    def test_the_request_carries_the_alias_arm_of_the_model_reference(self):
        """Spelled out rather than sent as the union's bare-string arm, which also accepts
        `providerId/providerModelId` — so a misconfigured reference would silently become a
        direct provider pointer under a name that says "alias"."""
        with patch(_SIGNED, return_value=_response({"scores": [0.5]})) as signed:
            _call(_docs(1))
        body = json.loads(signed.call_args.kwargs["body"])
        assert body["model"] == {"aliasId": _MODEL}
        assert body["query"] == "dividend"

    def test_the_request_is_tenant_scoped(self):
        """It scopes the call and the cost attribution the service records."""
        with patch(_SIGNED, return_value=_response({"scores": [0.5]})) as signed:
            _call(_docs(1))
        assert signed.call_args.kwargs["headers"]["X-Tenant-ID"] == "t-1"

    def test_the_request_names_the_calling_service(self):
        with patch(_SIGNED, return_value=_response({"scores": [0.5]})) as signed:
            _call(_docs(1))
        assert signed.call_args.kwargs["headers"]["X-Source-Service"] == "search-service"

    def test_the_url_is_the_rerank_route_with_the_stage_appearing_exactly_once(self):
        """The failure this pins is silent: `PLATFORM_API_BASE_URL` already ends in `/v1`, so
        a hand-built path yields `/v1/v1/models/rerank`, which API Gateway answers 403 to
        BEFORE the authorizer runs — and a fail-closed gateway reads that as a missing model
        forever."""
        with patch(_SIGNED, return_value=_response({"scores": [0.5]})) as signed:
            _call(_docs(1))
        url = signed.call_args.args[1]
        assert url == "https://api.example.test/v1/models/rerank"
        assert url.count("/v1") == 1
