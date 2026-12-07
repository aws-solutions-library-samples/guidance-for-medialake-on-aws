"""The Models-service seam. Its contract is: **it never raises.**

Every failure mode collapses to `ModelAnswer(ok=False)` because the caller's recovery is the
same in all of them — the deterministic fallback — and a caller that had to distinguish a
timeout from a 403 would be deciding policy the loop already owns.

The rows that matter most are the ones asserting NO RAISE and the ones asserting the
response READ, because the response shape belongs to another domain and a mis-read makes a
WORKING model a permanent fallback with nothing on this side saying why.

## Every fixture here is the shape `models/api/routes/invoke.ts` actually returns

That is the whole lesson of this file's first version. Its fixtures were invented alongside
the reader — `data.content`, `data.choices[0].message.content`, `usage.promptTokens` — none of
which that route emits, and none of which any test could contradict because the same guess
wrote both sides. Twenty-one green rows over a contract that did not exist. The fixtures below
are copied from the route's own response builder (`output.messages[]`, `usage.inputTokens`,
`diagnostics.resolvedModelId`, `provider.modelId`) and from `jsonResponse`'s `{data}` envelope.

The one thing still asserted TOLERANTLY is the two shapes that genuinely vary: the envelope
(`{data: …}` vs a bare body, because both occur across this platform) and a message `content`
that is a string vs a block array (`MessageSchema` allows both).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

_TENANT = "tenant-abc"
_ALIAS = "entity-view-composer"
#: WITH the ``/v1`` stage, because that is what the platform actually deploys.
#:
#: This was ``https://api.example.test`` — no stage — and that single omission hid a
#: live bug for the whole life of this module. The route built its URL by hand as
#: ``f"{base_url}/v1/models/invoke"`` while ``PLATFORM_API_BASE_URL`` already ends in
#: ``/v1`` (verified on a real deployment:
#: ``https://f6g7h8i9j0.execute-api.us-east-1.amazonaws.com/v1/``), so every request
#: went to ``/v1/v1/models/invoke`` — a 403 from the gateway ahead of the authorizer,
#: swallowed by the fallback, and therefore indistinguishable from "the model declined".
#: Every AI view generation silently fell back to the deterministic draft.
#:
#: A stageless fixture makes a hand-built path and ``service_url`` agree. A staged one
#: makes them differ, which is the whole point.
_BASE = "https://api.example.test/v1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", _BASE)
    monkeypatch.setenv("ENTITY_VIEW_MODEL_ALIAS", _ALIAS)


def _clear_base_url_cache() -> None:
    """Drop `service_urls`' memoized base URL so an env change inside a test takes effect."""
    from shared_utilities import service_urls

    service_urls.reset_cache()


def _gateway():
    from infra.model_gateway import ModelGateway

    return ModelGateway()


def _response(payload, status: int = 200) -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    return response


def _invoke(response=None, *, side_effect=None):
    """Drive one call with `signed_request` patched. Returns (answer, mock)."""
    with patch("infra.sigv4.signed_request") as signed:
        if side_effect is not None:
            signed.side_effect = side_effect
        else:
            signed.return_value = response
        answer = _gateway().invoke([{"role": "user", "content": "go"}], tenant_id=_TENANT)
    return answer, signed


def _payload(text: str = '{"schemaVersion": "1"}', **overrides) -> dict:
    """A response in `invoke.ts`'s own shape, enveloped by `jsonResponse`."""
    data: dict = {
        "output": {"messages": [{"role": "assistant", "content": text}], "toolCalls": []},
        "usage": {"inputTokens": 900, "outputTokens": 120},
        "cost": 0.0042,
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-x", "region": "us-east-1"},
        "diagnostics": {
            "invocationId": "inv-1",
            "resolvedModelId": "entity-view-composer-sonnet",
            "aliasId": _ALIAS,
            "routeIndex": 0,
            "latencyMs": 4210,
            "retryCount": 0,
            "finishReason": "stop",
        },
    }
    data.update(overrides)
    return {"data": data, "meta": {"requestId": "req-1"}}


_OK = _payload()


# ---------------------------------------------------------------------------
# The happy path, and what rides on the request
# ---------------------------------------------------------------------------


class TestTheRequest:
    def test_it_posts_to_the_invoke_route_with_the_alias(self):
        _answer, signed = _invoke(_response(_OK))

        method, url = signed.call_args.args
        assert method == "POST"
        # The stage appears ONCE. This asserted `f"{_BASE}/v1/models/invoke"` while the
        # fixture's base had no stage, so it read as correct and passed against a URL that
        # doubles the stage on every real deployment. Anchored on the literal now, because
        # interpolating the base is exactly how the assertion tracked the bug.
        assert url == "https://api.example.test/v1/models/invoke"
        assert "/v1/v1/" not in url
        body = json.loads(signed.call_args.kwargs["body"])
        # `{aliasId}` — the ALIAS arm of `ModelReferenceSchema`. `{"alias": ...}` (this
        # file's first version) is the key from `PromptRefSchema.promptRef`, not the model
        # reference: every request was a Zod 400, so the AI path could never invoke a model
        # while every test here stayed green.
        assert body["model"] == {"aliasId": _ALIAS}

    def test_it_sends_the_tenant_header(self):
        """The models service resolves the alias, the policy AND the provider credentials
        per tenant, so a call without this would resolve against the wrong tenant's model
        policy — which is worse than failing."""
        _answer, signed = _invoke(_response(_OK))

        headers = signed.call_args.kwargs["headers"]
        assert headers["X-Tenant-ID"] == _TENANT
        assert headers["X-Source-Service"] == "entity-service"

    def test_the_temperature_is_ZERO(self):
        """Two authors generating a page for the same type from the same facts should get the
        same draft — this feature sits beside a rules engine whose promise is determinism, and
        a creative temperature would make "regenerate" a lottery."""
        _answer, signed = _invoke(_response(_OK))

        body = json.loads(signed.call_args.kwargs["body"])
        assert body["input"]["temperature"] == 0.0

    def test_it_does_not_stream(self):
        _answer, signed = _invoke(_response(_OK))
        assert json.loads(signed.call_args.kwargs["body"])["stream"] is False

    def test_it_sends_the_messages_VERBATIM(self):
        """The prompt is the domain's; this seam is transport. A gateway that reshaped a
        message would be a second author of the prompt."""
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}]
        with patch("infra.sigv4.signed_request") as signed:
            signed.return_value = _response(_OK)
            _gateway().invoke(messages, tenant_id=_TENANT)

        assert json.loads(signed.call_args.kwargs["body"])["input"]["messages"] == messages

    def test_the_timeout_sits_under_the_api_gateway_ceiling(self):
        from infra.model_gateway import _TIMEOUT_SECONDS

        # API Gateway's integration ceiling is 29s; a timeout at or above it would let the
        # gateway kill the request before this seam could report a bounded failure.
        assert _TIMEOUT_SECONDS < 29

    def test_it_returns_the_content_and_the_resolved_model_id(self):
        answer, _signed = _invoke(_response(_OK))

        assert answer.ok is True
        assert answer.text == '{"schemaVersion": "1"}'
        # The CATALOG model id from `diagnostics.resolvedModelId` — what ran — in preference
        # to the provider's own id and to the alias we asked for.
        assert answer.model_id == "entity-view-composer-sonnet"


# ---------------------------------------------------------------------------
# It never raises
# ---------------------------------------------------------------------------


class TestItNeverRaises:
    def test_a_network_failure_is_ok_False(self):
        answer, _signed = _invoke(side_effect=RuntimeError("connection reset"))
        assert answer.ok is False

    def test_a_timeout_is_ok_False(self):
        answer, _signed = _invoke(side_effect=TimeoutError("too slow"))
        assert answer.ok is False

    @pytest.mark.parametrize("status", [400, 403, 404, 410, 422, 429, 500, 503])
    def test_every_non_2xx_is_ok_False(self, status):
        """403 means the service-registry ceiling does not grant `models:invoke`; 410 means
        the aliased model was removed. Both are operator-actionable and neither is the
        author's problem, so both fall back."""
        answer, _signed = _invoke(_response(_OK, status=status))
        assert answer.ok is False

    def test_an_unparseable_body_is_ok_False(self):
        response = MagicMock()
        response.status_code = 200
        response.json.side_effect = ValueError("not json")
        answer, _signed = _invoke(response)
        assert answer.ok is False

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"data": {}},
            {"data": {"output": {}}},
            {"data": {"output": {"messages": []}}},
            _payload(""),
            _payload("   "),
            {"data": {"output": {"messages": [{"role": "assistant"}]}}},
            {"data": {"output": {"messages": [{"role": "assistant", "content": []}]}}},
            None,
        ],
        ids=[
            "empty",
            "empty-data",
            "empty-output",
            "no-messages",
            "empty-content",
            "blank-content",
            "content-missing",
            "empty-blocks",
        ]
        + ["null"],
    )
    def test_a_2xx_with_NO_CONTENT_is_ok_False(self, payload):
        """A 2xx with nothing in it is a refusal we cannot act on — a content filter, or a
        `finishReason: length` with nothing emitted. Reported as unavailable rather than
        handed to the parser, which would call it "prose" and spend the one repair on an
        empty turn."""
        answer, _signed = _invoke(_response(payload))
        assert answer.ok is False


# ---------------------------------------------------------------------------
# Configuration — an unset seam is a POSTURE, not an outage
# ---------------------------------------------------------------------------


class TestConfiguration:
    def test_no_endpoint_means_no_call_at_all(self, monkeypatch):
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        with patch("infra.sigv4.signed_request") as signed:
            answer = _gateway().invoke([{"role": "user", "content": "go"}], tenant_id=_TENANT)

        assert answer.ok is False
        assert signed.call_count == 0

    def test_no_alias_means_no_call_at_all(self, monkeypatch):
        """Deliberately not "pick a default model": a default would silently spend a
        tenant's model budget on a choice no operator made."""
        monkeypatch.delenv("ENTITY_VIEW_MODEL_ALIAS", raising=False)
        with patch("infra.sigv4.signed_request") as signed:
            answer = _gateway().invoke([{"role": "user", "content": "go"}], tenant_id=_TENANT)

        assert answer.ok is False
        assert signed.call_count == 0

    def test_generation_configured_reports_BOTH_halves(self, monkeypatch):
        """Read by the route to decide whether to OFFER generation, so an author is never
        shown a path guaranteed to fall back (A4-5 applied to a capability)."""
        from infra.model_gateway import generation_configured

        assert generation_configured() is True

        monkeypatch.setenv("ENTITY_VIEW_MODEL_ALIAS", "  ")
        assert generation_configured() is False

        monkeypatch.setenv("ENTITY_VIEW_MODEL_ALIAS", _ALIAS)
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "")
        # The base URL is resolved ONCE and cached for the life of the container, so a
        # mid-test change needs the cache cleared. Right in a Lambda, and the reason the
        # autouse fixture in `tests/entities/conftest.py` resets it between cases.
        _clear_base_url_cache()
        assert generation_configured() is False


# ---------------------------------------------------------------------------
# Reading another domain's response shape
# ---------------------------------------------------------------------------


class TestTheResponseRead:
    def test_it_reads_the_assistant_turn_out_of_output_messages(self):
        """`invoke.ts` builds `output.messages = [{role:'assistant', content: text}]`. This is
        the ONE shape that matters, and the one the first version of this reader missed."""
        answer, _signed = _invoke(_response(_payload("DEFINITION")))

        assert answer.ok is True
        assert answer.text == "DEFINITION"

    def test_it_reads_a_BARE_body_as_well_as_an_enveloped_one(self):
        """`jsonResponse` envelopes under `data`, but bare bodies occur across this platform
        and a gateway that understood only one would report a working seam as unavailable."""
        answer, _signed = _invoke(_response(_payload("DEFINITION")["data"]))

        assert answer.text == "DEFINITION"

    def test_it_joins_the_TEXT_blocks_of_a_block_array(self):
        """`MessageSchema.content` is `string | MessageContentBlock[]`, so a block array is a
        legal answer that this reader must not drop."""
        payload = {
            "data": {
                "output": {
                    "messages": [
                        {
                            "role": "assistant",
                            "content": [
                                {"type": "text", "text": '{"schemaVersion":'},
                                {"type": "text", "text": ' "1"}'},
                            ],
                        }
                    ]
                }
            }
        }
        answer, _signed = _invoke(_response(payload))

        assert answer.text == '{"schemaVersion":\n "1"}'

    def test_it_SKIPS_media_blocks_rather_than_stringifying_them(self):
        """A definition is text. `{"type":"media"}` in the parser's input would be prose, and
        would spend the one repair on an answer the model got right."""
        payload = {
            "data": {
                "output": {
                    "messages": [
                        {
                            "role": "assistant",
                            "content": [
                                {"type": "media", "mediaType": "image", "ref": {"kind": "url"}},
                                {"type": "text", "text": "{}"},
                            ],
                        }
                    ]
                }
            }
        }
        answer, _signed = _invoke(_response(payload))

        assert answer.text == "{}"

    def test_it_takes_the_LAST_assistant_turn_not_the_first(self):
        """A chat response is a list and the newest turn is the answer. Reading `[0]` would
        return an earlier turn the moment that route grew one."""
        payload = {
            "data": {
                "output": {
                    "messages": [
                        {"role": "assistant", "content": "FIRST"},
                        {"role": "assistant", "content": "LAST"},
                    ]
                }
            }
        }
        answer, _signed = _invoke(_response(payload))

        assert answer.text == "LAST"

    @pytest.mark.parametrize(
        "diagnostics,provider,expected",
        [
            ({"resolvedModelId": "catalog-1", "aliasId": "a"}, {"modelId": "p-1"}, "catalog-1"),
            ({"aliasId": "a"}, {"modelId": "p-1"}, "p-1"),
            ({"aliasId": "echoed-alias"}, {}, "echoed-alias"),
        ],
        ids=["resolved-model-id", "provider-model-id", "alias-echo"],
    )
    def test_it_prefers_the_RESOLVED_model_id_over_the_alias(self, diagnostics, provider, expected):
        """An alias can be repointed and the route can fail over between routes
        (`diagnostics.routeIndex`), so the alias answers "what did we ask for" and this
        answers "what ran"."""
        payload = {
            "data": {
                "output": {"messages": [{"role": "assistant", "content": "x"}]},
                "diagnostics": diagnostics,
                "provider": provider,
            }
        }
        answer, _signed = _invoke(_response(payload))

        assert answer.model_id == expected

    def test_it_falls_back_to_the_alias_only_when_the_response_names_NOTHING(self):
        """The env-var fallback is a last resort, not the normal path — which is exactly what
        the first version got wrong: it read three keys the route never emits, so every
        provenance record claimed the alias was what ran."""
        payload = {"data": {"output": {"messages": [{"role": "assistant", "content": "x"}]}}}
        answer, _signed = _invoke(_response(payload))

        assert answer.model_id == _ALIAS

    def test_it_carries_the_route_own_usage_latency_cost_and_finish_reason(self):
        answer, _signed = _invoke(_response(_OK))

        assert answer.telemetry == {
            "inputTokens": 900,
            "outputTokens": 120,
            "finishReason": "stop",
            "latencyMs": 4210,
            "cost": 0.0042,
        }

    def test_a_missing_usage_block_is_an_ABSENT_key_not_a_zero(self):
        """A zero would read as a measurement. This is audit colour on the provenance
        record, so it must not claim to have measured something it did not."""
        payload = {"data": {"output": {"messages": [{"role": "assistant", "content": "x"}]}}}
        answer, _signed = _invoke(_response(payload))

        assert answer.telemetry == {}

    def test_non_integer_usage_values_are_dropped_rather_than_coerced(self):
        payload = {
            "data": {
                "output": {"messages": [{"role": "assistant", "content": "x"}]},
                "usage": {"inputTokens": "lots", "outputTokens": 12},
            }
        }
        answer, _signed = _invoke(_response(payload))

        assert answer.telemetry == {"outputTokens": 12}

    def test_the_PROVIDER_shaped_names_this_file_once_guessed_are_NOT_read(self):
        """The regression guard. `data.content`, `choices[0].message.content` and
        `usage.promptTokens` appear nowhere in `invoke.ts`; a reader that accepted them would
        pass its own invented fixtures and miss every real response.
        """
        guessed = {
            "data": {
                "content": "GUESSED",
                "choices": [{"message": {"content": "GUESSED"}}],
                "usage": {"promptTokens": 1, "completionTokens": 2, "totalTokens": 3},
                "finishReason": "stop",
            }
        }
        answer, _signed = _invoke(_response(guessed))

        assert answer.ok is False
        assert answer.text == ""
