"""Tests for the query-embedding gateway's SYNC-FIRST submit.

Why this file exists: the gateway used to force `async: true` on every embed, so a
text query became submit-then-poll. Measured on a real deployment
(`twelvelabs.marengo-embed-3-0-v1:0`, 512 dims) that cost **14,566 ms**, against
**~900 ms** for the same vector returned inline. The async submit answers in under a
second and reports `estimatedCompletionSeconds: 120`, so nearly all of it was the
poll loop waiting on a job that never needed to be a job.

The behaviour worth pinning is therefore: ask synchronously, use an inline vector
when one comes back, and fall back to the job path only for a model that refuses
(409) — never the other way round.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from infra import query_embedding_gateway as gw

_MODEL = "twelvelabs.marengo-embed-3-0-v1:0"
_VECTOR = [0.5] * 8


class _Response:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload


def _inline(vector: list[float]) -> dict:
    return {"data": {"embeddings": [{"id": "query", "vector": list(vector)}]}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """A configured service URL and an empty cache for every test."""
    gw.reset_cache()
    monkeypatch.setattr(gw, "base_url_configured", lambda: True)
    monkeypatch.setattr(gw, "service_url", lambda *_a, **_k: "https://models.invalid/embed")
    yield
    gw.reset_cache()


def _install(monkeypatch, responses: list[_Response]) -> MagicMock:
    """Install a fake `signed_request` returning `responses` in order."""
    calls = MagicMock()
    calls.side_effect = list(responses)
    monkeypatch.setattr(gw, "signed_request", calls, raising=False)
    # The gateway imports it lazily from `infra.sigv4`; patch there too.
    import infra.sigv4 as sigv4

    monkeypatch.setattr(sigv4, "signed_request", calls, raising=False)
    return calls


def _submitted_bodies(calls: MagicMock) -> list[dict]:
    return [json.loads(c.kwargs["body"]) for c in calls.call_args_list]


class TestItAsksSynchronouslyFirst:
    def test_the_first_submit_is_not_async(self, monkeypatch):
        """The one-line difference worth 13 seconds."""
        calls = _install(monkeypatch, [_Response(200, _inline(_VECTOR))])

        assert gw.embed_query("a hiker", _MODEL, tenant_id="t-1") == _VECTOR

        bodies = _submitted_bodies(calls)
        assert len(bodies) == 1, "a synchronous answer must not be followed by a job submit"
        assert bodies[0]["async"] is False

    def test_an_inline_vector_is_returned_without_polling(self, monkeypatch):
        calls = _install(monkeypatch, [_Response(200, _inline(_VECTOR))])
        polled = MagicMock()
        monkeypatch.setattr(gw, "_poll_for_vector", polled)

        gw.embed_query("a hiker", _MODEL, tenant_id="t-1")

        polled.assert_not_called()
        assert calls.call_count == 1

    def test_the_text_is_sent_as_written(self, monkeypatch):
        """No expansion or rewriting: the space was built from natural language."""
        calls = _install(monkeypatch, [_Response(200, _inline(_VECTOR))])
        gw.embed_query("  a hiker on a mountain  ", _MODEL, tenant_id="t-1")
        item = _submitted_bodies(calls)[0]["input"]["items"][0]
        assert item["content"]["text"] == "  a hiker on a mountain  "
        assert item["modality"] == "text"


class TestTheAsyncPathSurvivesAsAFallback:
    def test_a_409_retries_as_a_job_and_polls(self, monkeypatch):
        """An async-only model must still work — that was the original reason for
        forcing async, and it is preserved rather than dropped."""
        calls = _install(
            monkeypatch,
            [_Response(409), _Response(200, {"data": {"jobId": "job-1"}})],
        )
        monkeypatch.setattr(gw, "_poll_for_vector", lambda *_a, **_k: _VECTOR)

        assert gw.embed_query("a hiker", _MODEL, tenant_id="t-1") == _VECTOR

        bodies = _submitted_bodies(calls)
        assert [b["async"] for b in bodies] == [False, True], (
            "the fallback must be sync-then-async, never async-first"
        )

    def test_a_409_on_both_shapes_is_a_clear_error(self, monkeypatch):
        """Distinguishes 'wrong request shape' from 'model unavailable', which lead to
        opposite next actions."""
        _install(monkeypatch, [_Response(409), _Response(409)])
        with pytest.raises(gw.QueryEmbeddingError, match="BOTH a synchronous and an async"):
            gw.embed_query("a hiker", _MODEL, tenant_id="t-1")


class TestFailuresStillRaiseRatherThanReturningAZeroVector:
    def test_a_non_2xx_raises(self, monkeypatch):
        """A zero vector is a valid k-NN query returning arbitrary neighbours, which
        looks like working semantic search returning irrelevant results."""
        _install(monkeypatch, [_Response(403)])
        with pytest.raises(gw.QueryEmbeddingError, match="403"):
            gw.embed_query("a hiker", _MODEL, tenant_id="t-1")

    def test_a_2xx_with_neither_vector_nor_job_raises(self, monkeypatch):
        _install(monkeypatch, [_Response(200, {"data": {}})])
        with pytest.raises(gw.QueryEmbeddingError, match="neither an inline embedding nor a jobId"):
            gw.embed_query("a hiker", _MODEL, tenant_id="t-1")

    def test_an_unconfigured_service_url_raises(self, monkeypatch):
        monkeypatch.setattr(gw, "base_url_configured", lambda: False)
        with pytest.raises(gw.QueryEmbeddingError, match="no Models Service URL"):
            gw.embed_query("a hiker", _MODEL, tenant_id="t-1")


class TestCaching:
    def test_a_repeat_query_does_not_resubmit(self, monkeypatch):
        calls = _install(monkeypatch, [_Response(200, _inline(_VECTOR))])
        first = gw.embed_query("a hiker", _MODEL, tenant_id="t-1")
        second = gw.embed_query("a hiker", _MODEL, tenant_id="t-1")
        assert first == second == _VECTOR
        assert calls.call_count == 1

    def test_the_cache_is_keyed_by_model_too(self, monkeypatch):
        """Two models are two different vector spaces; one cache entry serving both
        would return a vector from the wrong space."""
        other = [0.25] * 8
        calls = _install(
            monkeypatch,
            [_Response(200, _inline(_VECTOR)), _Response(200, _inline(other))],
        )
        assert gw.embed_query("a hiker", _MODEL, tenant_id="t-1") == _VECTOR
        assert gw.embed_query("a hiker", "cohere.embed-english-v3", tenant_id="t-1") == other
        assert calls.call_count == 2


class TestTheFallbackSpendsTheRemainingBudgetNotAFreshOne:
    """One embedding budget covers the whole call, including a 409 retry.

    `deadline_seconds` is the search's budget for embedding the query. The synchronous
    attempt spends part of it, so handing the async re-submit the full figure again lets a
    single fallback consume up to TWICE the budget before polling starts — at which point
    `_poll_for_vector` computes a negative remaining and fails immediately. The caller
    waits twice as long only to be told it timed out.
    """

    def test_the_retry_timeout_is_smaller_than_the_full_budget(self, monkeypatch):
        clock = iter([0.0, 3.0, 3.0, 3.0, 3.0, 3.0])
        monkeypatch.setattr(gw.time, "monotonic", lambda: next(clock))
        calls = _install(
            monkeypatch,
            [_Response(409), _Response(200, _inline([0.1, 0.2]))],
        )

        assert gw.embed_query("a query", "model-x", tenant_id="t-1", deadline_seconds=10.0) == [
            0.1,
            0.2,
        ]

        timeouts = [c.kwargs["timeout"] for c in calls.call_args_list]
        assert timeouts[0] == 10.0, "the first attempt gets the whole budget"
        assert timeouts[1] == pytest.approx(7.0), (
            "the retry must get the REMAINING budget; a fresh 10.0 here is the bug"
        )

    def test_an_exhausted_budget_fails_fast_rather_than_retrying(self, monkeypatch):
        """No time left is a distinct, nameable outcome, not a doomed second request."""
        clock = iter([0.0, 11.0, 11.0, 11.0])
        monkeypatch.setattr(gw.time, "monotonic", lambda: next(clock))
        _install(monkeypatch, [_Response(409)])

        with pytest.raises(gw.QueryEmbeddingError) as caught:
            gw.embed_query("a query", "model-x", tenant_id="t-1", deadline_seconds=10.0)
        assert "no time left to retry" in str(caught.value)


class TestModelReference:
    """A query must be embedded through the same provider that built the corpus."""

    def test_a_bare_id_is_bedrock_exactly_as_before(self) -> None:
        assert gw.model_reference("twelvelabs.marengo-embed-3-0-v1:0") == {
            "providerId": "bedrock",
            "providerModelId": "twelvelabs.marengo-embed-3-0-v1:0",
        }

    def test_a_qualified_id_names_its_provider(self) -> None:
        assert gw.model_reference("twelvelabs/marengo3.5") == {
            "providerId": "twelvelabs",
            "providerModelId": "marengo3.5",
        }

    def test_a_bedrock_arn_is_not_mistaken_for_a_qualified_reference(self) -> None:
        arn = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.twelvelabs.marengo"
        assert gw.model_reference(arn) == {"providerId": "bedrock", "providerModelId": arn}


class TestTheSharedTier:
    """A vector embedded by one search container is reused by every other (2026-11-22).

    The container cache died with its container, so each new container paid ~730 ms of Marengo
    again for a query the deployment had already embedded.
    """

    @pytest.fixture
    def shared(self, monkeypatch):
        store: dict[tuple[str, str], list[float]] = {}
        from infra import result_set_store

        monkeypatch.setenv("SEARCH_RESULT_SET_TABLE_NAME", "results")
        monkeypatch.setattr(result_set_store, "load_query_vector", lambda t, k: store.get((t, k)))
        monkeypatch.setattr(
            result_set_store,
            "save_query_vector",
            lambda t, k, v: store.__setitem__((t, k), list(v)) or True,
        )
        return store

    def test_a_new_embedding_is_written_to_the_shared_tier(self, monkeypatch, shared):
        _install(monkeypatch, [_Response(200, _inline(_VECTOR))])

        vector, source = gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1")

        assert (vector, source) == (_VECTOR, "model")
        assert list(shared.values()) == [_VECTOR]

    def test_another_container_reads_it_without_calling_the_model(self, monkeypatch, shared):
        _install(monkeypatch, [_Response(200, _inline(_VECTOR))])
        gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1")
        gw.reset_cache()  # a different container: empty in-process cache
        calls = _install(monkeypatch, [])

        vector, source = gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1")

        assert (vector, source) == (_VECTOR, "table")
        calls.assert_not_called()
        assert gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1")[1] == "memory"

    def test_the_model_is_part_of_the_key(self, monkeypatch, shared):
        _install(
            monkeypatch, [_Response(200, _inline(_VECTOR)), _Response(200, _inline([0.1] * 8))]
        )
        gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1")
        gw.reset_cache()

        assert gw.embed_query_with_source("a hiker", "other-model", tenant_id="t-1")[1] == "model"

    def test_a_failing_shared_tier_never_fails_the_embed(self, monkeypatch):
        from infra import result_set_store

        monkeypatch.setenv("SEARCH_RESULT_SET_TABLE_NAME", "results")

        def boom(*_a, **_k):
            raise RuntimeError("dynamodb down")

        monkeypatch.setattr(result_set_store, "load_query_vector", boom)
        monkeypatch.setattr(result_set_store, "save_query_vector", boom)
        _install(monkeypatch, [_Response(200, _inline(_VECTOR))])

        assert gw.embed_query_with_source("a hiker", _MODEL, tenant_id="t-1") == (_VECTOR, "model")
