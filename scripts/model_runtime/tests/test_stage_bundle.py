"""Tests for ``scripts/model_runtime/stage_bundle.py``.

Run with the backend test environment (stdlib + boto3 + moto + PyYAML)::

    /tmp/venv-backend/bin/python -m pytest scripts/model_runtime/tests -q -p no:cacheprovider

What moto 5.x does and does not model (verified while writing these tests):

* ``PutObject`` / ``CompleteMultipartUpload`` with ``If-None-Match: *`` return ``412
  PreconditionFailed`` when the key exists, and ``PutObject`` honours ``If-Match`` — so
  the conditional-write and lease paths run against moto directly;
* moto stores and returns ``ChecksumSHA256`` (composite for multipart) but does **not**
  validate a caller-supplied checksum (real S3 answers ``BadDigest``), so that refusal is
  exercised through :class:`_BadDigestS3`, a stub that raises what S3 raises.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

SCRIPT = Path(__file__).resolve().parents[1] / "stage_bundle.py"
_spec = importlib.util.spec_from_file_location("stage_bundle", SCRIPT)
assert _spec is not None and _spec.loader is not None
sb = importlib.util.module_from_spec(_spec)
sys.modules["stage_bundle"] = sb
_spec.loader.exec_module(sb)

BUCKET = "ml-dev-modelctl-artifacts-123456789012-eu-west-1"
IID = "01J0000000000000000000000A"
VERSION = "1.0.0"
RUN = "b" + "1" * 40
MIB = 1024 * 1024


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(weights: list[dict[str, Any]], version: str = VERSION) -> dict[str, Any]:
    return {
        "api_version": "medialake.models/v1",
        "kind": "ModelPackage",
        "metadata": {"model_id": "alpha", "version": version},
        "spec": {"weights": weights},
    }


def _https(name: str, data: bytes, *, size: bool = False) -> dict[str, Any]:
    pin: dict[str, Any] = {
        "path": name,
        "upstream": {
            "type": "https",
            "url": f"https://huggingface.co/x/resolve/{'a' * 40}/{name}",
        },
        "member": "",
        "sha256": _sha(data),
    }
    if size:
        pin["size"] = len(data)
    return pin


class _Upstreams:
    """``open_upstream`` over an in-memory URL → bytes table, counting fetches."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.fetched: list[str] = []

    def __call__(self, upstream: dict[str, Any]) -> io.BytesIO:
        url = upstream["url"]
        self.fetched.append(url)
        return io.BytesIO(self.blobs[url])


@pytest.fixture()
def s3(monkeypatch: pytest.MonkeyPatch) -> Any:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-1")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-west-1"}
        )
        client.put_bucket_versioning(
            Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"}
        )
        yield client


def _request(tmp_path: Path, manifest: dict[str, Any], **kw: Any) -> Any:
    return sb.StageRequest(
        manifest=manifest,
        installation_id=IID,
        version=VERSION,
        run_id=RUN,
        bucket=BUCKET,
        work_dir=tmp_path / "work",
        **kw,
    )


def _stage(
    tmp_path: Path, s3: Any, pins: list[dict[str, Any]], blobs: dict[str, bytes], **kw
):
    upstreams = _Upstreams(blobs)
    return sb.stage(_request(tmp_path, _manifest(pins), **kw), s3, upstreams), upstreams


# ── hashing and the canonical manifest ────────────────────────────────────


def test_bundle_digest_is_deterministic_and_order_independent() -> None:
    rows = [("b/two.bin", "b" * 64, 2), ("a.json", "a" * 64, 1)]
    assert sb.bundle_digest(rows) == sb.bundle_digest(list(reversed(rows)))
    body = sb.canonical_bundle_manifest(rows)
    assert body == (
        b'{"files":[{"path":"a.json","sha256":"' + b"a" * 64 + b'","size":1},'
        b'{"path":"b/two.bin","sha256":"' + b"b" * 64 + b'","size":2}],"version":1}'
    )
    assert sb.bundle_digest(rows) == _sha(body)
    # any change to a path, a hash or a size moves the digest
    assert sb.bundle_digest([("a.json", "a" * 64, 1)]) != sb.bundle_digest(
        [("a.json", "a" * 64, 2)]
    )


def test_stream_hashing_matches_the_whole_file(tmp_path: Path) -> None:
    data = b"x" * (3 * MIB + 7)
    sha, size = sb.stream_to_file(io.BytesIO(data), tmp_path / "f", cap=len(data))
    assert (sha, size) == (_sha(data), len(data))
    with pytest.raises(sb.StagingError) as exc:
        sb.stream_to_file(io.BytesIO(data), tmp_path / "g", cap=len(data) - 1)
    assert exc.value.code == "HASH_MISMATCH"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/abs.bin",
        "a\\b.bin",
        "a//b",
        "./a",
        "a/../b",
        "..",
        "a/./b",
        "x\x00y",
        "_bundle.json",
    ],
)
def test_path_normalization_refuses(path: str) -> None:
    with pytest.raises(sb.StagingError) as exc:
        sb.normalize_logical_path(path)
    assert exc.value.code == "PATH_INVALID"


def test_loader_paths_keep_their_directories() -> None:
    for path in ("model_index.json", "transformer/config.json", "a/b/c.safetensors"):
        assert sb.normalize_logical_path(path) == path


def test_duplicate_logical_paths_are_refused() -> None:
    with pytest.raises(sb.StagingError):
        sb.weight_pins(_manifest([_https("a.bin", b"1"), _https("a.bin", b"2")]))


def test_one_part_up_to_the_threshold_multipart_above() -> None:
    assert not sb.uses_multipart(sb.MULTIPART_THRESHOLD)
    assert sb.uses_multipart(sb.MULTIPART_THRESHOLD + 1)
    assert sb.MULTIPART_THRESHOLD == 5 * 1024**3


def test_composite_checksum_is_the_s3_shape() -> None:
    parts = [hashlib.sha256(b"a").digest(), hashlib.sha256(b"b").digest()]
    joined = base64.b64encode(hashlib.sha256(b"".join(parts)).digest()).decode()
    assert sb.composite_checksum(parts) == f"{joined}-2"


# ── staging: one part ─────────────────────────────────────────────────────


def test_stages_a_content_addressed_bundle_and_its_result(tmp_path, s3) -> None:
    blobs = {"a.json": b'{"a":1}', "sub/w.bin": b"w" * 1000}
    pins = [_https(name, data) for name, data in blobs.items()]
    by_url = {p["upstream"]["url"]: blobs[p["path"]] for p in pins}
    result, _ = _stage(tmp_path, s3, pins, by_url)

    digest = sb.bundle_digest([(n, _sha(d), len(d)) for n, d in blobs.items()])
    prefix = f"models/{IID}/{VERSION}/bundles/sha256/{digest}/"
    assert result["bundleDigest"] == digest and result["bundlePrefix"] == prefix
    for name, data in blobs.items():
        obj = s3.get_object(Bucket=BUCKET, Key=prefix + name, ChecksumMode="ENABLED")
        assert obj["Body"].read() == data
        assert (
            obj["ChecksumSHA256"]
            == base64.b64encode(hashlib.sha256(data).digest()).decode()
        )
    manifest = s3.get_object(Bucket=BUCKET, Key=prefix + "_bundle.json")["Body"].read()
    assert _sha(manifest) == digest

    stored = json.loads(
        s3.get_object(Bucket=BUCKET, Key=f"models-staging/{RUN}/result.json")[
            "Body"
        ].read()
    )
    assert stored == result
    assert stored["status"] == "succeeded" and stored["runId"] == RUN
    assert stored["bundleManifest"]["sha256"] == digest
    assert [f["path"] for f in stored["files"]] == ["a.json", "sub/w.bin"]
    for f in stored["files"]:
        assert set(f) == {
            "path",
            "key",
            "sha256",
            "size",
            "versionId",
            "partCount",
            "storedChecksum",
            "checksumType",
        }
        assert (
            f["partCount"] == 1
            and f["checksumType"] == "FULL_OBJECT"
            and f["versionId"]
        )
        assert (
            f["storedChecksum"] == base64.b64encode(bytes.fromhex(f["sha256"])).decode()
        )
    assert not (tmp_path / "work" / "spool").exists()


def test_a_hash_mismatch_uploads_nothing(tmp_path, s3) -> None:
    pin = _https("a.bin", b"pinned")
    with pytest.raises(sb.StagingError) as exc:
        _stage(tmp_path, s3, [pin], {pin["upstream"]["url"]: b"tampered"})
    assert exc.value.code == "HASH_MISMATCH"
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_a_declared_size_mismatch_is_refused(tmp_path, s3) -> None:
    pin = _https("a.bin", b"abc", size=True)
    pin["size"] = 4
    with pytest.raises(sb.StagingError) as exc:
        _stage(tmp_path, s3, [pin], {pin["upstream"]["url"]: b"abc"})
    assert exc.value.code == "HASH_MISMATCH"


def test_a_412_is_accepted_when_the_same_object_is_there(tmp_path, s3) -> None:
    pin = _https("a.bin", b"same")
    blobs = {pin["upstream"]["url"]: b"same"}
    first, _ = _stage(tmp_path, s3, [pin], blobs)
    again, _ = _stage(tmp_path, s3, [pin], blobs)  # every PutObject now answers 412
    assert again["files"][0]["versionId"] == first["files"][0]["versionId"]
    assert again["bundleDigest"] == first["bundleDigest"]


def test_a_412_with_another_object_is_artifact_conflict(tmp_path, s3) -> None:
    pin = _https("a.bin", b"pinned")
    digest = sb.bundle_digest([("a.bin", pin["sha256"], 6)])
    s3.put_object(
        Bucket=BUCKET,
        Key=f"models/{IID}/{VERSION}/bundles/sha256/{digest}/a.bin",
        Body=b"other!",
        ChecksumAlgorithm="SHA256",
    )
    with pytest.raises(sb.StagingError) as exc:
        _stage(tmp_path, s3, [pin], {pin["upstream"]["url"]: b"pinned"})
    assert exc.value.code == "ARTIFACT_CONFLICT"


class _BadDigestS3:
    """moto accepts any ChecksumSHA256; real S3 answers 400 BadDigest. This stub does."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def put_object(self, **kwargs: Any) -> Any:
        if kwargs["Key"].endswith(".bin"):
            raise ClientError(
                {
                    "Error": {"Code": "BadDigest"},
                    "ResponseMetadata": {"HTTPStatusCode": 400},
                },
                "PutObject",
            )
        return self._inner.put_object(**kwargs)


def test_s3_bad_digest_is_a_hash_mismatch(tmp_path, s3) -> None:
    pin = _https("a.bin", b"x")
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(
            _request(tmp_path, _manifest([pin])),
            _BadDigestS3(s3),
            _Upstreams({pin["upstream"]["url"]: b"x"}),
        )
    assert exc.value.code == "HASH_MISMATCH"


def test_the_put_carries_if_none_match_and_the_expected_checksum(tmp_path, s3) -> None:
    calls: list[dict[str, Any]] = []

    class _Recording:
        def __getattr__(self, name: str) -> Any:
            return getattr(s3, name)

        def put_object(self, **kwargs: Any) -> Any:
            calls.append({k: v for k, v in kwargs.items() if k != "Body"})
            return s3.put_object(**kwargs)

    pin = _https("a.bin", b"payload")
    sb.stage(
        _request(tmp_path, _manifest([pin])),
        _Recording(),
        _Upstreams({pin["upstream"]["url"]: b"payload"}),
    )
    (weight,) = [c for c in calls if c["Key"].endswith("/a.bin")]
    assert weight["IfNoneMatch"] == "*" and weight["ChecksumAlgorithm"] == "SHA256"
    assert (
        weight["ChecksumSHA256"]
        == base64.b64encode(hashlib.sha256(b"payload").digest()).decode()
    )
    (manifest,) = [c for c in calls if c["Key"].endswith("/_bundle.json")]
    assert manifest["IfNoneMatch"] == "*"


# ── staging: multipart (threshold lowered; moto enforces the 5 MiB part floor) ──


def test_multipart_above_the_threshold_with_part_checksums(tmp_path, s3) -> None:
    data = b"m" * (11 * MIB + 3)
    pin = _https("big.safetensors", data, size=True)
    result, _ = _stage(
        tmp_path,
        s3,
        [pin],
        {pin["upstream"]["url"]: data},
        part_size=5 * MIB,
        multipart_threshold=6 * MIB,
    )
    (f,) = result["files"]
    parts = [
        hashlib.sha256(data[i : i + 5 * MIB]).digest()
        for i in range(0, len(data), 5 * MIB)
    ]
    assert f["partCount"] == 3 and f["checksumType"] == "COMPOSITE"
    assert f["sha256"] == _sha(data) and f["size"] == len(data)
    assert (
        f["storedChecksum"].split("-")[0] == sb.composite_checksum(parts).split("-")[0]
    )
    key = result["bundlePrefix"] + "big.safetensors"
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == data
    # the lease was taken and released; no upload is left open
    lease = f"models/{IID}/{VERSION}/bundles/sha256/_leases/{result['bundleDigest']}"
    with pytest.raises(ClientError):
        s3.head_object(Bucket=BUCKET, Key=lease)
    assert not s3.list_multipart_uploads(Bucket=BUCKET).get("Uploads")


def test_a_multipart_hash_mismatch_aborts_before_completion(tmp_path, s3) -> None:
    data = b"m" * (11 * MIB)
    pin = _https("big.bin", data, size=True)
    pin["sha256"] = "0" * 64
    with pytest.raises(sb.StagingError) as exc:
        _stage(
            tmp_path,
            s3,
            [pin],
            {pin["upstream"]["url"]: data},
            part_size=5 * MIB,
            multipart_threshold=6 * MIB,
        )
    assert exc.value.code == "HASH_MISMATCH"
    assert not s3.list_multipart_uploads(Bucket=BUCKET).get("Uploads")
    assert not [
        o
        for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
        if "big.bin" in o["Key"]
    ]


def test_a_held_lease_refuses_a_competing_multipart_run(tmp_path, s3) -> None:
    data = b"m" * (6 * MIB + 1)
    pin = _https("big.bin", data, size=True)
    digest = sb.bundle_digest([("big.bin", pin["sha256"], len(data))])
    s3.put_object(
        Bucket=BUCKET,
        Key=f"models/{IID}/{VERSION}/bundles/sha256/_leases/{digest}",
        Body=json.dumps(
            {"runId": "other", "acquiredAt": "2999-01-01T00:00:00+00:00"}
        ).encode(),
    )
    with pytest.raises(sb.StagingError) as exc:
        _stage(
            tmp_path,
            s3,
            [pin],
            {pin["upstream"]["url"]: data},
            part_size=5 * MIB,
            multipart_threshold=6 * MIB,
        )
    assert exc.value.code == "LEASE_HELD"


def test_a_stale_lease_is_taken_over_conditionally(tmp_path, s3) -> None:
    data = b"m" * (6 * MIB + 1)
    pin = _https("big.bin", data, size=True)
    digest = sb.bundle_digest([("big.bin", pin["sha256"], len(data))])
    s3.put_object(
        Bucket=BUCKET,
        Key=f"models/{IID}/{VERSION}/bundles/sha256/_leases/{digest}",
        Body=json.dumps(
            {"runId": "crashed", "acquiredAt": "2000-01-01T00:00:00+00:00"}
        ).encode(),
    )
    result, _ = _stage(
        tmp_path,
        s3,
        [pin],
        {pin["upstream"]["url"]: data},
        part_size=5 * MIB,
        multipart_threshold=6 * MIB,
    )
    assert result["files"][0]["partCount"] == 2


def test_a_completed_multipart_object_is_accepted_on_412_by_composite(
    tmp_path, s3
) -> None:
    data = b"m" * (6 * MIB + 1)
    pin = _https("big.bin", data, size=True)
    kw = {"part_size": 5 * MIB, "multipart_threshold": 6 * MIB}
    first, _ = _stage(tmp_path, s3, [pin], {pin["upstream"]["url"]: data}, **kw)
    again, _ = _stage(tmp_path, s3, [pin], {pin["upstream"]["url"]: data}, **kw)
    assert again["files"][0]["versionId"] == first["files"][0]["versionId"]


# ── upstream kinds ────────────────────────────────────────────────────────


def test_archive_members_are_extracted_by_name_and_fetched_once(tmp_path, s3) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("inner/a.bin", b"A")
        zf.writestr("inner/b.bin", b"BB")
    url = "https://example.com/bundle.zip"
    pins = [
        {
            "path": "a.bin",
            "upstream": {"type": "https", "url": url},
            "member": "inner/a.bin",
            "sha256": _sha(b"A"),
        },
        {
            "path": "b.bin",
            "upstream": {"type": "https", "url": url},
            "member": "inner/b.bin",
            "sha256": _sha(b"BB"),
        },
    ]
    result, upstreams = _stage(tmp_path, s3, pins, {url: buf.getvalue()})
    assert upstreams.fetched == [url]
    assert [(f["path"], f["size"]) for f in result["files"]] == [
        ("a.bin", 1),
        ("b.bin", 2),
    ]


def test_tar_members_are_supported(tmp_path) -> None:
    archive = tmp_path / "x.tar"
    with tarfile.open(archive, "w") as tf:
        info = tarfile.TarInfo("m/w.bin")
        info.size = 3
        tf.addfile(info, io.BytesIO(b"abc"))
    sb.extract_member(archive, "m/w.bin", tmp_path / "out")
    assert (tmp_path / "out").read_bytes() == b"abc"


def _export_pins(
    out_files: dict[str, bytes], sources: dict[str, bytes], recipe: str = "toy@1"
):
    src = [
        {
            "path": name,
            "upstream": {
                "type": "https",
                "url": f"https://huggingface.co/s/resolve/{'b' * 40}/{name}",
            },
            "sha256": _sha(data),
        }
        for name, data in sources.items()
    ]
    pins = [
        {
            "path": name,
            "upstream": {"type": "export", "recipe": recipe, "sources": src},
            "member": name,
            "sha256": _sha(data),
        }
        for name, data in out_files.items()
    ]
    blobs = {s["upstream"]["url"]: sources[s["path"]] for s in src}
    return pins, blobs


class _Recipe:
    """A recipe stand-in: checks its verified sources, writes fixed outputs, counts runs."""

    def __init__(
        self, outputs: dict[str, bytes], expect_sources: dict[str, bytes]
    ) -> None:
        self.outputs, self.expect, self.runs = outputs, expect_sources, []

    def __call__(self, recipe: str, src: Path, out: Path) -> None:
        self.runs.append(recipe)
        assert {p.name: p.read_bytes() for p in src.iterdir()} == self.expect
        for name, data in self.outputs.items():
            (out / name).write_bytes(data)


def test_an_export_recipe_runs_once_for_its_pins_and_each_output_is_verified(
    tmp_path, s3
) -> None:
    outputs = {"model.bin": b"weights", "config.json": b"{}"}
    sources = {"model.safetensors": b"source-weights", "config.json": b'{"a":1}'}
    pins, blobs = _export_pins(outputs, sources)
    recipe = _Recipe(outputs, sources)
    upstreams = _Upstreams(blobs)
    result = sb.stage(_request(tmp_path, _manifest(pins)), s3, upstreams, recipe)
    assert recipe.runs == ["toy"]
    assert sorted(f["path"] for f in result["files"]) == ["config.json", "model.bin"]
    assert len(upstreams.fetched) == 2


def test_a_tampered_recipe_source_fails_before_the_recipe_runs(tmp_path, s3) -> None:
    outputs = {"model.bin": b"weights"}
    sources = {"model.safetensors": b"source-weights"}
    pins, blobs = _export_pins(outputs, sources)
    blobs = {url: b"tampered" for url in blobs}
    recipe = _Recipe(outputs, sources)
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(_request(tmp_path, _manifest(pins)), s3, _Upstreams(blobs), recipe)
    assert exc.value.code == "HASH_MISMATCH" and recipe.runs == []


def test_a_recipe_output_that_moved_fails_the_pin(tmp_path, s3) -> None:
    pins, blobs = _export_pins({"model.bin": b"weights"}, {"s.bin": b"s"})
    recipe = _Recipe({"model.bin": b"different bytes"}, {"s.bin": b"s"})
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(_request(tmp_path, _manifest(pins)), s3, _Upstreams(blobs), recipe)
    assert exc.value.code == "HASH_MISMATCH"


def test_a_missing_output_or_an_unknown_recipe_version_fails_closed(
    tmp_path, s3
) -> None:
    pins, blobs = _export_pins({"model.bin": b"weights"}, {"s.bin": b"s"})
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(
            _request(tmp_path, _manifest(pins)),
            s3,
            _Upstreams(blobs),
            _Recipe({}, {"s.bin": b"s"}),
        )
    assert exc.value.code == "RECIPE_FAILED"
    pins, blobs = _export_pins(
        {"model.bin": b"weights"}, {"s.bin": b"s"}, recipe="toy@2"
    )
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(
            _request(tmp_path / "b", _manifest(pins)),
            s3,
            _Upstreams(blobs),
            _Recipe({}, {}),
        )
    assert exc.value.code == "MANIFEST_INVALID"


def test_the_buildspec_lists_a_manifests_recipes() -> None:
    pins, _ = _export_pins({"a": b"1"}, {"s": b"2"}, recipe="whisper-ct2-int8@1")
    plain = _https("w.bin", b"x")
    assert sb.recipes_in(_manifest([*pins, plain])) == ["whisper-ct2-int8"]
    assert sb.recipes_in(_manifest([plain])) == []


def test_https_only_and_redirects_only_to_approved_hosts() -> None:
    with pytest.raises(sb.StagingError):
        sb.open_https("http://huggingface.co/x", token=None, timeout=1)
    handler = sb._HubRedirects()
    req = __import__("urllib.request").request.Request("https://huggingface.co/x")
    req.add_header("Authorization", "Bearer hf_x")
    with pytest.raises(sb.StagingError) as exc:
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/x")
    assert exc.value.code == "UPSTREAM_REFUSED"
    moved = handler.redirect_request(
        req, None, 302, "Found", {}, "https://cdn-lfs.huggingface.co/x"
    )
    assert moved is not None and not moved.has_header("Authorization")


def test_the_xet_cdn_redirect_is_followed_but_a_lookalike_is_refused() -> None:
    """Observed in testing: public Xet files redirect to us.aws.cdn.hf.co."""
    handler = sb._HubRedirects()
    req = __import__("urllib.request").request.Request("https://huggingface.co/x")
    req.add_header("Authorization", "Bearer hf_x")
    moved = handler.redirect_request(
        req, None, 302, "Found", {}, "https://us.aws.cdn.hf.co/xet-bridge-us/abc?sig=1"
    )
    assert moved is not None and not moved.has_header("Authorization")
    for host in ("us.aws.cdn.hf.co.evil.example", "evil-us.aws.cdn.hf.co"):
        with pytest.raises(sb.StagingError) as exc:
            handler.redirect_request(req, None, 302, "Found", {}, f"https://{host}/x")
        assert exc.value.code == "UPSTREAM_REFUSED"


def test_the_manifest_version_must_be_the_artifact_set_version(tmp_path, s3) -> None:
    pin = _https("a.bin", b"x")
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(
            _request(tmp_path, _manifest([pin], version="2.0.0")), s3, _Upstreams({})
        )
    assert exc.value.code == "MANIFEST_INVALID"


def test_cli_writes_a_failed_result_on_a_typed_failure(
    tmp_path, s3, monkeypatch
) -> None:
    pin = _https("a.bin", b"pinned")
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps(_manifest([pin])))
    monkeypatch.setattr(
        sb,
        "default_opener",
        lambda *a, **k: _Upstreams({pin["upstream"]["url"]: b"bad"}),
    )
    monkeypatch.setattr(boto3, "client", lambda *a, **k: s3)
    code = sb.main(
        [
            "--manifest",
            str(manifest),
            "--installation-id",
            IID,
            "--version",
            VERSION,
            "--run-id",
            RUN,
            "--bucket",
            BUCKET,
            "--work-dir",
            str(tmp_path / "w"),
        ]
    )
    assert code == 1
    result = json.loads(
        s3.get_object(Bucket=BUCKET, Key=f"models-staging/{RUN}/result.json")[
            "Body"
        ].read()
    )
    assert result["status"] == "failed" and result["errorCode"] == "HASH_MISMATCH"


def test_the_moss_manifest_parses_with_every_weight_direct_https() -> None:
    root = Path(__file__).resolve().parents[3]
    manifest = sb.load_manifest(
        root / "extensions/models/moss-transcribe-diarize-0-9b/1.0.0/manifest.yaml"
    )
    pins = sb.weight_pins(manifest)
    assert len(pins) == 16
    assert all(p.upstream["type"] == "https" and not p.member for p in pins)
    big = [p for p in pins if p.size]
    assert [p.path for p in big] == ["model-00000-of-00001.safetensors"]
    assert not sb.uses_multipart(big[0].size or 0)  # 1.8 GB: one conditional PutObject


class _HubResponse(io.BytesIO):
    def __init__(self, data: bytes, headers: dict[str, str]) -> None:
        super().__init__(data)
        self.headers = headers


def _git_oid(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_a_non_lfs_hub_file_must_match_the_git_blob_the_hub_names(tmp_path, s3) -> None:
    data = b'{"architectures": ["X"]}'
    pin = _https("config.json", data)

    def opener(oid: str):
        return lambda upstream: _HubResponse(data, {"ETag": f'"{oid}"'})

    sb.stage(_request(tmp_path / "ok", _manifest([pin])), s3, opener(_git_oid(data)))
    with pytest.raises(sb.StagingError) as exc:
        sb.stage(_request(tmp_path / "bad", _manifest([pin])), s3, opener("0" * 40))
    assert exc.value.code == "HASH_MISMATCH" and "Git blob" in exc.value.message


def test_an_lfs_file_is_checked_by_its_sha256_only(tmp_path, s3) -> None:
    data = b"weights"
    pin = _https("model.safetensors", data)
    headers = {"ETag": '"' + "0" * 40 + '"', "X-Linked-Etag": '"' + _sha(data) + '"'}
    sb.stage(
        _request(tmp_path, _manifest([pin])), s3, lambda u: _HubResponse(data, headers)
    )


def test_a_cdn_etag_after_an_lfs_redirect_is_not_read_as_a_git_blob(
    tmp_path, s3
) -> None:
    data = b"weights"
    pin = _https("model.safetensors", data)

    class _Cdn(_HubResponse):
        def geturl(self) -> str:
            return "https://us.aws.cdn.hf.co/xet-bridge-us/abc"

    sb.stage(
        _request(tmp_path, _manifest([pin])),
        s3,
        lambda u: _Cdn(data, {"ETag": '"' + "1" * 40 + '"'}),
    )


def test_the_live_hub_answers_a_non_lfs_file_with_its_git_blob(tmp_path) -> None:
    """Recorded 2026-11-11: config.json of Qwen2.5-0.5B-Instruct at 7ae5576 ends on the Hub."""
    data = b"x"
    response = _HubResponse(
        data, {"ETag": '"0dbb161213629a23f0fc00ef286e6b1e366d180f"'}
    )
    url = (
        "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/resolve/"
        + "7ae557604adf67be50417f59c2c2f167def9a775/config.json"
    )
    assert (
        sb.hub_git_blob_oid(response, url) == "0dbb161213629a23f0fc00ef286e6b1e366d180f"
    )


def test_a_hub_403_is_gated_access_denied_with_the_steps(monkeypatch) -> None:
    import urllib.error  # noqa: PLC0415

    class Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, io.BytesIO()
            )

    monkeypatch.setattr(sb.urllib.request, "build_opener", lambda *a: Opener())
    url = (
        "https://huggingface.co/black-forest-labs/FLUX.1-schnell/resolve/"
        + "a" * 40
        + "/vae/config.json"
    )
    with pytest.raises(sb.StagingError) as exc:
        sb.open_https(url, token="t", timeout=1)
    assert exc.value.code == "GATED_ACCESS_DENIED"
    assert (
        "https://huggingface.co/black-forest-labs/FLUX.1-schnell" in exc.value.message
    )
    assert "Agree and access repository" in exc.value.message


def test_a_non_hub_403_is_not_reported_as_gated(monkeypatch) -> None:
    import urllib.error  # noqa: PLC0415

    class Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, io.BytesIO()
            )

    monkeypatch.setattr(sb.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(urllib.error.HTTPError):
        sb.open_https("https://example.com/x", token=None, timeout=1)
