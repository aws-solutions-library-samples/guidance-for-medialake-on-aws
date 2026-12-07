"""The seam to the intent router: off by default, never raising, and answer-cached.

Three properties, each of which fails silently if it breaks:

* **Off unless switched on.** The router changes ranking, so a deployment that merely deployed
  it must not start reordering results. A default-on gateway would change every search the
  moment the feature landed.
* **Never raises.** Routing is an enhancement over an ordering that is already correct, so any
  failure that became a 5xx would trade a correct result for no result.
* **The answer is cached, for CORRECTNESS not latency.** The router is not deterministic —
  measured, at temperature 0, a non-winning modality can shift one 0.1 step between runs — and
  ``result_set_store``'s best-effort writes rest on a re-run reproducing an ordering exactly.
  Reusing the answer is what keeps that true.

"""

from __future__ import annotations

import json

import pytest
from infra import intent_router_gateway as gateway
from infra.intent_router_gateway import (
    PROMPT_VERSION,
    ROUTER_ENABLED_ENV,
    ROUTER_FUNCTION_ENV,
    RUNTIME_TABLE_ENV,
    answer_cache_key,
    is_enabled,
    route_query,
)

WEIGHTS = {"visual": 0.6, "audio": 0.0, "transcription": 0.1, "metadata": 0.3}
ANSWER = {
    "weights": WEIGHTS,
    "reasoning": "visual elements dominate",
    "modelId": "qwen25-05b-search-intent",
    "degraded": False,
}


class _Payload:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body


class _StubLambda:
    def __init__(self, payload=ANSWER, *, function_error=None, raises=None):
        self._payload = payload
        self._function_error = function_error
        self._raises = raises
        self.invocations: list[dict] = []

    def invoke(self, **kwargs):
        self.invocations.append(kwargs)
        if self._raises:
            raise self._raises
        body = (
            self._payload
            if isinstance(self._payload, bytes)
            else json.dumps(self._payload).encode()
        )
        out = {"Payload": _Payload(body)}
        if self._function_error:
            out["FunctionError"] = self._function_error
        return out


ALIAS = "arn:aws:lambda:eu-west-1:123456789012:function:ml-dev-model-search-intent-router:live"


def _row(*, status="ready", alias=ALIAS, version="1.0.1", installation="01JROUTER"):
    return {
        "status": {"S": status},
        "current_version": {"S": version},
        "installation_id": {"S": installation},
        "target_descriptor": {"M": {"function_alias_arn": {"S": alias}}},
    }


class _StubDynamo:
    """``models-runtime``'s endpoint-index, as the gateway queries it."""

    def __init__(self, rows=None, *, raises=None):
        self._rows = [_row()] if rows is None else rows
        self._raises = raises
        self.queries: list[dict] = []

    def query(self, **kwargs):
        self.queries.append(kwargs)
        if self._raises:
            raise self._raises
        return {"Items": self._rows}


class _StubStore:
    """Stand-in for ``result_set_store``'s two router-answer methods."""

    def __init__(self, cached=None, *, load_raises=None, save_raises=None):
        self._cached = cached
        self._load_raises = load_raises
        self._save_raises = save_raises
        self.saved: list[tuple[str, str, dict]] = []
        self.loads: list[tuple[str, str]] = []

    def load_router_answer(self, tenant_id, key):
        self.loads.append((tenant_id, key))
        if self._load_raises:
            raise self._load_raises
        return self._cached

    def save_router_answer(self, tenant_id, key, answer, *, ttl_seconds=0):
        if self._save_raises:
            raise self._save_raises
        self.saved.append((tenant_id, key, answer))
        return True


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Reset the module's memoised clients and function name around every test.

    The memoisation is per execution environment in production, which in one test process means
    one test's "no router configured" would become every later test's answer.
    """
    gateway._reset_for_tests()
    monkeypatch.delenv(ROUTER_ENABLED_ENV, raising=False)
    monkeypatch.delenv(ROUTER_FUNCTION_ENV, raising=False)
    monkeypatch.delenv(RUNTIME_TABLE_ENV, raising=False)
    yield
    gateway._reset_for_tests()


@pytest.fixture
def wired(monkeypatch):
    """Enable routing and install stub clients. Returns the stubs."""

    def _install(lambda_stub=None, dynamo_stub=None):
        monkeypatch.setenv(ROUTER_ENABLED_ENV, "true")
        monkeypatch.setenv(ROUTER_FUNCTION_ENV, ALIAS)
        monkeypatch.setenv(RUNTIME_TABLE_ENV, "ml-dev-models-runtime")
        lambda_stub = lambda_stub or _StubLambda()
        dynamo_stub = dynamo_stub or _StubDynamo()
        monkeypatch.setattr(gateway, "_lambda_client", lambda_stub)
        monkeypatch.setattr(gateway, "_dynamodb_client", dynamo_stub)
        return lambda_stub, dynamo_stub

    return _install


class TestItIsOffUnlessSwitchedOn:
    def test_no_env_means_disabled(self) -> None:
        """Default OFF. The router changes ranking, so enabling it should be a deliberate act
        rather than a consequence of deploying it."""
        assert is_enabled() is False

    @pytest.mark.parametrize("value", ["false", "1", "yes", "TRUE ", "", "  "])
    def test_only_the_literal_true_enables_it(self, monkeypatch, value) -> None:
        """``"1"`` and ``"yes"`` are the plausible near-misses. Accepting them would make the
        flag's meaning depend on who set it."""
        monkeypatch.setenv(ROUTER_ENABLED_ENV, value)
        assert is_enabled() is (value.strip().lower() == "true")

    def test_a_disabled_gateway_does_no_work_at_all(self, monkeypatch) -> None:
        """Not a cache read, not a table read. A disabled deployment must pay nothing."""
        store = _StubStore()
        monkeypatch.setattr(gateway, "_dynamodb_client", _StubDynamo())
        assert route_query("a stormy coastline", tenant_id="t-1", answer_store=store) is None
        assert store.loads == []

    def test_an_empty_query_is_not_routed(self, wired) -> None:
        lambda_stub, _dynamo = wired()
        assert route_query("   ", tenant_id="t-1", answer_store=_StubStore()) is None
        assert lambda_stub.invocations == []


class TestASuccessfulRoute:
    def test_it_returns_the_modality_weights(self, wired) -> None:
        wired()
        answer = route_query("a stormy coastline", tenant_id="t-1", answer_store=_StubStore())
        assert answer is not None
        assert answer.weights == WEIGHTS

    def test_it_carries_the_reasoning_and_the_model_id(self, wired) -> None:
        """The reasoning is for the search plan and is never acted on; the model id is what
        makes a weight set attributable to a re-pinnable artifact."""
        wired()
        answer = route_query("x", tenant_id="t-1", answer_store=_StubStore())
        assert answer.reasoning == "visual elements dominate"
        assert answer.model_id == "qwen25-05b-search-intent"

    def test_it_invokes_exactly_the_bound_live_alias(self, wired) -> None:
        """The granted alias, read back from its ready Deployment, never another."""
        lambda_stub, dynamo_stub = wired()
        route_query("x", tenant_id="t-1", answer_store=_StubStore())
        (query,) = dynamo_stub.queries
        assert query["IndexName"] == "endpoint-index"
        assert query["ExpressionAttributeValues"] == {
            ":e": {"S": "ml-dev-model-search-intent-router"}
        }
        assert lambda_stub.invocations[0]["FunctionName"] == ALIAS

    def test_it_sends_the_trained_prompt_version(self, wired) -> None:
        """Part of the trained input format, not a tunable — the adapter was distilled with this
        marker in the user turn."""
        lambda_stub, _dynamo = wired()
        route_query("x", tenant_id="t-1", answer_store=_StubStore())
        sent = json.loads(lambda_stub.invocations[0]["Payload"])
        assert sent == {"query": "x", "promptVersion": PROMPT_VERSION}

    def test_it_invokes_synchronously(self, wired) -> None:
        """An async invocation returns no payload at all, so the weights would be silently
        absent on every request."""
        lambda_stub, _dynamo = wired()
        route_query("x", tenant_id="t-1", answer_store=_StubStore())
        assert lambda_stub.invocations[0]["InvocationType"] == "RequestResponse"

    def test_the_lookup_is_cached_for_the_descriptor_ttl(self, wired, monkeypatch) -> None:
        """One table read per 60 s, not one per search; re-read after the TTL."""
        _lambda_stub, dynamo_stub = wired()
        clock = [1000.0]
        monkeypatch.setattr(gateway.time, "monotonic", lambda: clock[0])
        for _ in range(3):
            route_query("x", tenant_id="t-1", answer_store=_StubStore())
        assert len(dynamo_stub.queries) == 1
        clock[0] += gateway.RESOLVE_TTL_SECONDS + 1
        route_query("x", tenant_id="t-1", answer_store=_StubStore())
        assert len(dynamo_stub.queries) == 2


class TestTheAnswerIsCachedForReproducibility:
    def test_a_fresh_answer_is_written(self, wired) -> None:
        wired()
        store = _StubStore()
        route_query("a stormy coastline", tenant_id="t-1", answer_store=store)
        assert len(store.saved) == 1
        tenant, key, saved = store.saved[0]
        assert tenant == "t-1"
        assert key == answer_cache_key("a stormy coastline", artifact="01JROUTER@1.0.1")
        assert saved["weights"] == WEIGHTS
        assert saved["promptVersion"] == PROMPT_VERSION

    def test_a_cached_answer_short_circuits_the_model(self, wired) -> None:
        """This is the property that matters. The router is NOT deterministic, and
        ``result_set_store``'s best-effort writes rest on a re-run reproducing an ordering
        exactly — reusing the answer is what keeps that true."""
        lambda_stub, _dynamo = wired()
        answer = route_query("x", tenant_id="t-1", answer_store=_StubStore(cached=dict(ANSWER)))
        assert answer.weights == WEIGHTS
        assert answer.cached is True
        assert lambda_stub.invocations == []

    def test_a_fresh_answer_reports_that_it_is_not_cached(self, wired) -> None:
        """The plan reports this, because it is the reason two requests on one query agree —
        without it, their agreement looks like an assumption about a model that does not hold."""
        wired()
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()).cached is False

    def test_the_key_depends_only_on_the_query_and_prompt_version(self) -> None:
        """NOT the profile, the filters or the page — the router never sees any of those, so
        keying on them would fragment the cache and defeat the reproducibility it exists for."""
        assert answer_cache_key("a stormy coastline") == answer_cache_key("A Stormy   Coastline")
        assert answer_cache_key("a") != answer_cache_key("b")
        assert answer_cache_key("a", "v1") != answer_cache_key("a", "v2")

    def test_the_key_depends_on_the_served_model_artifact(self) -> None:
        """An upgraded or reinstalled model must not serve the previous one's cached answers."""
        assert answer_cache_key("a", artifact="01JA@1.0.0") != answer_cache_key(
            "a", artifact="01JA@1.0.1"
        )
        assert answer_cache_key("a", artifact="01JA@1.0.0") != answer_cache_key(
            "a", artifact="01JB@1.0.0"
        )

    def test_the_served_installation_and_version_namespace_the_cache(self, wired) -> None:
        wired(dynamo_stub=_StubDynamo([_row(version="1.0.1", installation="01JROUTER")]))
        store = _StubStore()
        answer = route_query("x", tenant_id="t-1", answer_store=store)
        assert answer.model_artifact == "01JROUTER@1.0.1"
        assert store.saved[0][1] == answer_cache_key("x", artifact="01JROUTER@1.0.1")

    def test_weights_are_renormalized_and_drift_is_reported(self) -> None:
        from infra.intent_router_gateway import normalized

        weights, drifted = normalized(
            {"visual": 0.2, "audio": 0.0, "transcription": 0.3, "metadata": 0.3}
        )
        assert sum(weights.values()) == pytest.approx(1.0)
        assert drifted
        assert (
            normalized({"visual": 0.5, "audio": 0.0, "transcription": 0.25, "metadata": 0.25})[1]
            is False
        )

    def test_a_cache_read_failure_falls_through_to_the_model(self, wired) -> None:
        """A broken cache costs reproducibility, not the route."""
        lambda_stub, _dynamo = wired()
        answer = route_query(
            "x", tenant_id="t-1", answer_store=_StubStore(load_raises=RuntimeError("throttled"))
        )
        assert answer.weights == WEIGHTS
        assert lambda_stub.invocations

    def test_a_cache_write_failure_still_returns_the_answer(self, wired) -> None:
        wired()
        answer = route_query(
            "x", tenant_id="t-1", answer_store=_StubStore(save_raises=RuntimeError("throttled"))
        )
        assert answer.weights == WEIGHTS

    def test_an_unusable_cached_row_is_ignored_rather_than_trusted(self, wired) -> None:
        """A row written by an older shape must not become weights. Re-validated on read for the
        same reason it is validated on invoke."""
        lambda_stub, _dynamo = wired()
        answer = route_query(
            "x", tenant_id="t-1", answer_store=_StubStore(cached={"weights": {"visual": "lots"}})
        )
        assert answer.cached is False
        assert lambda_stub.invocations


class TestEveryFailureDegradesToNone:
    def test_no_function_or_table_configured(self, monkeypatch) -> None:
        """A deployment wired without the router. Not an error — a configuration."""
        monkeypatch.setenv(ROUTER_ENABLED_ENV, "true")
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_the_router_is_not_installed(self, wired) -> None:
        lambda_stub, _ = wired(dynamo_stub=_StubDynamo([]))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None
        assert lambda_stub.invocations == []

    @pytest.mark.parametrize("status", ["provisioning", "draining", "failed", "removed"])
    def test_a_deployment_that_is_not_ready(self, wired, status) -> None:
        lambda_stub, _ = wired(dynamo_stub=_StubDynamo([_row(status=status)]))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None
        assert lambda_stub.invocations == []

    def test_a_descriptor_naming_another_function_is_refused(self, wired) -> None:
        other = ALIAS.replace("search-intent-router", "something-else")
        lambda_stub, _ = wired(dynamo_stub=_StubDynamo([_row(alias=other)]))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None
        assert lambda_stub.invocations == []

    def test_an_unreadable_table(self, wired) -> None:
        wired(dynamo_stub=_StubDynamo(raises=RuntimeError("AccessDenied")))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_a_negative_answer_is_cached_too(self, wired) -> None:
        """Otherwise a deployment with no router installed pays a Query on every search."""
        _lambda_stub, dynamo_stub = wired(dynamo_stub=_StubDynamo([]))
        for _ in range(3):
            route_query("x", tenant_id="t-1", answer_store=_StubStore())
        assert len(dynamo_stub.queries) == 1

    @pytest.mark.parametrize(
        "error",
        [RuntimeError("timed out"), TimeoutError("read timeout"), OSError("connection reset")],
    )
    def test_an_invocation_failure(self, wired, error) -> None:
        wired(lambda_stub=_StubLambda(raises=error))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_a_function_error_header_is_not_parsed_as_weights(self, wired) -> None:
        """A Lambda handler error is reported in a HEADER, not as an exception. Without checking
        it, a traceback would be parsed as a weight map, find no weights, and be reported as "no
        answer" — losing the fact that the router actually failed."""
        wired(lambda_stub=_StubLambda(payload={"errorMessage": "boom"}, function_error="Unhandled"))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_a_degraded_router_response(self, wired) -> None:
        """The router's own "I could not answer". It already returns an empty weight map, so
        this is the same outcome by a shorter path."""
        wired(
            lambda_stub=_StubLambda(
                payload={"weights": {}, "degraded": True, "reason": "modelNotLoaded"}
            )
        )
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    @pytest.mark.parametrize(
        "weights",
        [
            {},
            {"visual": 0.6},
            {"visual": 0.6, "audio": 0.0, "transcription": 0.1},
            {"visual": "high", "audio": 0, "transcription": 0, "metadata": 0.4},
            {"visual": -0.5, "audio": 0, "transcription": 0, "metadata": 0.5},
            {"visual": True, "audio": 0, "transcription": 0, "metadata": 0.4},
            {"visual": 0, "audio": 0, "transcription": 0, "metadata": 0},
        ],
    )
    def test_an_unusable_weight_map(self, wired, weights) -> None:
        """Re-validated here rather than trusted: the router validates its own generation, but
        this is the other side of an invocation boundary this module does not control.

        ``True`` is in the list deliberately — ``bool`` is an ``int`` in Python, so a stray one
        would otherwise read as the weight 1.0. All-zero is refused because it suppresses every
        channel rather than ranking them.
        """
        wired(lambda_stub=_StubLambda(payload={"weights": weights, "degraded": False}))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_a_non_json_payload(self, wired) -> None:
        wired(lambda_stub=_StubLambda(payload=b"not json at all"))
        assert route_query("x", tenant_id="t-1", answer_store=_StubStore()) is None

    def test_an_unusable_answer_is_not_cached(self, wired) -> None:
        """Caching a bad answer would make one bad invocation last an hour."""
        wired(lambda_stub=_StubLambda(payload={"weights": {}, "degraded": True}))
        store = _StubStore()
        route_query("x", tenant_id="t-1", answer_store=store)
        assert store.saved == []


class TestTheBudgetIsBounded:
    def test_the_read_timeout_matches_the_stage_budget(self) -> None:
        """A socket that outlives the budget is spending time the route has already given up
        on."""
        assert gateway._BOTO_CONFIG.read_timeout == gateway.ROUTER_BUDGET_MS / 1000.0

    def test_it_does_not_retry(self) -> None:
        """A retry doubles the worst case inside a request that still has fusion and reranking
        to do, to recover an ENHANCEMENT. The correct response to a slow router is to fuse with
        the profile's weights."""
        assert gateway._BOTO_CONFIG.retries["max_attempts"] == 1

    def test_the_answer_ttl_outlives_a_result_set(self) -> None:
        """Its whole job is to survive a result-set cache miss, so an answer that expired first
        would leave exactly the gap it exists to close."""
        from domain.result_set import RESULT_SET_TTL_SECONDS

        assert gateway.ANSWER_TTL_SECONDS > RESULT_SET_TTL_SECONDS
