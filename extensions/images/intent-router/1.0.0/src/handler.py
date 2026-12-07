"""Intent-router Lambda — a search query in, per-modality weights out.

Invoked synchronously by the search route. The caller maps the four modality weights onto
whichever channels the active search profile fuses and multiplies the result into ``rrf`` in
rank space; it treats an empty weight map as "nothing to apply" and falls back to the
profile's static weights. So every failure mode here has one correct expression: **return no
weights and say why**.

WHAT THE MODEL IS, AND WHY THAT CONSTRAINS THIS FILE
----------------------------------------------------
A LoRA fine-tune of Qwen2.5-0.5B-Instruct, distilled to emit weights over exactly
``visual`` / ``audio`` / ``transcription`` / ``metadata``. Two consequences that look like
arbitrary choices and are not:

* **The prompt is not editable copy.** It is the text the adapter was trained against.
  Rewording it moves the model off its training distribution and the failure is silent — it
  still answers, in the right shape, worse. There is deliberately no runtime prompt override.
* **The router never sees a channel id.** It cannot: the vocabulary is fixed by training, and
  channel ids vary per tenant. An earlier iteration that passed a profile's channels into the
  prompt measured at chance. Profile-awareness lives in the caller's modality-to-channel
  mapping.

THIS HANDLER DOES NOT RAISE
---------------------------
Not as a style preference — as the contract. It sits inside a user-facing search request, and
the alternative to a degraded ranking is not a better ranking, it is a 500 on a search that
had every document it needed. So the top-level catch is deliberately broad, and it is broader
than ``Exception``: see :func:`handler` for why ``BaseException`` is the right width in this
one place. The things it swallows include the ones that are genuinely alarming: a model that
will not load, a native library that will not import, an out-of-memory during generation.
Those are reported as ``degraded`` with a reason and logged at ERROR, where a metric filter
and an alarm can see them, rather than raised where they would take the search down.

The one thing a broad catch must not do is hide the difference between "the router chose not
to answer" and "the router broke". So the response always carries ``reason``, and a refusal
(a malformed payload) is logged at INFO while a fault is logged at ERROR with a traceback.

COLD START
----------
The model is loaded at module scope so the ~400 MB download, the grammar compile and the
prefill of the static system prompt happen once per execution environment, while the
container is already being waited on. A cold start that fails does not fail the module:
``_SESSION`` stays ``None``, every invocation degrades, and the next container tries again.
Raising at import would make Lambda retry initialisation on every invocation and surface as
an invocation error to the caller, which is precisely what must not happen.

"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import model_loader
import routing
from model_loader import RouterSession
from routing import RoutingRefused

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

#: The runtime driver sets the model identity.
MODEL_ID_ENV = "AUDIO_MODEL_ID"
CONTEXT_TOKENS_ENV = "ROUTER_CONTEXT_TOKENS"
MAX_OUTPUT_TOKENS_ENV = "ROUTER_MAX_OUTPUT_TOKENS"

#: Reasons, as a closed vocabulary so a consumer or a metric filter can key on them rather
#: than on free text.
REASON_NOT_LOADED = "modelNotLoaded"
REASON_REFUSED = "routingRefused"
REASON_GENERATION_FAILED = "generationFailed"
REASON_UNPARSEABLE = "answerUnparseable"
REASON_FAULT = "unexpectedFault"

#: The loaded session, or ``None`` when cold start could not produce one.
_SESSION: RouterSession | None = None
#: Why it is ``None``, so every degraded response can say so rather than reporting a bare
#: "not loaded" that gives an operator nothing to act on.
_LOAD_ERROR: str | None = None


def _resolve_artifact() -> model_loader.ArtifactRef:
    """Where the GGUF is and what it should hash to: the verified bundle."""
    return model_loader.resolve_artifact()


def _load_session() -> RouterSession:
    """Acquire the model and open a session. Called once, at module scope."""
    artifact = _resolve_artifact()
    model_id = os.environ.get(MODEL_ID_ENV, "unknown")
    context_tokens = int(os.environ.get(CONTEXT_TOKENS_ENV, "2048"))
    max_output_tokens = int(os.environ.get(MAX_OUTPUT_TOKENS_ENV, "192"))

    model_path = model_loader.download_and_verify(artifact.s3_uri, artifact.sha256)
    threads = model_loader.n_threads(model_loader.resolve_memory_limit_mb())

    return RouterSession.load(
        str(model_path),
        routing.load_prompt_text(),
        routing.GRAMMAR,
        model_id=model_id,
        context_tokens=context_tokens,
        max_output_tokens=max_output_tokens,
        threads=threads,
    )


def _initialise() -> None:
    """Populate ``_SESSION`` or ``_LOAD_ERROR``. Never raises — see the module docstring."""
    global _SESSION, _LOAD_ERROR
    try:
        _SESSION = _load_session()
        _LOAD_ERROR = None
    except BaseException as exc:  # noqa: BLE001 — same width, same reason, as `handler`
        # Wider than `Exception` for the reason given in `handler`, plus one specific to
        # import time: an escaping exception here makes Lambda re-run the initialisation on
        # every invocation and report an invocation error to the search route, so the function
        # would be permanently down rather than permanently degraded.
        _SESSION = None
        _LOAD_ERROR = f"{type(exc).__name__}: {exc}"
        logger.error("intent router could not initialise: %s", _LOAD_ERROR, exc_info=True)


def _degraded(reason: str, detail: str, *, model_id: str | None = None) -> dict[str, Any]:
    """The no-weights response.

    ``weights`` is an empty object rather than omitted, because the caller's resolver branches
    on falsiness and an absent key would make a malformed response and a refusal take the same
    path for different reasons.
    """
    return {
        "weights": {},
        "reasoning": None,
        "degraded": True,
        "reason": reason,
        "detail": detail,
        "modelId": model_id,
    }


def handler(event: Any, context: Any = None) -> dict[str, Any]:
    """Route one query. Returns modality weights, or a reason it did not. Never raises.

    The outermost guard. :func:`_route` already catches everything it can name; this exists
    for what it cannot — a fault in those guard clauses themselves, or in the logging. It is
    the difference between a degraded search and a failed one, and it is cheap.

    Args:
        event: ``{"query": str, "promptVersion": str}``. ``promptVersion`` is optional and
            defaults to the trained ``v1``.
        context: The Lambda context. Unused for sizing — threads were fixed at cold start from
            the same allocation — and accepted so the signature is the one Lambda invokes.

    Returns:
        On success ``{"weights": {"visual": .., "audio": .., "transcription": ..,
        "metadata": ..}, "degraded": False, ...}``. On any failure the same shape with an
        empty ``weights`` and a ``reason``.
    """
    try:
        return _route(event, context)
    except BaseException as exc:  # noqa: BLE001 — deliberately wider than Exception
        # `BaseException`, not `Exception`, and this is the one place in the repo where that is
        # the right call. The contract is that this function cannot propagate, and `Exception`
        # does not deliver it: `KeyboardInterrupt`, `SystemExit` and `GeneratorExit` all escape
        # it, and any of them reaching Lambda's runtime is reported to the caller as an
        # invocation error — a 500 on a search that had every document it needed.
        #
        # The usual objections do not apply here. There is no interactive interrupt in Lambda,
        # nothing in this path calls `sys.exit`, and the failure that genuinely cannot be
        # caught — a native `abort()` from a ggml assertion — kills the process and is not an
        # exception at all. So the set this widens over is: things that cannot happen, plus
        # things that must not propagate if they do.
        #
        # A caught `BaseException` is reported as `unexpectedFault` rather than as the branch's
        # own reason, which is deliberately more alarming: it means something outside every
        # failure mode this handler enumerates.
        logger.error("intent router faulted outside the guarded path: %s", exc, exc_info=True)
        return _degraded(REASON_FAULT, f"{type(exc).__name__}: {exc}")


def _route(event: Any, _context: Any = None) -> dict[str, Any]:
    """The guarded routing path. Every failure it can name becomes a degraded response.

    ``_context`` is accepted and unused: threads were sized at cold start from the same
    allocation the context would report, so there is nothing left for it to decide. Kept in
    the signature so :func:`handler` can forward what Lambda gave it without deciding which
    arguments matter.
    """
    started = time.monotonic()

    if _SESSION is None:
        # Logged at WARNING per invocation rather than ERROR: the ERROR with the traceback was
        # already emitted once at cold start, and repeating it per request would bury it under
        # its own noise.
        logger.warning("intent router invoked with no loaded model: %s", _LOAD_ERROR)
        return _degraded(REASON_NOT_LOADED, _LOAD_ERROR or "model not loaded")

    try:
        query, prompt_version = routing.parse_request(event)
    except RoutingRefused as exc:
        logger.info("intent router declined: %s", exc)
        return _degraded(REASON_REFUSED, str(exc), model_id=_SESSION.model_id)

    try:
        raw = _SESSION.answer(routing.build_user_turn(query, prompt_version))
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        logger.error("intent router generation failed: %s", exc, exc_info=True)
        return _degraded(
            REASON_GENERATION_FAILED,
            f"{type(exc).__name__}: {exc}",
            model_id=_SESSION.model_id,
        )

    try:
        weights = routing.parse_modality_weights(raw)
    except RoutingRefused as exc:
        # ERROR, unlike the refusal above: the grammar was supposed to make this unreachable,
        # so reaching it means the constraint is not being applied — a misconfiguration that
        # silently degrades every request, not a per-request quirk.
        logger.error("intent router answer failed validation: %s", exc)
        return _degraded(REASON_UNPARSEABLE, str(exc), model_id=_SESSION.model_id)

    latency_ms = int((time.monotonic() - started) * 1000)
    logger.info("routed in %dms: %s", latency_ms, json.dumps(weights, sort_keys=True))
    return {
        "weights": weights,
        # Transparency, not a signal. Carried so the search plan can show WHY a page was
        # ordered the way it was; nothing downstream branches on it.
        "reasoning": routing.reasoning_from(raw),
        "degraded": False,
        "reason": None,
        "detail": None,
        "modelId": _SESSION.model_id,
        "promptVersion": prompt_version,
        "latencyMs": latency_ms,
    }


_initialise()
