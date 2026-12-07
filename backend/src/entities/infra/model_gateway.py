"""The seam to the Models service: one signed call, bounded, never raising.

Sibling of `templates_gateway` and `entity_type_authority`,
and it follows their contract exactly: **this module never raises.** A seam that
cannot answer returns ``ModelAnswer(ok=False)``, and `domain/view_generation.run_generation`
turns that into the deterministic fallback plus an honest outcome. A raise here would be an
exception on an author's create path where a working draft belongs.

## Ad-hoc `input.messages`, not a compiled prompt

`POST /v1/models/invoke` takes either an ad-hoc message array or a `prompt` reference. The
prompt path is the only one that reaches the service's output-contract executor — five
enforcement modes including native structured output — and it is deliberately not used.
See `domain/view_generation`'s module doc for the argument; the short version is that the
contract executor's validator is a JSON-Schema check, the authority here is the publish-gate
validator, and routing through the prompt would put the weaker validator first and let it
spend the one repair the AC allocates to this domain.

The concrete consequence: we send the schema as an instruction and validate ourselves. Filed
as a possible improvement — a seeded prompt whose `outputContract` carried the definition
schema would get constrained decoding where the destination supports it — but it needs the
models service to accept an inline schema on an ad-hoc call, or this domain to ship prompt
content into another domain's catalog.

## Why a MODEL ALIAS and not a model id

`ModelReferenceSchema` (`models/api/models.ts`) is a union, and the `{aliasId}` arm is the
one used here. An alias is an INDIRECTION the models service owns: the alias→model routing
table lives in its catalog, so an operator repoints which model answers without touching this
deployment. What lives here is only WHICH alias to ask for, in `ENTITY_VIEW_MODEL_ALIAS` —
that one IS a Lambda environment variable and changing it is a deploy.

An unset alias is NOT_CONFIGURED, which is a static deployment posture rather than an outage —
the same distinction `entity_type_authority` draws, and for the same reason: an unconfigured
seam must not make every generation attempt look like a transient failure worth retrying.

## The response shape is READ FROM THE ROUTE, not guessed

`_content` / `_model_id` / `_telemetry` below read the shape `models/api/routes/invoke.ts`
actually returns — `data.output.messages[]`, `data.diagnostics.resolvedModelId`,
`data.usage.inputTokens`. The first cut of this file read `data.content`,
`data.choices[0].message.content` and `usage.promptTokens`: plausible provider-shaped names
that appear nowhere in that route. Every one of them missed, so the gateway would have
reported a WORKING model as "no content" forever, and the suite was green because its
fixtures were invented alongside the reader. Tolerant fallbacks are kept for the envelope
(`{data}` vs bare) and for a text-vs-blocks `content`, because those two genuinely vary; the
provider-shaped aliases are gone, because inventing shapes is what hid the defect.

"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from domain.view_generation import ModelAnswer

from shared_utilities.service_urls import (
    ServicePaths,
    base_url_configured,
    get_base_url,
    service_url,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MODEL_ALIAS_ENV",
    "ModelGateway",
    "generation_configured",
]

#: The alias the entity-view generator invokes. An ALIAS so an operator can repoint the
#: model without a deploy, and so the choice is visible in one place rather than compiled in.
MODEL_ALIAS_ENV = "ENTITY_VIEW_MODEL_ALIAS"

#: Generous. A definition is a large structured document and this is an author-initiated,
#: interactive-but-not-instant action behind a wizard step — not a page-open read. The API
#: Gateway integration ceiling (29s) is the real bound, so this sits under it with room for
#: the response to come back.
_TIMEOUT_SECONDS = 25.0

#: Enough for a definition with a dozen sections plus the JSON the model is asked to emit.
_MAX_TOKENS = 8000

#: Zero, deliberately. Two authors generating a page for the same type from the same facts
#: should get the same draft — the whole feature sits beside a rules engine whose promise is
#: determinism, and a creative temperature would make "regenerate" a lottery
#: rather than a re-run.
_TEMPERATURE = 0.0


def generation_configured() -> bool:
    """Whether the AI path has a seam to reach at all.

    Read by the route to decide whether to OFFER generation, so an author is never shown a
    path that is guaranteed to fall back. This is the A4-5 rule applied to a capability
    rather than to a permission: name the thing that performs the action, and withhold the
    offer in every state it refuses.
    """
    return bool(_base_url() and _alias())


def _base_url() -> str:
    """The shared API base, or ``""`` when this deployment has none.

    Read through ``shared_utilities.service_urls`` rather than a MODELS_SERVICE_* variable
    of this module's own: there is one REST API behind every seam here, and a per-service
    name asserted otherwise. ``base_url_configured`` rather than a bare ``get_base_url``
    because generation is genuinely OPTIONAL — an unset base means the AI path is not
    offered, which is a supported deployment rather than a fault to raise on.
    """
    return (get_base_url() if base_url_configured() else "").rstrip("/")


def _alias() -> str:
    return (os.environ.get(MODEL_ALIAS_ENV) or "").strip()


class ModelGateway:
    """One call to `POST /v1/models/invoke`. Stateless; safe to construct at import."""

    def invoke(self, messages: list[dict[str, str]], *, tenant_id: str) -> ModelAnswer:
        """Send the messages and return what came back.

        Never raises. Every failure — unconfigured, network, non-2xx, unparseable body,
        empty content — is ``ok=False``, because the caller's recovery is the same in all of
        them and a caller that had to distinguish them would be deciding policy the loop
        already owns.

        ``tenant_id`` rides as ``X-Tenant-ID``: the models service resolves the alias, the
        policy and the provider credentials per tenant, so a call without it would either
        fail or — worse — resolve against the wrong tenant's model policy.
        """
        base_url = _base_url()
        alias = _alias()
        if not base_url or not alias:
            logger.debug(
                "AI generation is not configured; the deterministic draft is the only answer",
                extra={"has_endpoint": bool(base_url), "has_alias": bool(alias)},
            )
            return ModelAnswer(ok=False)

        from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seam)

        body = json.dumps(
            {
                # `{aliasId}` — the ALIAS arm of `ModelReferenceSchema`, spelled out rather
                # than sent as the union's bare-string arm. The bare string also accepts
                # `providerId/providerModelId`, so a misconfigured env var would silently
                # become a direct provider reference under a name that says "alias".
                "model": {"aliasId": alias},
                "mode": "chat",
                "stream": False,
                "input": {
                    "messages": messages,
                    "temperature": _TEMPERATURE,
                    "maxTokens": _MAX_TOKENS,
                },
            }
        )
        headers = {
            "X-Source-Service": "entity-service",
            "X-Tenant-ID": tenant_id,
            "Content-Type": "application/json",
        }
        url = service_url(ServicePaths.MODELS, "/invoke")

        try:
            response = signed_request(
                "POST", url, headers=headers, body=body, timeout=_TIMEOUT_SECONDS
            )
        except Exception:
            logger.warning(
                "Model invocation failed; generation falls back to the deterministic draft",
                exc_info=True,
            )
            return ModelAnswer(ok=False)

        if not 200 <= response.status_code < 300:
            # Logged at WARNING with the status because the two interesting cases are
            # operator-actionable and indistinguishable from the author's side: 403 means
            # the service registry ceiling does not grant `models:invoke`, and 410 means the
            # aliased model was removed from the catalog.
            logger.warning(
                "Model invocation returned non-2xx; generation falls back",
                extra={"status_code": response.status_code, "alias": alias},
            )
            return ModelAnswer(ok=False)

        try:
            payload: Any = response.json() or {}
        except Exception:
            logger.warning("Model invocation body was unparseable; generation falls back")
            return ModelAnswer(ok=False)

        text = _content(payload)
        if not text:
            # A 2xx with no content is a refusal we cannot act on — a content filter, or a
            # `finishReason` of `length` with nothing emitted. Reported as unavailable
            # rather than handed to the parser, which would call it "prose" and spend the
            # repair on an empty turn.
            logger.warning(
                "Model invocation returned no content; generation falls back",
                extra={"alias": alias},
            )
            return ModelAnswer(ok=False)

        return ModelAnswer(
            ok=True,
            text=text,
            model_id=_model_id(payload),
            telemetry=_telemetry(payload),
        )


def _data(payload: Any) -> dict[str, Any]:
    """The response envelope's ``data`` block, or the payload itself.

    Both shapes are accepted because `json_response`-style envelopes and bare bodies both
    occur across this platform's services, and a gateway that only understood one would
    report a working seam as unavailable.
    """
    if isinstance(payload, dict):
        inner = payload.get("data")
        if isinstance(inner, dict):
            return inner
        return payload
    return {}


def _content(payload: Any) -> str:
    """The assistant's text, from where `invoke.ts` actually puts it.

    The route builds ``output.messages = [{role: 'assistant', content: text}]`` and returns
    it through ``jsonResponse``, so the path is ``data.output.messages[-1].content``. The LAST
    assistant turn rather than the first: a chat response is a list and the newest turn is the
    answer, and a reader that took ``[0]`` would return an earlier turn the moment that route
    grew one.

    ``content`` is ``string | MessageContentBlock[]`` in ``MessageSchema``, so a block array is
    joined over its ``text`` blocks. Media blocks are skipped rather than stringified — a
    definition is text, and ``{"type":"media"}`` in the parser's input would be prose.
    """
    data = _data(payload)
    output = data.get("output")
    messages = output.get("messages") if isinstance(output, dict) else None
    if not isinstance(messages, list):
        return ""

    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") not in (None, "assistant"):
            continue
        text = _message_text(message.get("content"))
        if text:
            return text
    return ""


def _message_text(content: Any) -> str:
    """One message's text: a plain string, or the text blocks of a block array."""
    if isinstance(content, str):
        return content if content.strip() else ""
    if isinstance(content, list):
        parts = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ]
        joined = "\n".join(part for part in parts if part.strip())
        return joined if joined.strip() else ""
    return ""


def _model_id(payload: Any) -> str | None:
    """Which model actually answered — recorded on the provenance record.

    The RESOLVED id, not the alias we asked for: an alias can be repointed and the route can
    fail over between routes (``diagnostics.routeIndex``), so the alias answers "what did we
    ask for" and this answers "what ran". Read in the route's own order of specificity:

    * ``diagnostics.resolvedModelId`` — the catalog model id the resolver picked;
    * ``provider.modelId`` — the provider's own id for it, when the catalog id is absent;
    * ``diagnostics.aliasId`` — what the route resolved the alias to, echoed back;
    * the alias we sent, as the last resort.

    The env-var fallback is LAST and is a fallback, not the normal path — which is exactly
    what the first cut of this function got wrong: it read three keys the route never emits,
    so every provenance record claimed the alias was what ran.
    """
    data = _data(payload)
    diagnostics = data.get("diagnostics") if isinstance(data.get("diagnostics"), dict) else {}
    provider = data.get("provider") if isinstance(data.get("provider"), dict) else {}

    for candidate in (
        diagnostics.get("resolvedModelId"),
        provider.get("modelId"),
        diagnostics.get("aliasId"),
    ):
        if isinstance(candidate, str) and candidate:
            return candidate

    return _alias() or None


def _telemetry(payload: Any) -> dict[str, Any]:
    """Token usage, latency, cost and the finish reason — the provenance record's model metadata.

    Best-effort and never load-bearing: this is the audit colour on the provenance record, so
    a missing block is an absent key rather than a zero that would read as a measurement. Keys
    are the route's own (``usage.inputTokens`` / ``outputTokens``,
    ``diagnostics.finishReason`` / ``latencyMs``) — not the provider-shaped
    ``promptTokens``/``completionTokens`` this function first guessed at, which would have
    recorded an empty block on every successful call.
    """
    data = _data(payload)
    out: dict[str, Any] = {}

    usage = data.get("usage")
    if isinstance(usage, dict):
        for key in ("inputTokens", "outputTokens"):
            value = usage.get(key)
            if isinstance(value, int):
                out[key] = value

    diagnostics = data.get("diagnostics")
    if isinstance(diagnostics, dict):
        finish = diagnostics.get("finishReason")
        if isinstance(finish, str) and finish:
            out["finishReason"] = finish
        latency = diagnostics.get("latencyMs")
        if isinstance(latency, int):
            out["latencyMs"] = latency

    cost = data.get("cost")
    if isinstance(cost, (int, float)):
        out["cost"] = cost
    elif isinstance(cost, dict):
        total = cost.get("totalCost", cost.get("total"))
        if isinstance(total, (int, float)):
            out["cost"] = total

    return out
