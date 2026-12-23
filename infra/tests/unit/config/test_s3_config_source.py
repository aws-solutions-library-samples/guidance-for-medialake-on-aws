"""S3ConfigSource fails closed: only a real "not found" means missing.

Uses botocore's Stubber, so no AWS call is made and no credentials are read.
"""

from __future__ import annotations

import io
import json

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from config.errors import ConfigurationError, SourceNotFoundError, YAMLParseError
from config.loader import S3ConfigSource

BUCKET = "ml-config-bucket"
OWNER = "123456789012"


def _source(owner: str | None = None) -> tuple[S3ConfigSource, Stubber]:
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",  # noqa: S106 - fake value for the stub
    )
    source = S3ConfigSource(BUCKET, expected_bucket_owner=owner)
    source._s3_client = client
    return source, Stubber(client)


def _body(payload: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(payload), len(payload))


def test_load_returns_parsed_json():
    source, stub = _source()
    stub.add_response(
        "get_object",
        {"Body": _body(json.dumps({"a": 1}).encode())},
        {"Bucket": BUCKET, "Key": "dev/base-config/config.json"},
    )
    with stub:
        assert source.load("dev/base-config/config.json") == {"a": 1}


def test_load_passes_expected_bucket_owner():
    source, stub = _source(OWNER)
    stub.add_response(
        "get_object",
        {"Body": _body(b"{}")},
        {"Bucket": BUCKET, "Key": "k.json", "ExpectedBucketOwner": OWNER},
    )
    with stub:
        assert source.load("k.json") == {}
    stub.assert_no_pending_responses()


def test_load_missing_key_is_source_not_found():
    source, stub = _source()
    stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
    with stub, pytest.raises(SourceNotFoundError):
        source.load("missing.json")


@pytest.mark.parametrize("code,status", [("AccessDenied", 403), ("ExpiredToken", 400)])
def test_load_access_error_fails_closed(code, status):
    source, stub = _source()
    stub.add_client_error("get_object", service_error_code=code, http_status_code=status)
    with stub, pytest.raises(ConfigurationError) as info:
        source.load("k.json")
    assert not isinstance(info.value, SourceNotFoundError)
    assert code in str(info.value)


def test_load_bad_json_is_parse_error():
    source, stub = _source()
    stub.add_response("get_object", {"Body": _body(b"{not json")})
    with stub, pytest.raises(YAMLParseError):
        source.load("k.json")


def test_exists_true_and_false():
    source, stub = _source(OWNER)
    stub.add_response(
        "head_object", {}, {"Bucket": BUCKET, "Key": "here", "ExpectedBucketOwner": OWNER}
    )
    stub.add_client_error("head_object", service_error_code="404", http_status_code=404)
    with stub:
        assert source.exists("here") is True
        assert source.exists("gone") is False


def test_exists_access_denied_fails_closed():
    # A 403 on HEAD is what a missing ListBucket grant looks like; it must not
    # read as "no file" and let the deploy go ahead with defaults.
    source, stub = _source()
    stub.add_client_error("head_object", service_error_code="403", http_status_code=403)
    with stub, pytest.raises(ConfigurationError):
        source.exists("k.json")


def test_list_files_filters_suffix():
    source, stub = _source()
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "dev/pipelines/a.json"}, {"Key": "dev/pipelines/b.txt"}]},
        {"Bucket": BUCKET, "Prefix": "dev/pipelines/"},
    )
    with stub:
        assert source.list_files("dev/pipelines/*.json") == ["dev/pipelines/a.json"]


def test_list_files_empty_prefix_is_empty_list():
    source, stub = _source()
    stub.add_response("list_objects_v2", {"KeyCount": 0})
    with stub:
        assert source.list_files("dev/agents/*.json") == []


def test_list_files_access_error_fails_closed():
    source, stub = _source()
    stub.add_client_error(
        "list_objects_v2", service_error_code="AccessDenied", http_status_code=403
    )
    with stub, pytest.raises(ConfigurationError):
        source.list_files("dev/pipelines/*.json")
