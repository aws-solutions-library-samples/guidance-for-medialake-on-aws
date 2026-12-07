"""Registry-to-registry image copy over the ECR API."""

from __future__ import annotations

import hashlib
import io
import json

import pytest
from botocore.exceptions import ClientError

from image_copy import PART_BYTES, ImageCopyError, copy_image


def _d(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


class Registry:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.images: dict[str, tuple[str, str]] = {}  # digest -> (manifest, tag)
        self.uploads: dict[str, bytearray] = {}
        self.parts: list[int] = []

    # source side
    def batch_get_image(self, repositoryName, imageIds, acceptedMediaTypes):  # noqa: ANN001, ANN201, N803
        d = imageIds[0]["imageDigest"]
        if d not in self.images:
            return {"images": []}
        m = self.images[d][0]
        return {
            "images": [
                {
                    "imageManifest": m,
                    "imageManifestMediaType": json.loads(m)["mediaType"],
                }
            ]
        }

    def get_download_url_for_layer(self, repositoryName, layerDigest):  # noqa: ANN001, ANN201, N803
        return {"downloadUrl": layerDigest}

    # destination side
    def describe_images(self, repositoryName, imageIds):  # noqa: ANN001, ANN201, N803
        d = imageIds[0]["imageDigest"]
        if d not in self.images:
            raise ClientError(
                {"Error": {"Code": "ImageNotFoundException"}}, "DescribeImages"
            )
        return {"imageDetails": [{"imageDigest": d}]}

    def batch_check_layer_availability(self, repositoryName, layerDigests):  # noqa: ANN001, ANN201, N803
        return {
            "layers": [
                {
                    "layerDigest": d,
                    "layerAvailability": "AVAILABLE"
                    if d in self.blobs
                    else "UNAVAILABLE",
                }
                for d in layerDigests
            ]
        }

    def initiate_layer_upload(self, repositoryName):  # noqa: ANN001, ANN201, N803
        uid = f"u{len(self.uploads)}"
        self.uploads[uid] = bytearray()
        return {"uploadId": uid}

    def upload_layer_part(
        self, repositoryName, uploadId, partFirstByte, partLastByte, layerPartBlob
    ):  # noqa: ANN001, ANN201, N803
        assert (
            len(self.uploads[uploadId]) == partFirstByte
            and len(layerPartBlob) <= PART_BYTES
        )
        assert partLastByte == partFirstByte + len(layerPartBlob) - 1
        self.uploads[uploadId] += layerPartBlob
        self.parts.append(len(layerPartBlob))

    def complete_layer_upload(self, repositoryName, uploadId, layerDigests):  # noqa: ANN001, ANN201, N803
        self.blobs[layerDigests[0]] = bytes(self.uploads.pop(uploadId))

    def put_image(
        self,
        repositoryName,
        imageManifest,
        imageManifestMediaType,
        imageTag,
        imageDigest,
    ):  # noqa: ANN001, ANN201, N803
        assert _d(imageManifest.encode()) == imageDigest
        self.images[imageDigest] = (imageManifest, imageTag)


def _image(reg: Registry, layers: list[bytes]) -> str:
    config = b'{"architecture":"amd64"}'
    for b in (config, *layers):
        reg.blobs[_d(b)] = b
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
            "config": {"digest": _d(config)},
            "layers": [{"digest": _d(b)} for b in layers],
        }
    )
    digest = _d(manifest.encode())
    reg.images[digest] = (manifest, "src")
    return digest


def _opener(src: Registry, corrupt: str | None = None):  # noqa: ANN202
    return lambda digest: io.BytesIO(
        b"x" + src.blobs[digest] if digest == corrupt else src.blobs[digest]
    )


def test_copies_every_blob_in_parts_and_puts_the_manifest() -> None:
    src, dst = Registry(), Registry()
    big = bytes(range(256)) * (PART_BYTES // 256 * 2 + 10)  # just over two parts
    digest = _image(src, [b"small", big])
    r = copy_image(
        src,
        dst,
        src_repo="a",
        dst_repo="b",
        digest=digest,
        tag="t",
        opener=_opener(src),
    )
    assert r.digest == digest and r.layers_copied == 3 and not r.already_present
    assert dst.images[digest][1] == "t"
    assert max(dst.parts) == PART_BYTES and dst.blobs[_d(big)] == big


def test_a_second_copy_is_a_no_op_and_present_layers_are_skipped() -> None:
    src, dst = Registry(), Registry()
    digest = _image(src, [b"one", b"two"])
    dst.blobs[_d(b"one")] = b"one"
    r = copy_image(
        src,
        dst,
        src_repo="a",
        dst_repo="b",
        digest=digest,
        tag="t",
        opener=_opener(src),
    )
    assert r.layers_skipped == 1 and r.layers_copied == 2
    again = copy_image(
        src,
        dst,
        src_repo="a",
        dst_repo="b",
        digest=digest,
        tag="t",
        opener=_opener(src),
    )
    assert again.already_present


def test_a_blob_altered_in_transit_fails_the_copy() -> None:
    src, dst = Registry(), Registry()
    digest = _image(src, [b"layer"])
    with pytest.raises(ImageCopyError) as exc:
        copy_image(
            src,
            dst,
            src_repo="a",
            dst_repo="b",
            digest=digest,
            tag="t",
            opener=_opener(src, _d(b"layer")),
        )
    assert exc.value.code == "REPLICA_IMAGE_MISMATCH"
    assert digest not in dst.images


def test_a_missing_source_image_is_reported() -> None:
    with pytest.raises(ImageCopyError) as exc:
        copy_image(
            Registry(),
            Registry(),
            src_repo="a",
            dst_repo="b",
            digest="sha256:" + "0" * 64,
            tag="t",
        )
    assert exc.value.code == "REPLICA_IMAGE_MISSING"
