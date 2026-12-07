"""Content-addressed bundles, build names and image tags.

The canonical bundle manifest is the single trust anchor a serving image receives
(``bundleDigest``): the staging build writes it as ``_bundle.json`` beside the
weights, the finalizer recomputes its digest, and the startup verifier re-hashes every
file against it. Its bytes are therefore defined exactly here:

* entries ``{"path", "sha256", "size"}`` sorted by the UTF-8 bytes of ``path``;
* the document ``{"files": [...], "version": 1}`` serialized as JSON with sorted keys,
  ``(",", ":")`` separators and ``ensure_ascii=False``, encoded UTF-8, no trailing newline;
* ``bundleDigest`` is the lowercase hex SHA-256 of those bytes.

``scripts/model_runtime/stage_bundle.py`` runs inside CodeBuild with the standard library
and boto3 only, so it carries a copy of :func:`canonical_bundle_manifest`; a test pins the
two to the same bytes (a duplicate is allowed only when a test pins it).

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

__all__ = [
    "BUNDLE_MANIFEST_FILE",
    "BUNDLE_MANIFEST_VERSION",
    "MULTIPART_THRESHOLD",
    "BundleEntry",
    "BundlePathError",
    "build_role_name",
    "bundle_digest",
    "bundle_object_key",
    "bundle_root",
    "bundles_subtree",
    "canonical_bundle_manifest",
    "checksum_b64",
    "composite_checksum",
    "image_result_key",
    "image_tag",
    "lease_key",
    "normalize_logical_path",
    "parse_image_ref",
    "run_hash",
    "staging_prefix",
    "staging_result_key",
]

#: The canonical manifest beside the weights; never a weight path (reserved).
BUNDLE_MANIFEST_FILE = "_bundle.json"
BUNDLE_MANIFEST_VERSION = 1
#: S3's single-``PutObject`` ceiling: larger files are multipart.
MULTIPART_THRESHOLD = 5 * 1024**3

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
#: Key segments taken from table items; never a path separator or a traversal.
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
#: ``extensions/images/<image_id>/<x.y.z>`` (the manifest's ``ImageSource.ref``).
_IMAGE_REF = re.compile(
    r"^extensions/images/(?P<id>[a-z0-9][a-z0-9-]*)/(?P<version>\d+\.\d+\.\d+)$"
)
#: ECR tag charset and length (``[a-zA-Z0-9-_.]``, at most 128).
_ECR_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
#: IAM role names are at most 64 characters.
_ROLE_NAME_MAX = 64
#: Characters of ``sha256(run_id)`` in the ephemeral role name.
RUN_HASH_LENGTH = 16


class BundlePathError(ValueError):
    """A logical path, key segment or bundle table violates the bundle rules."""


@dataclass(frozen=True)
class BundleEntry:
    """One row of the canonical bundle manifest: logical path, full SHA-256, size."""

    path: str
    sha256: str
    size: int

    def __post_init__(self) -> None:
        normalize_logical_path(self.path)
        if not _SHA256.match(self.sha256):
            raise BundlePathError(f"{self.path}: sha256 must be 64 lowercase hex characters")
        if not isinstance(self.size, int) or isinstance(self.size, bool) or self.size < 0:
            raise BundlePathError(f"{self.path}: size must be a non-negative integer")


def normalize_logical_path(path: str) -> str:
    """Return ``path`` if it is a normalized loader-visible relative POSIX path.

    Refused (never rewritten — a silent rewrite would change what the loader sees):
    empty, a leading ``/``, a backslash, an empty, ``.`` or ``..`` segment, a NUL or
    control character, and the reserved :data:`BUNDLE_MANIFEST_FILE`.
    """
    if not isinstance(path, str) or not path:
        raise BundlePathError("a logical path must be a non-empty string")
    if path.startswith("/"):
        raise BundlePathError(f"{path!r}: a logical path is relative (no leading '/')")
    if "\\" in path:
        raise BundlePathError(f"{path!r}: a logical path uses '/' only (no backslash)")
    if any(ord(c) < 0x20 or c == "\x7f" for c in path):
        raise BundlePathError(f"{path!r}: control characters are not allowed")
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        raise BundlePathError(f"{path!r}: no empty, '.' or '..' segment")
    if path == BUNDLE_MANIFEST_FILE:
        raise BundlePathError(f"{path!r} is reserved for the canonical bundle manifest")
    return path


def _ordered(entries: Iterable[BundleEntry]) -> list[BundleEntry]:
    rows = sorted(entries, key=lambda e: e.path.encode("utf-8"))
    seen: set[str] = set()
    for row in rows:
        if row.path in seen:
            raise BundlePathError(f"duplicate logical path {row.path!r}")
        seen.add(row.path)
    if not rows:
        raise BundlePathError("a bundle has at least one file")
    return rows


def canonical_bundle_manifest(entries: Iterable[BundleEntry]) -> bytes:
    """The exact bytes of ``_bundle.json`` (module docstring)."""
    doc = {
        "files": [{"path": e.path, "sha256": e.sha256, "size": e.size} for e in _ordered(entries)],
        "version": BUNDLE_MANIFEST_VERSION,
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def bundle_digest(entries: Iterable[BundleEntry]) -> str:
    """``bundleDigest``: hex SHA-256 of :func:`canonical_bundle_manifest`."""
    return hashlib.sha256(canonical_bundle_manifest(entries)).hexdigest()


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def _segment(value: str, what: str) -> str:
    if not _SEGMENT.match(value or ""):
        raise BundlePathError(f"{what} {value!r} is not a safe key segment")
    return value


def _digest(value: str) -> str:
    if not _SHA256.match(value or ""):
        raise BundlePathError(f"bundle digest {value!r} must be 64 lowercase hex characters")
    return value


def bundles_subtree(installation_id: str, version: str) -> str:
    """``models/<installationId>/<version>/bundles/sha256/`` — every bundle of a Version."""
    return (
        f"models/{_segment(installation_id, 'installation id')}/"
        f"{_segment(version, 'version')}/bundles/sha256/"
    )


def bundle_root(installation_id: str, version: str, digest: str) -> str:
    """The content-addressed bundle root the loader sees (``ModelDataSource``)."""
    return f"{bundles_subtree(installation_id, version)}{_digest(digest)}/"


def bundle_object_key(installation_id: str, version: str, digest: str, path: str) -> str:
    return bundle_root(installation_id, version, digest) + normalize_logical_path(path)


def lease_key(installation_id: str, version: str, digest: str) -> str:
    """The conditional multipart lease. Outside every bundle root, so the loader never sees it."""
    return f"{bundles_subtree(installation_id, version)}_leases/{_digest(digest)}"


def _run(run_id: str) -> str:
    if not _RUN_ID.match(run_id or ""):
        raise BundlePathError(f"run id {run_id!r} must match {_RUN_ID.pattern}")
    return run_id


def staging_prefix(run_id: str) -> str:
    """``models-staging/<runId>/``: run-scoped and expired after one day."""
    return f"models-staging/{_run(run_id)}/"


def staging_result_key(run_id: str) -> str:
    return f"{staging_prefix(run_id)}result.json"


def image_result_key(run_id: str, image_key: str) -> str:
    """One result per image key of a run (a run may build several keys)."""
    contract, sep, arch = image_key.partition("#")
    if not sep:
        raise BundlePathError(f"image key {image_key!r} is not '<contract>#<architecture>'")
    return f"{staging_prefix(run_id)}image-{_segment(contract, 'contract')}-{_segment(arch, 'arch')}.json"


# ---------------------------------------------------------------------------
# Checksums
# ---------------------------------------------------------------------------


def checksum_b64(sha256_hex: str) -> str:
    """S3 ``ChecksumSHA256`` (base64 of the raw digest) of a hex SHA-256."""
    return base64.b64encode(bytes.fromhex(_digest(sha256_hex))).decode("ascii")


def composite_checksum(part_digests: Sequence[bytes]) -> str:
    """S3's composite ``ChecksumSHA256`` of a multipart object: ``b64(sha256(∥parts))-N``.

    Deterministic for the same bytes and part size, so a competing run's object can be
    compared with what this run would have completed.
    """
    if not part_digests:
        raise BundlePathError("a multipart object has at least one part")
    joined = hashlib.sha256(b"".join(part_digests)).digest()
    return f"{base64.b64encode(joined).decode('ascii')}-{len(part_digests)}"


# ---------------------------------------------------------------------------
# Images and build roles
# ---------------------------------------------------------------------------


def parse_image_ref(ref: str) -> tuple[str, str]:
    """``extensions/images/<id>/<version>`` → ``(image_id, version)``."""
    match = _IMAGE_REF.match(ref or "")
    if not match:
        raise BundlePathError(f"image ref {ref!r} is not extensions/images/<id>/<x.y.z>")
    return match.group("id"), match.group("version")


def image_tag(image_id: str, version: str, contract: str, arch: str, source_hash: str) -> str:
    """``<image_id>-<version>-<contract>-<arch>-<sha12>``: immutable, content-addressed."""
    tag = f"{image_id}-{version}-{contract}-{arch}-{_digest(source_hash)[:12]}"
    if not _ECR_TAG.match(tag):
        raise BundlePathError(f"image tag {tag!r} is not a valid ECR tag")
    return tag


def run_hash(run_id: str) -> str:
    return hashlib.sha256(_run(run_id).encode("utf-8")).hexdigest()[:RUN_HASH_LENGTH]


def build_role_name(resource_prefix: str, environment: str, run_id: str) -> str:
    """``{prefix}-{env}-modelctl-build-<runHash>``; IAM caps names at 64."""
    name = f"{resource_prefix}-{environment}-modelctl-build-{run_hash(run_id)}"
    if len(name) > _ROLE_NAME_MAX:
        raise BundlePathError(f"build role name {name!r} exceeds {_ROLE_NAME_MAX} characters")
    return name
