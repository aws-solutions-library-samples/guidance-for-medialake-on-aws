"""Analyze Image node handler (1.3.0) — multimodal (vision) Models Service invocation.

Sends an image to a vision-capable model to extract topics, summarize, describe,
classify, or caption it. Like ``analyze-text`` it delegates to the **Models
Service** (``ctx.models``) rather than calling a provider SDK, and references a
prompt by **stable prompt id** (compiled via the Prompt Service). The difference
is the input: the image is resolved to a signed URL and reaches the model as
part of the compiled prompt, so the model actually *sees* the image.

The handler:

1. Resolves **which image** to analyze. Two mutually exclusive sources, checked
   in this order:

   * config ``imageUri`` — an explicit ``s3://bucket/key`` URI (presigned here)
     or an already-fetchable ``https://`` URL. Asset resolution is skipped
     entirely.
   * otherwise the target asset id (config ``assetId`` → upstream
     ``detail.asset_id`` / ``asset_id``), whose image representation is resolved
     to a signed URL.

2. Resolves the tagged ``model`` reference and the ``prompt`` reference
   (``{promptId, range | label | version}``) from config, and builds the prompt **variables**
   (``{{path}}`` interpolation against the upstream payload).
3. Feeds the image in as the ``image`` variable (an asset reference, or the signed URL of an explicit frame) and calls
   ``ctx.models.invoke(mode="chat", ...)`` with the prompt reference alone.
   Returns the assistant text as ``analysis``.

**New in 1.3.0.** ``hedgeAfterSeconds`` (default 0, off): when the model has not
answered after that many seconds, the same request is sent once more and the first
answer is kept. A live hour's frame reads take 5-11 s, but one took 29.4 s and alone
pushed its window run past 60 s; a second sampling started at 15 s answers sooner. Only
the answer kept is recorded as this step's model invocation.

An absent ``reasoningEffort`` means ``low``, the manifest's
default: 1.2.0 read it as "send no setting", so a pipeline that never set the
field ran Claude Sonnet 5.5 at high effort. ``none`` or ``""`` still sends no
reasoning setting.

**New in 1.2.0.** The default model is Claude Sonnet 5.5, and ``reasoningEffort``
(default ``low``) is sent as ``input.reasoning.effort``. Sonnet 5.5 thinks at high
effort unless told otherwise, and that thinking shares ``maxTokens`` with the
answer. 1.1.0's default, Claude 3.5 Sonnet (20240620), has been shut down.

**New in 1.1.0.**

* ``imageUri`` — 1.0.0 could only analyze an *asset's* image, via
  ``ctx.assets.resolve_subject(...)`` over the ``proxy/viewing`` /
  ``source/original`` purposes. On a **video** asset every one of those purposes
  yields the video, not a still, so frame-level analysis (a lower-third name card,
  a shot keyframe) was unreachable. ``imageUri`` accepts the frame directly, and
  because it is ``{{path}}``-interpolated a Map chunk item can supply one frame
  per invocation. Cropping stays with whatever produced the frame — an analysis
  node has no business re-encoding pixels.
* ``maxTokens`` — same reason ``analyze-text`` carries it: the provider's own
  default truncates a rich structured JSON answer mid-object. A vision prompt
  that returns one object per detected graphic is exactly that shape.
* ``write_scope: read_only`` + ``map_compatible: true`` — the node reads a
  representation and invokes a model; it mutates nothing. Without an **explicit**
  safe write scope in the manifest, ``map-items`` fails closed (undeclared
  defaults to ``shared_resource``), so a Map could not drive this node at all.

**How the image reaches the model (v3).** It travels as the ``image`` *media
variable*, never as a message part: the Models Service **ignores
``input.messages`` entirely when a prompt is compiled**, so a media block passed
there would be dropped and the model would answer a prompt whose image it never
saw. The prompt places the image with ``{{media image}}``; this node supplies the
variable (its manifest's ``supplied_variables``), so an author never maps it. The
*prompt author* decides where the image sits relative to the instructions. An
asset goes as a reference and the Models Service resolves the representation
the variable's purpose asks for; an explicit frame goes as a fetchable URL.

Requirements: references the prompt by id; invokes only via the Models Service;
never embeds provider SDKs.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        SubjectUnavailableError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        SubjectUnavailableError,
        node_handler,
    )


logger = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

# The prompt variable this node fills itself (its manifest's ``supplied_variables``):
# the image under analysis, as an asset reference when the subject is an asset or
# as a fetchable URL for an explicit frame. The Models service resolves an asset
# reference to the representation the variable's purpose asks for.
_IMAGE_VARIABLE = "image"

#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"

#: How long the presigned fallback URL stays valid. The Models Service fetches
#: the image immediately after compile, so a short window is plenty.
_PRESIGN_EXPIRES_IN = 900

# Default max output tokens for the model. The Models Service passes
# ``input.maxTokens`` straight to the provider; when omitted the provider's own
# (low) default applies and a rich structured JSON answer gets truncated
# mid-object. 4096 covers analysis-style outputs without being wasteful;
# override per-node via the ``maxTokens`` field.
#
# This is an ``input`` concern, not a prompt one: the prompt supplies the turns,
# ``input`` carries the provider knobs (``InvokeRequestSchema.input.maxTokens``
# is ``int().min(1).max(1000000).optional()``), so it survives the prompt variables
# change untouched. Kept byte-for-byte consistent with ``analyze-text`` so the
# two analysis nodes cannot drift apart on the same knob.
_DEFAULT_MAX_TOKENS = 4096


def _resolve_max_tokens(config: dict[str, Any]) -> int | None:
    """Resolve the max output tokens: configured value, else the default.

    Returns ``None`` only if explicitly set to 0 (meaning "let the provider
    decide"); otherwise a positive int (the configured value or the default).
    """
    raw = config.get("maxTokens")
    if raw is None or raw == "":
        return _DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TOKENS
    if value <= 0:
        return None
    return value


#: The efforts the Models Service accepts as ``input.reasoning.effort``.
_REASONING_EFFORTS = ("low", "medium", "high")


def _resolve_reasoning_effort(config: dict[str, Any]) -> str | None:
    """The configured reasoning effort, or ``None`` to send no reasoning setting.

    1.2.0, the same knob ``analyze-text`` gained in 1.2.3. A model that thinks by
    default (Claude Sonnet 5.5, this version's default) spends its output budget on
    thinking unless the effort is bounded, and then stops before the answer is
    complete (``finishReason: length``). ``none`` or empty sends no setting, which is
    the request 1.1.0 sent. Absent is ``low`` (1.3.0).
    """
    raw = config.get("reasoningEffort", "low")
    if raw is None:
        # 1.3.0: absent (or null) is the manifest default, not "no setting".
        raw = "low"
    if raw == "" or raw == "none":
        return None
    if raw not in _REASONING_EFFORTS:
        raise ValueError(
            f"analyze-image: reasoningEffort must be one of none, low, medium or high, got {raw!r}"
        )
    return str(raw)


#: 1.3.0: the most ``hedgeAfterSeconds`` may be.
_MAX_HEDGE_SECONDS = 600


def _resolve_hedge_seconds(config: dict[str, Any]) -> float:
    """``hedgeAfterSeconds`` as seconds; 0 (the default) turns the hedge off."""
    raw = config.get("hedgeAfterSeconds")
    if raw is None or raw == "":
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"analyze-image: hedgeAfterSeconds must be a number, got {raw!r}"
        ) from None
    if not 0 <= value <= _MAX_HEDGE_SECONDS:
        raise ValueError(
            f"analyze-image: hedgeAfterSeconds must be from 0 to {_MAX_HEDGE_SECONDS}, got {raw!r}"
        )
    return value


def _invoke_hedged(models: Any, hedge_after: float, **request: Any) -> dict[str, Any]:
    """``models.invoke(**request)``; with ``hedge_after`` > 0, a second identical request
    once the first has not answered in that time, keeping the first answer to arrive.

    Each call takes its own idempotency key from the client, so the second is a fresh
    sampling and never the first one's cached job. A call that fails while the other is
    still running is ignored; when both fail, the first one's error is raised. The call
    not kept is abandoned (its thread is not waited for).
    """
    if hedge_after <= 0:
        return models.invoke(**request)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analyze-image-hedge")
    try:
        first = pool.submit(models.invoke, **request)
        try:
            return first.result(timeout=hedge_after)
        except FutureTimeout:
            pass
        logger.info("analyze-image: no answer yet, sending the request once more",
                    extra={"hedge_after_seconds": hedge_after})  # fmt: skip
        second = pool.submit(models.invoke, **request)
        pending = {first, second}
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                if future.exception() is None:
                    return future.result()
        return first.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


#: Module-level client cache — reused across warm invocations, monkeypatched in tests.
_s3_client: Any = None


def _get_s3_client() -> Any:
    """Return a SigV4 S3 client (see the presign-url node for the rationale)."""
    global _s3_client
    if _s3_client is None:
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _s3_client


def _presign_s3_uri(uri: Any) -> str | None:
    """Presign an ``s3://bucket/key`` URI, or ``None`` when it is not one.

    A key is mandatory: ``s3://bucket`` alone addresses no object, and
    presigning it would hand the model a URL that 404s at fetch time — an
    error much cheaper to raise here than to diagnose from a model answer
    about an image it never saw.
    """
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        return None
    return _get_s3_client().generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=_PRESIGN_EXPIRES_IN,
    )


#: Ordered preference for the image to analyse: the displayable copy first, then
#: the ingested original. "analysis" is NOT a representation purpose.
_IMAGE_ACCEPTS = ("proxy/viewing", "source/original")


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort parse of a JSON object from a model response.

    Vision/chat models often wrap JSON in a ```json … ``` fence or add prose.
    Returns the parsed dict, or ``None`` when no JSON object can be recovered.
    """
    import json as _json

    if not text or not isinstance(text, str):
        return None
    candidate = text.strip()
    # Strip a leading/trailing markdown code fence if present.
    if candidate.startswith("```"):
        candidate = candidate.split("```", 2)
        candidate = candidate[1] if len(candidate) > 1 else ""
        if candidate.startswith("json"):
            candidate = candidate[len("json") :]
        candidate = candidate.strip()
    try:
        parsed = _json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        pass
    # Fall back to the first {...} span.
    start = candidate.find("{")
    end = candidate.rfind("}")
    if 0 <= start < end:
        try:
            parsed = _json.loads(candidate[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None
    return None


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    """Walk a dotted path through nested dicts and lists.

    A numeric segment indexes a sequence, so ``items.0.uri`` addresses the
    first element. 1.0.0 only walked dicts and returned ``None`` on a list,
    which made a Map chunk document unaddressable: the middleware hands a
    processor iteration ``{chunk_index, items: [...]}``, so every per-item
    reference goes through a list index. Strictly additive — a path that
    resolved in 1.0.0 resolves identically here.
    """
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, (list, tuple)):
            # Negative indexes are deliberately NOT supported: "-1" in a
            # pipeline config reads as a typo far more often than as intent.
            if not segment.isdigit():
                return None
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _build_variables(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Resolve the prompt variable values passed to the Prompt Service.

    Configured ``variables`` values are ``{{path}}``-interpolated against the
    upstream payload; when empty, the upstream payload is passed through so a
    prompt's variables can be filled from its keys directly.
    """
    raw = config.get("variables")
    if isinstance(raw, dict) and raw:
        return {key: _interpolate(value, data) for key, value in raw.items()}
    return dict(data)


def _prompt_reference(config: dict[str, Any]) -> dict[str, Any]:
    """The ``promptRef`` the Models service compiles: id plus ONE of range, label, version.

    A reference with none of the three binds the current major (``^1``), never a
    moving ``latest``: a prompt's major is its contract with the node.
    """
    prompt_cfg = config.get("prompt")
    if not isinstance(prompt_cfg, dict) or not prompt_cfg.get("promptId"):
        raise ValueError("analyze-image: 'prompt' must reference a prompt by promptId")
    ref: dict[str, Any] = {"promptId": prompt_cfg["promptId"]}
    for key in ("version", "label", "range"):
        value = prompt_cfg.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            return ref
    ref["range"] = _DEFAULT_RANGE
    return ref


def _prompt_label(ref: dict[str, Any]) -> str:
    """How the binding is described in logs and attribution (``^1``, ``production``, ``1.2.0``)."""
    return str(ref.get("version") or ref.get("label") or ref.get("range") or "")


def _prompt_diagnostics(result: dict[str, Any]) -> dict[str, Any]:
    """The prompt-attribution subset of the Models Service ``diagnostics`` block.

    Only the fields that explain *this* run's output shape are kept: the version
    the alias actually resolved to, the enforcement mode that was used (and
    whether it was degraded from the one the prompt asked for), and any slots the
    PII policy redacted. The rest of ``diagnostics`` is transport detail.
    """
    diagnostics = result.get("diagnostics") or {}
    if not isinstance(diagnostics, dict):
        return {}
    keep = (
        "promptVersion",
        "enforcementMode",
        "enforcementRequested",
        "enforcementDegraded",
        "redactedSlots",
        "schemaViolations",
    )
    return {key: diagnostics[key] for key in keep if key in diagnostics}


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve which asset's image to analyze.

    Order: explicit config ``assetId`` (may be a {{template}}), then common
    upstream shapes emitted by the trigger (``detail.asset_id`` / ``asset_id`` /
    ``assetId``). Mirrors update-asset-metadata's resolution order.
    """
    configured = config.get("assetId")
    if isinstance(configured, str) and configured.strip():
        resolved = _interpolate(configured, data)
        if resolved:
            return str(resolved)

    detail = data.get("detail") if isinstance(data, dict) else None
    candidates = []
    if isinstance(detail, dict):
        candidates += [detail.get("asset_id"), detail.get("assetId")]
    candidates += [data.get("asset_id"), data.get("assetId")]
    for c in candidates:
        if isinstance(c, str) and c.strip():
            return c
    return ""


def _resolve_explicit_image(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the configured ``imageUri`` after ``{{path}}`` interpolation.

    Returns ``""`` when the field is absent or interpolates to nothing — an
    unresolved reference must fall through to asset resolution rather than
    silently sending the model a literal ``"{{items.0.uri}}"``.
    """
    raw = config.get("imageUri")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    resolved = _interpolate(raw, data)
    return str(resolved).strip() if resolved else ""


def _explicit_image_url(image_uri: str) -> str:
    """Turn a configured ``imageUri`` into an anonymously fetchable URL.

    ``s3://`` is presigned (the Models Service fetches server-side with no
    credentials); ``https://`` is passed through on the caller's assertion that
    it is already fetchable. Anything else is rejected rather than guessed at:
    a bare bucket/key string has no unambiguous reading, and an ``http://`` URL
    would leak the fetch in clear text.
    """
    presigned = _presign_s3_uri(image_uri)
    if presigned:
        return presigned
    if image_uri.startswith("https://"):
        return image_uri
    raise ValueError(
        "analyze-image: 'imageUri' must be an s3://bucket/key URI or an "
        f"https:// URL, got {image_uri!r}"
    )


def _invoke_metadata(config: dict[str, Any]) -> dict[str, Any]:
    """Request metadata: the safety-checker setting rides with the call."""
    metadata: dict[str, Any] = {}
    if config.get("safetyChecker") is False:
        metadata["safetyChecker"] = False
    return metadata


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Analyze an image via a vision model and return the result as ``analysis``."""
    config = dict(ctx.config)
    data = inputs.data or {}

    model_ref = config.get("model")
    if not model_ref:
        raise ValueError("analyze-image: 'model' config field is required")

    prompt_ref = _prompt_reference(config)
    prompt_id = prompt_ref["promptId"]
    binding = _prompt_label(prompt_ref)

    # An explicit ``imageUri`` wins outright: it is the only way to analyze a
    # still that is not an asset representation (a video frame, a crop). The
    # asset id is still resolved when available, purely as provenance on the
    # output — it is no longer REQUIRED in this branch, because a frame may come
    # from a Map chunk that carries no asset id at all.
    explicit_uri = _resolve_explicit_image(config, data)
    asset_id = _resolve_asset_id(config, data)
    if not explicit_uri and not asset_id:
        raise ValueError(
            "analyze-image: could not resolve an image to analyze "
            "(set config.imageUri, or config.assetId, or pass an upstream "
            "detail.asset_id)"
        )

    image_source = "asset_representation"
    if explicit_uri:
        image_url = _explicit_image_url(explicit_uri)
        image_source = "explicit_uri"
        ctx.logger.info(
            "analyze-image: using explicit image uri",
            extra={
                "image_uri": explicit_uri,
                "presigned": image_url != explicit_uri,
                "asset_id": asset_id,
            },
        )
    else:
        # Preflight: the asset must have an image the model can read. The URL is
        # NOT built here any more — the asset goes to the Models Service as a
        # reference and the service resolves the representation the prompt's
        # variable asks for, so cookie-gated CloudFront URLs never reach a
        # provider. One call carrying the ordered preference: the displayable image
        # first, the ingested original as the fallback.
        try:
            subject = ctx.assets.resolve_subject(asset_id, accepts=_IMAGE_ACCEPTS)
            component = subject.primary()
        except SubjectUnavailableError as exc:
            raise ValueError(
                f"analyze-image: no usable image representation for asset {asset_id} "
                f"(accepts={list(_IMAGE_ACCEPTS)}): {exc}"
            ) from exc
        image_url = None
        ctx.logger.info(
            "analyze-image: resolved image representation",
            extra={
                "asset_id": asset_id,
                "purpose": subject.purpose,
                "delivery": component.delivery,
            },
        )

    variables = _build_variables(config, data)
    max_tokens = _resolve_max_tokens(config)

    # The image travels as the ``image`` media variable, so the prompt's
    # ``{{media image}}`` renders to it. An asset goes as a reference and the
    # Models service picks the representation; an explicit frame goes as
    # the fetchable URL. Written last and unconditionally: a stale upstream key
    # of the same name must never win over the image we just resolved.
    variables[_IMAGE_VARIABLE] = (
        image_url if image_source == "explicit_uri" else {"assetId": asset_id, "accepts": "proxy"}
    )

    ctx.logger.info(
        "analyze-image: invoking Models Service (vision)",
        extra={
            "prompt_id": prompt_id,
            "binding": binding,
            "asset_id": asset_id,
            "image_source": image_source,
            "max_tokens": max_tokens,
        },
    )

    # Every message part — instructions AND the image — comes from the compiled
    # prompt, so send NO ``messages``. ``input.messages`` is ignored outright
    # when a prompt is compiled (honouring both would let a caller append
    # arbitrary content to a governed prompt), so a media block passed there
    # would be dropped and the model would answer without ever seeing the image.
    #
    # ``maxTokens`` is the one exception and belongs here regardless: it is a
    # provider knob on ``input``, not message content, so the Models Service
    # honours it alongside a compiled prompt.
    invoke_input: dict[str, Any] = {}
    if max_tokens is not None:
        invoke_input["maxTokens"] = max_tokens
    effort = _resolve_reasoning_effort(config)
    if effort is not None:
        invoke_input["reasoning"] = {"effort": effort}

    result = _invoke_hedged(
        ctx.models,
        _resolve_hedge_seconds(config),
        model=model_ref,
        input=invoke_input,
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": prompt_ref,
            "variables": variables,
        },
        metadata=_invoke_metadata(config),
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)

    output = result.get("output") or {}
    messages = output.get("messages") or []
    analysis_text: str = ""
    if messages:
        content = messages[0].get("content")
        analysis_text = content if isinstance(content, str) else str(content)

    # The prompt asks the model for a JSON object ({topics, summary}); vision
    # models commonly wrap it in a ```json fence. Parse it into a dict so
    # downstream nodes (update-asset-metadata sourcePath) get structured fields
    # to merge — a raw string would be dropped by the dict-only extractor.
    structured = _parse_json_object(analysis_text)

    data: dict[str, Any] = {
        # ``analysis`` is the structured object when parseable, else the raw
        # text (kept addressable either way); ``analysis_text`` always holds raw.
        "analysis": structured if structured else {"text": analysis_text},
        "analysis_text": analysis_text,
        "asset_id": asset_id,
        # Which image was actually looked at. Under a Map every chunk answers
        # the same prompt, so without this the outputs are indistinguishable
        # and a fabricated reading cannot be traced back to its frame. The
        # UNSIGNED uri is recorded on purpose: a presigned URL is a credential
        # and expires, so it is useless as a durable reference.
        "image_source": image_source,
        "image_uri": explicit_uri,
        "provider": result.get("provider"),
        "usage": result.get("usage"),
        "prompt_id": prompt_id,
        # Version actually compiled + how the output contract was enforced.
        # Without this a run is unattributable: the alias may have moved between
        # executions, and a degraded enforcement mode is the usual reason
        # otherwise-identical runs produce different-shaped output.
        "prompt_diagnostics": _prompt_diagnostics(result),
    }
    # Surface the common fields at the top level too, so a sourcePath can point
    # straight at them if desired.
    if isinstance(structured, dict):
        if "topics" in structured:
            data["topics"] = structured["topics"]
        if "summary" in structured:
            data["summary"] = structured["summary"]

    return NodeOutput(data=data)
