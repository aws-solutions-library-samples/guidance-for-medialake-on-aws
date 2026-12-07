"""Generate Embeddings node handler (2.0.0) — asset → vector embeddings.

Asks the Models Service for embeddings and emits them as node outputs. A PURE
PRODUCER: it writes to no index, no metadata namespace and no asset. Every
embedding write in a pipeline is visible in the DAG as a ``store-embeddings``
step, so a reader of the graph can see where vectors come from and where they go.

Four boundaries are deliberate:

* **The provider is never touched here.** ``ctx.models`` calls the Models
  Service, which owns credential resolution, per-tenant policy, cost attribution
  and the provider request shape. Swapping Marengo for another embedding model is
  a config value, not a code change, and no API key is ever in reach of this node.

* **Sync vs async is a wiring decision, not a runtime one.** Step Functions edges
  are static: a node that sometimes emitted a job handle and sometimes an
  envelope would leave one wired branch dead at runtime, and the failure would
  surface as a downstream node receiving an unrecognisable payload. The
  ``execution`` config picks the shape up front, and the node fails loudly if the
  service answers with the other one. Since 2.0.0 nobody chooses it: the manifest
  derives it from Modality and the model (Text on a pinned provider model → inline,
  anything else → a job) and the pipelines service writes it on every save.

* **Media goes by S3 URI, never by bytes and never by presigned URL.** The
  provider reads the object itself, which is what lets a multi-gigabyte video be
  embedded at all. Accepting an HTTPS URL and downloading it here would
  reintroduce a size ceiling invisibly.

* **The output surface is TOTAL per path.** The sync/skip paths emit every
  envelope key on every outcome; the async path emits the flat job-handle
  contract (``event_source`` / ``job_id`` / ``metadata``) that
  ``wait-for-async-job`` reads from the top level of the upstream ``data`` dict
  — the same shape ``mediaconvert-submit`` emits. A pipeline template
  referencing a key that is absent gets the literal ``"{{nodes...}}"`` string
  substituted, which then flows into a vector write as a metadata value — so a
  partial output surface is a correctness problem downstream, not a convenience
  one.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    SubjectUnavailableError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: EventBridge source the Models Service publishes job completions under. The
#: async-job completion router correlates on ``(event_source, job_id)``, so this
#: string must match ``EVENT_SOURCE`` in ``backend/src/models/domain/events.ts``
#: and the router's ``CORRELATION_PATHS`` key.
MODELS_EVENT_SOURCE = "media-lake.models"

#: Modalities that carry media rather than text.
MEDIA_MODALITIES = frozenset({"video", "image", "audio"})

#: Modalities Marengo segments, and therefore the only ones that accept
#: ``embeddingOption`` / ``embeddingScope`` / ``segmentation`` / a fused embedding.
#: Image and text return a single embedding and the model rejects the fields.
MEDIA_SEGMENTED_MODALITIES = frozenset({"video", "audio"})

#: Marengo 3.0's embedding families, as requestable option names.
#:
#: ``fused`` is deliberately ABSENT: it is a returned option value, not a
#: requestable one — fusion is asked for with ``embeddingType: fused_embedding``
#: (this node's ``fusedEmbedding`` flag), and listing it here would let an author
#: request a family the request schema has no field for.
EMBEDDING_OPTIONS = frozenset({"visual", "audio", "transcription"})

#: ``clip`` yields per-segment vectors, ``asset`` one vector for the whole media.
#: One invocation can return both, and the scope is echoed on every embedding —
#: which is what lets granularity be recorded rather than inferred.
EMBEDDING_SCOPES = frozenset({"clip", "asset"})

#: ``dynamic`` is shot-boundary detection (Marengo's video default); ``fixed`` cuts
#: at a constant duration (its audio default, ~10 s).
SEGMENTATION_METHODS = frozenset({"dynamic", "fixed"})


class EmbeddingConfigError(ValueError):
    """Raised when the node's configuration cannot produce an embed request.

    A ``ValueError`` subclass so the middleware classifies it as
    non-retryable — a misconfigured node fails identically on every attempt, and
    retrying it only delays the error.
    """


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the subject asset id from config, then the upstream payload.

    The ladder matches ``transcribe-audio`` and ``presign-url`` so an author who
    has wired one of those knows what to expect here.
    """
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id:
        return asset_id

    detail = data.get("detail")
    if not isinstance(detail, dict):
        detail = {}
    candidate = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or ""
    )
    return str(candidate).strip()


def _resolve_media(
    ctx: NodeContext,
    config: dict[str, Any],
    asset_id: str,
) -> tuple[str | None, str | None, str]:
    """Resolve the S3 URI of the media to embed.

    Returns:
        ``(s3_uri, representation_id, reason)``. ``s3_uri`` is ``None`` when
        nothing resolved, in which case ``reason`` explains why in terms an author
        can act on.
    """
    override = str(config.get("mediaUri") or "").strip()
    if override:
        if not override.startswith("s3://"):
            raise EmbeddingConfigError(
                f"mediaUri must be an s3:// URI; received '{override[:32]}'. The provider "
                "reads the object directly, so a presigned or CloudFront URL cannot be used."
            )
        return override, None, ""

    if not asset_id:
        return (
            None,
            None,
            "no assetId was configured and none was found in the upstream payload",
        )

    purpose = str(config.get("purpose") or "proxy/viewing").strip()
    # An absent accessor is a wiring problem, not a transient one. Left to raise
    # AttributeError it would be classified RETRYABLE and re-run until attempts
    # ran out; named here it fails once and says what is missing.
    if getattr(ctx, "assets", None) is None:
        raise EmbeddingConfigError(
            "this node needs the middleware's asset accessor to resolve media for "
            f"purpose '{purpose}', and none was injected. Set 'mediaUri' to embed a "
            "specific S3 object without resolution."
        )

    try:
        subject = ctx.assets.resolve_subject(asset_id, accepts=[purpose])
    except SubjectUnavailableError as exc:
        # Reported as a reason rather than raised: this node's caller decides whether
        # an unembeddable asset skips or fails the run. But the reason now says WHICH
        # refusal it was — cold storage, absent, or denied — instead of the single
        # "still pending" that used to cover all three.
        return None, None, f"{type(exc).__name__}: {exc}"

    # The underlying object URI, never a delivery-plane URL. A managed origin resolves
    # to a CloudFront address that only works with the caller's tenant media cookie,
    # which a model provider does not have.
    component = subject.primary()
    if not component.uri:
        return (
            None,
            subject.representation_id,
            f"resolved {subject.purpose} on asset '{asset_id}' but it has no S3 URI",
        )

    return component.uri, subject.representation_id, ""


def _build_item(
    modality: str,
    asset_id: str,
    config: dict[str, Any],
    media_uri: str | None,
) -> dict[str, Any]:
    """Build the single ``EmbedItem`` sent to the Models Service."""
    # Item id is the asset id so the service's order-preserving response, and any
    # provider diagnostic that echoes the id, are readable without a lookup.
    item_id = asset_id or "input"

    if modality == "text":
        text = str(config.get("text") or "").strip()
        if not text:
            raise EmbeddingConfigError(
                "Text is required when Modality is Text, and it resolved to an empty "
                "string. A {{...}} expression that resolves to nothing produces this — "
                "check the upstream step actually emitted the referenced key."
            )
        return {"id": item_id, "modality": "text", "content": {"text": text}}

    if not media_uri:
        raise EmbeddingConfigError(f"modality '{modality}' requires a resolved S3 media URI")
    return {"id": item_id, "modality": modality, "content": {"s3Uri": media_uri}}


def _integral(value: Any) -> int | None:
    """Return ``value`` as an int when it is an integral number, else ``None``.

    Clip bounds arrive as JSON numbers. The Models Service normalizes them
    through ``Math.round``, so today they cross the wire as integers — but the
    key rule below is load-bearing enough that it should not depend on that.
    A ``6000.0`` or ``"6000"`` reaching ``isinstance(v, int)`` would be rejected,
    the ``#seg:`` axis would vanish, every clip of one representation would
    collapse onto one key, and the write would fail as "Request must not contain
    duplicate keys" — the exact failure this module documents.

    ``bool`` is excluded deliberately: it is an ``int`` subclass in Python, and a
    ``True`` silently keyed as ``1`` would be worse than a rejection.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        return int(parsed) if parsed.is_integer() else None
    return None


def vector_key(
    asset_id: str,
    representation_id: str | None,
    start_ms: Any,
    end_ms: Any,
    embedding_option: Any = None,
) -> str:
    """Build the vector-store key for one embedding.

    THE KEY IS THE IDENTITY OF A VECTOR. Two vectors that are genuinely
    different content must produce different keys, and re-embedding the same
    content must reproduce the same key — that is what makes a re-run overwrite
    in place instead of accumulating near-duplicates.

    Four axes, each appended only when it applies:

    * ``asset_id`` — the subject.
    * ``#rep:`` — which representation was embedded. A proxy and a master are
      different pixels and so different vectors.
    * ``#seg:`` — the clip's time range. Absent for a whole-asset embedding.
    * ``#opt:`` — WHICH EMBEDDING a clip-scoped model returned for that range.
      Marengo returns several per clip (``visual``, ``audio``,
      ``transcription``), all sharing one time range. Omitting this axis made
      every video write collapse onto one key per clip and the Indexes Service
      correctly rejected the batch with "Request must not contain duplicate
      keys" — found live on the first video run. Dropping the duplicates instead
      would have silently discarded the audio vector and made speech
      unsearchable.

    This function is duplicated verbatim in ``generate-embeddings`` and
    ``store-embeddings`` because nodes are independently packaged and share no
    code. The two copies MUST stay byte-identical: the inline path builds keys in
    one and the asynchronous path in the other, and a divergence would make
    switching a pipeline between paths duplicate every vector rather than
    replace it. Their agreement is asserted by a test in each node.
    """
    key = asset_id or "input"
    if representation_id:
        key = f"{key}#rep:{representation_id}"
    start = _integral(start_ms)
    end = _integral(end_ms)
    if start is not None and end is not None:
        key = f"{key}#seg:{start}-{end}"
    option = str(embedding_option or "").strip().lower()
    if option:
        key = f"{key}#opt:{option}"
    return key


def _vectors_from_response(
    response: dict[str, Any],
    asset_id: str,
    representation_id: str | None,
) -> list[dict[str, Any]]:
    """Convert the service's ``embeddings`` list into storable vector records.

    Keys are built the same way the ``store-embeddings`` node and the Indexes
    Service build them, so a re-embed of the same content overwrites in place
    instead of accumulating near-duplicates. Building them here rather than at the
    store step means the key is derived from the response that produced the
    vector, so a clip's key and its ``start_ms``/``end_ms`` metadata cannot
    disagree.
    """
    records: list[dict[str, Any]] = []
    for entry in response.get("embeddings") or []:
        if not isinstance(entry, dict):
            continue
        vector = entry.get("vector")
        if not isinstance(vector, list) or not vector:
            continue

        metadata = entry.get("metadata") or {}
        start_ms = metadata.get("startMs", metadata.get("start_ms"))
        end_ms = metadata.get("endMs", metadata.get("end_ms"))
        embedding_option = metadata.get("embeddingOption", metadata.get("embedding_option"))

        records.append(
            {
                "key": vector_key(asset_id, representation_id, start_ms, end_ms, embedding_option),
                "vector": vector,
                # Coerced through the same helper the key uses, so a vector's
                # metadata can never disagree with its own key's `#seg:` axis.
                "start_ms": _integral(start_ms),
                "end_ms": _integral(end_ms),
                "embedding_option": embedding_option,
            }
        )
    return records


def _empty_output(
    asset_id: str,
    representation_id: str | None,
    modality: str,
    reason: str,
    *,
    status: str = "completed",
) -> NodeOutput:
    """Build the total output surface with no vectors and no job.

    "Total" is load-bearing: a consumer reading a key that exists on the success
    path and not here gets a ``KeyError`` on the skip path only, which is the
    hardest kind of bug to notice. The phase-2 segmentation facts are therefore
    present and empty rather than absent.
    """
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "representation_id": representation_id,
            "modality": modality,
            "dimension": None,
            "model": {},
            "vectors": [],
            "vector_count": 0,
            "usage": {},
            "skipped_reason": reason,
            "segmentation": None,
            "embedding_options": None,
            "embedding_scopes": None,
        },
        status=status,
    )


def _string_list(value: Any) -> list[str]:
    """Normalize a config array to a clean list of lowercase strings.

    Accepts a comma-separated string as well as a list, because a pipeline author
    filling a text field is a real and unremarkable way to configure an array in
    this UI, and silently reading it as one option named
    ``"visual,audio,transcription"`` would request a family the model has never
    heard of.
    """
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, list | tuple):
        parts = [str(part) for part in value]
    else:
        return []
    return [cleaned for part in parts if (cleaned := str(part).strip().lower())]


def _embed_options(config: dict[str, Any], modality: str) -> dict[str, Any]:
    """Build the Models Service ``options`` block from node config.

    Every option here is **omitted when not configured**, never defaulted to the
    provider's own value. That distinction is the whole point of this version: the
    Models Service used to pin video to ``['visual', 'audio']``, which is narrower
    than Marengo 3.0's own ``['visual', 'audio', 'transcription']``, and so
    suppressed the transcription family with nothing anywhere reporting that a
    family had been dropped. Sending a default back to the provider re-creates that
    bug one layer up; sending nothing lets the model's default mean what it says.

    ``segmentation`` is requested so ``segmentation_method`` can be recorded as
    FACT on every stored vector rather than guessed at downstream. That is what
    retired the ``model_native`` taxonomy value.

    Args:
        config: The node's configuration.
        modality: Already-validated modality.

    Returns:
        An options dict, possibly empty.

    Raises:
        EmbeddingConfigError: A configured value is not usable.
    """
    options: dict[str, Any] = {}

    dimension = config.get("dimension")
    if isinstance(dimension, int) and dimension > 0:
        options["dimension"] = dimension

    embedding_options = _string_list(config.get("embeddingOptions"))
    if embedding_options:
        unknown = [o for o in embedding_options if o not in EMBEDDING_OPTIONS]
        if unknown:
            raise EmbeddingConfigError(
                f"embeddingOptions contains {unknown}, which are not Marengo families; "
                f"expected any of {sorted(EMBEDDING_OPTIONS)}"
            )
        options["embeddingOptions"] = embedding_options

    embedding_scopes = _string_list(config.get("embeddingScopes"))
    if embedding_scopes:
        unknown = [s for s in embedding_scopes if s not in EMBEDDING_SCOPES]
        if unknown:
            raise EmbeddingConfigError(
                f"embeddingScopes contains {unknown}; expected any of {sorted(EMBEDDING_SCOPES)}"
            )
        options["embeddingScopes"] = embedding_scopes

    method = str(config.get("segmentationMethod") or "").strip().lower()
    if method:
        if method not in SEGMENTATION_METHODS:
            raise EmbeddingConfigError(
                f"segmentationMethod must be one of {sorted(SEGMENTATION_METHODS)}; "
                f"received '{method}'"
            )
        segmentation: dict[str, Any] = {"method": method}
        duration = _integral(config.get("segmentationDurationSec"))
        if duration is not None:
            # The two methods take DIFFERENT parameters and the model rejects the
            # wrong one, so one config field is mapped to whichever the chosen
            # method accepts rather than exposing both and letting an author pair
            # them wrongly.
            if method == "dynamic":
                segmentation["minDurationSec"] = duration
            else:
                segmentation["durationSec"] = duration
        options["segmentation"] = segmentation

    if config.get("fusedEmbedding"):
        options["fused"] = True

    # Refused here, not just at the service boundary, because the message can name
    # the node's own field. Image and text return a single embedding and Marengo
    # rejects these fields outright.
    if modality not in MEDIA_SEGMENTED_MODALITIES:
        offenders = [
            key
            for key in ("embeddingOptions", "embeddingScopes", "segmentation", "fused")
            if key in options
        ]
        if offenders:
            raise EmbeddingConfigError(
                f"modality '{modality}' returns a single embedding, so {offenders} cannot be "
                "requested; those apply to video and audio only"
            )

    return options


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate embeddings for an asset via the Models Service."""
    config = dict(ctx.config or {})
    data = dict(inputs.data or {})

    modality = str(config.get("modality") or "").strip().lower()
    if modality not in {"video", "image", "audio", "text"}:
        raise EmbeddingConfigError(
            f"modality must be one of video, image, audio, text; received '{modality}'"
        )

    execution = str(config.get("execution") or "async").strip().lower()
    if execution not in {"async", "sync"}:
        raise EmbeddingConfigError(f"execution must be 'async' or 'sync'; received '{execution}'")

    model = config.get("model")
    if not model:
        raise EmbeddingConfigError("a model reference is required")

    asset_id = _resolve_asset_id(config, data)

    representation_id: str | None = None
    media_uri: str | None = None
    if modality in MEDIA_MODALITIES:
        media_uri, representation_id, reason = _resolve_media(ctx, config, asset_id)
        if media_uri is None:
            if config.get("failOnMissing", True):
                raise EmbeddingConfigError(f"cannot embed asset '{asset_id}': {reason}")
            logger.warning("Skipping embedding: %s", reason)
            return _empty_output(asset_id, representation_id, modality, reason, status="skipped")

    item = _build_item(modality, asset_id, config, media_uri)

    options = _embed_options(config, modality)

    response = ctx.models.embed(
        model,
        [item],
        # `async_` is explicit rather than inferred so the service's answer is
        # predictable from the pipeline definition alone. Asking for inline from an
        # async-only model returns 409 ASYNC_REQUIRED naming the model, which is
        # exactly the error an author needs.
        async_=execution == "async",
        options=options or None,
        metadata={
            # Cost attribution. The pipeline and execution ids let a spend report
            # answer "which pipeline run cost this", which an invocation id alone
            # cannot.
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            "nodeInstanceId": ctx.instance_id,
        },
    )

    job_id = response.get("jobId")
    # Provenance: the embedding call is a generation contribution of every vector
    # (and of the set they land in). The Models service's snapshot on the response
    # names the model as it was; downstream writers carry it along the run.
    ctx.record_model_invocation_from_result(response, role="embedding")

    if execution == "async":
        if not job_id:
            raise EmbeddingConfigError(
                "the saved configuration expected a separate job, but the Models Service "
                "answered inline (no jobId). Execution is derived when the pipeline is "
                "saved; re-save the pipeline so it matches the model it now uses."
            )
        logger.info(
            "Submitted async embedding job",
            extra={"job_id": job_id, "asset_id": asset_id, "modality": modality},
        )
        # FLAT handle contract (matches mediaconvert-submit, the platform's
        # reference async submit node): the wait node reads ``event_source`` and
        # ``job_id`` from the TOP LEVEL of the upstream ``data`` dict, persists
        # only ``metadata``, and the completion router rebuilds the payload as
        # ``{"job_handle": {event_source, job_id, metadata}}`` — so the asset
        # context MUST ride inside ``metadata`` to survive to Store Embeddings.
        return NodeOutput(
            data={
                "event_source": MODELS_EVENT_SOURCE,
                "job_id": job_id,
                "metadata": {
                    "asset_id": asset_id,
                    "representation_id": representation_id,
                    "modality": modality,
                    "dimension": options.get("dimension"),
                    "status_url": response.get("statusUrl"),
                    # The segmentation REQUESTED, carried so the store step can
                    # record `segmentation_method` / `segmentation_params` as fact
                    # rather than inferring it. This is the whole reason the
                    # `model_native` taxonomy value could be retired.
                    #
                    # It must ride inside `metadata`: the wait node persists only
                    # `metadata` and the completion router rebuilds the payload as
                    # `{"job_handle": {event_source, job_id, metadata}}`, so
                    # anything at the top level here does not survive to the store
                    # step.
                    "segmentation": options.get("segmentation"),
                    "embedding_options": options.get("embeddingOptions"),
                    "embedding_scopes": options.get("embeddingScopes"),
                },
            }
        )

    if job_id:
        raise EmbeddingConfigError(
            f"the saved configuration expected an inline answer, but the Models Service "
            f"queued job '{job_id}'. Execution is derived when the pipeline is saved; "
            "re-save the pipeline so it matches the model it now uses."
        )

    vectors = _vectors_from_response(response, asset_id, representation_id)
    if not vectors:
        raise EmbeddingConfigError(
            "the Models Service returned no usable vectors. This is a provider or model "
            "problem, not a configuration one — check the model's embed capability."
        )

    provider = response.get("provider") or {}
    dimensions = {len(v["vector"]) for v in vectors}

    logger.info(
        "Generated embeddings inline",
        extra={
            "asset_id": asset_id,
            "modality": modality,
            "vector_count": len(vectors),
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "representation_id": representation_id,
            "modality": modality,
            # None on a mixed set rather than a guess; the store step validates
            # against the index's dimension and reports the mismatch per vector.
            "dimension": next(iter(dimensions)) if len(dimensions) == 1 else None,
            "model": {
                "provider_id": provider.get("id"),
                "provider_model_id": provider.get("modelId"),
                "region": provider.get("region"),
            },
            "vectors": vectors,
            "vector_count": len(vectors),
            "usage": response.get("usage") or {},
            "skipped_reason": "",
            # Mirrors the async path's `metadata.segmentation`: the store step reads
            # the same facts whichever route the vectors arrived by, so it needs no
            # branch on execution mode.
            "segmentation": options.get("segmentation"),
            "embedding_options": options.get("embeddingOptions"),
            "embedding_scopes": options.get("embeddingScopes"),
        }
    )
