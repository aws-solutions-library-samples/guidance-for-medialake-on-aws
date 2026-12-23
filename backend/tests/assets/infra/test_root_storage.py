"""The root-scoped storage port and its S3 adapter, against moto."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import boto3
import pytest
from domain.storage import (
    KeyOutOfScope,
    ObjectChanged,
    ObjectNotFound,
    RootNotReadable,
    UnsupportedProvider,
    check_access,
    check_prefix,
)
from domain.storage_roots import (
    MANAGED_DERIVED,
    Locator,
    ReadState,
    StorageRoot,
    managed_root,
)
from moto import mock_aws

REGION = "eu-west-1"

pytestmark = pytest.mark.real_storage_roots
BUCKET = "acme-masters"


def _root(prefix="masters/", **overrides) -> StorageRoot:
    fields = {
        "root_id": "c-1",
        "tenant_id": "t1",
        "locator": Locator(provider="s3", bucket=BUCKET, region=REGION, prefix=prefix),
        "config_rev": 1,
    }
    fields.update(overrides)
    return StorageRoot(**fields)


class TestChecks:
    def test_a_revoked_root_reads_nothing(self):
        root = _root(read_state=ReadState.REVOKED)
        with pytest.raises(RootNotReadable):
            check_access(root, "masters/a.mov")
        with pytest.raises(RootNotReadable):
            check_prefix(root, "masters/")

    def test_keys_outside_the_root_are_refused(self):
        with pytest.raises(KeyOutOfScope):
            check_access(_root(), "elsewhere/a.mov")

    @pytest.mark.parametrize("prefix", ["", "mas", "masters"])
    def test_a_listing_may_not_widen_the_scope(self, prefix):
        with pytest.raises(KeyOutOfScope):
            check_prefix(_root(), prefix)

    @pytest.mark.parametrize("prefix", ["masters/", "masters/2026/", "masters/ep"])
    def test_a_listing_inside_the_scope_is_allowed(self, prefix):
        check_prefix(_root(), prefix)

    def test_a_shared_root_lists_only_the_tenants_part(self):
        root = managed_root(MANAGED_DERIVED, "t1", bucket="derived", region=REGION)
        check_prefix(root, "tenant/t1/")
        for prefix in ("tenant/t1", "tenant/", "tenant/t2/"):
            with pytest.raises(KeyOutOfScope):
                check_prefix(root, prefix)


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield client


@pytest.fixture
def provider(s3):
    from infra.storage.s3 import S3StorageProvider

    session = boto3.Session(region_name="us-east-1")
    return S3StorageProvider(session_for=lambda _root: session)


def _put(s3, key, body=b"0123456789"):
    return s3.put_object(Bucket=BUCKET, Key=key, Body=body)["VersionId"]


class TestS3Provider:
    def test_resolves_the_address_from_the_root(self, provider):
        address = provider.resolve_address(_root(), "masters/a.mov", "v1")
        assert (address.bucket, address.key, address.region, address.version_id) == (
            BUCKET,
            "masters/a.mov",
            REGION,
            "v1",
        )

    def test_head_reads_size_etag_and_version(self, provider, s3):
        version = _put(s3, "masters/a.mov")
        info = provider.head(_root(), "masters/a.mov")
        assert info.size == 10 and info.etag and info.version_id == version

    def test_head_of_an_old_version(self, provider, s3):
        first = _put(s3, "masters/a.mov", b"first")
        _put(s3, "masters/a.mov", b"second, longer")
        assert provider.head(_root(), "masters/a.mov", first).size == 5

    def test_keys_keep_their_exact_identity(self, provider, s3):
        for key in ("masters/a/../b.mov", "masters//x.mov", "masters/a+b.mov"):
            _put(s3, key)
            assert provider.head(_root(), key).key == key

    def test_a_missing_object_is_not_found(self, provider):
        with pytest.raises(ObjectNotFound):
            provider.head(_root(), "masters/missing.mov")

    def test_out_of_scope_keys_never_reach_s3(self, provider, s3):
        _put(s3, "elsewhere/secret.mov")
        with pytest.raises(KeyOutOfScope):
            provider.head(_root(), "elsewhere/secret.mov")
        with pytest.raises(KeyOutOfScope):
            provider.presign(_root(), "elsewhere/secret.mov", ttl_seconds=60)

    def test_reads_a_byte_range(self, provider, s3):
        _put(s3, "masters/a.mov")
        assert provider.read_range(_root(), "masters/a.mov", 2, 5) == b"234"
        assert provider.read_range(_root(), "masters/a.mov", 5, 5) == b""

    def test_a_changed_object_fails_the_range_read(self, provider, s3):
        _put(s3, "masters/a.mov")
        with pytest.raises(ObjectChanged):
            provider.read_range(_root(), "masters/a.mov", 0, 2, etag='"not-the-etag"')

    def test_lists_a_prefix_without_folder_markers(self, provider, s3):
        for key in ("masters/seq/", "masters/seq/f1.png", "masters/seq/f2.png"):
            _put(s3, key)
        keys = [o.key for o in provider.list(_root(), "masters/seq/", limit=10)]
        assert keys == ["masters/seq/f1.png", "masters/seq/f2.png"]
        assert len(provider.list(_root(), "masters/seq/", limit=1)) == 1

    def test_presigns_in_the_roots_region_with_the_version(self, provider, s3):
        _put(s3, "masters/a.mov")
        url, expires_at = provider.presign(
            _root(), "masters/a.mov", version_id="v9", filename="a.mov", ttl_seconds=600
        )
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        assert parsed.netloc.startswith(f"{BUCKET}.s3.")
        assert f"/{REGION}/s3/aws4_request" in query["X-Amz-Credential"][0]
        assert query["versionId"] == ["v9"]
        assert "attachment" in query["response-content-disposition"][0]
        assert expires_at > 0

    def test_capabilities_describe_s3(self, provider):
        caps = provider.capabilities(_root())
        assert caps.presign and caps.range_reads and caps.list and caps.restore and caps.versions


def test_an_unknown_provider_has_no_adapter():
    from infra.storage import provider_for

    root = _root(locator=Locator(provider="gcs", bucket="b", region="r"))
    with pytest.raises(UnsupportedProvider):
        provider_for(root)


def test_s3_roots_get_the_s3_adapter():
    from infra.storage import provider_for
    from infra.storage.s3 import S3StorageProvider

    assert isinstance(provider_for(_root()), S3StorageProvider)


@pytest.mark.parametrize("provider_name", ["gcs", "azure-blob", "s3"])
def test_a_source_root_has_no_adapter_whatever_its_provider(provider_name):
    """A source root is a record: even one naming ``s3`` reaches no bytes."""
    from domain.storage_roots import source_root_id
    from infra.storage import provider_for

    root = _root(
        root_id=source_root_id("c-1"),
        locator=Locator(provider=provider_name, bucket=BUCKET, region=REGION),
    )
    with pytest.raises(UnsupportedProvider):
        provider_for(root)
