"""Fetch and digest-verify the pinned Decider ONNX bundle into /tmp.

Same all-or-nothing discipline as ``ct2-asr``'s ``ct2_assets``: every member is required,
fetched to ``<name>.partial``, verified against the registry's sha256, then renamed into
place. A bundle missing a member does not fail loudly on its own — a decoder without its
external-data file fails inside ONNX Runtime with a message about a tensor, not about a
missing download — so completeness is checked here, up front, with every problem named.

Members are fetched CONCURRENTLY (bounded). The bundle is ~3.8 GB (decoder 1.5, embeddings
1.9, vision 0.37); a serial download would dominate the cold start.

Digests are verified on download only, not on a warm cache hit — /tmp is private to the
execution environment and re-hashing gigabytes per invocation would cost more than the
download it protects.
"""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final

import model_bundle

#: Where the bundle lands. /tmp survives warm invocations.
CACHE_ROOT: Final = os.environ.get("DECIDER_MODEL_CACHE_DIR", "/tmp/decider-model")
#: The bundle root the lambda-container driver passes. Its manifest
#: is verified against ``MEDIALAKE_BUNDLE_DIGEST`` by :func:`bundle_from_env`.
BUNDLE_ENV: Final = model_bundle.BUNDLE_URI_ENV
#: Everything the runtime opens. The graph files reference their ``*_data`` siblings by
#: relative location, so both halves must be present and side by side.
REQUIRED_MEMBERS: Final[tuple[str, ...]] = (
    "decoder_model_merged_q8.onnx",
    "decoder_model_merged_q8.onnx_data",
    "embed_tokens.onnx",
    "embed_tokens.onnx_data",
    "vision_encoder_q8.onnx",
    "vision_encoder_q8.onnx_data",
    "head.npy",
    "decider_config.json",
    "tokenizer.json",
)
#: Parallelism for the fetch. Lambda's network is the bound, not CPU; four streams
#: saturate it on a 10 GB function without starving the runtime's own start.
FETCH_WORKERS: Final = 4


class AssetConfigError(ValueError):
    """The bundle manifest is missing or malformed."""


class AssetIntegrityError(RuntimeError):
    """A fetched artifact does not match its pinned digest."""


def sha256_file(path: str | Path, *, chunk_size: int = 8 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise AssetConfigError(f"artifact URI must be an s3:// URI, got {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise AssetConfigError(f"artifact URI must include a bucket and a key, got {uri!r}")
    return bucket, key


def bundle_from_env(
    env: dict[str, str] | None = None, *, s3_client: Any = None
) -> dict[str, dict[str, str]]:
    """The verified bundle's pins, checked for this runner.

    The only trust anchor is ``MEDIALAKE_BUNDLE_DIGEST``: :func:`model_bundle.pins_from_env`
    reads the canonical ``_bundle.json`` under ``MEDIALAKE_BUNDLE_URI`` and refuses one
    that does not hash to it. :func:`ensure_bundle` then checks every file it downloads.
    """
    source = env if env is not None else dict(os.environ)
    try:
        parsed = model_bundle.pins_from_env(source, s3_client=s3_client)
    except model_bundle.BundleVerificationError as exc:
        raise AssetConfigError(f"the model bundle cannot be verified: {exc}") from exc
    return validate_bundle(parsed)


def validate_bundle(parsed: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Parse the manifest and report EVERY missing member at once."""
    if not isinstance(parsed, dict) or not parsed:
        raise AssetConfigError("the model bundle lists no files")
    problems: list[str] = []
    bundle: dict[str, dict[str, str]] = {}
    for member in REQUIRED_MEMBERS:
        entry = parsed.get(member)
        if not isinstance(entry, dict):
            problems.append(f"{member}: missing")
            continue
        uri, digest = entry.get("s3Uri"), entry.get("sha256")
        if not uri:
            problems.append(f"{member}: no s3Uri")
        if not digest:
            problems.append(f"{member}: no sha256")
        if uri and digest:
            bundle[member] = {"s3Uri": str(uri), "sha256": str(digest)}
    if problems:
        raise AssetConfigError(f"{BUNDLE_ENV} is incomplete: " + "; ".join(problems))
    return bundle


def _fetch_one(root: Path, member: str, pin: dict[str, str], s3_client: Any) -> None:
    final_path = root / member
    if final_path.exists():
        return
    bucket, key = parse_s3_uri(pin["s3Uri"])
    staging = root / f"{member}.partial"
    s3_client.download_file(bucket, key, str(staging))
    actual = sha256_file(staging)
    if actual != pin["sha256"]:
        staging.unlink(missing_ok=True)
        raise AssetIntegrityError(
            f"{member} digest mismatch: expected {pin['sha256']}, got {actual}. Refusing "
            "to load an artifact that is not the reviewed one."
        )
    staging.rename(final_path)


def ensure_bundle(
    bundle: dict[str, dict[str, str]], *, s3_client: Any = None, cache_root: str | None = None
) -> str:
    """Fetch every absent member (concurrently), verify each digest, return the DIRECTORY."""
    root = Path(cache_root or CACHE_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    missing = {m: p for m, p in bundle.items() if not (root / m).exists()}
    if missing:
        if s3_client is None:
            import boto3  # noqa: PLC0415 — absent from the test environment by design

            s3_client = boto3.client("s3")
        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            futures = [pool.submit(_fetch_one, root, m, p, s3_client) for m, p in missing.items()]
            for future in futures:
                future.result()  # re-raises the first integrity/config error
    return str(root)
