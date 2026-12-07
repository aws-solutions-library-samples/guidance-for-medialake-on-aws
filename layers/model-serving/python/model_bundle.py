"""Verify a staged model bundle.

Copied into every serving image (``COPY layers/model-serving/python/model_bundle.py``).
The container's only artifact trust anchor is ``bundleDigest`` (``MEDIALAKE_BUNDLE_DIGEST``).

Two ways in, one rule:

* a SageMaker container has the bundle mounted (``ModelDataSource``) and calls
  :func:`verify_from_env` on the model directory at startup;
* a Lambda function reads the bundle from ``MEDIALAKE_BUNDLE_URI`` at start
  (``s3-read-at-start``) and calls :func:`pins_from_env`, which fetches the canonical
  manifest, verifies it against ``bundleDigest`` and returns each file's location and
  SHA-256 for the image's own download-and-verify loop.

Either way the canonical ``_bundle.json`` (``{"files":[{path,sha256,size}...],"version":1}``,
sorted keys, no spaces, files in UTF-8 path order — the bytes
``backend/src/models/runtime/state/bundle.py`` writes) must hash to ``bundleDigest``, every
file must match it, and on any mismatch the model refuses to serve.

Standard library only (boto3 is imported lazily, for :func:`pins_from_env`); no
credential beyond the runtime role.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

__all__ = [
    "BUNDLE_DIGEST_ENV",
    "BUNDLE_MANIFEST_FILE",
    "BUNDLE_URI_ENV",
    "BundleVerificationError",
    "manifest_files",
    "pins_from_env",
    "verify_bundle",
    "verify_from_env",
]

BUNDLE_DIGEST_ENV = "MEDIALAKE_BUNDLE_DIGEST"
BUNDLE_URI_ENV = "MEDIALAKE_BUNDLE_URI"
BUNDLE_MANIFEST_FILE = "_bundle.json"
BUNDLE_MANIFEST_VERSION = 1
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1024 * 1024


class BundleVerificationError(RuntimeError):
    """The staged bundle is not the one ``bundleDigest`` names."""


def _canonical(files: list[dict]) -> bytes:
    doc = {
        "files": [{"path": f["path"], "sha256": f["sha256"], "size": f["size"]} for f in files],
        "version": BUNDLE_MANIFEST_VERSION,
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _check_path(logical: object) -> str:
    if (
        not isinstance(logical, str)
        or not logical
        or logical.startswith("/")
        or "\\" in logical
        or any(seg in ("", ".", "..") for seg in logical.split("/"))
        or logical == BUNDLE_MANIFEST_FILE
    ):
        raise BundleVerificationError(f"bundle lists an unsafe path {logical!r}")
    return logical


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def manifest_files(raw: bytes, digest: str) -> list[dict]:
    """The files of a canonical ``_bundle.json`` that hashes to ``digest``, else refuse."""
    if not _HEX64.match(digest or ""):
        raise BundleVerificationError("bundleDigest is not 64 lower-case hex characters")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise BundleVerificationError(
            f"{BUNDLE_MANIFEST_FILE} does not hash to bundleDigest {digest}"
        )
    try:
        doc = json.loads(raw)
        files = doc["files"]
        if doc.get("version") != BUNDLE_MANIFEST_VERSION or not isinstance(files, list):
            raise ValueError("unsupported manifest")
        if not files:
            raise ValueError("a bundle has at least one file")
        ordered = sorted(files, key=lambda f: str(f.get("path")).encode())
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BundleVerificationError(
            f"{BUNDLE_MANIFEST_FILE} is not a bundle manifest: {exc}"
        ) from exc
    for entry in files:
        _check_path(entry.get("path"))
        if not isinstance(entry.get("size"), int) or not _HEX64.match(str(entry.get("sha256"))):
            raise BundleVerificationError(f"{entry.get('path')}: no size or sha256")
    if _canonical(ordered) != raw:
        raise BundleVerificationError(f"{BUNDLE_MANIFEST_FILE} is not in canonical form")
    return files


def verify_bundle(model_dir: Path, digest: str) -> list[str]:
    """Verify ``model_dir`` against ``digest``; return the verified logical paths."""
    manifest = model_dir / BUNDLE_MANIFEST_FILE
    if not manifest.is_file():
        raise BundleVerificationError(f"no {BUNDLE_MANIFEST_FILE} in {model_dir}")
    verified: list[str] = []
    for entry in manifest_files(manifest.read_bytes(), digest):
        path = model_dir / entry["path"]
        size, sha = entry["size"], entry["sha256"]
        if not path.is_file():
            raise BundleVerificationError(f"{entry['path']} is listed but not staged")
        if path.stat().st_size != size:
            raise BundleVerificationError(f"{entry['path']}: size {path.stat().st_size} != {size}")
        if _sha256(path) != sha:
            raise BundleVerificationError(f"{entry['path']}: sha256 does not match the manifest")
        verified.append(entry["path"])
    return verified


def _digest_from(env) -> str:
    digest = str(env.get(BUNDLE_DIGEST_ENV, "")).strip()
    if not digest:
        raise BundleVerificationError(
            f"{BUNDLE_DIGEST_ENV} is unset; refusing to serve unverified weights"
        )
    return digest


def verify_from_env(model_dir: Path, environ: dict | None = None) -> list[str]:
    """:func:`verify_bundle` with the digest from ``MEDIALAKE_BUNDLE_DIGEST`` (required)."""
    env = os.environ if environ is None else environ
    return verify_bundle(model_dir, _digest_from(env))


def _split_s3(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise BundleVerificationError(f"{BUNDLE_URI_ENV} {uri!r} is not an s3:// URI")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise BundleVerificationError(f"{BUNDLE_URI_ENV} {uri!r} names no bucket and prefix")
    return bucket, key


def pins_from_env(environ: dict | None = None, *, s3_client=None) -> dict[str, dict[str, str]]:
    """``{logical path: {"s3Uri", "sha256", "size"}}`` from the verified bundle manifest.

    Reads ``MEDIALAKE_BUNDLE_URI`` (the bundle root) and ``MEDIALAKE_BUNDLE_DIGEST``,
    fetches ``<root>_bundle.json`` and refuses anything that does not hash to the digest
    or is not canonical. The caller downloads each file and checks it against its
    ``sha256`` before using it.
    """
    env = os.environ if environ is None else environ
    uri = str(env.get(BUNDLE_URI_ENV, "")).strip()
    if not uri or not str(env.get(BUNDLE_DIGEST_ENV, "")).strip():
        raise BundleVerificationError(
            f"{BUNDLE_URI_ENV} and {BUNDLE_DIGEST_ENV} are required; refusing to serve "
            "weights that cannot be verified"
        )
    digest = _digest_from(env)
    root = uri if uri.endswith("/") else uri + "/"
    bucket, prefix = _split_s3(root)
    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    body = s3_client.get_object(Bucket=bucket, Key=prefix + BUNDLE_MANIFEST_FILE)["Body"]
    return {
        f["path"]: {"s3Uri": root + f["path"], "sha256": f["sha256"], "size": str(f["size"])}
        for f in manifest_files(body.read(), digest)
    }
