"""Unit tests for the intake_bucket_cors custom resource handler.

The design requires the intake bucket's CORS to be locked to known app origins
(no ``*``). The bucket exists before the UI distribution does, so the rule is
written by this resource from the UI stack rather than declared on the bucket.
"""

import importlib.util
import os
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "intake_bucket_cors"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("intake_bucket_cors_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)

BUCKET = "ml-dev-uploads-123456789012-us-east-1"


@pytest.fixture
def bucket():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        _spec.loader.exec_module(_mod)
        _mod.s3 = s3
        yield s3


def _event(request_type="Create", **props):
    return {
        "RequestType": request_type,
        "ResourceProperties": {
            "BucketName": BUCKET,
            "AllowedOrigins": ["https://d111111abcdef8.cloudfront.net"],
            **props,
        },
    }


def test_create_writes_the_app_origin_and_nothing_wider(bucket):
    _mod.handler(_event(), None)
    rules = bucket.get_bucket_cors(Bucket=BUCKET)["CORSRules"]
    assert len(rules) == 1
    assert rules[0]["AllowedOrigins"] == ["https://d111111abcdef8.cloudfront.net"]
    assert "*" not in rules[0]["AllowedOrigins"]
    assert set(rules[0]["AllowedMethods"]) == {"PUT", "HEAD"}
    # Multipart completion reads part ETags.
    assert "ETag" in rules[0]["ExposeHeaders"]


def test_custom_domain_is_added_beside_the_distribution(bucket):
    _mod.handler(
        _event(
            AllowedOrigins=["https://d111111abcdef8.cloudfront.net", "https://media.example.com"]
        ),
        None,
    )
    rules = bucket.get_bucket_cors(Bucket=BUCKET)["CORSRules"]
    assert rules[0]["AllowedOrigins"] == [
        "https://d111111abcdef8.cloudfront.net",
        "https://media.example.com",
    ]


def test_update_replaces_rather_than_appends(bucket):
    _mod.handler(_event(), None)
    _mod.handler(_event("Update", AllowedOrigins=["https://media.example.com"]), None)
    rules = bucket.get_bucket_cors(Bucket=BUCKET)["CORSRules"]
    assert len(rules) == 1
    assert rules[0]["AllowedOrigins"] == ["https://media.example.com"]


def test_wildcard_and_non_https_origins_are_refused(bucket):
    with pytest.raises(ValueError, match="https://"):
        _mod.handler(_event(AllowedOrigins=["*"]), None)
    with pytest.raises(ValueError, match="https://"):
        _mod.handler(_event(AllowedOrigins=["http://localhost:5173"]), None)
    with pytest.raises(ValueError, match="at least one"):
        _mod.handler(_event(AllowedOrigins=[]), None)


def test_delete_removes_the_configuration(bucket):
    _mod.handler(_event(), None)
    _mod.handler(_event("Delete"), None)
    with pytest.raises(bucket.exceptions.ClientError) as exc:
        bucket.get_bucket_cors(Bucket=BUCKET)
    assert exc.value.response["Error"]["Code"] == "NoSuchCORSConfiguration"


def test_physical_id_is_stable_across_requests(bucket):
    created = _mod.handler(_event(), None)["PhysicalResourceId"]
    updated = _mod.handler(_event("Update"), None)["PhysicalResourceId"]
    assert created == updated
