"""shot-embed — embed one batch of coarse frames.

Second of the three shot nodes, and the ``map-items`` target: one invocation, one batch,
no view of the sequence.

**This node does not load the model.** It asks the Models Service to embed frames it names
by S3 reference — `POST /models/embed` with `model: dinov2-vits14-reg-cls` and
`options.geometry: letterbox`. That indirection is the point: the ONNX runtime is
a platform capability with consumers beyond shots, one image serves every model, and a
node that loaded its own weights would be a second place the artifact version is decided.

**The geometry is not configurable here, and that is deliberate.** The Models Service
ACCEPTS `crop` and `squeeze` — it warns and proceeds, because a caller may be embedding
for something other than shot comparison — so nothing on the route can stop a shot
pipeline from de-calibrating itself. :func:`~medialake_node_core.shots.embed_request_options`
is the only gate, and this node calls it rather than building the options dict inline.

Frames are passed **by reference**, never by value: the request body is capped, and the
Models Service API role has `s3:GetObject` on the pipeline bucket while this node's role
does not need it at all. The node never reads a frame.

Profile ``API_PARALLEL``: it waits on one synchronous HTTP call per batch and holds
nothing. The memory is for the response — 256 × 384 floats of JSON is a couple of
megabytes, and it is parsed before it is written.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import write_artifact  # noqa: E402
from node_middleware.shots import (  # noqa: E402
    MAX_EMBED_BATCH,
    embed_request_options,
)

logger = logging.getLogger(__name__)

#: The registry id of the pinned model. A constant, not a config field: the
#: thresholds in `medialake_node_core.shots` were measured on THIS model's embeddings,
#: so a different model is a re-calibration rather than a setting.
SHOT_EMBED_MODEL_ID = "dinov2-vits14-reg-cls"

#: The catalog provider that owns the model. `internal` means "published by this
#: deployment to itself": the inference function lives in this account and is invoked with
#: the service's own role, which is why the provider carries no credential. Paired with
#: `SHOT_EMBED_MODEL_ID` this forms the direct provider reference the embed route resolves
#: without an alias.
SHOT_EMBED_PROVIDER_ID = "internal"

#: Expected embedding width. Checked against the response because a width mismatch means
#: the vectors cannot go into the index they were sized for — and storing them anyway
#: corrupts that index in a way no later read detects.
EXPECTED_DIMENSION = 384


class ShotEmbedError(RuntimeError):
    """A batch could not be embedded in a way a retry would fix."""


def build_embed_request(
    frame_keys: list[str], *, bucket: str, model_id: str = SHOT_EMBED_MODEL_ID
) -> dict[str, Any]:
    """Build the `POST /models/embed` body for one batch.

    Item ids are the frame KEYS rather than positions. The route promises order
    preservation, but the response is also keyed by id, and using the key means a
    reassembly bug is impossible rather than merely unlikely: there is no arithmetic
    between "what I asked for" and "what came back".

    Raises:
        ShotEmbedError: On an empty batch, or one over the published cap. Both are
            refused here rather than at the route: `shot-plan` already windowed to the
            cap, so an over-cap batch means the plan and this node disagree, and that is
            worth failing loudly at the first invocation instead of getting a ``413``
            from N of them.
    """
    if not frame_keys:
        raise ShotEmbedError(
            "empty batch. shot-plan does not emit one, so this means the map payload was "
            "reshaped between the two nodes."
        )
    if len(frame_keys) > MAX_EMBED_BATCH:
        raise ShotEmbedError(
            f"batch of {len(frame_keys)} exceeds the {MAX_EMBED_BATCH} cap. shot-plan "
            "windows to the cap, so this is a disagreement between the plan and this "
            "node rather than a caller error."
        )
    return {
        # `ModelReferenceSchema` accepts a bare string, {aliasId}, {id}, or
        # {providerId, providerModelId} — and NOT {modelId}, which is what this sent.
        # The route answered 422 VALIDATION_ERROR {field: "model"} for every batch, so
        # the shot pipeline could never embed.
        #
        # A DIRECT provider reference, not {aliasId}. The id looks like an alias — it
        # matches the lowercase/digit/hyphen alias pattern — but matching the pattern is
        # not being one: `resolveModelReference` sends {aliasId} to `getAlias` and raises
        # NotFoundError when no alias row exists, and nothing creates an alias for this
        # model. What the platform DOES create is a provider model: `catalog-sync`
        # dispatches `syncInternalOnnxModels` for the seeded `internal` provider, which
        # writes PROVIDER_MODEL#internal#<id>. So {aliasId} traded a 422 for a 404 while
        # the model was registered the whole time. `{providerId, providerModelId}`
        # resolves that row directly, with no alias indirection to seed or keep in step.
        "model": {"providerId": SHOT_EMBED_PROVIDER_ID, "providerModelId": model_id},
        "async": False,
        "input": {
            "items": [
                {
                    "id": key,
                    "modality": "image",
                    "content": {"s3Uri": f"s3://{bucket}/{key}"},
                }
                for key in frame_keys
            ]
        },
        # The ONLY place the calibrated geometry is decided. See the module docstring.
        "options": embed_request_options(),
    }


def parse_embed_response(
    payload: dict[str, Any], frame_keys: list[str]
) -> tuple[list[list[float]], dict[str, Any]]:
    """Extract embeddings in REQUEST order, plus the diagnostics worth keeping.

    Reassembles by id, not by position. The route preserves order, but this pipeline's
    every distance is between consecutive frames — so a single misalignment does not
    error, it invents boundaries where the sequence jumped and misses the real ones. An
    id-keyed lookup makes that failure unrepresentable.

    Returns:
        ``(embeddings, diagnostics)`` where ``embeddings[i]`` belongs to
        ``frame_keys[i]``.

    Raises:
        ShotEmbedError: On a missing embedding, a wrong width, or a spilled response.
            The spill case is refused rather than followed: at 384 dimensions and a
            256-item cap the response is ~2 MB and never spills, so a
            ``resultArtifact`` means something about the contract changed — and reading
            it blind would be guessing at a shape this node has never seen.
    """
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

    if "resultArtifact" in data:
        raise ShotEmbedError(
            "the embed response spilled to an artifact. At 384 dimensions and a "
            f"{MAX_EMBED_BATCH}-item cap the inline response is about 2 MB and never "
            "spills, so this means the model width or the cap changed. Read the "
            "artifact deliberately rather than by accident."
        )

    rows = data.get("embeddings")
    if not isinstance(rows, list):
        raise ShotEmbedError("embed response carries no 'embeddings' list")

    by_id: dict[str, list[float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = row.get("id")
        vector = row.get("embedding")
        if isinstance(item_id, str) and isinstance(vector, list):
            by_id[item_id] = [float(v) for v in vector]

    embeddings: list[list[float]] = []
    for key in frame_keys:
        vector = by_id.get(key)
        if vector is None:
            raise ShotEmbedError(
                f"no embedding returned for frame {key!r}. Refusing to continue: the "
                "distances are between CONSECUTIVE frames, so a missing one silently "
                "moves every boundary after it."
            )
        if len(vector) != EXPECTED_DIMENSION:
            raise ShotEmbedError(
                f"frame {key!r} returned a {len(vector)}-dimensional embedding, expected "
                f"{EXPECTED_DIMENSION}. These vectors are sized for an index; storing a "
                "different width corrupts it undetectably."
            )
        embeddings.append(vector)

    diagnostics = (
        data.get("diagnostics") if isinstance(data.get("diagnostics"), dict) else {}
    )
    return embeddings, {
        # Carried forward so `shot-detect` can name black frames without re-deriving
        # them, and so the artifact version rides in provenance rather than being
        # inferred from the deploy date.
        "black_frames": list(diagnostics.get("blackFrames") or []),
        "model_version": diagnostics.get("modelVersion"),
        "geometry": diagnostics.get("geometry"),
        "dimension": data.get("dimension") or EXPECTED_DIMENSION,
    }


#: Env var carrying the Models Service base URL. Same shape the face nodes use for the
#: Entity Service, and required rather than defaulted for the same reason: a guessed
#: endpoint fails with a DNS error that names nothing about the wiring.
ENV_MODELS_URL = "MODELS_SERVICE_URL"


def _models_url() -> str:
    url = os.environ.get(ENV_MODELS_URL) or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise ShotEmbedError(
            f"{ENV_MODELS_URL} is required. Shot detection embeds frames through the "
            "Models Service rather than loading the model itself, so without the "
            "endpoint there is nothing to call."
        )
    return url.rstrip("/")


def _map_item(data: dict[str, Any]) -> dict[str, Any]:
    """The single batch descriptor inside a ``map-items`` chunk, or ``data`` unchanged.

    A Map chunk's input document is
    ``{items, chunk_index, chunk_id, chunk_key, item_range, map_run_id}`` — the batch is
    inside ``items``, NOT at the top level. Reading the document as though it were the batch
    is the mistake `face-detect._chunk_window` was written to fix and `extract-frames`
    repeated; this node repeated it too, failing every fan-out invocation with "no frameKeys
    on this map item" while `shot-plan`'s batches were perfectly well-formed. Found on a live
    run, immediately after the extraction fan-out and shot-plan both started working.

    A chunk carrying more than one batch is REFUSED rather than partly processed: this node
    embeds one batch per invocation and keys its artifact on the batch's first coarse index,
    so a chunk of three would embed the first and drop two — and `shot-detect` reassembles by
    that index, so the missing vectors would move every boundary after the gap.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return data
    if len(items) != 1:
        raise ShotEmbedError(
            f"this chunk carries {len(items)} batches; shot-embed embeds exactly one per "
            "invocation, so set the map-items chunking to {strategy: size, chunk_size: 1}"
        )
    item = items[0]
    if not isinstance(item, dict):
        raise ShotEmbedError(
            f"map item must be an object, got {type(item).__name__}; shot-plan emits one "
            "batch descriptor per item"
        )
    return item


def _resolve_batch(
    config: dict[str, Any], data: dict[str, Any]
) -> tuple[list[str], int, str]:
    """Pull this invocation's batch out of the map item.

    Presence is tested with ``isinstance``, not truthiness. An EMPTY list is a distinct
    condition from an absent one — it means the plan produced a batch with no frames,
    which is a wiring fault worth naming — and ``or`` would collapse the two and fall
    through to the "no batch" message, sending a reader to look for a missing key that is
    actually present.
    """
    item = _map_item(data)
    for source in (config, item):
        keys = source.get("frameKeys")
        if not isinstance(keys, list):
            keys = source.get("frame_keys")
        if isinstance(keys, list):
            first = source.get("firstCoarseIndex")
            if first is None:
                first = source.get("first_coarse_index")
            bucket = source.get("bucket") or config.get("bucket") or item.get("bucket")
            if not isinstance(bucket, str) or not bucket:
                raise ShotEmbedError(
                    "the batch carries no bucket. shot-plan emits it on every batch; a "
                    "batch without one has been reshaped in between."
                )
            return [str(k) for k in keys], int(first or 0), bucket
    raise ShotEmbedError(
        "no frameKeys on this map item. shot-embed is the map-items target of shot-plan "
        "and expects one batch descriptor per invocation."
    )


@node_handler
def handler(context: NodeContext, node_input: NodeInput) -> NodeOutput:
    """Embed one batch through the Models Service and write it as an artifact."""
    # Config lives on the CONTEXT, not the input: `NodeInput` carries only `data`,
    # `source_instance_id`, `source_handle` and `artifacts`. Reading it off the input
    # raised "'NodeInput' object has no attribute 'config'" on every real invocation.
    config = context.config or {}
    data = node_input.data if isinstance(node_input.data, dict) else {}

    frame_keys, first_coarse_index, bucket = _resolve_batch(config, data)
    request = build_embed_request(frame_keys, bucket=bucket)

    response = context.http.post(f"{_models_url()}/v1/models/embed", json=request)
    status = getattr(response, "status_code", 500)
    if status >= 300:
        raise ShotEmbedError(
            f"embedding failed (HTTP {status}) for a batch of {len(frame_keys)} frames "
            f"starting at coarse index {first_coarse_index}. Refusing to continue with a "
            "partial sequence: the distances are between consecutive frames, so a gap "
            "moves every boundary after it."
        )

    embeddings, diagnostics = parse_embed_response(response.json(), frame_keys)

    artifact = write_artifact(
        context.s3.client,
        bucket=context.data_bucket,
        tenant_id=context.tenant_id,
        run_id=context.node_run_id,
        stage="shot-embed",
        items=[
            {
                # The GLOBAL coarse index, not the position within this batch. This is
                # what lets `shot-detect` reassemble an unordered fan-out — map-items
                # makes no ordering promise, and positional reassembly of an unordered
                # result is how every frame after the first gap lands on the wrong shot.
                "coarse_index": first_coarse_index + offset,
                "frame_key": key,
                "embedding": vector,
            }
            for offset, (key, vector) in enumerate(
                zip(frame_keys, embeddings, strict=True)
            )
        ],
        # `producer` is the manifest's free-form record; there is no `metadata` parameter.
        # `first_coarse_index` and `black_frames` are ALSO on this node's own output, and
        # that is the copy `shot-detect` reads — it takes them from the chunk's output
        # document, not from here, because the map manifest hands it output documents.
        producer={
            "node_id": context.node_id,
            "version": context.version,
            "first_coarse_index": first_coarse_index,
            "item_count": len(frame_keys),
            "dimension": diagnostics["dimension"],
            "model_id": SHOT_EMBED_MODEL_ID,
            "model_version": diagnostics["model_version"],
            "geometry": diagnostics["geometry"],
            "black_frames": diagnostics["black_frames"],
        },
        attempt=f"b{first_coarse_index}",
    )

    logger.info(
        "shot batch embedded",
        extra={
            "item_count": len(frame_keys),
            "first_coarse_index": first_coarse_index,
            "model_version": diagnostics["model_version"],
            "black_frame_count": len(diagnostics["black_frames"]),
        },
    )

    return NodeOutput(
        data=build_output_data(
            artifact=artifact,
            first_coarse_index=first_coarse_index,
            item_count=len(frame_keys),
            diagnostics=diagnostics,
        )
    )


def build_output_data(
    *,
    artifact: Any,
    first_coarse_index: int,
    item_count: int,
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    """Assemble the node's output payload.

    A separate function so the SERIALIZATION is testable without a NodeContext, an S3
    client or an HTTP round trip. It was not, and the consequence was a whole-run failure
    after every batch had already embedded: `embeddings` carried the `ArtifactReference`
    DATACLASS, which is not JSON-serializable, so it travelled to `shot-detect` as its
    repr — the literal string ``ArtifactReference(uri='s3://...', schema_version=1, ...)``
    — and `shot-detect` refused it with ``Not an s3:// URI``.

    `to_payload()["artifact"]` — the BARE block, which is what every other node emits
    (`face-detect`, `face-plan`, `face-resolve`, `face-cluster` all do exactly this) and
    what a pipeline template can address: `shot-detection-pipeline` 1.2.0 reads
    `{{nodes.shot_detect.output.shots.uri}}`, so the reference has to expose `uri` at its
    top level. `read_artifact` accepts it bare or wrapped via
    `ArtifactReference.from_payload`.
    """
    return {
        "embeddings": artifact.to_payload()["artifact"],
        "first_coarse_index": first_coarse_index,
        "item_count": item_count,
        "dimension": diagnostics["dimension"],
        "model_version": diagnostics["model_version"],
        "black_frames": diagnostics["black_frames"],
    }
