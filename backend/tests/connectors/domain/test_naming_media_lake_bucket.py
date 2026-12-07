"""Media Lake bucket classification used by the connector bucket picker.

``is_media_lake_bucket`` decides whether a bucket is platform-deployed (CDK or
runtime-provisioned) and must therefore be hidden from the connector
available-buckets listing / dropdown. The classifier is pure — it matches on the
``{resource_prefix}-{environment}-`` naming stem every Media Lake bucket carries
(see ``infra/constants/_core.py`` ``ResourceNames.bucket_name``).
"""

from __future__ import annotations

from connectors.domain.naming import is_media_lake_bucket

PREFIX = "ml2"
ENV = "dev"


class TestExcludesMediaLakeBuckets:
    def test_cdk_bucket_with_full_qualified_name_is_media_lake(self):
        # Shape produced by ResourceNames.bucket_name:
        # {prefix}-{env}-{name}-{account7}-{region}
        name = "ml2-dev-assets-1234567-us-east-1"
        assert is_media_lake_bucket(name, resource_prefix=PREFIX, environment=ENV) is True

    def test_uploads_intake_bucket_is_media_lake(self):
        name = "ml2-dev-uploads-7654321-eu-west-1"
        assert is_media_lake_bucket(name, resource_prefix=PREFIX, environment=ENV) is True

    def test_logs_and_config_buckets_are_media_lake(self):
        for name in ("ml2-dev-logs-1234567-us-east-1", "ml2-dev-config-1234567-us-east-1"):
            assert is_media_lake_bucket(name, resource_prefix=PREFIX, environment=ENV) is True

    def test_match_is_case_insensitive(self):
        # S3 names are lowercase, but a configured prefix/env need not be.
        name = "ml2-dev-assets-1234567-us-east-1"
        assert is_media_lake_bucket(name, resource_prefix="ML2", environment="DEV") is True


class TestKeepsCustomerBuckets:
    def test_arbitrary_customer_bucket_is_not_media_lake(self):
        assert (
            is_media_lake_bucket("acme-media-archive", resource_prefix=PREFIX, environment=ENV)
            is False
        )

    def test_prefix_match_without_environment_segment_is_not_media_lake(self):
        # A customer bucket that merely starts with the resource prefix must not
        # be excluded — the full "{prefix}-{env}-" stem has to match.
        assert (
            is_media_lake_bucket("ml2-marketing-assets", resource_prefix=PREFIX, environment=ENV)
            is False
        )

    def test_different_environment_is_not_excluded(self):
        # A bucket from another environment deployment is not "ours" for this
        # deployment's picker — stem includes the environment.
        assert (
            is_media_lake_bucket(
                "ml2-prod-assets-1234567-us-east-1", resource_prefix=PREFIX, environment=ENV
            )
            is False
        )

    def test_prefix_as_substring_not_at_start_is_not_excluded(self):
        assert (
            is_media_lake_bucket("customer-ml2-dev-bucket", resource_prefix=PREFIX, environment=ENV)
            is False
        )


class TestDegradesSafely:
    def test_empty_bucket_name_returns_false(self):
        assert is_media_lake_bucket("", resource_prefix=PREFIX, environment=ENV) is False

    def test_missing_resource_prefix_returns_false(self):
        # Cannot build a meaningful stem — exclude nothing rather than hide all.
        assert (
            is_media_lake_bucket(
                "ml2-dev-assets-1234567-us-east-1", resource_prefix="", environment=ENV
            )
            is False
        )

    def test_missing_environment_returns_false(self):
        assert (
            is_media_lake_bucket(
                "ml2-dev-assets-1234567-us-east-1", resource_prefix=PREFIX, environment=""
            )
            is False
        )
