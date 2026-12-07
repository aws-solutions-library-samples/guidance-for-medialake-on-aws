"""Downloads bucket: zip and scratch prefixes expire independently; uploads are aborted."""

from __future__ import annotations

from aws_cdk import App, Stack, assertions

from constructs.data.downloads_bucket import DownloadsBucket, DownloadsBucketProps


def _rules(**props) -> dict[str, dict]:
    app = App()
    stack = Stack(app, "T", env={"account": "123456789012", "region": "us-east-1"})
    DownloadsBucket(
        stack,
        "Downloads",
        props=DownloadsBucketProps(environment="dev", resource_prefix="ml", **props),
    )
    template = assertions.Template.from_stack(stack)
    (bucket,) = template.find_resources("AWS::S3::Bucket").values()
    config = bucket["Properties"]
    assert config["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] is True
    return {r["Id"]: r for r in config["LifecycleConfiguration"]["Rules"]}


def test_default_lifecycle() -> None:
    rules = _rules()
    assert rules["ExpireDownloadZips"]["Prefix"] == "tenants/"
    assert rules["ExpireDownloadZips"]["ExpirationInDays"] == 5
    assert "Transitions" not in rules["ExpireDownloadZips"]
    assert rules["ExpireDownloadScratch"]["Prefix"] == "work/"
    assert rules["ExpireDownloadScratch"]["ExpirationInDays"] == 1
    assert rules["AbortIncompleteMultipartUploads"]["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": 1
    }


def test_configured_retention_and_transitions() -> None:
    rules = _rules(zip_retention_days=120, zip_transitions=(("STANDARD_IA", 30),))
    zips = rules["ExpireDownloadZips"]
    assert zips["ExpirationInDays"] == 120
    assert zips["Transitions"] == [{"StorageClass": "STANDARD_IA", "TransitionInDays": 30}]
