"""Unit tests for S3ArtifactStore with moto-mocked S3.

 (immutable S3 artifacts under templates/ prefix),
3.3 (body snapshots + SHA-256 checksums).
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import ImmutableArtifactError
from templates.infra.artifact_store import S3ArtifactStore, sha256_hex

BUCKET = "test-artifacts-bucket"


@pytest.fixture
def store():
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        import templates.infra.artifact_store as mod

        mod._s3 = boto3.client("s3", region_name="us-east-1")
        yield S3ArtifactStore(BUCKET)


class TestKeyBuilders:
    def test_keys_are_under_templates_prefix(self, store) -> None:
        assert store.package_manifest_key("pkg", "1.2.0").startswith(
            "templates/packages/pkg/releases/1.2.0/"
        )
        assert store.resource_body_key("res", "3.1.2", "yaml") == (
            "templates/resources/res/releases/3.1.2/body.yaml"
        )
        assert store.internal_body_key("t-1", "tpl-1", "2.0.0") == (
            "templates/internal/t-1/tpl-1/versions/2.0.0/body.json"
        )


class TestRoundTrip:
    def test_json_roundtrip(self, store) -> None:
        key = store.package_manifest_key("pkg", "1.2.0")
        store.put_json(key, {"kind": "PublishedTemplatePackage", "version": "1.2.0"})
        assert store.get_json(key)["version"] == "1.2.0"

    def test_resource_body_returns_matching_checksum(self, store) -> None:
        body = b"name: review-system-prompt\nmax_words: 200\n"
        key, checksum = store.write_resource_body("review-system-prompt", "3.1.2", body)
        assert key == "templates/resources/review-system-prompt/releases/3.1.2/body.yaml"
        assert checksum == sha256_hex(body)
        assert store.get_bytes(key) == body


class TestImmutability:
    def test_put_immutable_refuses_overwrite(self, store) -> None:
        key = store.package_manifest_key("pkg", "1.2.0")
        store.put_json(key, {"v": 1}, immutable=True)
        with pytest.raises(ImmutableArtifactError) as exc:
            store.put_json(key, {"v": 2}, immutable=True)
        assert exc.value.error_code == "TEMPLATE-010"

    def test_mutable_put_overwrites(self, store) -> None:
        key = store.package_checksums_key("pkg", "1.2.0")
        store.put_json(key, {"v": 1})
        store.put_json(key, {"v": 2})  # no immutable flag → overwrite allowed
        assert store.get_json(key)["v"] == 2

    def test_resource_body_is_immutable(self, store) -> None:
        store.write_resource_body("r", "1.0.0", b"abc")
        with pytest.raises(ImmutableArtifactError):
            store.write_resource_body("r", "1.0.0", b"def")


class TestChecksum:
    def test_verify_checksum_passes_on_match(self, store) -> None:
        data = b"hello"
        store.verify_checksum(data, sha256_hex(data))  # no raise

    def test_verify_checksum_raises_on_mismatch(self, store) -> None:
        with pytest.raises(ValueError, match="checksum mismatch"):
            store.verify_checksum(b"hello", sha256_hex(b"world"))
