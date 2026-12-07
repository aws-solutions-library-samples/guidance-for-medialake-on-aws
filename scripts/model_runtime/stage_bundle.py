#!/usr/bin/env python3
"""Stage one ModelPackage's weights as a content-addressed bundle.

Runs inside the ``modelctl-staging`` CodeBuild project, as the per-run ephemeral service
role (``serviceRoleOverride``), with the standard library and boto3 only. One run stages
one ArtifactSet bundle::

    python scripts/model_runtime/stage_bundle.py \\
        --manifest extensions/models/<model_id>/<version>/manifest.yaml \\
        --installation-id <iid> --version <version> --run-id <runId> --bucket <bucket>

What it guarantees, in order:

1. **Every file is hashed while it streams**, under a size cap and connect/read
   timeouts, and refused (``HASH_MISMATCH``) when its SHA-256 or declared size differs
   from the pin. Bytes are never trusted before that check.
2. **The bundle is content-addressed.** ``bundleDigest`` is the SHA-256 of the canonical
   manifest (ordered ``{path, sha256, size}``; same bytes as
   ``backend/src/models/runtime/state/bundle.py``), and every file lands at
   ``models/<iid>/<version>/bundles/sha256/<bundleDigest>/<logicalPath>``. Sizes are
   known only after a fetch unless the pin declares them, so a file without a declared
   size is spooled to local disk first; a file that declares a size above 5 GB is
   streamed straight into a multipart upload.
3. **One-part files (≤ 5 GB)** go up with one ``PutObject`` carrying
   ``If-None-Match: *`` and the expected ``ChecksumSHA256``, so S3 itself rejects a
   corrupted body. A ``412`` is accepted only when ``HeadObject`` shows the same checksum
   and size; anything else is ``ARTIFACT_CONFLICT``.
4. **Multipart files (> 5 GB)** carry a checksum per part (validated by S3); the full
   SHA-256 is checked locally before ``CompleteMultipartUpload`` (``If-None-Match: *``),
   and the upload is aborted on any mismatch or error. A conditional lease object
   serialises multipart creation for the bundle; S3's composite checksum is recorded as
   is (it is not the full-file digest) together with the part count.
5. ``_bundle.json`` (the canonical manifest bytes) is written beside the weights, and the
   run-result manifest ``models-staging/<runId>/result.json`` lists every object's logical
   path, sha256, size, S3 version ID, part count and stored checksum for the finalizer.

6. ``upstream.type: export`` pins are built in this run: each recipe's sources
   are fetched and verified like any other file into a source directory, the recipe runs
   (``scripts/audio_model_exports.py <recipe> --src --out``, its tools installed by the
   buildspec), and each pin takes its ``member`` from the output and is verified against
   its own SHA-256. Pins sharing a recipe and source list run the recipe once.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

# ---------------------------------------------------------------------------
# Constants and canonical encoding (mirrors runtime/state/bundle.py; a test pins them)
# ---------------------------------------------------------------------------

BUNDLE_MANIFEST_FILE = "_bundle.json"
BUNDLE_MANIFEST_VERSION = 1
#: S3's single-PutObject ceiling (5 GB, as S3 counts it: 5 GiB).
MULTIPART_THRESHOLD = 5 * 1024**3
#: Parts of 64 MiB: a 50 GB file is ~800 parts, far under S3's 10,000.
DEFAULT_PART_SIZE = 64 * 1024**2
MIN_PART_SIZE = 5 * 1024**2
#: Streamed in 1 MiB chunks: the staging container is small.
CHUNK = 1024 * 1024
#: Refuse an upstream that streams more than this when no size is declared.
DEFAULT_MAX_FILE_BYTES = 200 * 1024**3
CONNECT_TIMEOUT_SECONDS = 30
#: A lease left by a crashed run may be taken over after this long (> build timeout).
LEASE_TTL_SECONDS = 6 * 3600
#: redirects only over https, only to the Hub and its exact LFS/Xet hosts.
HUB_HOST = "huggingface.co"
ALLOWED_REDIRECT_HOSTS = frozenset(
    {
        HUB_HOST,
        "cdn-lfs.huggingface.co",
        "cdn-lfs-us-1.huggingface.co",
        "cdn-lfs-eu-1.huggingface.co",
        "cas-bridge.xethub.hf.co",
        # Observed 2026-11-09 (eu-west-1): Xet-backed LFS files now
        # redirect from huggingface.co straight to this CDN host. Every file is still
        # verified against its pinned SHA-256, so the host list bounds where bytes come
        # from, not whether they are trusted.
        "us.aws.cdn.hf.co",
    }
)


class StagingError(Exception):
    """A typed staging refusal; ``code`` is recorded on the ArtifactSet by the finalizer."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def normalize_logical_path(path: str) -> str:
    """A normalized relative POSIX path; refused, never rewritten."""
    if not isinstance(path, str) or not path:
        raise StagingError("PATH_INVALID", "a logical path must be a non-empty string")
    if path.startswith("/"):
        raise StagingError("PATH_INVALID", f"{path!r}: no leading '/'")
    if "\\" in path:
        raise StagingError("PATH_INVALID", f"{path!r}: no backslash")
    if any(ord(c) < 0x20 or c == "\x7f" for c in path):
        raise StagingError(
            "PATH_INVALID", f"{path!r}: control characters are not allowed"
        )
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        raise StagingError("PATH_INVALID", f"{path!r}: no empty, '.' or '..' segment")
    if path == BUNDLE_MANIFEST_FILE:
        raise StagingError(
            "PATH_INVALID", f"{path!r} is reserved for the bundle manifest"
        )
    return path


def canonical_bundle_manifest(entries: Iterable[tuple[str, str, int]]) -> bytes:
    """The exact bytes of ``_bundle.json``: ``{files: [{path, sha256, size}], version: 1}``."""
    rows = sorted(entries, key=lambda e: e[0].encode("utf-8"))
    seen: set[str] = set()
    for path, _, _ in rows:
        normalize_logical_path(path)
        if path in seen:
            raise StagingError("PATH_INVALID", f"duplicate logical path {path!r}")
        seen.add(path)
    if not rows:
        raise StagingError("PATH_INVALID", "a bundle has at least one file")
    doc = {
        "files": [{"path": p, "sha256": s, "size": n} for p, s, n in rows],
        "version": BUNDLE_MANIFEST_VERSION,
    }
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def bundle_digest(entries: Iterable[tuple[str, str, int]]) -> str:
    return hashlib.sha256(canonical_bundle_manifest(entries)).hexdigest()


def checksum_b64(sha256_hex: str) -> str:
    return base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")


def composite_checksum(part_digests: list[bytes]) -> str:
    joined = hashlib.sha256(b"".join(part_digests)).digest()
    return f"{base64.b64encode(joined).decode('ascii')}-{len(part_digests)}"


def _strip_parts(checksum: str | None) -> str:
    """``<b64>-<N>`` → ``<b64>``: S3 reports the part count in the composite string."""
    return (checksum or "").split("-", 1)[0]


def uses_multipart(size: int, threshold: int = MULTIPART_THRESHOLD) -> bool:
    """One ``PutObject`` up to and including the threshold; multipart above it."""
    return size > threshold


def bundle_prefix(installation_id: str, version: str, digest: str) -> str:
    return f"models/{installation_id}/{version}/bundles/sha256/{digest}/"


def lease_key(installation_id: str, version: str, digest: str) -> str:
    return f"models/{installation_id}/{version}/bundles/sha256/_leases/{digest}"


def result_key(run_id: str) -> str:
    return f"models-staging/{run_id}/result.json"


# ---------------------------------------------------------------------------
# The package manifest
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WeightPin:
    path: str
    upstream: dict[str, Any]
    member: str
    sha256: str
    size: int | None


def load_manifest(path: Path) -> dict[str, Any]:
    """JSON, or YAML when PyYAML is installed (the buildspec installs it pinned)."""
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml  # noqa: PLC0415 — optional: JSON manifests need only the stdlib
        except ImportError as exc:  # pragma: no cover - environment guard
            raise StagingError(
                "MANIFEST_INVALID",
                "a YAML manifest needs PyYAML (scripts/model_runtime/)",
            ) from exc
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict) or data.get("kind") != "ModelPackage":
        raise StagingError("MANIFEST_INVALID", f"{path} is not a ModelPackage manifest")
    return data


def weight_pins(manifest: dict[str, Any]) -> list[WeightPin]:
    raw = (manifest.get("spec") or {}).get("weights")
    if not isinstance(raw, list) or not raw:
        raise StagingError(
            "MANIFEST_INVALID", "spec.weights must list at least one pin"
        )
    pins: list[WeightPin] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise StagingError(
                "MANIFEST_INVALID", f"spec.weights[{i}] must be a mapping"
            )
        sha = str(item.get("sha256") or "")
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise StagingError(
                "MANIFEST_INVALID", f"spec.weights[{i}].sha256 is not hex"
            )
        size = item.get("size")
        if size is not None and (
            not isinstance(size, int) or isinstance(size, bool) or size < 0
        ):
            raise StagingError(
                "MANIFEST_INVALID", f"spec.weights[{i}].size is not an integer"
            )
        upstream = item.get("upstream")
        if not isinstance(upstream, dict) or "type" not in upstream:
            raise StagingError(
                "MANIFEST_INVALID", f"spec.weights[{i}].upstream has no type"
            )
        pins.append(
            WeightPin(
                path=normalize_logical_path(str(item.get("path") or "")),
                upstream=upstream,
                member=str(item.get("member") or ""),
                sha256=sha,
                size=size,
            )
        )
    if len({p.path for p in pins}) != len(pins):
        raise StagingError("PATH_INVALID", "spec.weights names a logical path twice")
    return pins


# ---------------------------------------------------------------------------
# Upstreams
# ---------------------------------------------------------------------------


class _HubRedirects(urllib.request.HTTPRedirectHandler):
    """follow only https redirects to approved hosts; drop the token off-Hub."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        target = urllib.parse.urlparse(newurl)
        if target.scheme != "https" or target.hostname not in ALLOWED_REDIRECT_HOSTS:
            raise StagingError(
                "UPSTREAM_REFUSED",
                f"redirect to {target.scheme}://{target.hostname} refused",
            )
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and target.hostname != HUB_HOST:
            new.remove_header("Authorization")
        return new


def open_https(url: str, *, token: str | None, timeout: float) -> IO[bytes]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise StagingError("UPSTREAM_REFUSED", f"{url!r} is not an https URL")
    request = urllib.request.Request(url, method="GET")  # noqa: S310 — https checked above
    if token and parsed.hostname == HUB_HOST:
        request.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(_HubRedirects)
    try:
        return opener.open(request, timeout=timeout)  # noqa: S310
    except urllib.error.HTTPError as exc:
        if parsed.hostname == HUB_HOST and exc.code in (401, 403):
            raise StagingError(
                "GATED_ACCESS_DENIED", gated_access_message(url, exc.code)
            ) from exc
        raise


def gated_access_message(url: str, status: int) -> str:
    """The refusal for a Hub file the token may not read, with what to do.

    The text comes from ``hub_vetting.gated_access_help``, so the preflight and staging tell an
    administrator the same thing.
    """
    import importlib.util  # noqa: PLC0415

    parts = urllib.parse.urlparse(url).path.strip("/").split("/")
    repo = "/".join(parts[:2]) if len(parts) >= 2 else url
    spec = importlib.util.spec_from_file_location(
        "_hub_vetting_help", Path(__file__).resolve().parent / "hub_vetting.py"
    )
    assert spec is not None and spec.loader is not None
    hv = sys.modules.get("_hub_vetting_help")
    if hv is None:
        hv = importlib.util.module_from_spec(spec)
        sys.modules["_hub_vetting_help"] = (
            hv  # dataclasses resolve their module by name
        )
        spec.loader.exec_module(hv)
    refusal = hv.gated_access_denied(repo, status)
    steps = " ".join(f"({i}) {step}" for i, step in enumerate(refusal.help["steps"], 1))
    return f"{refusal.message}. {steps}"


def open_s3(upstream: dict[str, Any], s3: Any) -> IO[bytes]:
    url = str(upstream.get("url") or "")
    bucket, _, key = url.removeprefix("s3://").partition("/")
    if not url.startswith("s3://") or not bucket or not key:
        raise StagingError("UPSTREAM_REFUSED", f"{url!r} is not s3://bucket/key")
    version_id = upstream.get("version_id")
    if not version_id:
        raise StagingError(
            "UPSTREAM_REFUSED", f"{url} is not pinned to an S3 version id"
        )
    return s3.get_object(Bucket=bucket, Key=key, VersionId=version_id)["Body"]


Opener = Callable[[dict[str, Any]], IO[bytes]]


def default_opener(s3: Any, *, token: str | None, timeout: float) -> Opener:
    def open_upstream(upstream: dict[str, Any]) -> IO[bytes]:
        kind = upstream.get("type")
        if kind == "https":
            return open_https(
                str(upstream.get("url") or ""), token=token, timeout=timeout
            )
        if kind == "s3":
            return open_s3(upstream, s3)
        if kind == "export":
            raise StagingError(
                "MANIFEST_INVALID",
                "an export upstream is built by its recipe, not opened",
            )
        raise StagingError("MANIFEST_INVALID", f"unknown upstream type {kind!r}")

    return open_upstream


_GIT_OID = frozenset("0123456789abcdef")


def hub_git_blob_oid(source: IO[bytes], url: str) -> str | None:
    """The Git blob SHA-1 the Hub states for a non-LFS file, else ``None``.

    The Hub answers a ``resolve`` URL for a file stored in Git with its blob id as the
    ``ETag``; an LFS (or Xet) file instead carries ``X-Linked-Etag`` with the content
    SHA-256 and is covered by the pin's own SHA-256.
    """
    # The final response must still be the Hub's: an LFS/Xet file redirects to a CDN whose
    # ETag means something else.
    final = source.geturl() if hasattr(source, "geturl") else url
    if (
        urllib.parse.urlparse(url).hostname != HUB_HOST
        or urllib.parse.urlparse(final).hostname != HUB_HOST
    ):
        return None
    headers = getattr(source, "headers", None)
    if headers is None or headers.get("X-Linked-Etag"):
        return None
    etag = str(headers.get("ETag") or "").strip().removeprefix("W/").strip('"').lower()
    return etag if len(etag) == 40 and set(etag) <= _GIT_OID else None


def git_blob_sha1(path: Path) -> str:
    """``sha1("blob <size>\\0" + bytes)``: Git's object id for a file's content."""
    size = path.stat().st_size
    digest = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def stream_to_file(
    source: IO[bytes], target: Path, *, cap: int, chunk: int = CHUNK
) -> tuple[str, int]:
    """Copy ``source`` to ``target`` while hashing; refuse more than ``cap`` bytes."""
    digest = hashlib.sha256()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        while block := source.read(chunk):
            size += len(block)
            if size > cap:
                raise StagingError(
                    "HASH_MISMATCH", f"{target.name}: more than {cap} bytes"
                )
            digest.update(block)
            out.write(block)
    return digest.hexdigest(), size


def hash_file(path: Path, *, cap: int) -> tuple[str, int]:
    """SHA-256 and size of a local file (an extracted archive member), under ``cap``."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as src:
        while block := src.read(CHUNK):
            size += len(block)
            if size > cap:
                raise StagingError(
                    "HASH_MISMATCH", f"{path.name}: more than {cap} bytes"
                )
            digest.update(block)
    return digest.hexdigest(), size


def extract_member(archive: Path, member: str, target: Path) -> None:
    """Pull one named member out of a zip or tar to a path WE choose (no traversal)."""
    if zipfile.is_zipfile(archive):
        with (
            zipfile.ZipFile(archive) as zf,
            zf.open(member) as src,
            target.open("wb") as out,
        ):
            shutil.copyfileobj(src, out, CHUNK)
        return
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            extracted = tf.extractfile(member)
            if extracted is None:
                raise StagingError(
                    "MANIFEST_INVALID", f"member {member!r} is not a file"
                )
            with extracted, target.open("wb") as out:
                shutil.copyfileobj(extracted, out, CHUNK)
        return
    raise StagingError("MANIFEST_INVALID", f"{archive.name} is neither zip nor tar")


def _verify(pin: WeightPin, sha: str, size: int) -> None:
    if sha != pin.sha256:
        raise StagingError(
            "HASH_MISMATCH", f"{pin.path}: pinned sha256 {pin.sha256}, fetched {sha}"
        )
    if pin.size is not None and size != pin.size:
        raise StagingError(
            "HASH_MISMATCH", f"{pin.path}: pinned size {pin.size}, got {size}"
        )


# ---------------------------------------------------------------------------
# S3 writes
# ---------------------------------------------------------------------------


@dataclass
class ObjectReceipt:
    path: str
    key: str
    sha256: str
    size: int
    version_id: str | None
    part_count: int
    stored_checksum: str | None
    checksum_type: str

    def as_result(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "key": self.key,
            "sha256": self.sha256,
            "size": self.size,
            "versionId": self.version_id,
            "partCount": self.part_count,
            "storedChecksum": self.stored_checksum,
            "checksumType": self.checksum_type,
        }


def _code(exc: Exception) -> tuple[str, int]:
    response = getattr(exc, "response", None) or {}
    error = response.get("Error") or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0
    return str(error.get("Code") or ""), int(status)


def _precondition_failed(exc: Exception) -> bool:
    code, status = _code(exc)
    return status == 412 or code in ("PreconditionFailed", "412")


@dataclass
class BundleWriter:
    """Conditional writes of one bundle."""

    s3: Any
    bucket: str
    installation_id: str
    version: str
    run_id: str
    digest: str
    part_size: int = DEFAULT_PART_SIZE
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    _lease_etag: str | None = None

    @property
    def prefix(self) -> str:
        return bundle_prefix(self.installation_id, self.version, self.digest)

    def key(self, path: str) -> str:
        return self.prefix + normalize_logical_path(path)

    # -- one part ---------------------------------------------------------------

    def put_single(self, path: str, local: Path, sha: str, size: int) -> ObjectReceipt:
        key, b64 = self.key(path), checksum_b64(sha)
        try:
            with local.open("rb") as body:
                out = self.s3.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=body,
                    ContentLength=size,
                    IfNoneMatch="*",
                    ChecksumAlgorithm="SHA256",
                    ChecksumSHA256=b64,
                )
        except Exception as exc:
            if _precondition_failed(exc):
                return self._existing_single(path, key, sha, size)
            if _code(exc)[0] in (
                "BadDigest",
                "InvalidDigest",
                "XAmzContentSHA256Mismatch",
            ):
                raise StagingError(
                    "HASH_MISMATCH", f"S3 rejected {path}: {exc}"
                ) from exc
            raise
        return ObjectReceipt(
            path,
            key,
            sha,
            size,
            out.get("VersionId"),
            1,
            out.get("ChecksumSHA256") or b64,
            "FULL_OBJECT",
        )

    def _existing_single(
        self, path: str, key: str, sha: str, size: int
    ) -> ObjectReceipt:
        """A 412 is fine only when the object already there is exactly this one."""
        head = self.s3.head_object(Bucket=self.bucket, Key=key, ChecksumMode="ENABLED")
        stored = head.get("ChecksumSHA256")
        if stored != checksum_b64(sha) or head.get("ContentLength") != size:
            raise StagingError(
                "ARTIFACT_CONFLICT",
                f"{key} exists with checksum {stored} and size {head.get('ContentLength')}",
            )
        return ObjectReceipt(
            path, key, sha, size, head.get("VersionId"), 1, stored, "FULL_OBJECT"
        )

    # -- multipart --------------------------------------------------------------

    def acquire_lease(self) -> None:
        """Serialise multipart creation for this bundle across concurrent runs."""
        key = lease_key(self.installation_id, self.version, self.digest)
        body = json.dumps(
            {"runId": self.run_id, "acquiredAt": self.clock().isoformat()},
            sort_keys=True,
        ).encode()
        try:
            out = self.s3.put_object(
                Bucket=self.bucket, Key=key, Body=body, IfNoneMatch="*"
            )
            self._lease_etag = out.get("ETag")
            return
        except Exception as exc:
            if not _precondition_failed(exc):
                raise
        held = self.s3.get_object(Bucket=self.bucket, Key=key)
        holder = json.loads(held["Body"].read() or b"{}")
        if holder.get("runId") == self.run_id:
            self._lease_etag = held.get("ETag")  # this run's own retry
            return
        acquired = datetime.fromisoformat(
            str(holder.get("acquiredAt") or "1970-01-01T00:00:00+00:00")
        )
        if (self.clock() - acquired).total_seconds() < LEASE_TTL_SECONDS:
            raise StagingError(
                "LEASE_HELD",
                f"run {holder.get('runId')} is staging this bundle; retry later",
            )
        try:  # take over a stale lease, only if nobody else did first
            out = self.s3.put_object(
                Bucket=self.bucket, Key=key, Body=body, IfMatch=held.get("ETag")
            )
        except Exception as exc:
            if _precondition_failed(exc):
                raise StagingError(
                    "LEASE_HELD", "another run took over the stale lease"
                ) from exc
            raise
        self._lease_etag = out.get("ETag")

    def release_lease(self) -> None:
        if self._lease_etag is None:
            return
        self.s3.delete_object(
            Bucket=self.bucket,
            Key=lease_key(self.installation_id, self.version, self.digest),
        )
        self._lease_etag = None

    def put_multipart(
        self, path: str, source: IO[bytes], expected_sha: str, expected_size: int
    ) -> ObjectReceipt:
        if self._lease_etag is None:
            raise RuntimeError("multipart creation needs the bundle lease")
        key = self.key(path)
        upload = self.s3.create_multipart_upload(
            Bucket=self.bucket, Key=key, ChecksumAlgorithm="SHA256"
        )
        upload_id = upload["UploadId"]
        try:
            full = hashlib.sha256()
            parts: list[dict[str, Any]] = []
            digests: list[bytes] = []
            size = 0
            for number, block in enumerate(_blocks(source, self.part_size), start=1):
                size += len(block)
                if size > expected_size:
                    raise StagingError(
                        "HASH_MISMATCH", f"{path}: more than {expected_size} bytes"
                    )
                full.update(block)
                part = hashlib.sha256(block).digest()
                b64 = base64.b64encode(part).decode("ascii")
                out = self.s3.upload_part(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    PartNumber=number,
                    Body=block,
                    ChecksumAlgorithm="SHA256",
                    ChecksumSHA256=b64,
                )
                parts.append(
                    {"PartNumber": number, "ETag": out["ETag"], "ChecksumSHA256": b64}
                )
                digests.append(part)
            sha = full.hexdigest()
            if sha != expected_sha or size != expected_size:
                raise StagingError(
                    "HASH_MISMATCH",
                    f"{path}: pinned {expected_sha}/{expected_size}, streamed {sha}/{size}",
                )
            composite = composite_checksum(digests)
            try:
                done = self.s3.complete_multipart_upload(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    MultipartUpload={"Parts": parts},
                    IfNoneMatch="*",
                )
            except Exception as exc:
                if not _precondition_failed(exc):
                    raise
                self._abort(key, upload_id)
                return self._existing_multipart(
                    path, key, sha, size, composite, len(parts)
                )
        except BaseException:
            self._abort(key, upload_id)
            raise
        return ObjectReceipt(
            path,
            key,
            sha,
            size,
            done.get("VersionId"),
            len(parts),
            done.get("ChecksumSHA256") or composite,
            "COMPOSITE",
        )

    def _abort(self, key: str, upload_id: str) -> None:
        try:
            self.s3.abort_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id
            )
        except Exception as exc:  # noqa: BLE001 — the lifecycle rule aborts it after a day
            _log(
                f"    abort of {key} failed ({exc}); the bucket lifecycle rule cleans it up"
            )

    def _existing_multipart(
        self, path: str, key: str, sha: str, size: int, composite: str, parts: int
    ) -> ObjectReceipt:
        """Same bytes and part size give the same composite checksum, so it is comparable."""
        head = self.s3.head_object(Bucket=self.bucket, Key=key, ChecksumMode="ENABLED")
        stored = head.get("ChecksumSHA256")
        if (
            _strip_parts(stored) != _strip_parts(composite)
            or head.get("ContentLength") != size
        ):
            raise StagingError(
                "ARTIFACT_CONFLICT",
                f"{key} exists with checksum {stored} and size {size}",
            )
        return ObjectReceipt(
            path, key, sha, size, head.get("VersionId"), parts, stored, "COMPOSITE"
        )

    # -- the canonical manifest and the run result ---------------------------------

    def put_bundle_manifest(self, body: bytes) -> dict[str, Any]:
        key = self.prefix + BUNDLE_MANIFEST_FILE
        sha = hashlib.sha256(body).hexdigest()
        try:
            out = self.s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
                IfNoneMatch="*",
                ChecksumAlgorithm="SHA256",
                ChecksumSHA256=checksum_b64(sha),
            )
            version_id = out.get("VersionId")
        except Exception as exc:
            if not _precondition_failed(exc):
                raise
            held = self.s3.get_object(Bucket=self.bucket, Key=key)
            if held["Body"].read() != body:
                raise StagingError(
                    "ARTIFACT_CONFLICT", f"{key} holds another manifest"
                ) from exc
            version_id = held.get("VersionId")
        return {"key": key, "sha256": sha, "size": len(body), "versionId": version_id}


def _blocks(source: IO[bytes], part_size: int) -> Iterator[bytes]:
    """Exactly ``part_size`` bytes per block (the last may be shorter)."""
    while True:
        buf = bytearray()
        while len(buf) < part_size:
            chunk = source.read(min(CHUNK, part_size - len(buf)))
            if not chunk:
                break
            buf += chunk
        if not buf:
            return
        yield bytes(buf)
        if len(buf) < part_size:
            return


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class StageRequest:
    manifest: dict[str, Any]
    installation_id: str
    version: str
    run_id: str
    bucket: str
    work_dir: Path
    part_size: int = DEFAULT_PART_SIZE
    multipart_threshold: int = MULTIPART_THRESHOLD
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES


#: The recipe script, relative to the build source root.
RECIPES_SCRIPT = Path("scripts/audio_model_exports.py")
#: Recipe versions this staging script can run. A manifest naming another fails closed.
SUPPORTED_RECIPE_VERSION = "1"

RecipeRunner = Callable[[str, Path, Path], None]


def recipe_id(upstream: dict[str, Any]) -> str:
    """``<id>`` of ``<id>@<version>``; refuses a version this script does not run."""
    recipe = str(upstream.get("recipe") or "")
    name, _, version = recipe.partition("@")
    if not name or version != SUPPORTED_RECIPE_VERSION:
        raise StagingError(
            "MANIFEST_INVALID",
            f"export recipe {recipe!r} is not <id>@{SUPPORTED_RECIPE_VERSION}",
        )
    return name


def export_group_key(upstream: dict[str, Any]) -> str:
    """Pins sharing a recipe and an identical source list share one recipe run."""
    return json.dumps(
        {"recipe": upstream.get("recipe"), "sources": upstream.get("sources")},
        sort_keys=True,
    )


def recipes_in(manifest: dict[str, Any]) -> list[str]:
    """The recipe ids a manifest's export pins need, sorted (for the buildspec)."""
    return sorted(
        {
            recipe_id(p.upstream)
            for p in weight_pins(manifest)
            if p.upstream.get("type") == "export"
        }
    )


def subprocess_recipe_runner(script: Path = RECIPES_SCRIPT) -> RecipeRunner:
    def run(recipe: str, src: Path, out: Path) -> None:
        _log(f"  running export recipe {recipe}")
        done = subprocess.run(  # noqa: S603 - fixed script, recipe id validated
            [sys.executable, str(script), recipe, "--src", str(src), "--out", str(out)],
            check=False,
        )
        if done.returncode != 0:
            raise StagingError(
                "RECIPE_FAILED", f"export recipe {recipe} exited {done.returncode}"
            )

    return run


def _fetch_sources(
    upstream: dict[str, Any], src_dir: Path, open_upstream: Opener, cap: int
) -> None:
    sources = upstream.get("sources")
    if not isinstance(sources, list) or not sources:
        raise StagingError("MANIFEST_INVALID", "an export upstream lists no sources")
    for source in sources:
        path = normalize_logical_path(str(source.get("path") or ""))
        expected = str(source.get("sha256") or "")
        inner = source.get("upstream") or {}
        if inner.get("type") not in ("https", "s3"):
            raise StagingError(
                "MANIFEST_INVALID", f"export source {path} is not https or s3"
            )
        _log(f"  fetching recipe source {path}")
        with open_upstream(inner) as stream:
            sha, _ = stream_to_file(stream, src_dir / path, cap=cap)
        if sha != expected:
            raise StagingError(
                "HASH_MISMATCH",
                f"export source {path}: sha256 {sha} != pinned {expected}",
            )


def _log(message: str) -> None:
    print(message, flush=True)  # noqa: T201 — CodeBuild CLI output, not a Lambda


def stage(
    request: StageRequest,
    s3: Any,
    open_upstream: Opener,
    run_recipe: RecipeRunner | None = None,
) -> dict[str, Any]:
    """Stage the bundle and write ``result.json``; returns the result document."""
    meta = request.manifest.get("metadata") or {}
    if str(meta.get("version")) != request.version:
        raise StagingError(
            "MANIFEST_INVALID",
            f"manifest is version {meta.get('version')!r}, the ArtifactSet is {request.version!r}",
        )
    pins = weight_pins(request.manifest)
    spool = request.work_dir / "spool"
    archives: dict[str, Path] = {}
    entries: list[tuple[str, str, int]] = []
    spooled: dict[str, Path] = {}
    streamed: list[WeightPin] = []
    recipe_outputs: dict[str, Path] = {}
    try:
        # Pass 1: every file whose size is not declared above the threshold is spooled
        # (hashing as it streams), so its size is known for the bundle digest.
        for index, pin in enumerate(pins):
            if pin.upstream.get("type") == "export":
                key = export_group_key(pin.upstream)
                out = recipe_outputs.get(key)
                if out is None:
                    name = recipe_id(pin.upstream)
                    group = spool / f"_recipe-{len(recipe_outputs):03d}"
                    _fetch_sources(
                        pin.upstream,
                        group / "src",
                        open_upstream,
                        request.max_file_bytes,
                    )
                    out = group / "out"
                    out.mkdir(parents=True)
                    (run_recipe or subprocess_recipe_runner())(name, group / "src", out)
                    shutil.rmtree(group / "src", ignore_errors=True)
                    recipe_outputs[key] = out
                member = normalize_logical_path(pin.member or pin.path)
                produced = out / member
                if not produced.is_file():
                    raise StagingError(
                        "RECIPE_FAILED", f"{pin.path}: the recipe wrote no {member}"
                    )
                target = spool / f"{index:05d}"
                shutil.copyfile(produced, target)
                cap = pin.size if pin.size is not None else request.max_file_bytes
                sha, size = hash_file(target, cap=cap)
                _verify(pin, sha, size)
                entries.append((pin.path, sha, size))
                spooled[pin.path] = target
                continue
            if pin.size is not None and uses_multipart(
                pin.size, request.multipart_threshold
            ):
                if pin.member:
                    raise StagingError(
                        "MANIFEST_INVALID",
                        f"{pin.path}: a > 5 GB archive member is not supported",
                    )
                streamed.append(pin)
                entries.append((pin.path, pin.sha256, pin.size))
                continue
            target = spool / f"{index:05d}"
            cap = pin.size if pin.size is not None else request.max_file_bytes
            _log(f"  fetching {pin.path}")
            if pin.member:
                url = str(pin.upstream.get("url") or "")
                archive = archives.get(url)
                if archive is None:
                    archive = (
                        spool
                        / f"_archive-{hashlib.sha256(url.encode()).hexdigest()[:16]}"
                    )
                    with open_upstream(pin.upstream) as src:
                        stream_to_file(src, archive, cap=request.max_file_bytes)
                    archives[url] = archive
                extract_member(archive, pin.member, target)
                sha, size = hash_file(target, cap=cap)
            else:
                with open_upstream(pin.upstream) as src:
                    sha, size = stream_to_file(src, target, cap=cap)
                    oid = hub_git_blob_oid(src, str(pin.upstream.get("url") or ""))
                if oid is not None and git_blob_sha1(target) != oid:
                    raise StagingError(
                        "HASH_MISMATCH",
                        f"{pin.path}: the bytes are not the Git blob {oid} the Hub names",
                    )
            _verify(pin, sha, size)
            entries.append((pin.path, sha, size))
            spooled[pin.path] = target
        for archive in archives.values():
            archive.unlink(missing_ok=True)
        for out in recipe_outputs.values():
            shutil.rmtree(out.parent, ignore_errors=True)

        manifest_bytes = canonical_bundle_manifest(entries)
        digest = hashlib.sha256(manifest_bytes).hexdigest()
        writer = BundleWriter(
            s3,
            request.bucket,
            request.installation_id,
            request.version,
            request.run_id,
            digest,
            part_size=request.part_size,
        )
        _log(f"  bundle sha256:{digest} -> s3://{request.bucket}/{writer.prefix}")
        sizes = {path: size for path, _, size in entries}
        shas = {path: sha for path, sha, _ in entries}
        needs_lease = bool(streamed) or any(
            uses_multipart(sizes[p], request.multipart_threshold) for p in spooled
        )
        receipts: list[ObjectReceipt] = []
        if needs_lease:
            writer.acquire_lease()
        try:
            for path, local in spooled.items():
                if uses_multipart(sizes[path], request.multipart_threshold):
                    with local.open("rb") as src:
                        receipts.append(
                            writer.put_multipart(path, src, shas[path], sizes[path])
                        )
                else:
                    receipts.append(
                        writer.put_single(path, local, shas[path], sizes[path])
                    )
                local.unlink()
                _log(f"  staged {path}")
            for pin in streamed:
                _log(f"  streaming {pin.path} ({pin.size} bytes, multipart)")
                with open_upstream(pin.upstream) as src:
                    receipts.append(
                        writer.put_multipart(pin.path, src, pin.sha256, pin.size or 0)
                    )
        finally:
            if needs_lease:
                writer.release_lease()
        manifest_object = writer.put_bundle_manifest(manifest_bytes)
    finally:
        shutil.rmtree(spool, ignore_errors=True)

    result = {
        "status": "succeeded",
        "runId": request.run_id,
        "installationId": request.installation_id,
        "version": request.version,
        "bucket": request.bucket,
        "bundleDigest": digest,
        "bundlePrefix": writer.prefix,
        "bundleManifest": manifest_object,
        "files": [
            r.as_result()
            for r in sorted(receipts, key=lambda r: r.path.encode("utf-8"))
        ],
        "stagedAt": datetime.now(UTC).isoformat(),
    }
    write_result(s3, request.bucket, request.run_id, result)
    return result


def write_result(s3: Any, bucket: str, run_id: str, result: dict[str, Any]) -> None:
    """``models-staging/<runId>/result.json``: run-scoped, so a retried build overwrites it."""
    s3.put_object(
        Bucket=bucket,
        Key=result_key(run_id),
        Body=json.dumps(result, sort_keys=True, indent=2).encode("utf-8"),
        ContentType="application/json",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage one content-addressed model bundle"
    )
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--list-recipes",
        action="store_true",
        help="print the export recipe ids the manifest needs, one per line, and exit",
    )
    parser.add_argument("--installation-id")
    parser.add_argument("--version")
    parser.add_argument("--run-id")
    parser.add_argument("--bucket")
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--part-size", type=int, default=DEFAULT_PART_SIZE)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION"))
    parser.add_argument(
        "--token-env",
        default="HF_TOKEN",
        help="Environment variable holding the Hub token; absent for public models",
    )
    args = parser.parse_args(argv)
    if args.list_recipes:
        for recipe in recipes_in(load_manifest(args.manifest)):
            print(recipe)  # noqa: T201 - consumed by the buildspec
        return 0
    missing = [
        f"--{n.replace('_', '-')}"
        for n in ("installation_id", "version", "run_id", "bucket")
        if not getattr(args, n)
    ]
    if missing:
        parser.error(f"staging needs {', '.join(missing)}")
    if args.part_size < MIN_PART_SIZE:
        parser.error(f"--part-size must be at least {MIN_PART_SIZE}")

    import boto3  # noqa: PLC0415 — the only non-stdlib dependency, imported when run

    s3 = boto3.client("s3", region_name=args.region)
    work_dir = args.work_dir or Path(tempfile.mkdtemp(prefix="modelctl-stage-"))
    timeout = float(os.environ.get("MODELCTL_STAGE_READ_TIMEOUT", "300"))
    token = os.environ.get(args.token_env) or None
    try:
        request = StageRequest(
            manifest=load_manifest(args.manifest),
            installation_id=args.installation_id,
            version=args.version,
            run_id=args.run_id,
            bucket=args.bucket,
            work_dir=work_dir,
            part_size=args.part_size,
        )
        result = stage(request, s3, default_opener(s3, token=token, timeout=timeout))
    except StagingError as exc:
        _log(f"ERROR {exc}")
        write_result(
            s3,
            args.bucket,
            args.run_id,
            {
                "status": "failed",
                "runId": args.run_id,
                "errorCode": exc.code,
                "message": exc.message,
            },
        )
        return 1
    except Exception as exc:
        # Recorded for the finalizer, then re-raised so the build fails with its trace.
        write_result(
            s3,
            args.bucket,
            args.run_id,
            {
                "status": "failed",
                "runId": args.run_id,
                "errorCode": "BUILD_FAILED",
                "message": f"{type(exc).__name__}: {exc}"[:1000],
            },
        )
        raise
    _log(f"staged {len(result['files'])} files as sha256:{result['bundleDigest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
