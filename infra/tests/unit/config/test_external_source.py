"""fetch_external_config fails closed and records which object it read."""

from __future__ import annotations

import hashlib
import io
import json

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from config.errors import ConfigurationError
from config.external_source import (
    fetch_external_config,
    parse_external_config,
    parse_s3_uri,
    stamp_json,
)

URI = "s3://ml-config/dev/deploy-config.yaml"
DOC = b"resource_prefix: ext\nenvironments:\n  dev:\n    aws_region: eu-west-1\n"


def _client():
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",  # noqa: S106 - fake value for the stub
    )
    return client, Stubber(client)


def _ok(payload: bytes = DOC, **extra) -> dict:
    return {
        "Body": StreamingBody(io.BytesIO(payload), len(payload)),
        "ContentLength": len(payload),
        "ETag": '"abc123"',
        "VersionId": "v7",
        **extra,
    }


def test_parse_s3_uri():
    assert parse_s3_uri(URI) == ("ml-config", "dev/deploy-config.yaml")
    for bad in ("", "ml-config/key", "s3://ml-config", "s3://ml-config/", "https://x/y"):
        with pytest.raises(ConfigurationError):
            parse_s3_uri(bad)


def test_fetch_reads_pins_and_records_identity():
    client, stub = _client()
    stub.add_response(
        "get_object",
        _ok(),
        {
            "Bucket": "ml-config",
            "Key": "dev/deploy-config.yaml",
            "VersionId": "v7",
            "ExpectedBucketOwner": "123456789012",
        },
    )
    with stub:
        data, prov = fetch_external_config(
            client, URI, version_id="v7", expected_bucket_owner="123456789012"
        )
    assert data["environments"]["dev"]["aws_region"] == "eu-west-1"
    assert prov.version_id == "v7"
    assert prov.etag == "abc123"
    assert prov.sha256 == hashlib.sha256(DOC).hexdigest()
    assert prov.uri == URI


def test_fetch_json_document():
    client, stub = _client()
    stub.add_response("get_object", _ok(json.dumps({"resource_prefix": "j"}).encode()))
    with stub:
        data, _ = fetch_external_config(client, URI)
    assert data == {"resource_prefix": "j"}


@pytest.mark.parametrize(
    ("code", "status"),
    [("NoSuchKey", 404), ("NoSuchVersion", 404), ("AccessDenied", 403), ("ExpiredToken", 400)],
)
def test_every_read_error_fails_closed(code, status):
    client, stub = _client()
    stub.add_client_error("get_object", service_error_code=code, http_status_code=status)
    with stub, pytest.raises(ConfigurationError, match=code):
        fetch_external_config(client, URI)


def test_bad_owner_format_is_refused_before_any_call():
    client, stub = _client()
    with stub, pytest.raises(ConfigurationError, match="12-digit"):
        fetch_external_config(client, URI, expected_bucket_owner="me")
    stub.assert_no_pending_responses()


def test_size_cap_from_content_length():
    client, stub = _client()
    stub.add_response("get_object", _ok(b"a: 1\n"))
    with stub, pytest.raises(ConfigurationError, match="limit"):
        fetch_external_config(client, URI, max_bytes=2)


def test_size_cap_from_body_when_length_is_missing():
    client, stub = _client()
    response = _ok(b"a: 1\nb: 2\n")
    del response["ContentLength"]
    stub.add_response("get_object", response)
    with stub, pytest.raises(ConfigurationError, match="larger"):
        fetch_external_config(client, URI, max_bytes=4)


@pytest.mark.parametrize("payload", [b"- a\n- b\n", b"just text", b""])
def test_non_mapping_is_refused(payload):
    with pytest.raises(ConfigurationError, match="mapping"):
        parse_external_config(payload, URI)


def test_bad_yaml_names_the_line():
    with pytest.raises(ConfigurationError, match="line 2"):
        parse_external_config(b"a: 1\nb: c: d\n", URI)


def test_unsafe_yaml_tag_is_refused():
    with pytest.raises(ConfigurationError):
        parse_external_config(b"a: !!python/object/apply:os.system ['true']\n", URI)


def test_stamp_has_identity_and_paths_only():
    client, stub = _client()
    stub.add_response("get_object", _ok())
    with stub:
        _, prov = fetch_external_config(client, URI)
    stamp = json.loads(stamp_json(prov, ["resource_prefix"], []))
    assert stamp["uri"] == URI
    assert stamp["changed"] == ["resource_prefix"]
    assert "eu-west-1" not in json.dumps(stamp)
