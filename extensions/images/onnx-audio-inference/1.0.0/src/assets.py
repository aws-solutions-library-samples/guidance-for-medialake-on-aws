"""Fetch and digest-verify a model's pinned artifacts into /tmp.

Generalises ``onnx-asr``'s ``asr_assets`` in exactly one way: the required member list
is DISCOVERED from the bundle rather than hardcoded, because this image serves more
than one model and their member names differ (``segmentation_int8.onnx`` versus
``embedding_int8.onnx``). What is required is structural instead — exactly one
``.onnx`` graph and a ``preprocessor_config.json`` — and that structure is what the
handler dispatches on.

THE BUNDLE IS ALL-OR-NOTHING. A function that loaded the graph but not the
preprocessor config would start, answer, and be wrong: it would fall back to some
default front end, and a wrong front end produces confident wrong numbers rather than
an error (see ``fbank``'s module docstring). So a missing or mismatched member fails
the whole load and names itself.

Digests are verified ON DOWNLOAD ONLY, not on cache hit — the same trade
``onnx-inference`` documents. Re-hashing on every warm invocation would cost more than
the download it protects, and /tmp is private to the execution environment.

"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Final

import model_bundle

#: Where the bundle lands. /tmp is a Lambda sandbox's only writable path and it
#: survives warm invocations, which is what makes the cache-hit path free.
CACHE_ROOT: Final = os.environ.get("AUDIO_MODEL_CACHE_DIR", "/tmp/audio-model")  # noqa: S108

#: The bundle root the lambda-container driver passes. Its manifest
#: is verified against ``MEDIALAKE_BUNDLE_DIGEST`` by :func:`bundle_from_env`.
BUNDLE_ENV: Final = model_bundle.BUNDLE_URI_ENV

#: The config that decides the front end. Required for every model this image serves —
#: it is the dispatch key, so its absence is not recoverable.
PREPROCESSOR_MEMBER: Final = "preprocessor_config.json"

_ONNX_SUFFIX: Final = ".onnx"


class AssetConfigError(ValueError):
    """The bundle manifest is missing, malformed, or not a shape this image serves."""


class AssetIntegrityError(RuntimeError):
    """A fetched artifact does not match its pinned digest."""


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Digest a file in chunks, so a large graph is never in memory twice."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise AssetConfigError(f"not an s3:// URI: {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise AssetConfigError(f"s3 URI missing bucket or key: {uri!r}")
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

    Reporting all problems in one error rather than one per redeploy: a partially
    wired construct is a single fix, and discovering it member by member is a cold
    start each time.
    """
    if not isinstance(parsed, dict) or not parsed:
        raise AssetConfigError("the model bundle lists no files")

    problems: list[str] = []
    bundle: dict[str, dict[str, str]] = {}
    for member, entry in parsed.items():
        if not isinstance(entry, dict):
            problems.append(f"{member}: not an object")
            continue
        uri = entry.get("s3Uri") or entry.get("s3_uri")
        digest = entry.get("sha256")
        if not uri:
            problems.append(f"{member}: no s3Uri")
        if not digest:
            problems.append(f"{member}: no sha256")
        if uri and digest:
            bundle[str(member)] = {"s3Uri": str(uri), "sha256": str(digest)}

    graphs = [m for m in bundle if m.endswith(_ONNX_SUFFIX)]
    if len(graphs) != 1:
        problems.append(
            f"expected exactly one {_ONNX_SUFFIX} member, found {len(graphs)}: "
            f"{sorted(graphs)}. This image runs one graph per function; two would make "
            "the choice implicit."
        )
    if PREPROCESSOR_MEMBER not in bundle:
        problems.append(
            f"{PREPROCESSOR_MEMBER} is required — it names the feature extractor, and "
            "guessing the front end produces confident wrong output rather than an error"
        )

    if problems:
        raise AssetConfigError(
            f"{BUNDLE_ENV} is unusable — the bundle is all-or-nothing because a partial "
            "load answers with wrong numbers: " + "; ".join(sorted(problems))
        )
    return bundle


def graph_member(bundle: dict[str, dict[str, str]]) -> str:
    """The single ``.onnx`` member's name. Validated by :func:`bundle_from_env`."""
    return next(m for m in bundle if m.endswith(_ONNX_SUFFIX))


def ensure_bundle(
    bundle: dict[str, dict[str, str]],
    *,
    s3_client: Any = None,
    cache_root: str | None = None,
) -> dict[str, str]:
    """Fetch every member if absent, verify each digest, return local paths.

    Each download goes to ``<name>.partial`` and is renamed only once its digest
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
        staging.parent.mkdir(parents=True, exist_ok=True)
        s3_client.download_file(bucket, key, str(staging))
        actual = sha256_file(staging)
        if actual != pin["sha256"]:
            staging.unlink(missing_ok=True)
            raise AssetIntegrityError(
                f"{member} digest mismatch: expected {pin['sha256']}, got {actual}. The "
                "artifact at this location is not the reviewed artifact — refusing to "
                "load it. Re-publish the bundle rather than updating the pin."
            )
        staging.rename(final_path)
        paths[member] = str(final_path)

    return paths


def load_json_member(paths: dict[str, str], member: str) -> dict[str, Any]:
    """Read one verified JSON member."""
    path = paths.get(member)
    if not path:
        raise AssetConfigError(f"{member} was not fetched")
    with open(path, encoding="utf-8") as handle:
        loaded = json.load(handle)
    if not isinstance(loaded, dict):
        raise AssetConfigError(f"{member} is not a JSON object")
    return loaded
