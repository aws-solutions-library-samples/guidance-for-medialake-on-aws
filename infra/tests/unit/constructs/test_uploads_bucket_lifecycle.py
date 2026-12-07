"""The intake bucket's lifecycle — and the one rule that must NOT be there.

The bucket shipped with a blanket 30-day ``expiration`` on current objects, under
the name ``ExpireAbandonedIntake``. That was written for the pre-connector design,
where a presigned PUT landed and a separate completion call registered it, so a
client could abandon in between.

With a managed connector watching the whole bucket, a completed PUT is registered
within seconds and the object IS the resulting asset's original — "source original
stays in its connector". The blanket rule would therefore have deleted the bytes of
every asset registered here on its 30th day, leaving an asset record pointing at
nothing, and it would have taken 30 days to notice.

No filter can rescue that rule: S3 lifecycle matches only prefix or tag, and
nothing about a landed object distinguishes registered from abandoned — the
``medialake-*`` tags are stamped before registration, not by it.

"""

import os
import sys
from pathlib import Path

os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")

import pytest  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

from aws_cdk import App, Environment, Stack, assertions  # noqa: E402
from aws_cdk import aws_kms as kms  # noqa: E402

from constructs.data.uploads_bucket import UploadsBucket, UploadsBucketProps  # noqa: E402


@pytest.fixture(scope="module")
def template():
    app = App()
    stack = Stack(
        app, "TestUploadsBucketStack", env=Environment(account="123456789012", region="us-east-1")
    )
    key = kms.Key(stack, "Key")
    UploadsBucket(
        stack,
        "UploadsBucket",
        props=UploadsBucketProps(
            environment="dev",
            resource_prefix="ml2",
            kms_key=key,
        ),
    )
    return assertions.Template.from_stack(stack)


def _rules(template):
    for bucket in template.find_resources("AWS::S3::Bucket").values():
        config = bucket.get("Properties", {}).get("LifecycleConfiguration")
        if config:
            return config["Rules"]
    raise AssertionError("no bucket with a lifecycle configuration")


class TestRegisteredOriginalsSurvive:
    def test_no_rule_expires_a_current_object(self, template):
        # The whole point. An ExpirationInDays here empties every asset registered
        # from this bucket, on a clock long enough that nothing notices.
        offenders = [
            rule
            for rule in _rules(template)
            if rule.get("ExpirationInDays") or rule.get("ExpirationDate")
        ]
        assert not offenders, f"current-object expiry would delete asset originals: {offenders}"

    def test_the_old_rule_is_gone_by_name_too(self, template):
        # Named explicitly so reintroducing it under the old id fails here rather
        # than 30 days later in a bucket.
        assert "ExpireAbandonedIntake" not in [r.get("Id") for r in _rules(template)]


class TestWhatIsStillCleanedUp:
    def test_superseded_versions_still_expire(self, template):
        # Safe to expire: the asset addresses the current version, and versioning is
        # on only to stop an in-flight overwrite destroying uncatalogued bytes.
        noncurrent = [r for r in _rules(template) if r.get("NoncurrentVersionExpiration")]
        assert noncurrent, "superseded intake versions should still be reclaimed"
        assert noncurrent[0]["NoncurrentVersionExpiration"]["NoncurrentDays"] == 7

    def test_incomplete_uploads_are_still_aborted(self, template):
        # The only genuinely abandonable thing left: a multipart upload that never
        # completed, which is not an object and never becomes an asset.
        aborts = [r for r in _rules(template) if r.get("AbortIncompleteMultipartUpload")]
        assert aborts
        assert aborts[0]["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == 1


class TestTheRestOfSection52:
    def test_versioning_is_on(self, template):
        template.has_resource_properties(
            "AWS::S3::Bucket", {"VersioningConfiguration": {"Status": "Enabled"}}
        )

    def test_public_access_is_blocked(self, template):
        for bucket in template.find_resources("AWS::S3::Bucket").values():
            block = bucket["Properties"].get("PublicAccessBlockConfiguration")
            if block:
                assert all(block.values())
