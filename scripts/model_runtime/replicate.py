"""Replicate one ArtifactSet into one location.

Run by the home ``{prefix}-{env}-modelctl-replicator`` CodeBuild project under its static
service role ``{prefix}-{env}-modelctl-replicator-build``. Input is one JSON document in
``REPLICA_REQUEST`` (written by the home location worker):

    {runId, locationId, account, region, locationRoleArn, externalId, deployment, environment,
     images: [{key, sourceRepository, digest, tag}], destRepository,
     sourceBucket, bundlePrefix, bundleDigest, manifestVersionId,
     files: [{path, sha256, size, s3VersionId, storedChecksum}],
     destBucket, destKmsKeyArn, resultBucket, resultKey}

* **Images** are pulled with the build's own (home) credentials and pushed with a chained
  session on the location's model location role, tagged ``medialake:operation =
  replicate-image``: the location repository grants push to that role only.
* **Bundle objects** are copied with the build's own credentials: the location's artifact bucket
  and KMS key grant exactly this role. Objects up to 5 GB use ``CopyObject`` with
  ``If-None-Match: *`` (412 on an existing key, task 8.0). Larger ones use ``UploadPartCopy`` on
  the source's own part boundaries and a conditional ``CompleteMultipartUpload``, so the
  destination's composite SHA-256 equals the source's and is checked against it.

The result (per image key the destination digest, per object the version ID and checksum) is
written to ``resultBucket/resultKey``; the location agent then verifies the replica in place.
Every step is idempotent: a rerun finds images and objects already present and checks them.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from image_copy import ImageCopyError, copy_image

SINGLE_COPY_LIMIT = 5 * 1024**3
FILE_WORKERS = 8
PART_WORKERS = 16
#: A ``CopyObject`` of several GB across regions answers only when the copy ends.
S3_CONFIG = Config(
    read_timeout=3600,
    retries={"max_attempts": 4, "mode": "standard"},
    max_pool_connections=FILE_WORKERS * PART_WORKERS,
)
SOURCE_IDENTITY = "system.replicator"


class ReplicaError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _strip_parts(checksum: str | None) -> str:
    return (checksum or "").split("-", 1)[0]


def location_session(req: dict[str, Any], sts: Any) -> dict[str, str]:
    """The chained ``replicate-image`` session on the model location role."""
    creds = sts.assume_role(
        RoleArn=req["locationRoleArn"],
        RoleSessionName=f"modelctl-replicate-{req['locationId']}"[:64],
        ExternalId=req["externalId"],
        SourceIdentity=SOURCE_IDENTITY,
        Tags=[
            {"Key": "medialake:deployment", "Value": req["deployment"]},
            {"Key": "medialake:location", "Value": req["locationId"]},
            {"Key": "medialake:operation", "Value": "replicate-image"},
        ],
        DurationSeconds=3600,
    )["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


def copy_images(
    req: dict[str, Any], src_ecr: Any, dst_ecr_factory: Any
) -> dict[str, Any]:
    out = {}
    for image in req["images"]:
        # A new session per image: a copy that outlives one fails and is resumed on the next.
        for attempt in range(3):
            try:
                result = copy_image(
                    src_ecr,
                    dst_ecr_factory(),
                    src_repo=image["sourceRepository"],
                    dst_repo=req["destRepository"],
                    digest=image["digest"],
                    tag=image["tag"],
                )
                break
            except ClientError as exc:
                if (
                    exc.response["Error"]["Code"] != "ExpiredTokenException"
                    or attempt == 2
                ):
                    raise
        out[image["key"]] = {
            "ref": f"{req['destRepository']}@{result.digest}",
            "digest": result.digest,
            "bytesCopied": result.bytes_copied,
            "seconds": result.seconds,
            "alreadyPresent": result.already_present,
        }
    return out


def _existing(s3: Any, bucket: str, key: str) -> dict[str, Any] | None:
    try:
        return s3.get_object_attributes(
            Bucket=bucket,
            Key=key,
            ObjectAttributes=["Checksum", "ObjectParts", "ObjectSize"],
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("NoSuchKey", "404", "NotFound"):
            return None
        raise


def _check_landed(
    s3: Any, req: dict[str, Any], f: dict[str, Any], key: str
) -> dict[str, str]:
    got = _existing(s3, req["destBucket"], key)
    if got is None:
        raise ReplicaError(
            "REPLICA_CHECKSUM_MISMATCH", f"{key} is missing after the copy"
        )
    checksum = (got.get("Checksum") or {}).get("ChecksumSHA256")
    if int(got.get("ObjectSize", -1)) != int(f["size"]) or _strip_parts(
        checksum
    ) != _strip_parts(f["storedChecksum"]):
        raise ReplicaError(
            "REPLICA_CHECKSUM_MISMATCH",
            f"{key} holds another object (size {got.get('ObjectSize')}, checksum {checksum})",
        )
    return {"versionId": str(got.get("VersionId") or ""), "checksum": str(checksum)}


#: Read size when re-hashing a landed multipart object.
REHASH_CHUNK = 8 * 1024 * 1024


def rehash_landed(
    s3: Any, bucket: str, key: str, version_id: str, expected: str
) -> str:
    """Stream the location's own copy and return its full SHA-256.

    S3 stores only a composite checksum for a multipart object, which proves the parts and
    not the file. The copy that landed in the location is read back and hashed whole, and a
    digest other than the one the build recorded is ``REPLICA_CHECKSUM_MISMATCH``.
    """
    body = s3.get_object(Bucket=bucket, Key=key, VersionId=version_id)["Body"]
    digest = hashlib.sha256()
    for chunk in iter(lambda: body.read(REHASH_CHUNK), b""):
        digest.update(chunk)
    got = digest.hexdigest()
    if got != expected:
        raise ReplicaError(
            "REPLICA_CHECKSUM_MISMATCH",
            f"{key}: the location's copy hashes to {got}, not {expected}",
        )
    return got


def _copy_multipart(
    s3: Any, req: dict[str, Any], f: dict[str, Any], key: str, source_s3: Any
) -> None:
    """``UploadPartCopy`` on the source's own part boundaries, concurrently, then a
    conditional complete: the destination's composite checksum equals the source's."""
    src_key = req["bundlePrefix"] + f["path"]
    parts = source_s3.get_object_attributes(
        Bucket=req["sourceBucket"],
        Key=src_key,
        VersionId=f["s3VersionId"],
        ObjectAttributes=["ObjectParts"],
        MaxParts=1000,
    )["ObjectParts"]["Parts"]
    upload = s3.create_multipart_upload(
        Bucket=req["destBucket"],
        Key=key,
        ChecksumAlgorithm="SHA256",
        ServerSideEncryption="aws:kms",
        SSEKMSKeyId=req["destKmsKeyArn"],
    )["UploadId"]
    ranges, first = [], 0
    for part in parts:
        last = first + int(part["Size"]) - 1
        ranges.append((part, first, last))
        first = last + 1

    def copy_part(item: tuple[dict[str, Any], int, int]) -> dict[str, Any]:
        part, start, end = item
        r = s3.upload_part_copy(
            Bucket=req["destBucket"],
            Key=key,
            UploadId=upload,
            PartNumber=int(part["PartNumber"]),
            CopySource={
                "Bucket": req["sourceBucket"],
                "Key": src_key,
                "VersionId": f["s3VersionId"],
            },
            CopySourceRange=f"bytes={start}-{end}",
        )["CopyPartResult"]
        if r.get("ChecksumSHA256") != part.get("ChecksumSHA256"):
            raise ReplicaError(
                "REPLICA_CHECKSUM_MISMATCH", f"{key} part {part['PartNumber']} differs"
            )
        return {
            "PartNumber": int(part["PartNumber"]),
            "ETag": r["ETag"],
            "ChecksumSHA256": r["ChecksumSHA256"],
        }

    try:
        with ThreadPoolExecutor(PART_WORKERS) as pool:
            done = sorted(pool.map(copy_part, ranges), key=lambda d: d["PartNumber"])
        s3.complete_multipart_upload(
            Bucket=req["destBucket"],
            Key=key,
            UploadId=upload,
            IfNoneMatch="*",
            MultipartUpload={"Parts": done},
        )
    except BaseException:
        s3.abort_multipart_upload(Bucket=req["destBucket"], Key=key, UploadId=upload)
        raise


def manifest_entry(req: dict[str, Any], s3: Any) -> dict[str, Any] | None:
    """The bundle's ``_bundle.json`` as a file entry, read from home by its version ID.

    Its SHA-256 is the bundle digest by definition (``state/bundle.py``); its size and stored
    checksum are what S3 holds, so it is copied and checked like every other object.
    """
    if not req.get("manifestVersionId"):
        return None
    attrs = s3.get_object_attributes(
        Bucket=req["sourceBucket"],
        Key=req["bundlePrefix"] + "_bundle.json",
        VersionId=req["manifestVersionId"],
        ObjectAttributes=["Checksum", "ObjectSize"],
    )
    return {
        "path": "_bundle.json",
        "sha256": req["bundleDigest"],
        "size": int(attrs["ObjectSize"]),
        "s3VersionId": req["manifestVersionId"],
        "storedChecksum": (attrs.get("Checksum") or {}).get("ChecksumSHA256"),
    }


def copy_bundle(req: dict[str, Any], s3: Any, source_s3: Any = None) -> dict[str, Any]:
    """Copy every file; ``s3`` is in the location's region, ``source_s3`` in home's.

    Files are copied concurrently, largest first: a cross-region copy is one slow stream
    per request, so throughput comes from running several at once.
    """
    source_s3 = source_s3 or s3

    def one(f: dict[str, Any]) -> tuple[str, dict[str, str]]:
        key = req["bundlePrefix"] + f["path"]
        if _existing(s3, req["destBucket"], key) is None:
            multipart = "-" in str(f.get("storedChecksum") or "")
            try:
                if not multipart and int(f["size"]) <= SINGLE_COPY_LIMIT:
                    s3.copy_object(
                        Bucket=req["destBucket"],
                        Key=key,
                        CopySource={
                            "Bucket": req["sourceBucket"],
                            "Key": key,
                            "VersionId": f["s3VersionId"],
                        },
                        ChecksumAlgorithm="SHA256",
                        ServerSideEncryption="aws:kms",
                        SSEKMSKeyId=req["destKmsKeyArn"],
                        IfNoneMatch="*",
                    )
                else:
                    _copy_multipart(s3, req, f, key, source_s3)
            except ClientError as exc:
                # 412: another run wrote it first; the checksum check below decides.
                if exc.response["Error"]["Code"] not in ("PreconditionFailed", "412"):
                    raise
        landed = _check_landed(s3, req, f, key)
        if "-" in str(f.get("storedChecksum") or ""):
            landed["rehashedSha256"] = rehash_landed(
                s3, req["destBucket"], key, landed["versionId"], str(f["sha256"])
            )
        return f["path"], landed

    order = sorted(req["files"], key=lambda f: -int(f["size"]))
    with ThreadPoolExecutor(FILE_WORKERS) as pool:
        return dict(pool.map(one, order))


def main() -> int:
    req = json.loads(os.environ["REPLICA_REQUEST"])
    region = req["region"]
    home = boto3.session.Session()
    src_ecr = home.client("ecr")
    sts = home.client("sts")
    s3 = home.client("s3", region_name=region, config=S3_CONFIG)
    result: dict[str, Any] = {"runId": req["runId"], "locationId": req["locationId"]}
    started = time.monotonic()
    try:
        result["images"] = copy_images(
            req,
            src_ecr,
            lambda: boto3.client(
                "ecr", region_name=region, **location_session(req, sts)
            ),
        )
        home_s3 = home.client("s3", config=S3_CONFIG)
        manifest = manifest_entry(req, home_s3)
        if manifest is not None:
            req = {**req, "files": [*req["files"], manifest]}
            result["manifest"] = {
                k: manifest[k] for k in ("sha256", "size", "storedChecksum")
            }
        result["objects"] = copy_bundle(req, s3, home_s3)
        result["status"] = "replicated"
    except (ReplicaError, ImageCopyError) as exc:
        result.update(status="failed", code=exc.code, message=str(exc)[:1000])
    except ClientError as exc:
        err = exc.response["Error"]
        result.update(
            status="failed",
            code=err.get("Code", "ClientError"),
            message=str(exc)[:1000],
        )
    result["seconds"] = round(time.monotonic() - started, 1)
    home.client("s3").put_object(
        Bucket=req["resultBucket"],
        Key=req["resultKey"],
        Body=json.dumps(result, sort_keys=True).encode(),
        ContentType="application/json",
    )
    print(json.dumps({k: result.get(k) for k in ("status", "code", "seconds")}))
    return 0 if result["status"] == "replicated" else 1


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["ReplicaError", "copy_bundle", "copy_images", "location_session", "main"]
