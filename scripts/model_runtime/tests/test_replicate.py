"""The replicator's bundle copy and session, on moto S3."""

from __future__ import annotations

import base64
import hashlib

import boto3
import pytest
from moto import mock_aws

import replicate as rep

REGION = "eu-central-1"


@pytest.fixture
def s3(monkeypatch):
    for k, v in {
        "AWS_ACCESS_KEY_ID": "t",
        "AWS_SECRET_ACCESS_KEY": "t",
        "AWS_DEFAULT_REGION": REGION,
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        kms = boto3.client("kms", region_name=REGION)
        key = kms.create_key()["KeyMetadata"]["Arn"]
        for b in ("home-art", "loc-art"):
            client.create_bucket(
                Bucket=b, CreateBucketConfiguration={"LocationConstraint": REGION}
            )
            client.put_bucket_versioning(
                Bucket=b, VersioningConfiguration={"Status": "Enabled"}
            )
        yield client, key


def _put(client, key: str, body: bytes) -> dict:
    out = client.put_object(
        Bucket="home-art", Key=key, Body=body, ChecksumAlgorithm="SHA256"
    )
    return {
        "path": key.split("/", 1)[1],
        "size": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "s3VersionId": out["VersionId"],
        "storedChecksum": base64.b64encode(hashlib.sha256(body).digest()).decode(),
    }


def _req(files, key) -> dict:
    return {
        "bundlePrefix": "b/",
        "sourceBucket": "home-art",
        "destBucket": "loc-art",
        "destKmsKeyArn": key,
        "files": files,
    }


def test_copies_each_object_and_returns_its_version_and_checksum(s3) -> None:
    client, key = s3
    files = [
        _put(client, "b/model.safetensors", b"w" * 1000),
        _put(client, "b/config.json", b"{}"),
    ]
    out = rep.copy_bundle(_req(files, key), client)
    assert set(out) == {"model.safetensors", "config.json"}
    for f in files:
        assert out[f["path"]]["checksum"] == f["storedChecksum"]
        body = client.get_object(Bucket="loc-art", Key="b/" + f["path"])["Body"].read()
        assert hashlib.sha256(body).hexdigest() == f["sha256"]


def test_a_rerun_copies_nothing_and_still_checks(s3) -> None:
    client, key = s3
    files = [_put(client, "b/a.bin", b"aaa")]
    first = rep.copy_bundle(_req(files, key), client)
    again = rep.copy_bundle(_req(files, key), client)
    assert again == first


def test_a_different_object_at_the_destination_is_a_mismatch(s3) -> None:
    client, key = s3
    files = [_put(client, "b/a.bin", b"aaa")]
    client.put_object(
        Bucket="loc-art", Key="b/a.bin", Body=b"other", ChecksumAlgorithm="SHA256"
    )
    with pytest.raises(rep.ReplicaError) as exc:
        rep.copy_bundle(_req(files, key), client)
    assert exc.value.code == "REPLICA_CHECKSUM_MISMATCH"


def test_the_session_is_replicate_image_with_the_external_id() -> None:
    seen = {}

    class Sts:
        def assume_role(self, **kw):
            seen.update(kw)
            return {
                "Credentials": {
                    "AccessKeyId": "a",
                    "SecretAccessKey": "b",
                    "SessionToken": "c",
                }
            }

    req = {
        "locationRoleArn": "arn:aws:iam::1:role/x",
        "locationId": "loc-euc1",
        "externalId": "e" * 64,
        "deployment": "m2-dev",
    }
    creds = rep.location_session(req, Sts())
    assert creds["aws_session_token"] == "c"
    tags = {t["Key"]: t["Value"] for t in seen["Tags"]}
    assert tags == {
        "medialake:deployment": "m2-dev",
        "medialake:location": "loc-euc1",
        "medialake:operation": "replicate-image",
    }
    assert (
        seen["SourceIdentity"] == "system.replicator" and seen["ExternalId"] == "e" * 64
    )


def test_the_manifest_is_copied_as_a_file_entry(s3) -> None:
    client, key = s3
    entry = _put(client, "b/_bundle.json", b'{"files":[]}')
    req = {
        **_req([], key),
        "bundleDigest": entry["sha256"],
        "manifestVersionId": entry["s3VersionId"],
    }
    got = rep.manifest_entry(req, client)
    assert got == {**entry, "path": "_bundle.json"}
    assert rep.manifest_entry({**req, "manifestVersionId": None}, client) is None


def _put_multipart(client, key: str, parts: list[bytes]) -> dict:
    """A multipart object in home, the way staging writes a large file."""
    up = client.create_multipart_upload(
        Bucket="home-art", Key=key, ChecksumAlgorithm="SHA256"
    )
    done = []
    for n, body in enumerate(parts, start=1):
        r = client.upload_part(
            Bucket="home-art",
            Key=key,
            UploadId=up["UploadId"],
            PartNumber=n,
            Body=body,
            ChecksumAlgorithm="SHA256",
        )
        done.append(
            {"PartNumber": n, "ETag": r["ETag"], "ChecksumSHA256": r["ChecksumSHA256"]}
        )
    out = client.complete_multipart_upload(
        Bucket="home-art",
        Key=key,
        UploadId=up["UploadId"],
        MultipartUpload={"Parts": done},
    )
    whole = b"".join(parts)
    attrs = client.get_object_attributes(
        Bucket="home-art", Key=key, ObjectAttributes=["Checksum"]
    )
    checksum = attrs["Checksum"]["ChecksumSHA256"]
    # Real S3 writes a composite checksum as "<base64>-<parts>"; moto omits the suffix.
    if "-" not in checksum:
        checksum = f"{checksum}-{len(parts)}"
    return {
        "path": key.split("/", 1)[1],
        "size": len(whole),
        "sha256": hashlib.sha256(whole).hexdigest(),
        "s3VersionId": out["VersionId"],
        "storedChecksum": checksum,
    }


def test_a_multipart_object_is_rehashed_in_the_location(s3, monkeypatch) -> None:
    """S3's composite checksum proves the parts; the copy that landed is read
    back and hashed whole."""
    client, key = s3

    def part_copy(s3c, req, f, k, _src):  # moto has no ObjectParts: copy it whole
        s3c.copy_object(
            Bucket=req["destBucket"],
            Key=k,
            CopySource={
                "Bucket": req["sourceBucket"],
                "Key": k,
                "VersionId": f["s3VersionId"],
            },
            ChecksumAlgorithm="SHA256",
        )

    monkeypatch.setattr(rep, "_copy_multipart", part_copy)
    monkeypatch.setattr(rep, "_strip_parts", lambda c: (c or "").split("-", 1)[0])
    parts = [b"a" * (5 * 1024 * 1024), b"tail"]
    f = _put_multipart(client, "b/w.bin", parts)
    # The stubbed copy lands one part; real S3 keeps the source's composite. Match it.
    whole = base64.b64encode(hashlib.sha256(b"".join(parts)).digest()).decode()
    f["storedChecksum"] = f"{whole}-2"
    out = rep.copy_bundle(_req([f], key), client)
    assert out["w.bin"]["rehashedSha256"] == f["sha256"]


def test_a_landed_copy_that_hashes_differently_is_refused(s3) -> None:
    client, _ = s3
    put = client.put_object(Bucket="loc-art", Key="b/w.bin", Body=b"tampered")
    with pytest.raises(rep.ReplicaError) as exc:
        rep.rehash_landed(client, "loc-art", "b/w.bin", put["VersionId"], "0" * 64)
    assert exc.value.code == "REPLICA_CHECKSUM_MISMATCH"


def test_a_one_part_object_is_not_rehashed(s3) -> None:
    client, key = s3
    f = _put(client, "b/small.json", b"{}")
    out = rep.copy_bundle(_req([f], key), client)
    assert "rehashedSha256" not in out["small.json"]
