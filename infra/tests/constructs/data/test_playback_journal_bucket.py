"""CDK synthesis tests for PlaybackJournalBucket.

The journal is the authoritative longer-term event archive: the construct exists
because sharing the pipeline-data bucket, which carries a 90-day object expiry,
would silently expire it. These tests pin that promise — nothing expires the
journal, and an accidental overwrite stays recoverable.

They also pin its teardown semantics: RETAIN in production (so a stack delete
cannot take the archive with it), DESTROY elsewhere (so ephemeral environments
stay cheap), an explicit caller policy overriding either way, and
``auto_delete_objects`` always derived from the RESOLVED policy — retention with
auto-delete left on would be worse than no retention.
"""

from __future__ import annotations

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk.assertions import Template

from constructs.data.playback_journal_bucket import (
    PlaybackJournalBucket,
    PlaybackJournalBucketProps,
)


def _stack_with_journal(environment: str, removal_policy: RemovalPolicy | None = None) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = Stack(app, f"TestJournal{environment.title()}Stack", env=env)
    key = kms.Key(stack, "TestKey", enable_key_rotation=True)
    kwargs = {} if removal_policy is None else {"removal_policy": removal_policy}
    PlaybackJournalBucket(
        stack,
        "PlaybackJournalBucket",
        props=PlaybackJournalBucketProps(
            environment=environment,
            resource_prefix="ml2",
            kms_key=key,
            **kwargs,
        ),
    )
    return Template.from_stack(stack)


def _synth(environment: str, removal_policy: RemovalPolicy | None = None) -> dict:
    template = _stack_with_journal(environment, removal_policy)
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 1, f"expected exactly one bucket, got {len(buckets)}"
    return next(iter(buckets.values()))


class TestArchiveDurability:
    def test_the_archive_has_no_expiration_lifecycle_rule(self) -> None:
        """The whole reason for a dedicated bucket: nothing expires the journal."""
        bucket = _synth("prod")
        rules = bucket["Properties"]["LifecycleConfiguration"]["Rules"]
        assert rules, "expected a resting-storage-class rule"
        for rule in rules:
            assert "ExpirationInDays" not in rule, rule
            assert "ExpirationDate" not in rule, rule

    def test_the_archive_is_versioned(self) -> None:
        """An accidental overwrite stays recoverable."""
        bucket = _synth("prod")
        assert bucket["Properties"]["VersioningConfiguration"]["Status"] == "Enabled"


class TestRemovalPolicy:
    def test_production_retains_the_archive_by_default(self) -> None:
        """A production stack delete cannot take the authoritative archive.

        This is the same rule ``DynamoDBTableProps`` applies (RETAIN for
        production, DESTROY for non-production). It inverts the earlier accepted
        behaviour, where the journal was destroyed with its stack in EVERY
        environment — safe only while no production environment existed.
        """
        for environment in ("prod", "production"):
            bucket = _synth(environment)
            assert bucket["DeletionPolicy"] == "Retain", environment
            assert bucket["UpdateReplacePolicy"] == "Retain", environment

    def test_non_production_is_still_torn_down(self) -> None:
        """Ephemeral environments must stay cheap to destroy."""
        for environment in ("dev", "test"):
            assert _synth(environment)["DeletionPolicy"] == "Delete", environment

    def test_a_caller_can_opt_into_retention(self) -> None:
        """An explicit policy is honoured, in either direction."""
        bucket = _synth("dev", RemovalPolicy.RETAIN)
        assert bucket["DeletionPolicy"] == "Retain"
        assert bucket["UpdateReplacePolicy"] == "Retain"

    def test_a_production_caller_must_opt_in_explicitly_to_destroy(self) -> None:
        """Destroying a production journal is possible, but never implicit."""
        bucket = _synth("prod", RemovalPolicy.DESTROY)
        assert bucket["DeletionPolicy"] == "Delete"

    def test_retain_disables_auto_delete(self) -> None:
        """auto_delete_objects installs a custom resource that empties the bucket.

        Retention is worthless if it is left on — a bucket that survives while
        its contents are emptied is worse than no retention at all — so it is
        derived from the RESOLVED policy rather than set independently.
        """
        retained = _stack_with_journal("prod", RemovalPolicy.RETAIN)
        assert retained.find_resources("Custom::S3AutoDeleteObjects") == {}

        destroyed = _stack_with_journal("prod", RemovalPolicy.DESTROY)
        assert destroyed.find_resources("Custom::S3AutoDeleteObjects") != {}

    def test_the_production_default_disables_auto_delete(self) -> None:
        """The resolved-by-environment path must not leave auto-delete on."""
        assert _stack_with_journal("prod").find_resources("Custom::S3AutoDeleteObjects") == {}
        assert _stack_with_journal("dev").find_resources("Custom::S3AutoDeleteObjects") != {}
