"""Read one WINDOW of shots with a vision model, through the governed prompt path.

`shot-window-plan` did the arithmetic: it packed the shot lane into windows, assigned each
frame its `f0..fN` slot key, resolved its S3 URI and wrote the label that introduces it.
This node does only the two things that cannot be done offline — presign the frames and
invoke the model — and then checks that the answer accounts for exactly the shots that were
asked about.

**Why a window and not a frame.** `analyze-image` sends one image per call, which is right
for reading a name card and structurally unable to decide a scene boundary: whether a shot
opens a scene is a comparison against what preceded it. Every window after the first
therefore carries a CONTEXT shot, and the model needs to see all of them in one call.

**How N images reach the model.** Through the compiled prompt, never through
`input.messages` — the Models Service ignores those outright when a prompt is supplied, so
a media block passed that way is dropped silently and the model answers about pictures it
never saw. `shot-window-enrichment-prompt` declares 40 alternating label/image_ref segment
pairs, each conditional on its own frame key; this node fills the `frames` and `labels`
OBJECT slots and the prompt renders exactly as many pairs as were supplied. The renderer
coalesces consecutive same-role segments, so the result is one user message whose parts
alternate label, frame, label, frame.

**The transcript is a slot, not a second assembly (1.3.0).** `shot-window-plan` 2.1.0
slices the cues to the window's span and renders them in the same time format as the frame
labels, and this node only places that string under the prompt's `transcript` slot. The
rendering is not repeated here on purpose: the model aligns a cue to a shot by comparing
the two texts, so a second formatter would be a second place the times could be restated
and drift. Empty is ordinary — a silent span, or no transcript wired — and the prompt's
transcript segment is conditional, so an empty slot renders nothing and the judgement is
the pictures-only one. A node version is needed because the node computes every slot and
an author only names it; a prompt slot nothing computes is refused PIPE_020 at
`create_pipeline`.

The slots are objects rather than arrays because the template compiler's path walk handles
dicts only: `{{frames.0}}` against a list renders as an empty string, which in a media
segment means the frame vanishes and the boundary is judged on evidence nobody knows is
missing.

**A short window is fine; a truncated one is not.** Fewer frames than the ceiling simply
leaves segment pairs unrendered. MORE frames than the prompt declares is refused here,
loudly, because the alternative is dropping the tail — and a dropped frame produces a
plausible wrong answer rather than an error. `shot-window-plan` already refuses an
`imageBudget` above the ceiling; this is the second half of the same guard, at the only
place that can see what was actually handed over.

**Gaps are carried, never fabricated.** A shot the model failed to report comes back in
`missing_shot_ids` for the assembler to record as a coverage gap. An id that was never asked
about is dropped into `unexpected_shot_ids`: it cannot be placed on any scene, and silently
keeping it would attribute a description to a shot that did not get one.

**The call is QUEUED and POLLED, never inline (1.2.0).** API Gateway terminates a
connection at 29 seconds and that is a hard service limit, so the Models Service's
synchronous route cannot carry a multi-image window at all: measured on a 12-minute
episode, a 22-image window took p50 29.1s and 12 of 23 calls died as `504`, while the
service itself reported every one of them as `success` — the model answered, was billed,
and replied into a socket that no longer existed. Halving the window to 12 images only
moved the odds (p50 15.0s, p90 26.3s, 1 of 27 still over the ceiling).

So this node asks for `async_=True` and polls `get_job` to completion inside its own
invocation. The pipeline still sees one synchronous step that returns
`shot_documents` — which is what keeps `assemble-scenes` and the Map unchanged — but the
29-second ceiling no longer applies, because each poll is a fast call and the bound is the
Lambda's own 300s.

Why not a task token. `map_config` permits a `task_token` Map processor and charges it the
blocking history cost, but `sfn_generator._build_map_items_states` injects `taskToken.$`
for `human_approval` processors ONLY: a `task_token` processor compiles to a plain
`lambda:invoke`, `ctx.task_token` arrives empty and `submit_async_job` raises
`MissingTaskTokenError`. And even with that fixed, `async_job_router._build_success_output`
OVERWRITES the node's `output.json` with a fixed job-handle envelope, so
`data.shot_documents` would not survive the resume — the `external_result` passthrough is
gated to `media-lake.nodes` with `validate_output` and does not apply to
`media-lake.models`. Both are platform changes; polling needs neither.

The `async` config field still exists and still emits a job handle for a downstream
`wait-for-async-job`. It is for use OUTSIDE a Map, where that node can follow this one; a
Map chunk admits exactly one processor, which is why it is not the default here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from typing import Any

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    if _LAYER.is_dir():
        sys.path.insert(0, str(_LAYER))
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodeTransientError,
        node_handler,
    )

sys.path.insert(0, os.path.dirname(__file__))

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: Journal event name.
JOURNAL_WINDOW_READ = "SHOT_WINDOW_READ"

#: Frame slots `shot-window-enrichment-prompt` 1.0.0 declares. Must not be raised without
#: republishing the prompt with more segment pairs — the node cannot see how many the
#: compiled prompt has, so this is the one number that has to be stated in both places.
PROMPT_FRAME_CEILING = 40

#: Default alias when the config names none. `latest` follows the prompt's newest published
#: version; `production` is the conventional pinned alias.
_DEFAULT_ALIAS = "latest"

#: The identity mapping: every slot `shot-window-enrichment-prompt` declares, named after
#: the value this node computes for it. Keys are PROMPT slot names — which is what
#: `create_pipeline` validates a node supplies — and values are this node's own roles.
DEFAULT_SLOT_MAP: dict[str, str] = {
    "frames": "frames",
    "labels": "labels",
    "window_index": "window_index",
    "required_shot_ids": "required_shot_ids",
    "context_shot_id": "context_shot_id",
    "transcript": "transcript",
}

#: Presign lifetime. The Models Service fetches each frame right after compiling, so this
#: only has to outlive one invocation — generous enough for a queued async job to be
#: dequeued, short enough that a leaked URL is not a lasting credential.
_PRESIGN_EXPIRES_IN = 1800

#: Default max output tokens. A window answers one document per shot, and at 16 shots that
#: measured ~1.7k output tokens — the provider's own default truncates it mid-object.
_DEFAULT_MAX_TOKENS = 8000

#: Poll cadence and wall-clock bound for the queued job.
#:
#: The node's Lambda is 300s (profile VCPU_1, 1769 MB) and the middleware installs a
#: SIGALRM guard ~30s before that deadline, so the wait is bounded below BOTH: a job that
#: overruns surfaces as this node's own clean timeout rather than the generic guard error.
#: 240s is ~4x the slowest window measured end to end (60.4s), which leaves room for queue
#: time without letting a stuck job hold an iteration for the whole invocation.
_POLL_INTERVAL_SECONDS = 3.0
_MAX_WAIT_SECONDS = 240.0

#: Terminal job states, as the Models Service reports them.
_TERMINAL_OK = frozenset({"completed", "succeeded"})
_TERMINAL_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})

#: How much of an unusable answer to put in the log.
#:
#: 1.1.0 logged NONE of it, which is why two windows of a 26-window run were
#: undiagnosable: `the answer carries no 'shots' array` says the shape was wrong and
#: nothing about what arrived, and the Models Service's invocation record stores usage and
#: latency but not the response body. Bounded because an answer is a few KB and a log line
#: is not an artifact store.
_ANSWER_LOG_CHARS = 2000
#: The ``diagnostics.finishReason`` that means the answer hit the output cap (1.0.2).
#:
#: An answer that stopped at the cap is INCOMPLETE, not mis-shaped, and the two need
#: opposite handling: a mis-shaped answer may come back right on a fresh sampling, while a
#: truncated one cannot change at all, because ``ModelsClient`` keys the job on
#: ``(execution_id, node_id, chunk_index, call_index)`` and hands every retry the same
#: cached answer. 1.0.1 measured that directly — 199 attempts, one job id per window,
#: byte-identical answer length on all six attempts of each.
#:
#: So truncation is classified PERMANENT. It costs nothing to retry (the replays are not
#: billed) but it cannot succeed either, and the wall clock is real: the two windows lost
#: on the 17:23 run spent roughly six minutes failing six times each on one cached answer.
_FINISH_REASON_TRUNCATED = "length"

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

#: The provider's tool-use scaffolding, when it leaks into the text channel (1.3.1).
#: Matches an opening ``<parameter name="shots">`` and its closing tag; both are stripped
#: before the JSON inside is decoded. Not anchored to ``shots`` by name — the attribute is
#: the provider's rendering of the output schema and is not something this node controls.
_PARAMETER_TAG = re.compile(r"</?parameter\b[^>]*>", re.IGNORECASE)

#: Module-level client cache — reused across warm invocations, monkeypatched in tests.
_s3_client: Any = None


class AnalyzeShotWindowError(ValueError):
    """The window or the prompt reference is unusable — deterministic, never retried.

    ``ValueError`` on purpose: ``medialake_node_core.errors._TYPE_ALIASES`` maps it to
    ``NodePermanentError``, and ``retry_taxonomy`` emits the non-retryable classes first as
    ``MaxAttempts: 0``. A frameless window or an unfetchable URI answers the same way on
    every attempt, so retrying would only spend the window's money again.

    1.0.2 adds one answer-side case to this class: an answer the provider stopped at the
    output cap (``diagnostics.finishReason == "length"``). It is the one unusable answer
    that is provably invariant under retry — see :class:`ShotWindowAnswerError` — so it
    belongs with the deterministic failures rather than among the fresh-roll ones.
    """


class ShotWindowAnswerError(NodeTransientError):
    """The model's answer is unusable — RETRYABLE, because asking again may not be.

    Split out of ``AnalyzeShotWindowError`` in 1.2.0. The distinction is not cosmetic: it
    is what the two lost windows of the first complete run needed. Both died on
    ``the answer carries no 'shots' array``, which was raised as a ``ValueError`` and so
    classified ``NodePermanentError`` — never retried, the Map tolerated the two losses at
    7.7%, and then ``assemble-scenes`` correctly refused to close a scene lane over shots
    it could not account for. One nondeterministic answer therefore cost the whole run.

    A malformed answer is a property of one sampling, not of the request: the same window
    re-asked is a fresh roll. ``NodeTransientError`` is retried 5 times by the platform
    taxonomy, at roughly $0.09 per window attempt on the measured figures.

    1.0.2 NARROWS THIS. The premise above holds for a MIS-SHAPED answer and not for a
    TRUNCATED one, and 1.0.1's own notes had already recorded why: ``ModelsClient``
    derives its idempotency key from ``(execution_id, node_id, chunk_index, call_index)``
    so a Step Functions retry is handed back the job already in flight. Every attempt
    therefore replays ONE answer — measured as 199 attempts billed as 36 calls, with
    byte-identical answer length across all six attempts of a window. A re-ask is not a
    fresh roll, so a deterministic defect can never be retried away.

    An answer that stopped at the output cap is exactly that deterministic defect, so it
    is raised as :class:`AnalyzeShotWindowError` instead. Everything else — a junk
    envelope, a non-JSON body, an empty answer, a ``shots`` string that is not a wrapped
    answer at all — stays here: those are not provably deterministic, and 1.0.1 was
    written precisely because classifying a recoverable shape as permanent cost a run.
    """


def _get_s3_client() -> Any:
    """A SigV4 S3 client, for presigning only (see the presign-url node)."""
    global _s3_client
    if _s3_client is None:
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _s3_client


def _presign(uri: str) -> str:
    """Presign an ``s3://bucket/key`` URI into a fetchable https URL.

    A provider cannot retrieve `s3://`: the Models Service replaces an unfetchable media
    reference with a TEXT part naming the problem, so the call still costs money and the
    model answers about a frame it never saw. Refusing here is cheaper.
    """
    if not isinstance(uri, str):
        raise AnalyzeShotWindowError(f"frame uri must be a string, got {uri!r}")
    if uri.startswith(("https://", "http://")):
        return uri
    if not uri.startswith("s3://"):
        raise AnalyzeShotWindowError(
            f"frame uri must be s3:// or https://, got {uri!r} — a provider cannot fetch "
            "anything else, and the Models Service would send a text apology in its place"
        )
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise AnalyzeShotWindowError(f"frame uri addresses no object: {uri!r}")
    return _get_s3_client().generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=_PRESIGN_EXPIRES_IN,
    )


def _walk(source: Any, path: str) -> Any:
    """Dot-path walk that also indexes lists, so `items.0.window` resolves."""
    if not path:
        return source
    cursor = source
    for part in path.split("."):
        if isinstance(cursor, dict):
            cursor = cursor.get(part)
        elif isinstance(cursor, list) and part.isdigit():
            index = int(part)
            cursor = cursor[index] if index < len(cursor) else None
        else:
            return None
    return cursor


def _resolve_window(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """The one window this invocation reads.

    Defaults to `items.0` — the shape a `map-items` chunk of size 1 hands over, which is
    how the whole lane gets read one window per invocation.
    """
    path = str(config.get("windowPath") or "items.0")
    window = _walk(data, path)
    if not isinstance(window, dict):
        raise AnalyzeShotWindowError(
            f"no window object at {path!r} on the input. Under map-items with "
            "chunk_size 1 the window arrives at 'items.0'; set windowPath otherwise."
        )
    if not isinstance(window.get("frames"), list) or not window["frames"]:
        raise AnalyzeShotWindowError(
            f"the window at {path!r} carries no frames — shot-window-plan emits them "
            "with their slot keys, labels and s3 uris already resolved"
        )
    if not isinstance(window.get("shot_ids"), list) or not window["shot_ids"]:
        raise AnalyzeShotWindowError(f"the window at {path!r} names no required shot_ids")
    return window


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    """Resolve `{{path}}` references in a config string against the upstream payload."""
    if not isinstance(value, str):
        return value
    match = _VARIABLE_PATTERN.fullmatch(value.strip())
    if match:
        return _walk(data, match.group(1))
    return _VARIABLE_PATTERN.sub(lambda m: str(_walk(data, m.group(1)) or ""), value)


def _resolve_max_tokens(config: dict[str, Any]) -> int | None:
    """Configured max output tokens, else the default. 0 means "let the provider decide"."""
    raw = config.get("maxTokens")
    if raw is None or raw == "":
        return _DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TOKENS
    return value if value > 0 else None


def _parse_documents(text: str) -> list[dict[str, Any]]:
    """The `shots` array out of the model's answer.

    The output contract asks for `native_structured_output`, so a conforming answer is a
    bare JSON object. A fence is tolerated because `degrade_to_prompt_instruction` is the
    declared fallback and an instructed model commonly wraps its JSON.

    1.0.1 adds the DOUBLE-ENCODED shape, measured on Claude Sonnet 5: the answer has the
    right key and the value is the whole object again, as a STRING::

        {"shots": "{\\"shots\\":[{\\"shot_id\\":155,\\"starts_new_scene\\":false, …}]}"}

    It reads as a contradiction in the log — `no 'shots' array (top-level keys:
    ['shots'])` — because the key IS there and only its type is wrong. `_unwrap_envelope`
    cannot reach it either: that one fires only when the answer has no `shots` of its own.
    """
    stripped = (text or "").strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    if not stripped:
        raise ShotWindowAnswerError("the model returned an empty answer")
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ShotWindowAnswerError(
            f"the model's answer is not JSON ({exc}); first 200 chars: {stripped[:200]!r}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ShotWindowAnswerError(f"expected a JSON object, got {type(parsed).__name__}")
    parsed = _unwrap_envelope(parsed)
    documents = parsed.get("shots")
    if isinstance(documents, str):
        documents = _decode_double_encoded_shots(documents)
    if not isinstance(documents, list):
        raise ShotWindowAnswerError(
            f"the answer carries no 'shots' array (top-level keys: {sorted(parsed)[:8]})"
        )
    return [doc for doc in documents if isinstance(doc, dict)]


def _decode_double_encoded_shots(value: str) -> list[dict[str, Any]] | None:
    """The documents out of a `shots` value that is a STRING, or ``None`` if unreadable.

    Measured on Claude Sonnet 5, a whole 36-window run: EVERY answer came back as
    ``{"shots": "<the same object, serialised>"}`` — 199 attempts over 34 windows, 199 of
    this one shape and none of any other. The content was entirely correct each time:
    real shot ids, boundary flags, settings, `named_entities`. The run was lost to one
    level of packaging, and it cost a full window fan-out to find out.

    Reuses ``_parse_wrapped_string`` rather than calling ``json.loads``, because the three
    tolerances that path already has are the ones a string value needs: it strips the
    provider's ``<parameter …>`` scaffolding, it decodes with ``raw_decode`` so trailing
    text cannot matter, and it accepts a bare ARRAY as the list itself. The only thing
    added here is where it is applied — ``_unwrap_envelope`` deliberately refuses an
    answer that has its own ``shots`` key, which is exactly this answer.

    ``None`` rather than a raise, so the caller still fails with the keys named when the
    string is not a wrapped answer at all. That also keeps a TRUNCATED answer failing:
    ``raw_decode`` cannot close an unterminated array, and inventing a partial shot list
    would hand ``assemble-scenes`` a window it cannot account for. Not observed —
    output ran 2,434 tokens on average against the 8,000 cap — but it is the shape that
    would come next if the window grew.
    """
    rescued = _parse_wrapped_string(value)
    if rescued is None:
        return None
    # Logged for the same reason the envelope unwrap is: a provider that double-encodes
    # is a fact about a run worth seeing, and silence here would hide the next model
    # that starts doing it.
    logger.warning(
        "analyze-shot-window: decoded a double-encoded 'shots' value",
        extra={"encoded_chars": len(value), "documents": len(rescued["shots"])},
    )
    return rescued["shots"]


def _unwrap_envelope(parsed: dict[str, Any]) -> dict[str, Any]:
    """Unwrap a single-key wrapper the structured-output path sometimes invents.

    Measured on a 12-window run: ten windows answered with ``{"shots": [...]}`` and two
    wrapped the identical, correct payload one level down under a junk key::

        {"$":               {"shots": [{"shot_id": 64,  …}]}}
        {"$PARAMETER_NAME": {"shots": [{"shot_id": 128, …}]}}

    ``$PARAMETER_NAME`` is the giveaway: it is the placeholder name from the output
    schema, not anything the prompt asks for. The model was handed a JSON schema and
    emitted the wrapper instead of unwrapping it — a known structured-output artifact, and
    nondeterministic, since the same prompt and the same window shape produced both forms
    in one run.

    Refusing those answers threw away work that was entirely correct: real shot documents,
    real descriptions, real boundary flags. And with the Map tolerating 10%, two wrapped
    answers out of twelve is 16.7% and loses the whole run.

    **1.3.1 adds a THIRD variant, and it is the one that cost a whole run.** The value
    under the wrapper key is not always an object — it can be a STRING carrying the
    provider's own tool-use scaffolding, with the documents inside it as text::

        {"$parameter": "<parameter name=\\"shots\\">[\\n  {\\"shot_id\\": 0, …}]"}

    Measured on a 35-window run: 5 windows answered in that shape, 14.3% against a 10%
    tolerance, and the execution failed having paid for all 35. The 1.2.0 unwrap could not
    help — it requires ``isinstance(only_value, dict)``, and this value is ``str`` — so
    every one of those answers was discarded with its content intact.

    So a string value is now parsed rather than rejected: any leading
    ``<parameter …>`` / trailing ``</parameter>`` tag is stripped, and the first JSON value
    in what remains is decoded with ``raw_decode`` so trailing scaffolding cannot matter. A
    bare ARRAY is accepted as the ``shots`` list itself, which is the shape actually
    observed — the XML attribute already said ``name="shots"``, so the model emitted the
    value without the key.

    Deliberately narrow, still. It fires only when the answer has EXACTLY ONE top-level key
    and no ``shots`` of its own, so an answer that is merely wrong still fails with its keys
    named. The wrapper key is never matched by name: three spellings have now been observed
    (``$``, ``$PARAMETER_NAME``, ``$parameter``) and the next provider will differ again.
    """
    if "shots" in parsed or len(parsed) != 1:
        return parsed
    (wrapper_key,) = parsed.keys()
    (only_value,) = parsed.values()

    unwrapped: dict[str, Any] | None = None
    if isinstance(only_value, dict) and isinstance(only_value.get("shots"), list):
        unwrapped = only_value
    elif isinstance(only_value, str):
        unwrapped = _parse_wrapped_string(only_value)

    if unwrapped is None:
        return parsed

    # Logged, not silent: an answer that needed unwrapping is a fact about the provider
    # worth seeing in a run, and the next spelling of the wrapper key is how anyone will
    # know this is still happening.
    logger.warning(
        "analyze-shot-window: unwrapped a single-key answer envelope",
        extra={"wrapper_key": wrapper_key[:60], "value_type": type(only_value).__name__},
    )
    return unwrapped


def _parse_wrapped_string(text: str) -> dict[str, Any] | None:
    """``{"shots": [...]}`` out of a wrapper STRING, or ``None`` if there is none.

    The observed payload is the provider's tool-use scaffolding leaking into the text
    channel: ``<parameter name="shots">`` followed by the documents as a JSON array. The
    closing tag may or may not be present, and there may be trailing text after the array,
    so the array is decoded with ``raw_decode`` instead of ``loads`` — a strict parse of
    the whole string fails on exactly the answers this exists to rescue.

    Returns ``None`` rather than raising: the caller then fails with the original keys
    named, which is the right outcome for a string that is not a wrapped answer at all.
    """
    body = _PARAMETER_TAG.sub("", text.strip()).strip()
    start = min(
        (i for i in (body.find("["), body.find("{")) if i != -1),
        default=-1,
    )
    if start == -1:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(body[start:])
    except ValueError:
        return None
    # A bare array IS the shots list: the stripped tag already named it `shots`.
    if isinstance(value, list):
        return {"shots": value}
    if isinstance(value, dict) and isinstance(value.get("shots"), list):
        return value
    return None


def _answer_text(result: dict[str, Any]) -> str:
    """The assistant's text out of an invoke response or a finished job's result body."""
    output = result.get("output") or {}
    messages = output.get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    return content if isinstance(content, str) else str(content)


def _finish_reason(result: dict[str, Any]) -> str:
    """The provider's finish reason, lowercased, or ``""`` when the body omits it.

    ``InvokeResponse.diagnostics.finishReason`` (``backend/src/models/domain/models.ts``),
    which the Models Service fills from the SDK result for both the inline and the job
    path. ``"length"`` is the one value that means the answer STOPPED AT THE CAP rather
    than when the model was done — ``pegasus-adapter`` spells the same contract out:
    "``stop`` or ``length``; ``length`` means the answer was truncated".

    ``""`` on anything missing, so an older or hand-built body keeps the 1.0.1
    classification instead of being newly declared permanent on absent evidence.
    """
    diagnostics = result.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return ""
    reason = diagnostics.get("finishReason")
    return reason.strip().lower() if isinstance(reason, str) else ""


def _job_result_body(job: dict[str, Any]) -> dict[str, Any]:
    """The response body of a finished job.

    ``ModelsClient.get_job`` already inlines a result the service spilled to S3 (payloads
    over ~400 KB come back as ``resultRef`` with no ``result`` — the voice-embed
    incident), so the only thing left to do here is insist that one of the two was
    present. Transient rather than permanent: an expired presigned reference is a timing
    failure, and the job itself can be read again.
    """
    result = job.get("result")
    if isinstance(result, dict) and result:
        return result
    raise ShotWindowAnswerError(
        f"the finished job carried neither 'result' nor a resolvable 'resultRef' "
        f"(job keys: {sorted(job)[:8]})"
    )


def _poll_job(
    ctx: NodeContext,
    job_id: str,
    *,
    interval_seconds: float,
    max_wait_seconds: float,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll a queued model job to a terminal state and return its result body.

    Follows `image-generation` 1.2.0, which is the shipped precedent for a node that
    submits and polls within its own invocation rather than parking on a token.

    Raises:
        ShotWindowAnswerError: The job finished in a failed state, or did not finish
            inside the budget. Both are retryable: a failed provider call and a slow
            queue are properties of the attempt, not of the window.
    """
    log = ctx.logger or logger
    deadline = monotonic_fn() + max_wait_seconds
    polls = 0
    last_status = "queued"
    while True:
        job = ctx.models.get_job(job_id)
        polls += 1
        last_status = str(job.get("status") or last_status).strip().lower()
        if last_status in _TERMINAL_OK:
            log.info(
                "analyze-shot-window: job finished",
                extra={"job_id": job_id, "polls": polls, "status": last_status},
            )
            return _job_result_body(job)
        if last_status in _TERMINAL_FAILED:
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            raise ShotWindowAnswerError(
                f"model job {job_id} finished as {last_status!r} "
                f"({error.get('code') or 'no code'}: {error.get('message') or 'no message'})"
            )
        if monotonic_fn() >= deadline:
            raise ShotWindowAnswerError(
                f"model job {job_id} did not finish within {max_wait_seconds:.0f}s "
                f"(last status {last_status!r} after {polls} polls). The node's own bound, "
                "below the Lambda deadline so the failure is this node's and not the "
                "middleware's timeout guard."
            )
        sleep_fn(interval_seconds)


def _resolve_wait_budget(config: dict[str, Any]) -> tuple[float, float]:
    """``(interval, max_wait)`` for the poll loop, from config or the defaults."""

    def _positive(key: str, default: float) -> float:
        raw = config.get(key)
        if raw is None or raw == "":
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    return (
        _positive("pollIntervalSeconds", _POLL_INTERVAL_SECONDS),
        _positive("maxWaitSeconds", _MAX_WAIT_SECONDS),
    )


def _map_slots(config: dict[str, Any], computed: dict[str, Any]) -> dict[str, Any]:
    """Place the computed values under the PROMPT's own slot names.

    ``slots`` maps *prompt slot name* -> *which value this node puts there*, and it exists
    for two reasons that happen to coincide.

    The first is the pipeline contract. ``create_pipeline`` validates that a node supplies
    every slot its prompt declares ``required`` with no default, and it reads the KEYS of
    this map (``pipelines.domain.prompt_bindings.collect_prompt_bindings``). A node that
    filled its slots silently was refused with PIPE_020 naming each one — there is no
    manifest vocabulary for "the node injects these"; the only one that exists,
    ``imageSlot``, names a single slot and cannot describe five.

    The second is that the prompt's slot NAMES stop being hardcoded here. A prompt variant
    calling the frame map ``images`` becomes a config change (``{"images": "frames"}``)
    rather than a node version.

    1.0.0 had neither, and so could not be used by a shipped pipeline at all.

    Raises:
        AnalyzeShotWindowError: If ``slots`` is not a mapping, names a value this node does
            not compute, or places neither frames nor labels.
    """
    mapping = config.get("slots")
    if not mapping:
        # The identity mapping — what `shot-window-enrichment-prompt` declares. Keeps a
        # hand-built pipeline working with no config while a shipped body stays explicit.
        mapping = dict(DEFAULT_SLOT_MAP)
    if not isinstance(mapping, dict):
        raise AnalyzeShotWindowError(
            f"slots must be a map of prompt slot name -> value name, got {type(mapping).__name__}"
        )
    values = {str(v) for v in mapping.values()}
    unknown = sorted(values - set(computed))
    if unknown:
        raise AnalyzeShotWindowError(
            f"slots maps value name(s) {unknown}, which this node does not compute. "
            f"Available: {sorted(computed)}."
        )
    # The two the prompt cannot render without. Refused rather than left out: a prompt
    # compiled with no `frames` renders every image segment empty and the model answers
    # from the label text alone — which succeeds, bills, and judges boundaries on nothing.
    missing = [role for role in ("frames", "labels") if role not in values]
    if missing:
        raise AnalyzeShotWindowError(
            f"slots places no {missing} value. The prompt's image segments read those, so "
            "without them the call still succeeds while the model sees no pictures."
        )
    return {str(key): computed[str(value)] for key, value in mapping.items()}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Presign the window's frames, read it with the model, and reconcile the answer.

    The model call is queued and polled to completion inside this invocation (1.2.0); the
    step is still synchronous from the pipeline's point of view and still returns
    ``shot_documents``.

    Raises:
        AnalyzeShotWindowError: Deterministic, never retried — the window is missing or
            frameless, it carries more frames than the prompt declares, a frame uri is
            unfetchable, the slot map is wrong, or no prompt is configured.
        ShotWindowAnswerError: Retryable — the job failed or overran the wait budget, the
            answer is not parseable, or not one required shot was reported.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    window = _resolve_window(config, data)
    entries = window["frames"]

    ceiling = PROMPT_FRAME_CEILING
    if len(entries) > ceiling:
        raise AnalyzeShotWindowError(
            f"window {window.get('index')} carries {len(entries)} frames but the prompt "
            f"declares {ceiling} slots. Refused rather than truncated: a dropped frame is "
            "a boundary judged on evidence nobody knows is missing. Lower the planner's "
            "imageBudget, or republish the prompt with more segment pairs."
        )

    prompt_config = config.get("prompt") or {}
    prompt_id = str(prompt_config.get("promptId") or "").strip()
    if not prompt_id:
        raise AnalyzeShotWindowError(
            "prompt.promptId is required — every message part, the instructions and the "
            "frames alike, comes from the compiled prompt"
        )
    alias = str(prompt_config.get("alias") or _DEFAULT_ALIAS)

    frames: dict[str, str] = {}
    labels: dict[str, str] = {}
    for entry in entries:
        slot = str(entry.get("slot") or "")
        if not slot:
            raise AnalyzeShotWindowError(
                "a frame carries no slot key; shot-window-plan assigns f0..fN in window "
                "order and the labels depend on that order"
            )
        frames[slot] = _presign(entry.get("s3_uri"))
        labels[slot] = str(entry.get("label") or "")

    asked = [int(s) for s in window["shot_ids"]]
    computed: dict[str, Any] = {
        "frames": frames,
        "labels": labels,
        "window_index": str(window.get("index", "")),
        "required_shot_ids": str(window.get("required_shot_ids") or ",".join(map(str, asked))),
        "context_shot_id": str(window.get("context_shot_id"))
        if window.get("context_shot_id") is not None
        else "none",
        # PASSED THROUGH, never assembled here (1.3.0). `shot-window-plan` 2.1.0 slices the
        # cues to this window's span and renders them in the same time format as the frame
        # labels; re-rendering them here would be a second place the times could be
        # restated and drift, and the model aligns a cue to a shot by comparing the two.
        #
        # Empty string when the planner found no speech over the span, or when no
        # transcript was wired at all — both are ordinary. The prompt's transcript segment
        # is conditional on the slot, so an empty value renders nothing and the judgement
        # is the pictures-only one. Defaulted here as well as in the planner so a window
        # from 2.0.0 still compiles: `{{transcript}}` with no value is an unresolved
        # reference, which renders the literal placeholder into the prompt.
        "transcript": str(window.get("transcript") or ""),
    }
    slots = _map_slots(config, computed)

    max_tokens = _resolve_max_tokens(config)
    invoke_input: dict[str, Any] = {}
    if max_tokens is not None:
        invoke_input["maxTokens"] = max_tokens

    log.info(
        "analyze-shot-window: invoking Models Service (vision, window)",
        extra={
            "window_index": window.get("index"),
            "frame_count": len(frames),
            "shot_count": len(asked),
            "prompt_id": prompt_id,
            "alias": alias,
            "max_tokens": max_tokens,
            # Whether this call actually carried any dialogue. A run where every window
            # reports zero is the signal that the transcript never reached the model —
            # which is indistinguishable from a silent programme in the answer alone.
            "transcript_cue_count": window.get("transcript_cue_count"),
            "transcript_chars": len(computed["transcript"]),
        },
    )

    # No ``messages``: `input.messages` is ignored outright when a prompt is compiled, so
    # media passed there would be dropped. ``maxTokens`` is a provider knob on ``input``
    # rather than message content, which is why it survives alongside a prompt.
    #
    # ``async_`` is ALWAYS true. The inline route cannot carry this call — see the module
    # docstring for the measurements — so the only question is who waits: this invocation
    # (the default) or a downstream `wait-for-async-job` when `async` is configured.
    hand_off = bool(config.get("async"))
    result = ctx.models.invoke(
        model=_interpolate(config.get("model"), data),
        input=invoke_input,
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": {"promptId": prompt_id, "alias": alias},
            "slots": slots,
        },
        async_=True,
    )

    job_id = str(result.get("jobId") or "").strip()

    if hand_off:
        if not job_id:
            # Asking for async from a model with no async path answers inline instead.
            # That is a success, but it is NOT a handle, and passing it on would park the
            # wait node on an empty job until its deadline (the analyze-text precedent).
            raise ShotWindowAnswerError(
                "async hand-off was configured but the Models Service answered inline, "
                f"so there is no job for a wait node to follow (keys: {sorted(result)[:8]})"
            )
        log.info(
            "analyze-shot-window: queued for a downstream wait node",
            extra={"job_id": job_id, "window_index": window.get("index")},
        )
        return NodeOutput(data={"job_handle": result, "window_index": window.get("index")})

    if job_id:
        interval, max_wait = _resolve_wait_budget(config)
        log.info(
            "analyze-shot-window: queued, polling to completion",
            extra={
                "job_id": job_id,
                "window_index": window.get("index"),
                "status": result.get("status"),
                "estimated_completion_seconds": result.get("estimatedCompletionSeconds"),
                "max_wait_seconds": max_wait,
            },
        )
        body = _poll_job(
            ctx,
            job_id,
            interval_seconds=interval,
            max_wait_seconds=max_wait,
        )
    else:
        # No job id and no hand-off: the service ran it inline anyway. Perfectly fine —
        # the response body is the same shape the job would have carried.
        log.info(
            "analyze-shot-window: the service answered inline despite the async request",
            extra={"window_index": window.get("index")},
        )
        body = result

    # Attribution is recorded off whichever body actually carries the usage.
    ctx.record_model_invocation_from_result(body, prompt_id=prompt_id, prompt_alias=alias)

    answer = _answer_text(body)

    try:
        documents = _parse_documents(answer)
    except ShotWindowAnswerError as exc:
        # The one place the raw answer is recorded. Without it the failure is a shape
        # complaint with no evidence, which is exactly how two windows of the first
        # complete run became undiagnosable.
        reason = _finish_reason(body)
        log.warning(
            "analyze-shot-window: unusable answer, logging it before failing",
            extra={
                "window_index": window.get("index"),
                "job_id": job_id or None,
                "answer_chars": len(answer),
                "finish_reason": reason or None,
                "answer_head": answer[:_ANSWER_LOG_CHARS],
            },
        )
        if reason == _FINISH_REASON_TRUNCATED:
            raise AnalyzeShotWindowError(
                "the answer stopped at the output cap, so it is incomplete rather than "
                f"malformed (finishReason=length, {len(answer)} chars): {exc}. Retrying "
                "cannot help: ModelsClient keys the job on "
                "(execution, node, chunk, call), so every attempt is handed back this "
                "same cached answer. Raise maxTokens for a window of this size."
            ) from exc
        raise

    # Reconcile what was answered against what was asked. The context shot is deliberately
    # NOT in `asked`: the prompt forbids reporting it, so a document for it is unexpected.
    wanted = set(asked)
    seen: set[int] = set()
    kept: list[dict[str, Any]] = []
    unexpected: list[Any] = []
    for doc in documents:
        raw = doc.get("shot_id")
        try:
            shot_id = int(raw)
        except (TypeError, ValueError):
            unexpected.append(raw)
            continue
        if shot_id not in wanted or shot_id in seen:
            unexpected.append(shot_id)
            continue
        seen.add(shot_id)
        kept.append(doc)

    missing = [shot_id for shot_id in asked if shot_id not in seen]
    if not kept:
        # Transient for the same reason a malformed answer is: the window was asked
        # correctly and the model answered about the wrong shots, which another sampling
        # may well get right.
        raise ShotWindowAnswerError(
            f"window {window.get('index')}: the model reported none of the "
            f"{len(asked)} required shots (unexpected ids: {unexpected[:8]})"
        )
    if missing or unexpected:
        log.warning(
            "analyze-shot-window: the answer did not account for the window exactly",
            extra={
                "window_index": window.get("index"),
                "missing_shot_ids": missing,
                "unexpected_shot_ids": unexpected[:16],
            },
        )

    # Documents in the order the ids were asked, so the assembler can walk them beside the
    # shot lane without sorting.
    by_id = {int(doc["shot_id"]): doc for doc in kept}
    ordered = [by_id[shot_id] for shot_id in asked if shot_id in by_id]

    log.info(
        JOURNAL_WINDOW_READ,
        extra={
            "journal_event": JOURNAL_WINDOW_READ,
            "window_index": window.get("index"),
            "shots_asked": len(asked),
            "shots_reported": len(ordered),
            "shots_missing": len(missing),
            "frame_count": len(frames),
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    return NodeOutput(
        data={
            "window_index": window.get("index"),
            "context_shot_id": window.get("context_shot_id"),
            "shot_documents": ordered,
            "required_shot_ids": asked,
            "missing_shot_ids": missing,
            "unexpected_shot_ids": unexpected[:16],
            "frame_count": len(frames),
            "provider": body.get("provider"),
            "usage": body.get("usage"),
            "prompt_id": prompt_id,
            # Which transport actually ran, so a run can be read back without guessing.
            "job_id": job_id or None,
        }
    )
