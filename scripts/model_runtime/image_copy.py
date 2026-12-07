"""Copy one image by digest between ECR repositories with the ECR API.

The replicator pulls with its home credentials and pushes with a location session, so source
and destination are two separate clients. No Docker daemon and no local disk: each layer streams
from its pre-signed download URL straight into ``UploadLayerPart`` calls of at most 20 MiB (the
ECR limit), in order, and the manifest is put last under its immutable tag.

Idempotent and restartable: a layer the destination already has (``BatchCheckLayerAvailability``)
is skipped, and a manifest already present under the tag with the same digest is treated as done
after ``DescribeImages`` confirms it. A copy interrupted by an expired session is resumed by
calling again with a new destination client.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from botocore.exceptions import ClientError

__all__ = ["CopyResult", "ImageCopyError", "copy_image", "PART_BYTES"]

#: ECR's maximum ``UploadLayerPart`` size.
PART_BYTES = 20 * 1024 * 1024
_MEDIA_TYPES = [
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
]


class ImageCopyError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class CopyResult:
    digest: str
    layers_copied: int = 0
    layers_skipped: int = 0
    bytes_copied: int = 0
    seconds: float = 0.0
    already_present: bool = False
    timings: list[dict[str, Any]] = field(default_factory=list)


def _describe(client: Any, repository: str, digest: str) -> str | None:
    try:
        out = client.describe_images(
            repositoryName=repository, imageIds=[{"imageDigest": digest}]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] in (
            "ImageNotFoundException",
            "RepositoryNotFoundException",
        ):
            return None
        raise
    details = out.get("imageDetails") or []
    return details[0]["imageDigest"] if details else None


def _open(url: str):  # noqa: ANN202 - an HTTP response
    return urllib.request.urlopen(url, timeout=120)  # noqa: S310 - an ECR pre-signed https URL


def _copy_blob(
    src: Any,
    dst: Any,
    *,
    src_repo: str,
    dst_repo: str,
    digest: str,
    opener: Callable[[str], Any],
) -> int:
    url = src.get_download_url_for_layer(repositoryName=src_repo, layerDigest=digest)[
        "downloadUrl"
    ]
    upload = dst.initiate_layer_upload(repositoryName=dst_repo)["uploadId"]
    sha = hashlib.sha256()
    first = 0
    with opener(url) as body:
        while True:
            chunk = body.read(PART_BYTES)
            if not chunk:
                break
            # ``read`` may return less than asked; keep filling to whole parts.
            while len(chunk) < PART_BYTES:
                more = body.read(PART_BYTES - len(chunk))
                if not more:
                    break
                chunk += more
            sha.update(chunk)
            dst.upload_layer_part(
                repositoryName=dst_repo,
                uploadId=upload,
                partFirstByte=first,
                partLastByte=first + len(chunk) - 1,
                layerPartBlob=chunk,
            )
            first += len(chunk)
    if "sha256:" + sha.hexdigest() != digest:
        raise ImageCopyError(
            "REPLICA_IMAGE_MISMATCH", f"blob {digest} hashed differently in transit"
        )
    try:
        dst.complete_layer_upload(
            repositoryName=dst_repo, uploadId=upload, layerDigests=[digest]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "LayerAlreadyExistsException":
            raise
    return first


def copy_image(
    src: Any,
    dst: Any,
    *,
    src_repo: str,
    dst_repo: str,
    digest: str,
    tag: str,
    opener: Callable[[str], Any] = _open,
    clock: Callable[[], float] = time.monotonic,
    concurrency: int = 4,
) -> CopyResult:
    """Copy ``src_repo@digest`` to ``dst_repo:tag``; the result's digest is the destination's."""
    started = clock()
    if _describe(dst, dst_repo, digest) == digest:
        return CopyResult(digest=digest, already_present=True)
    images = src.batch_get_image(
        repositoryName=src_repo,
        imageIds=[{"imageDigest": digest}],
        acceptedMediaTypes=_MEDIA_TYPES,
    )["images"]
    if not images:
        raise ImageCopyError(
            "REPLICA_IMAGE_MISSING", f"{src_repo}@{digest} is not in the source"
        )
    manifest_text = images[0]["imageManifest"]
    media_type = images[0].get("imageManifestMediaType") or json.loads(
        manifest_text
    ).get("mediaType")
    if "sha256:" + hashlib.sha256(manifest_text.encode()).hexdigest() != digest:
        raise ImageCopyError(
            "REPLICA_IMAGE_MISMATCH", "the source manifest does not hash to its digest"
        )
    manifest = json.loads(manifest_text)
    blobs = [
        manifest["config"]["digest"],
        *(layer["digest"] for layer in manifest["layers"]),
    ]
    have = dst.batch_check_layer_availability(
        repositoryName=dst_repo, layerDigests=blobs
    )
    present = {
        layer["layerDigest"]
        for layer in have.get("layers", [])
        if layer.get("layerAvailability") == "AVAILABLE"
    }
    result = CopyResult(digest=digest)
    todo = [b for b in blobs if b not in present]
    result.layers_skipped = len(blobs) - len(todo)

    def one(blob: str) -> dict[str, Any]:
        t = clock()
        size = _copy_blob(
            src, dst, src_repo=src_repo, dst_repo=dst_repo, digest=blob, opener=opener
        )
        return {"digest": blob, "bytes": size, "seconds": round(clock() - t, 1)}

    # Parts of one layer are sequential (ECR requires it); separate layers are independent.
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        for timing in pool.map(one, todo):
            result.layers_copied += 1
            result.bytes_copied += timing["bytes"]
            result.timings.append(timing)
    try:
        dst.put_image(
            repositoryName=dst_repo,
            imageManifest=manifest_text,
            imageManifestMediaType=media_type,
            imageTag=tag,
            imageDigest=digest,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in (
            "ImageAlreadyExistsException",
            "ImageTagAlreadyExistsException",
        ):
            raise
    landed = _describe(dst, dst_repo, digest)
    if landed != digest:
        raise ImageCopyError(
            "REPLICA_IMAGE_MISMATCH", f"the destination holds {landed}, not {digest}"
        )
    result.seconds = round(clock() - started, 1)
    return result
