"""Fetch and digest-verify the six pinned Whisper artifacts into /tmp.

The multi-artifact generalisation of ``onnx-inference``'s ``ensure_model``. That one
hardcodes a single ``model.onnx``; a Whisper bundle is two ONNX graphs plus four JSON
files, each with its own pin, so the download/verify/rename dance is a loop over named
members.

THE BUNDLE IS ALL-OR-NOTHING, and that is the reason this is not just a for-loop around
the existing helper. An endpoint that loaded the encoder and half the configs would
start, answer, and be wrong — the front end would use default geometry and the decoder
would use guessed token ids. So a missing or mismatched member fails the whole load and
names itself, rather than degrading.

Digests are verified ON DOWNLOAD ONLY, not on cache hit — the same trade
``onnx-inference`` documents: re-hashing ~240 MB on every warm invocation would cost far
more than the download it protects, and /tmp is private to the execution environment.

"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Final

import model_bundle

#: Where the bundle lands. /tmp is the only writable path in a Lambda sandbox and it
#: survives across warm invocations, which is what makes the cache-hit path free.
CACHE_ROOT: Final = os.environ.get("ASR_MODEL_CACHE_DIR", "/tmp/asr-model")

#: The bundle root the lambda-container driver passes. Its manifest
#: is verified against ``MEDIALAKE_BUNDLE_DIGEST`` by :func:`bundle_from_env`.
BUNDLE_ENV: Final = model_bundle.BUNDLE_URI_ENV

#: The members the runner cannot work without, checked at load rather than at first use.
#: A KeyError three layers into the decode loop is a much worse error message than this.
REQUIRED_MEMBERS: Final[tuple[str, ...]] = (
    "encoder_model_int8.onnx",
    "decoder_model_merged_int8.onnx",
    "preprocessor_config.json",
    "config.json",
    "generation_config.json",
    "tokenizer.json",
)


class AssetConfigError(ValueError):
    """The bundle manifest is missing or malformed."""


class AssetIntegrityError(RuntimeError):
    """A fetched artifact does not match its pinned digest."""


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Digest a file in chunks, so a 150 MB graph is never in memory twice."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """``s3://bucket/key`` to ``(bucket, key)``."""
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
    """Parse and validate the bundle manifest, naming every problem at once.

    Every missing member is reported in one error rather than one per redeploy: a
    partially-wired construct is a single fix, and discovering it six times is six cold
    starts.
    """
    if not isinstance(parsed, dict) or not parsed:
        raise AssetConfigError("the model bundle lists no files")

    problems: list[str] = []
    bundle: dict[str, dict[str, str]] = {}
    for member in REQUIRED_MEMBERS:
        entry = parsed.get(member)
        if not isinstance(entry, dict):
            problems.append(f"{member}: missing")
            continue
        uri = entry.get("s3Uri") or entry.get("s3_uri")
        digest = entry.get("sha256")
        if not uri:
            problems.append(f"{member}: no s3Uri")
        if not digest:
            problems.append(f"{member}: no sha256")
        if uri and digest:
            bundle[member] = {"s3Uri": str(uri), "sha256": str(digest)}
    if problems:
        raise AssetConfigError(
            f"{BUNDLE_ENV} is incomplete — the bundle is all-or-nothing because a "
            "partial load produces confident wrong output: " + "; ".join(problems)
        )
    return bundle


def ensure_bundle(
    bundle: dict[str, dict[str, str]], *, s3_client: Any = None, cache_root: str | None = None
) -> dict[str, str]:
    """Fetch every member if absent, verify each digest, return local paths.

    Each download goes to ``<name>.partial`` and is renamed only after its digest
    verifies, so a truncated fetch can never be mistaken for a cached artifact by the
    next invocation — one bad download would otherwise poison the sandbox for its life.
    """
    root = Path(cache_root or CACHE_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}

    for member, pin in bundle.items():
        final_path = root / member
        if final_path.exists():
            paths[member] = str(final_path)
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
                f"{member} digest mismatch: expected {pin['sha256']}, got {actual}. "
                "The artifact at this location is not the reviewed artifact — refusing "
                "to load it. Re-publish the bundle rather than updating the pin."
            )
        staging.rename(final_path)
        paths[member] = str(final_path)

    return paths


def load_json_member(paths: dict[str, str], member: str) -> dict[str, Any]:
    """Read one verified JSON member."""
    with open(paths[member], encoding="utf-8") as handle:
        loaded = json.load(handle)
    if not isinstance(loaded, dict):
        raise AssetConfigError(f"{member} must contain a JSON object")
    return loaded
