"""S3 receipt verification shared by the build resolver and finalizer.

A receipt is trusted only after S3 confirms it object by object, by exact key and
version ID:

* **one part** (``part_count == 1``): S3's ``ChecksumSHA256`` must equal the base64 of
  the file's full SHA-256, and the size must match;
* **multipart**: S3's SHA-256 is composite, so it is compared with the composite the
  build recorded (``<b64>-<N>``; S3 may report it without the suffix), and the part count
  must match. The full-file hash was checked by the build before it completed the upload
  and is re-checked by the serving image at startup, so S3 metadata is never the
  only trust boundary. User metadata (``x-amz-meta-*``) is never read.

No module here imports an AWS SDK: it calls the :class:`~...infra.build_aws.ArtifactObjects`
port.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol

from ..errors import ErrorCode
from ..manifest import ValidatedModelPackage
from ..state.bundle import (
    BUNDLE_MANIFEST_FILE,
    BundleEntry,
    BundlePathError,
    bundle_digest,
    bundle_root,
    canonical_bundle_manifest,
    checksum_b64,
)
from ..state.entities import ArtifactBundle, FileReceipt

__all__ = [
    "BuildVerificationError",
    "ObjectReader",
    "bundle_owner",
    "bundle_receipt_holds",
    "check_against_pins",
    "pinned_files",
    "verify_bundle_manifest",
    "verify_object",
]


class BuildVerificationError(Exception):
    """A build output disagrees with what S3, ECR or CodeBuild report; ``code`` is recorded."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message


class ObjectReader(Protocol):
    def attributes(self, key: str, version_id: str) -> dict[str, Any] | None: ...

    def head(
        self, key: str, version_id: str, *, part_number: int | None = None
    ) -> dict[str, Any]: ...

    def get_bytes(self, key: str, version_id: str | None = None) -> bytes | None: ...


def _without_parts(checksum: str | None) -> str:
    return (checksum or "").split("-", 1)[0]


def verify_object(
    objects: ObjectReader,
    *,
    key: str,
    path: str,
    sha256: str,
    size: int,
    version_id: str | None,
    part_count: int,
    stored_checksum: str | None,
) -> FileReceipt:
    """Confirm one object version in S3 and return its receipt (``BUNDLE_DIGEST_MISMATCH``)."""
    mismatch = ErrorCode.BUNDLE_DIGEST_MISMATCH
    if not version_id:
        raise BuildVerificationError(mismatch, f"{key}: no S3 version ID (the bucket is versioned)")
    attrs = objects.attributes(key, version_id)
    if attrs is None:
        raise BuildVerificationError(mismatch, f"{key}@{version_id} does not exist")
    if attrs.get("ObjectSize") != size:
        raise BuildVerificationError(
            mismatch, f"{key}: S3 size {attrs.get('ObjectSize')} != receipt size {size}"
        )
    checksum = (attrs.get("Checksum") or {}).get("ChecksumSHA256")
    parts = (attrs.get("ObjectParts") or {}).get("TotalPartsCount")
    if parts is None:
        parts = objects.head(key, version_id, part_number=1).get("PartsCount")
    if part_count == 1:
        if checksum != checksum_b64(sha256):
            raise BuildVerificationError(
                mismatch, f"{key}: S3 ChecksumSHA256 {checksum} is not the pinned SHA-256"
            )
        if parts not in (None, 1):
            raise BuildVerificationError(mismatch, f"{key}: S3 reports {parts} parts, not one")
        stored = checksum
    else:
        if not checksum or _without_parts(checksum) != _without_parts(stored_checksum):
            raise BuildVerificationError(
                mismatch, f"{key}: S3 composite checksum {checksum} != receipt {stored_checksum}"
            )
        if parts != part_count:
            raise BuildVerificationError(
                mismatch, f"{key}: S3 reports {parts} parts, the receipt {part_count}"
            )
        stored = stored_checksum
    return FileReceipt(
        path=path,
        sha256=sha256,
        size=size,
        s3_version_id=version_id,
        part_count=part_count,
        stored_checksum=stored,
    )


def pinned_files(package: ValidatedModelPackage) -> dict[str, tuple[str, int | None]]:
    """``logicalPath → (sha256, declared size)`` from the package's weights."""
    return {w.path: (w.sha256, w.size) for w in package.package.spec.weights}


def _check_against_pins(package: ValidatedModelPackage, entries: Iterable[BundleEntry]) -> None:
    pins = pinned_files(package)
    rows = {e.path: e for e in entries}
    if set(rows) != set(pins):
        raise BuildVerificationError(
            ErrorCode.BUNDLE_DIGEST_MISMATCH,
            f"bundle paths {sorted(rows)} are not the package's {sorted(pins)}",
        )
    for path, (sha, size) in pins.items():
        row = rows[path]
        if row.sha256 != sha or (size is not None and row.size != size):
            raise BuildVerificationError(
                ErrorCode.BUNDLE_DIGEST_MISMATCH, f"{path} does not match its pin"
            )


def verify_bundle_manifest(
    objects: ObjectReader,
    *,
    installation_id: str,
    version: str,
    digest: str,
    entries: list[BundleEntry],
    manifest_version_id: str | None,
) -> None:
    """``_bundle.json`` holds exactly the canonical bytes whose SHA-256 is ``digest``."""
    expected = canonical_bundle_manifest(entries)
    if bundle_digest(entries) != digest:
        raise BuildVerificationError(
            ErrorCode.BUNDLE_DIGEST_MISMATCH,
            f"the receipt's files hash to {bundle_digest(entries)}, not {digest}",
        )
    key = bundle_root(installation_id, version, digest) + BUNDLE_MANIFEST_FILE
    body = objects.get_bytes(key, manifest_version_id)
    if body != expected:
        raise BuildVerificationError(
            ErrorCode.BUNDLE_DIGEST_MISMATCH, f"{key} is missing or is not the canonical manifest"
        )


def bundle_owner(bundle: ArtifactBundle, version: str, default: str) -> str:
    """The installation whose prefix holds ``bundle`` (a reused bundle is another's), else ``default``."""
    parts = bundle.bundle_prefix.split("/")
    if len(parts) >= 2 and parts[0] == "models" and parts[1]:
        try:
            if bundle.bundle_prefix == bundle_root(parts[1], version, bundle.bundle_digest):
                return parts[1]
        except BundlePathError:
            pass
    return default


def bundle_receipt_holds(
    objects: ObjectReader,
    bundle: ArtifactBundle,
    package: ValidatedModelPackage,
    *,
    installation_id: str,
    version: str,
) -> bool:
    """The resolver's skip check: every recorded receipt still holds in S3."""
    if not bundle.bundle_digest or not bundle.files:
        return False
    try:
        entries = [BundleEntry(f.path, f.sha256, f.size) for f in bundle.files]
        _check_against_pins(package, entries)
        if bundle.bundle_prefix != bundle_root(installation_id, version, bundle.bundle_digest):
            return False
        verify_bundle_manifest(
            objects,
            installation_id=installation_id,
            version=version,
            digest=bundle.bundle_digest,
            entries=entries,
            manifest_version_id=bundle.manifest_version_id,
        )
        for f in bundle.files:
            verify_object(
                objects,
                key=bundle.bundle_prefix + f.path,
                path=f.path,
                sha256=f.sha256,
                size=f.size,
                version_id=f.s3_version_id,
                part_count=f.part_count,
                stored_checksum=f.stored_checksum,
            )
    except (BuildVerificationError, BundlePathError):
        return False
    return True


def check_against_pins(package: ValidatedModelPackage, entries: Iterable[BundleEntry]) -> None:
    """Public form of the pin check (the finalizer refuses a result that drifted)."""
    _check_against_pins(package, entries)
