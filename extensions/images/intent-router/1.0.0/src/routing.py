"""Prompt, grammar and modality parsing for the intent router — pure, no llama.cpp.

The router answers one question: for this query, how much does each **modality** matter?
Everything in this module is the part of that which can be decided without a model, and it is
separated out precisely so it can be tested without one.

THE VOCABULARY IS FIXED, AND THAT IS THE DESIGN
-----------------------------------------------
Four modalities, always: ``visual``, ``audio``, ``transcription``, ``metadata``. They are a
property of the model's TRAINING DATA, not a configuration — the adapter was distilled to
emit exactly these keys, so a deployment cannot add a fifth by editing config. Adding one is
a retraining exercise.

This is why the router knows nothing about search profiles or channel ids. An earlier
iteration asked the model to weight a profile's own channels, passing their operator-authored
descriptions in the prompt. Measured, that scored at CHANCE — and it could not have worked:
you cannot fine-tune against channel ids that vary per tenant, so the model had to reason
about arbitrary prose it was never trained on. Profile-awareness belongs in the MAPPING from
a modality to a profile's channels (``search.domain.modality_mapping``), which is where it
can vary per tenant without touching the model.

The consequences are all improvements. The grammar is constant, so it is compiled once at
init instead of per request. The prompt is fully static, so llama.cpp's prefix reuse applies
to every request rather than per profile. And the model's output cannot name a channel that
does not exist, because it never sees one.

THE PROMPT IS NOT EDITABLE COPY
-------------------------------
``prompt.md`` is the prompt the adapter was **distilled against**. Rewording it moves the
model off its training distribution, and the failure is silent: it still answers, in the
right shape, worse. A test asserts the file still matches the trained text.

WHY THE OUTPUT IS GRAMMAR-CONSTRAINED
-------------------------------------
Without a grammar this module would be a JSON parser with a pile of fallbacks. llama.cpp can
constrain decoding to a GBNF grammar, so :data:`GRAMMAR` admits exactly one object with
exactly the four keys and a numeric value for each. Malformed output stops being a case to
handle and becomes a case that cannot be produced.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

__all__ = [
    "GRAMMAR",
    "MAX_QUERY_CHARS",
    "MODALITIES",
    "REASONING_KEY",
    "RoutingRefused",
    "build_user_turn",
    "load_prompt_text",
    "parse_modality_weights",
    "parse_request",
]

#: The modalities the model emits. FIXED — see the module docstring.
#:
#: Order is the canonical one: it is the order the grammar requires, and keeping the
#: reported map in it makes two requests comparable at a glance.
MODALITIES: Final[tuple[str, ...]] = ("visual", "audio", "transcription", "metadata")

#: The model also emits a short free-text explanation. It is transparency, NOT a signal:
#: nothing downstream branches on it, and treating it as one would let a phrase the model
#: happened to produce change a ranking.
REASONING_KEY: Final = "reasoning"

#: Ceiling on query length fed to the model. A pasted document is not a query, and the prompt
#: shares a fixed context window with the answer.
MAX_QUERY_CHARS: Final = 512

#: The prompt version the model was trained with, echoed into the user turn.
#:
#: Part of the trained format rather than decoration — the distillation data carried this
#: marker, so dropping it changes the input shape the adapter learned.
DEFAULT_PROMPT_VERSION: Final = "v1"

#: The prompt file baked beside this module.
PROMPT_PATH: Final = Path(__file__).resolve().parent / "prompt.md"

#: GBNF admitting exactly one weight object.
#:
#: Constant, because the key set is. Compiled once at init rather than per request — which is
#: only possible because the model's vocabulary does not depend on the profile.
#:
#: ``reasoning`` is admitted but not required: the trained model emits it, and forcing it
#: would make a shorter valid answer impossible while forbidding it would fight the training.
#: The number rule accepts a leading zero and an optional fraction, which is the shape the
#: model actually produces (``0.6``, ``0``, ``1``); admitting exponent notation would widen
#: the grammar for output a weight never takes.
GRAMMAR: Final = "\n".join(
    [
        'root ::= "{" ws '
        + ' ws "," ws '.join(f'"\\"{modality}\\"" ws ":" ws number' for modality in MODALITIES)
        + f' ws ("," ws "\\"{REASONING_KEY}\\"" ws ":" ws string ws)? "}}"',
        'number ::= ("0" | "1") ("." [0-9]+)?',
        r'string ::= "\"" ( [^"\\] | "\\" . )* "\""',
        'ws ::= " "?',
    ]
)


class RoutingRefused(Exception):
    """The router will not answer this request.

    Not an error condition: a refusal returns no weights, and the caller's resolver treats an
    empty weight map as "nothing to apply" and fuses with the profile's static weights — a
    correct hybrid search. Raised rather than returned so a refusal cannot be mistaken for an
    answer by a caller that forgot to check.
    """


def load_prompt_text() -> str:
    """The distillation prompt, from the file baked beside this module."""
    return PROMPT_PATH.read_text(encoding="utf-8").strip()


def parse_request(event: Any) -> tuple[str, str]:
    """Read the query and prompt version out of an invocation payload.

    Returns:
        The query text (trimmed and truncated) and the prompt version.

    Raises:
        RoutingRefused: If the payload is not a shape the router can act on.
    """
    if not isinstance(event, dict):
        raise RoutingRefused(f"payload must be an object, got {type(event).__name__}")

    query = event.get("query")
    if not isinstance(query, str) or not query.strip():
        raise RoutingRefused("payload has no non-empty 'query'")

    version = event.get("promptVersion") or DEFAULT_PROMPT_VERSION
    if not isinstance(version, str) or not version.strip():
        raise RoutingRefused(f"'promptVersion' must be a non-empty string, got {version!r}")

    return query.strip()[:MAX_QUERY_CHARS], version.strip()


def build_user_turn(query: str, prompt_version: str = DEFAULT_PROMPT_VERSION) -> str:
    """Render the per-request turn.

    The shape is the TRAINED one, verbatim: ``[prompt_version=v1] Query: {query}``. It looks
    like an odd way to pass a version and it is not a design choice available to change — the
    distillation data carried this exact marker, and a fine-tune performs on the format it was
    trained on.
    """
    return f"[prompt_version={prompt_version}] Query: {query}"


def parse_modality_weights(text: str) -> dict[str, float]:
    """Read the model's weights back, verifying the key set independently.

    The grammar is supposed to make every check here unreachable, and they are performed
    anyway. A grammar is compiled from a string this module built, applied by a library this
    module does not control, in a process where a misconfiguration silently disables it —
    ``llama_cpp`` accepts ``grammar=None`` and generates freely. So the guarantee is
    re-established on the way out, where it costs a dict comparison.

    Returns:
        Every modality, in canonical order, as a non-negative float. NOT normalized: the
        caller rescales, because it is the side that knows which channels the weights will be
        mapped onto.

    Raises:
        RoutingRefused: If the answer is not parseable, omits a modality, or carries a value
            that is not a usable weight.
    """
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RoutingRefused(f"model output is not JSON: {exc}; output was {text[:200]!r}") from exc

    if not isinstance(parsed, dict):
        raise RoutingRefused(f"model output is {type(parsed).__name__}, expected an object")

    missing = [modality for modality in MODALITIES if modality not in parsed]
    if missing:
        raise RoutingRefused(
            f"model answer omits {missing}; asked for all of {list(MODALITIES)}. A partial "
            "answer would leave some modalities unweighted while reporting a route, which is "
            "a third ordering neither the router nor the profile asked for."
        )

    weights: dict[str, float] = {}
    for modality in MODALITIES:
        value = _finite_non_negative(parsed[modality])
        if value is None:
            raise RoutingRefused(
                f"modality {modality!r} has weight {parsed[modality]!r}, which is not a "
                "finite non-negative number. A negative weight would invert that modality's "
                "contribution to the ranking."
            )
        weights[modality] = value

    if sum(weights.values()) <= 0:
        # The model was asked for weights summing to 1.0. All-zero is not a routing decision,
        # it is an abstention — and honouring it literally would suppress every channel.
        raise RoutingRefused(
            f"every modality weight is zero ({weights}); that suppresses the whole search "
            "rather than ranking it"
        )

    return weights


def reasoning_from(text: str) -> str | None:
    """The model's free-text explanation, if it emitted one.

    Best effort and never fatal: this is transparency carried into the search plan, so a
    missing or malformed ``reasoning`` must not cost a usable weight set. Parsed separately
    from the weights for exactly that reason.
    """
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    value = parsed.get(REASONING_KEY)
    return value.strip()[:500] if isinstance(value, str) and value.strip() else None


def _finite_non_negative(value: Any) -> float | None:
    """``value`` as a usable weight, or ``None``.

    ``bool`` is rejected explicitly: it is an ``int`` in Python, so a stray ``True`` would
    otherwise read as the weight 1.0 — a plausible value that silently means something the
    model never said.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        return None
    return number
