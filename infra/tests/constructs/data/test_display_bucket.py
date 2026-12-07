"""CDK synthesis tests for the DisplayBucket construct.

Asserts the managed presentation-art bucket is secured (BLOCK_ALL + SSE-S3 +
SSL), expires superseded art by TAG rather than by age or prefix, deliberately
does NOT use Intelligent-Tiering, publishes its SSM name/arn, and that its
tenant-isolation policy scopes **writes only** — object reads must not be denied
in the bucket policy because they are gated by the CloudFront OAC + signed
cookie.

"""

from __future__ import annotations

import json
from typing import Any

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk.assertions import Match, Template

from constants import S3
from constructs.data.display_bucket import DisplayBucket, DisplayBucketProps


def _synth(**extra_props: Any) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = Stack(app, "TestDisplayBucketStack", env=env)
    DisplayBucket(
        stack,
        "DisplayBucket",
        props=DisplayBucketProps(
            environment="dev",
            resource_prefix="ml2",
            removal_policy=RemovalPolicy.DESTROY,
            **extra_props,
        ),
    )
    return Template.from_stack(stack)


def _policy_statements(template: Template) -> list[dict[str, Any]]:
    policies = template.find_resources("AWS::S3::BucketPolicy")
    statements: list[dict[str, Any]] = []
    for res in policies.values():
        doc = res["Properties"]["PolicyDocument"]
        statements.extend(doc.get("Statement", []))
    return statements


def _by_sid(statements: list[dict[str, Any]], sid: str) -> dict[str, Any]:
    for s in statements:
        if s.get("Sid") == sid:
            return s
    raise AssertionError(f"statement {sid!r} not found; sids={[s.get('Sid') for s in statements]}")


def _lifecycle_rules(template: Template) -> list[dict[str, Any]]:
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 1, "expected exactly one bucket in this synth"
    props = next(iter(buckets.values()))["Properties"]
    return props["LifecycleConfiguration"]["Rules"]


WRITE_ACTIONS = {
    "s3:PutObject",
    "s3:DeleteObject",
    "s3:PutObjectTagging",
    "s3:DeleteObjectTagging",
    "s3:AbortMultipartUpload",
}


class TestDisplayBucketSecurity:
    def test_block_all_public_access_and_sse_s3(self):
        # SSE-S3 rather than KMS for the same reason as Derived: the CloudFront
        # OAC principal reads objects directly and SSE-KMS would need a
        # cross-stack kms:Decrypt grant on the shared core key.
        t = _synth()
        t.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                },
                "BucketEncryption": Match.object_like(
                    {
                        "ServerSideEncryptionConfiguration": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "ServerSideEncryptionByDefault": Match.object_like(
                                            {"SSEAlgorithm": "AES256"}
                                        )
                                    }
                                )
                            ]
                        )
                    }
                ),
            },
        )

    def test_enforce_ssl_deny_present(self):
        stmts = _policy_statements(_synth())
        assert any(
            s.get("Effect") == "Deny"
            and "aws:SecureTransport" in json.dumps(s.get("Condition", {}))
            for s in stmts
        )

    def test_versioning_is_off(self):
        """The content hash is the version, so S3 versioning would be a second
        generation mechanism with its own expiry to get wrong."""
        body = json.dumps(_synth().to_json())
        assert '"VersioningConfiguration"' not in body

    def test_grant_cloudfront_oac_read_adds_scoped_statement(self):
        app = App()
        stack = Stack(app, "OacStack", env=Environment(account="123456789012", region="us-east-1"))
        db = DisplayBucket(
            stack,
            "DisplayBucket",
            props=DisplayBucketProps(
                environment="dev", resource_prefix="ml2", removal_policy=RemovalPolicy.DESTROY
            ),
        )
        db.grant_cloudfront_oac_read("arn:aws:cloudfront::123456789012:distribution/*")
        stmt = _by_sid(_policy_statements(Template.from_stack(stack)), "AllowCloudFrontOACRead")
        assert stmt["Effect"] == "Allow"
        assert stmt["Principal"] == {"Service": "cloudfront.amazonaws.com"}
        assert stmt["Condition"] == {
            "ArnLike": {"AWS:SourceArn": "arn:aws:cloudfront::123456789012:distribution/*"}
        }

    def test_ssm_parameters_published(self):
        t = _synth()
        for name in (
            "/ml2/dev/media/display-bucket-name",
            "/ml2/dev/media/display-bucket-arn",
        ):
            t.has_resource_properties("AWS::SSM::Parameter", {"Name": name})


class TestSupersededArtLifecycle:
    def test_expiry_is_filtered_by_tag_not_by_age(self):
        """The expiry rule MUST carry the superseded tag filter.

        Without the filter this rule deletes every object after the retention
        window — including art currently on screen — because a content-addressed
        key carries no age or generation information. This is the single most
        dangerous way to get this construct wrong, so it is asserted directly
        rather than inferred from the rule count.
        """
        rules = _lifecycle_rules(_synth())
        expiry = [r for r in rules if r.get("Id") == "ExpireSupersededDisplayArt"]
        assert len(expiry) == 1, f"expected one expiry rule, got {[r.get('Id') for r in rules]}"
        rule = expiry[0]
        assert rule["ExpirationInDays"] == S3.DisplayArt.SUPERSEDED_EXPIRATION_DAYS
        # CDK renders a single tag filter as TagFilters; either shape is fine so
        # long as the key/value are present and no unfiltered expiry exists.
        rendered = json.dumps(rule)
        assert S3.DisplayArt.SUPERSEDED_TAG_KEY in rendered
        assert S3.DisplayArt.SUPERSEDED_TAG_VALUE in rendered

    def test_no_unfiltered_expiration_rule_exists(self):
        for rule in _lifecycle_rules(_synth()):
            if "ExpirationInDays" not in rule:
                continue
            filters = json.dumps({k: v for k, v in rule.items() if "Tag" in k or "Prefix" in k})
            assert S3.DisplayArt.SUPERSEDED_TAG_KEY in filters, (
                f"rule {rule.get('Id')!r} expires objects without the superseded tag filter — "
                "it would delete art that is still referenced"
            )

    def test_retention_window_is_configurable(self):
        rules = _lifecycle_rules(_synth(superseded_expiration_days=7))
        expiry = next(r for r in rules if r.get("Id") == "ExpireSupersededDisplayArt")
        assert expiry["ExpirationInDays"] == 7

    def test_intelligent_tiering_is_deliberately_absent(self):
        """Display art is small; IT never auto-tiers objects under 128 KiB and
        charges per-object monitoring, so copying Derived's day-0 transition here
        would cost money and save none."""
        body = json.dumps(_synth().to_json())
        assert "INTELLIGENT_TIERING" not in body
        assert "DEEP_ARCHIVE" not in body
        assert '"GLACIER"' not in body


class TestDisplayBucketWriteIsolation:
    def test_cross_tenant_write_deny_scopes_writes_only(self):
        stmt = _by_sid(_policy_statements(_synth()), "DenyCrossTenantDisplayWrite")
        assert stmt["Effect"] == "Deny"
        actions = set(stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]])
        assert actions == WRITE_ACTIONS
        assert "tenant/${aws:PrincipalTag/TenantId}/*" in json.dumps(stmt["NotResource"])

    def test_pipeline_roles_cannot_write_presentation_art_at_all(self):
        """The concrete threat this bucket has to answer.

        ``PipelineExecutionPolicy`` grants every per-pipeline role
        ``s3:PutObject`` on ``NotResource = [pipeline-data]`` — i.e. every other
        bucket in the account at arbitrary keys — so a new bucket is writable by
        every pipeline role the moment it exists, including into another tenant's
        prefix. A pipeline that needs to set an entity's art goes through the
        entities API with SigV4 instead, which derives the tenant from the
        verified request context.
        """
        stmt = _by_sid(_policy_statements(_synth()), "DenyPipelineRoleDisplayWrite")
        assert stmt["Effect"] == "Deny"
        actions = set(stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]])
        assert actions == WRITE_ACTIONS
        assert "pipe-role-" in json.dumps(stmt["Condition"])

    def test_no_untagged_write_deny_would_lock_out_the_api_lambdas(self):
        """Derived's allowlist shape must NOT be copied here.

        The writers are multi-tenant API Lambdas: one role serving every tenant,
        so they cannot carry a per-tenant ``TenantId`` tag, and their execution
        role (``NeptuneReadRole``) has a CDK-generated name with no
        deterministic ARN pattern to exempt. An "untagged principals may not
        write" statement would therefore refuse the only legitimate writer — and
        would do it at runtime, not at synth.
        """
        sids = {s.get("Sid") for s in _policy_statements(_synth())}
        assert "DenyUntaggedDisplayWrite" not in sids

    def test_extra_denied_writer_patterns_are_honoured(self):
        role = "arn:aws:iam::123456789012:role/ml2-dev-some-broad-access-*"
        stmt = _by_sid(
            _policy_statements(_synth(extra_denied_writer_role_arn_patterns=(role,))),
            "DenyPipelineRoleDisplayWrite",
        )
        assert role in json.dumps(stmt["Condition"])

    def test_reads_are_not_denied_in_bucket_policy(self):
        # The CloudFront OAC service principal carries no TenantId tag; denying
        # reads here would break every image.
        for s in _policy_statements(_synth()):
            if s.get("Effect") != "Deny":
                continue
            actions = s.get("Action", [])
            actions = actions if isinstance(actions, list) else [actions]
            assert "s3:GetObject" not in actions, f"read denied by {s.get('Sid')}"

    def test_grant_tenant_art_write_includes_the_tagging_actions(self):
        """Supersede is a tag write, so a grant without it breaks cleanup silently.

        The art would store and display correctly; only the reclamation of the
        replaced object would fail, and it would fail as a swallowed best-effort
        call rather than a visible error.
        """
        app = App()
        stack = Stack(
            app, "GrantStack", env=Environment(account="123456789012", region="us-east-1")
        )
        db = DisplayBucket(
            stack,
            "DisplayBucket",
            props=DisplayBucketProps(
                environment="dev", resource_prefix="ml2", removal_policy=RemovalPolicy.DESTROY
            ),
        )
        role = iam.Role(
            stack, "WriterRole", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com")
        )
        db.grant_tenant_art_write(role)

        rendered = json.dumps(Template.from_stack(stack).to_json())
        for action in ("s3:PutObject", "s3:PutObjectTagging", "s3:DeleteObjectTagging"):
            assert action in rendered, f"{action} missing from the writer grant"
