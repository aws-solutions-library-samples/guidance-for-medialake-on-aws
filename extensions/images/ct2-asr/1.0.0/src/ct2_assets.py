"""Fetch and digest-verify a pinned CTranslate2 Whisper model directory into /tmp.

The same all-or-nothing discipline as ``onnx-asr``'s ``asr_assets``: a model directory
missing one member does not fail loudly on its own, it loads WRONG. Without
``preprocessor_config.json`` faster-whisper falls back to 80 mel bins where large-v3
needs 128; without ``tokenizer.json`` it tries to download one from the Hugging Face hub,
which a Lambda cannot reach and should not want to. So every member is required, fetched
to ``<name>.partial``, verified, and only then renamed into place.

Digests are verified on download only, not on a warm cache hit — /tmp is private to the
execution environment and re-hashing ~800 MB per invocation would cost more than the
download it protects.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Final

import model_bundle

#: Where the model directory lands. /tmp survives warm invocations.
CACHE_ROOT: Final = os.environ.get("CT2_MODEL_CACHE_DIR", "/tmp/ct2-model")

#: The bundle root the lambda-container driver passes. Its manifest
#: is verified against ``MEDIALAKE_BUNDLE_DIGEST`` by :func:`bundle_from_env`.
BUNDLE_ENV: Final = model_bundle.BUNDLE_URI_ENV

#: What ``faster_whisper.WhisperModel(model_dir)`` reads from a local directory.
REQUIRED_MEMBERS: Final[tuple[str, ...]] = (
    "model.bin",
    "config.json",
    "vocabulary.json",
    "tokenizer.json",
    "preprocessor_config.json",
)


class AssetConfigError(ValueError):
    """The bundle manifest is missing or malformed."""


class AssetIntegrityError(RuntimeError):
    """A fetched artifact does not match its pinned digest."""


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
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


def ensure_bundle(
    bundle: dict[str, dict[str, str]], *, s3_client: Any = None, cache_root: str | None = None
) -> str:
    """Fetch every member if absent, verify each digest, return the model DIRECTORY."""
    root = Path(cache_root or CACHE_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    for member, pin in bundle.items():
        final_path = root / member
        if final_path.exists():
            continue
        if s3_client is None:
            import boto3  # noqa: PLC0415 — absent from the test environment by design

            s3_client = boto3.client("s3")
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
    return str(root)
