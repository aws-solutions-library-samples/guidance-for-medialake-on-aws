"""ONNX inference Lambda — ONE image serving EVERY model.

This is the handler half of the ONNX platform. It knows how to download a model, size a
session and run a batch; it knows nothing about *which* model. Every model-specific
fact — the S3 location, the digest, the graph's input and output names, the input shape
— arrives as environment configuration written by the publish step from the
``ONNX_MODELS`` registry.

That separation is the entire point of this image: **adding a model is one registry entry and
one construct call — no image build, no new node, no Dockerfile.** A model constant
anywhere in this file would make that sentence false, so there is none.

Cold-start caching
------------------
The model is downloaded to ``/tmp`` on first use and reused across invocations in the
same execution environment. At 88 MB in-region that is roughly a second, amortised over
the thousands of frames a single window embeds. The cache is keyed by resolved model
path, and the digest is re-verified after download — a truncated or swapped object is
otherwise a silent source of wrong embeddings, which is the failure mode that is
hardest to notice, because inference still succeeds and still returns 384 numbers.

What is NOT verifiable outside the built image
----------------------------------------------
Anything touching ``onnxruntime`` or a real S3 object. So the parts that carry the
decisions — digest verification, request validation, batching limits, the response
envelope — are pure functions of their arguments, and the ONNX call is a thin edge.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
import preprocess

#: Where a downloaded model is cached. Lambda gives /tmp per execution environment, so
#: this is a cache with exactly the right lifetime — it dies with the sandbox.
MODEL_CACHE_DIR = "/tmp/onnx-models"  # noqa: S108 — Lambda's only writable path

#: Hard ceiling on items in one request. Matches the Models Service cap so a caller
#: cannot discover a different limit depending on which side rejects first.
MAX_BATCH_ITEMS = 256

#: The dynamic-axis sentinel, matching ``constants.DYNAMIC_DIM`` on the publish side.
#: One named thing rather than a bare -1 appearing in two files with no link.
DYNAMIC_DIM = -1

#: The settings :func:`model_config` validates. :func:`model_config_from_env` resolves them
#: from what the lambda-container driver passes: the model id
#: (``AUDIO_MODEL_ID``), the graph's location and SHA-256 from the bundle manifest verified
#: against ``MEDIALAKE_BUNDLE_DIGEST``, and the package's reviewed ``spec.embedding`` contract
#: (``MEDIALAKE_MODEL_CONTRACT``).
ENV_MODEL_ID = "ONNX_MODEL_ID"
ENV_MODEL_S3_URI = "ONNX_MODEL_S3_URI"
ENV_MODEL_SHA256 = "ONNX_MODEL_SHA256"
ENV_INPUT_NAME = "ONNX_INPUT_NAME"
ENV_OUTPUT_NAME = "ONNX_OUTPUT_NAME"
ENV_INPUT_SHAPE = "ONNX_INPUT_SHAPE"
ENV_OUTPUT_DIM = "ONNX_OUTPUT_DIM"

_SESSION_LOCK = threading.Lock()
_SESSION_CACHE: dict[str, Any] = {}


class InferenceRequestError(ValueError):
    """A caller-fixable problem: bad shape, too many items, missing field.

    Distinct from a model or infrastructure failure because the two need opposite
    responses — a request error must not be retried, and a download failure must.
    """


class ModelIntegrityError(RuntimeError):
    """The downloaded artifact does not match its pinned digest.

    Never retried and never tolerated. A digest mismatch means the bytes about to be
    loaded are not the bytes that were reviewed, and inference on the wrong model
    succeeds — returning embeddings that are simply wrong, in a way nothing downstream
    can detect.
    """


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/key`` into ``(bucket, key)``.

    Raises:
        InferenceRequestError: If the URI is not an ``s3://`` URI with a key. A
            bucket-only URI would otherwise become a ``GetObject`` with an empty key
            and an error that names neither the model nor the parameter.
    """
    if not uri.startswith("s3://"):
        raise InferenceRequestError(f"model URI must be an s3:// URI, got {uri!r}")
    remainder = uri[len("s3://") :]
    bucket, _, key = remainder.partition("/")
    if not bucket or not key:
        raise InferenceRequestError(f"model URI must include a bucket and a key, got {uri!r}")
    return bucket, key


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Digest a file in chunks.

    Chunked because the model does not need to be in memory twice on a function whose
    memory is also the thing that determines its CPU entitlement.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def verify_digest(path: str | Path, expected_sha256: str) -> None:
    """Re-verify a downloaded artifact against its pinned digest.

    The release job already verified the upstream fetch. This is the second check, on
    the copy that will actually be loaded — the one the first check does not cover.

    Raises:
        ModelIntegrityError: On mismatch, naming both digests. An error that says only
            "integrity check failed" makes the next question ("which one is wrong?")
            unanswerable from the log.
    """
    actual = sha256_file(path)
    if actual != expected_sha256:
        raise ModelIntegrityError(
            f"model artifact digest mismatch: expected {expected_sha256}, got {actual}. "
            "The artifact at this location is not the reviewed artifact — refusing to "
            "load it. Re-publish the model rather than updating the pin."
        )


def parse_input_shape(raw: str) -> tuple[int | None, ...]:
    """Parse the published shape, turning ``-1`` back into a dynamic axis.

    The inverse of ``OnnxModel.input_shape_param``. Kept as an explicit function with
    its own tests because a silent misparse here becomes a batch that binds without
    error and produces garbage.
    """
    if not raw.strip():
        raise InferenceRequestError("input shape is empty")
    dims: list[int | None] = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            raise InferenceRequestError(f"input shape has an empty dimension: {raw!r}")
        try:
            value = int(text)
        except ValueError:
            raise InferenceRequestError(
                f"input shape dimensions must be integers, got {text!r} in {raw!r}"
            ) from None
        if value == DYNAMIC_DIM:
            dims.append(None)
        elif value <= 0:
            raise InferenceRequestError(
                f"input shape dimensions must be positive or -1 (dynamic), got {value}"
            )
        else:
            dims.append(value)
    return tuple(dims)


def validate_batch(items: list[Any], expected_shape: tuple[int | None, ...]) -> None:
    """Check a request's batch before any model is loaded.

    Validating first means a malformed request costs nothing — no download, no session,
    no /tmp write. It also means the error names the request rather than surfacing as an
    ONNX bind failure several layers down.

    Raises:
        InferenceRequestError: Empty batch, over the cap, or an item whose shape does
            not match the model's non-dynamic dimensions.
    """
    if not items:
        raise InferenceRequestError("batch is empty — nothing to embed")
    if len(items) > MAX_BATCH_ITEMS:
        raise InferenceRequestError(
            f"batch has {len(items)} items, over the {MAX_BATCH_ITEMS} cap. Split the "
            "request; the cap exists because one invocation's memory is also its CPU "
            "entitlement."
        )
    # The leading axis is the batch and is expected to be dynamic; every later axis is
    # a property of the model and must match exactly.
    per_item_shape = expected_shape[1:]
    for index, item in enumerate(items):
        shape = _shape_of(item)
        if shape is None:
            continue
        if len(shape) != len(per_item_shape):
            raise InferenceRequestError(
                f"item {index} has {len(shape)} dimensions, model expects "
                f"{len(per_item_shape)} per item {per_item_shape}"
            )
        for axis, (actual, expected) in enumerate(zip(shape, per_item_shape, strict=True)):
            if expected is not None and actual != expected:
                raise InferenceRequestError(
                    f"item {index} axis {axis} is {actual}, model expects {expected}"
                )


def _shape_of(item: Any) -> tuple[int, ...] | None:
    """Best-effort shape of a batch item, without requiring numpy.

    Returns ``None`` when the shape cannot be determined, because a validator that
    guesses is worse than one that defers: the ONNX bind will reject a genuinely
    malformed item anyway, and a wrong guess here rejects a valid one.
    """
    shape = getattr(item, "shape", None)
    if shape is not None:
        return tuple(int(dim) for dim in shape)
    if isinstance(item, list):
        dims: list[int] = []
        cursor: Any = item
        while isinstance(cursor, list):
            dims.append(len(cursor))
            cursor = cursor[0] if cursor else None
        return tuple(dims)
    return None


def validate_references(references: Any) -> list[str]:
    """Check the request's frame references before any model is loaded.

    Validating first means a malformed request costs nothing — no download, no session,
    no /tmp write — and the error names the request rather than surfacing as an S3 or
    ONNX failure several layers down.

    Raises:
        InferenceRequestError: Not a list, empty, over the cap, or an entry that is not
            an ``s3://bucket/key`` URI.
    """
    if not isinstance(references, list):
        raise InferenceRequestError(
            "event must carry a 'references' list of s3:// frame URIs; got "
            f"{type(references).__name__}"
        )
    if not references:
        raise InferenceRequestError("references is empty — nothing to embed")
    if len(references) > MAX_BATCH_ITEMS:
        raise InferenceRequestError(
            f"request has {len(references)} references, over the {MAX_BATCH_ITEMS} cap. "
            "Split the request; the cap exists because one invocation's memory is also "
            "its CPU entitlement."
        )
    for index, reference in enumerate(references):
        if not isinstance(reference, str):
            raise InferenceRequestError(
                f"reference {index} is {type(reference).__name__}, expected an s3:// URI"
            )
        parse_frame_uri(reference, index)
    return list(references)


def parse_frame_uri(uri: str, index: int) -> tuple[str, str]:
    """Split a frame ``s3://bucket/key``, with the item index in any error.

    Separate from :func:`parse_s3_uri` only for the message: that one says "model URI",
    and a caller debugging frame 137 of a window is not helped by being told the model
    URI is wrong.
    """
    if not uri.startswith("s3://"):
        raise InferenceRequestError(f"reference {index} must be an s3:// URI, got {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise InferenceRequestError(
            f"reference {index} must include a bucket and a key, got {uri!r}"
        )
    return bucket, key


def resolve_geometry(requested: Any) -> str:
    """Resolve the preprocessing geometry, defaulting to the calibrated one.

    An unknown value is REFUSED rather than defaulted. Silently substituting
    ``letterbox`` for a typo would return embeddings the caller believes are in a
    different geometry, and substituting the typo's intent is impossible.
    """
    if requested is None or requested == "":
        return preprocess.GEOMETRY_LETTERBOX
    if not isinstance(requested, str) or requested not in preprocess.GEOMETRIES:
        raise InferenceRequestError(
            f"unknown geometry {requested!r}; expected one of "
            f"{', '.join(preprocess.GEOMETRIES)}. Note that only "
            f"{preprocess.GEOMETRY_LETTERBOX!r} is calibrated — the others are accepted "
            "and de-calibrate every distance threshold downstream."
        )
    return requested


MODEL_ID_ENV = "AUDIO_MODEL_ID"
CONTRACT_ENV = "MEDIALAKE_MODEL_CONTRACT"


def model_config_from_env(
    env: dict[str, str] | None = None, *, s3_client: Any = None
) -> dict[str, Any]:
    """Resolve the settings from the driver's environment and the verified bundle.

    Raises:
        RuntimeError: When the bundle cannot be verified, holds no single ``.onnx`` graph,
            or the contract is missing or malformed.
    """
    import model_bundle  # noqa: PLC0415 — copied beside this file by the Dockerfile

    source = os.environ if env is None else env
    try:
        pins = model_bundle.pins_from_env(source, s3_client=s3_client)
    except model_bundle.BundleVerificationError as exc:
        raise RuntimeError(f"the model bundle cannot be verified: {exc}") from exc
    graphs = [m for m in pins if m.endswith(".onnx")]
    if len(graphs) != 1:
        raise RuntimeError(f"the model bundle must hold exactly one .onnx graph, got {graphs}")
    try:
        contract = json.loads(source.get(CONTRACT_ENV) or "")
        shape = ",".join(str(DYNAMIC_DIM if d is None else d) for d in contract["input_shape"])
        settings = {
            ENV_MODEL_ID: str(source.get(MODEL_ID_ENV) or ""),
            ENV_MODEL_S3_URI: pins[graphs[0]]["s3Uri"],
            ENV_MODEL_SHA256: pins[graphs[0]]["sha256"],
            ENV_INPUT_NAME: str(contract["input_name"]),
            ENV_OUTPUT_NAME: str(contract["output_name"]),
            ENV_INPUT_SHAPE: shape,
            ENV_OUTPUT_DIM: str(contract["output_dim"]),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"{CONTRACT_ENV} is not the package's embedding contract: {exc}"
        ) from exc
    return model_config(settings)


def model_config(source: dict[str, str]) -> dict[str, Any]:
    """Validate the model's identity and calling convention.

    Raises:
        RuntimeError: If any required variable is missing, naming all of the missing
            ones at once. Reporting them one at a time turns a single wiring mistake
            into as many deploy-and-retry cycles as there are variables.
    """
    required = {
        "model_id": ENV_MODEL_ID,
        "s3_uri": ENV_MODEL_S3_URI,
        "sha256": ENV_MODEL_SHA256,
        "input_name": ENV_INPUT_NAME,
        "output_name": ENV_OUTPUT_NAME,
        "input_shape": ENV_INPUT_SHAPE,
    }
    missing = sorted(var for var in required.values() if not source.get(var))
    if missing:
        raise RuntimeError(
            f"ONNX inference function is missing required configuration: {missing}. "
            "The lambda-container driver passes the model id and the package's embedding "
            "contract, and the graph's pin comes from the verified bundle; a missing one "
            "means the Deployment was created without them."
        )
    config: dict[str, Any] = {key: source[var] for key, var in required.items()}
    config["input_shape"] = parse_input_shape(config["input_shape"])
    output_dim = source.get(ENV_OUTPUT_DIM)
    config["output_dim"] = int(output_dim) if output_dim else None
    return config


# =============================================================================
# The infrastructure edge — everything above this line is pure and tested.
# =============================================================================


def ensure_model(config: dict[str, Any], *, s3_client: Any = None) -> str:
    """Download the model to ``/tmp`` if absent, verify its digest, return the path.

    Idempotent per execution environment: the second call finds the file and skips the
    download, which is the intended caching. The digest is verified on DOWNLOAD
    only, not on cache hit — re-hashing 88 MB on every invocation would cost more than
    the download it is protecting, and /tmp is not writable by anything else.

    The download goes to a temporary name and is renamed only after verification, so a
    failed or partial download can never be mistaken for a cached model by the next
    invocation. Without that, one truncated download poisons the sandbox for its
    lifetime.
    """
    bucket, key = parse_s3_uri(config["s3_uri"])
    cache_dir = Path(MODEL_CACHE_DIR) / config["model_id"]
    cache_dir.mkdir(parents=True, exist_ok=True)
    final_path = cache_dir / "model.onnx"
    if final_path.exists():
        return str(final_path)

    if s3_client is None:
        import boto3  # noqa: PLC0415 — absent from the test environment by design

        s3_client = boto3.client("s3")

    staging_path = cache_dir / "model.onnx.partial"
    s3_client.download_file(bucket, key, str(staging_path))
    try:
        verify_digest(staging_path, config["sha256"])
    except ModelIntegrityError:
        staging_path.unlink(missing_ok=True)
        raise
    staging_path.rename(final_path)
    return str(final_path)


def get_session(config: dict[str, Any], context: Any = None, *, s3_client: Any = None) -> Any:
    """Return a cached ONNX session for this model, creating it on first use.

    Locked because Lambda can invoke concurrently within one execution environment for
    provisioned-concurrency and extension paths, and two threads racing to build the
    same session would each download and each hold a copy of the model's weights — on a
    function whose memory allocation is also its CPU entitlement.
    """
    model_id = config["model_id"]
    cached = _SESSION_CACHE.get(model_id)
    if cached is not None:
        return cached
    with _SESSION_LOCK:
        cached = _SESSION_CACHE.get(model_id)
        if cached is not None:
            return cached
        import ort_init  # noqa: PLC0415 — provided by the base image only

        model_path = ensure_model(config, s3_client=s3_client)
        session = ort_init.make_session(model_path, context)
        _SESSION_CACHE[model_id] = session
        return session


def fetch_frames(references: list[str], *, s3_client: Any = None) -> list[bytes]:
    """Download every referenced frame, in the caller's order.

    Order is the contract: the route maps `embeddings[i]` back to `input.items[i]`, so a
    reordering here would silently attach every embedding to the wrong frame — which for
    shot detection means boundaries at the wrong timecodes and no error anywhere.

    The function reads these under its OWN role. The route deliberately holds no
    `s3:GetObject`, so this is the only place frame bytes are read and the reference check
    the route performs is the actual boundary rather than a formality.
    """
    if s3_client is None:
        import boto3  # noqa: PLC0415 — absent from the test environment by design

        s3_client = boto3.client("s3")

    frames: list[bytes] = []
    for index, reference in enumerate(references):
        bucket, key = parse_frame_uri(reference, index)
        response = s3_client.get_object(Bucket=bucket, Key=key)
        frames.append(response["Body"].read())
    return frames


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """Embed a batch of frames named by S3 reference.

    Invoked directly by the Models Service's ``internal-lambda`` transport rather than
    through API Gateway, so the contract is a plain dict in and a plain dict out — no
    HTTP envelope, no API-shaped error body. A caller error and a model error are
    distinguished by ``errorType`` because they need opposite retry behaviour, and a
    transport that flattened both into "500" would make the difference unrecoverable.

    Expected event (matches ``InternalEmbedRequest`` in
    ``backend/src/models/infra/internal-lambda.ts``)::

        {"references": ["s3://bucket/key", ...],
         "geometry": "letterbox",
         "modelVersion": "1.0.0"}

    Returns::

        {"modelId": ..., "dim": 384, "count": N,
         "embeddings": [[...], ...],
         "blackFrames": ["s3://..."],
         "modelVersion": "1.0.0"}

    Keys are camelCase because the transport reads them that way. An earlier revision of
    this handler took preprocessed tensors under ``items`` and answered in snake_case —
    a contract that no caller spoke, so every live call failed on the first field.

    Embeddings are returned RAW, not L2-normalized. The reference normalizes only when
    computing distances, and `shots` does the same, so normalizing here would double-
    normalize a consumer that follows the reference and change nothing for one that does
    not — while making the stored vectors incomparable with the committed reference ones.
    """
    config = model_config_from_env()
    references = validate_references(event.get("references"))
    geometry = resolve_geometry(event.get("geometry"))

    requested_version = event.get("modelVersion")
    frames = fetch_frames(references)

    tensors: list[Any] = []
    black_frames: list[str] = []
    for reference, data in zip(references, frames, strict=True):
        tensor, is_black, _entropy = preprocess.preprocess_and_analyze(data, geometry)
        tensors.append(tensor)
        if is_black:
            black_frames.append(reference)

    session = get_session(config, context)
    outputs = [
        session.run([config["output_name"]], {config["input_name"]: batch})[0]
        for batch in preprocess.stack_batches(tensors)
    ]
    embeddings = np.concatenate(outputs).astype(np.float32)

    dim = int(embeddings.shape[-1])
    expected_dim = config.get("output_dim")
    if expected_dim is not None and dim != expected_dim:
        # Not a warning. The registry's output_dim is what any vector index was
        # created with, so a mismatch means these vectors cannot be stored — and
        # storing them anyway would corrupt an index in a way no read detects.
        raise ModelIntegrityError(
            f"model produced {dim}-dimensional embeddings but the registry declares "
            f"{expected_dim}. The published artifact and its registry entry disagree; "
            "one of them is wrong and neither should be used until that is resolved."
        )

    return {
        "modelId": config["model_id"],
        "dim": dim,
        "count": len(references),
        "embeddings": embeddings.tolist(),
        "blackFrames": black_frames,
        "modelVersion": requested_version or None,
    }
