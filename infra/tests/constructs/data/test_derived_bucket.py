"""CDK synthesis tests for the DerivedBucket construct.

Asserts the managed derived-media bucket is secured (BLOCK_ALL + KMS + SSL),
uses Intelligent-Tiering (automatic tiers only — no archive transitions),
publishes its SSM name/arn, and that its tenant-isolation policy scopes
**writes only** — object reads must NOT be denied in the bucket policy because
they are gated by the CloudFront OAC + signed cookie/URL.

"""

from __future__ import annotations

import json
from fnmatch import fnmatchcase
from typing import Any

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk.assertions import Match, Template

from constructs.data.derived_bucket import DerivedBucket, DerivedBucketProps


def _synth(**extra_props: Any) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = Stack(app, "TestDerivedBucketStack", env=env)
    key = kms.Key(stack, "TestKey", enable_key_rotation=True)
    DerivedBucket(
        stack,
        "DerivedBucket",
        props=DerivedBucketProps(
            environment="dev",
            resource_prefix="ml2",
            kms_key=key,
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


WRITE_ACTIONS = {
    "s3:PutObject",
    "s3:DeleteObject",
    "s3:PutObjectTagging",
    "s3:AbortMultipartUpload",
    "s3:RestoreObject",
}


class TestDerivedBucketSecurity:
    def test_block_all_public_access_and_sse_s3(self):
        # SSE-S3 (not KMS) so the CloudFront OAC reads transparently without a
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

    def test_grant_cloudfront_oac_read_adds_scoped_statement(self):
        app = App()
        stack = Stack(app, "OacStack", env=Environment(account="123456789012", region="us-east-1"))
        db = DerivedBucket(
            stack,
            "DerivedBucket",
            props=DerivedBucketProps(
                environment="dev", resource_prefix="ml2", removal_policy=RemovalPolicy.DESTROY
            ),
        )
        db.grant_cloudfront_oac_read("arn:aws:cloudfront::123456789012:distribution/*")
        stmt = _by_sid(_policy_statements(Template.from_stack(stack)), "AllowCloudFrontOACRead")
        assert stmt["Effect"] == "Allow"
        assert stmt["Principal"] == {"Service": "cloudfront.amazonaws.com"}
        # Scoped to CloudFront distributions in this account via ArnLike on
        # AWS:SourceArn (the exact id isn't known when the data plane deploys —
        # see grant_cloudfront_oac_read).
        assert stmt["Condition"] == {
            "ArnLike": {"AWS:SourceArn": "arn:aws:cloudfront::123456789012:distribution/*"}
        }

    def test_enforce_ssl_deny_present(self):
        # enforce_ssl=True adds an aws:SecureTransport deny statement.
        stmts = _policy_statements(_synth())
        assert any(
            s.get("Effect") == "Deny"
            and "aws:SecureTransport" in json.dumps(s.get("Condition", {}))
            for s in stmts
        )

    def test_intelligent_tiering_no_archive(self):
        t = _synth()
        t.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": Match.object_like(
                    {
                        "Rules": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Transitions": Match.array_with(
                                            [
                                                Match.object_like(
                                                    {"StorageClass": "INTELLIGENT_TIERING"}
                                                )
                                            ]
                                        )
                                    }
                                )
                            ]
                        )
                    }
                )
            },
        )
        # No archive transitions (GLACIER / DEEP_ARCHIVE) — would break playback.
        body = json.dumps(t.to_json())
        assert "DEEP_ARCHIVE" not in body
        assert '"GLACIER"' not in body

    def test_unregistered_managed_files_expire_by_pending_tag_only(self):
        """The orphan sweep (B-8) is a tag-filtered expiration: it may reach ONLY
        objects still tagged pending. A blanket expiration would delete committed
        derivatives, which are permanent."""
        t = _synth()
        rules = [r for r in t.to_json()["Resources"].values() if r["Type"] == "AWS::S3::Bucket"][0][
            "Properties"
        ]["LifecycleConfiguration"]["Rules"]
        pending = [r for r in rules if r.get("Id") == "ExpireUnregisteredManagedFiles"]
        assert len(pending) == 1
        rule = pending[0]
        assert rule["Status"] == "Enabled"
        assert rule["ExpirationInDays"] == 7
        assert rule["TagFilters"] == [{"Key": "medialake:pending", "Value": "true"}]
        # Every OTHER rule with an expiration must be tag-scoped too: the only other
        # one is the ephemeral-frames rule (person-faces).
        for other in rules:
            if other is rule:
                continue
            if "ExpirationInDays" in other or "ExpirationDate" in other:
                assert other.get("TagFilters"), other
                assert other.get("Id") == "ExpireEphemeralFrames", other

    def test_ephemeral_frames_expire_by_retention_tag_only(self):
        """person-faces live `faces` frames and crops go after 7 days, by tag."""
        t = _synth()
        rules = [r for r in t.to_json()["Resources"].values() if r["Type"] == "AWS::S3::Bucket"][0][
            "Properties"
        ]["LifecycleConfiguration"]["Rules"]
        ephemeral = [r for r in rules if r.get("Id") == "ExpireEphemeralFrames"]
        assert len(ephemeral) == 1
        assert ephemeral[0]["Status"] == "Enabled"
        assert ephemeral[0]["ExpirationInDays"] == 7
        assert ephemeral[0]["TagFilters"] == [{"Key": "medialake:retention", "Value": "ephemeral"}]
        assert "Prefix" not in ephemeral[0]

    def test_pending_tag_key_matches_the_node_middleware(self):
        """The producer writes the tag, the bucket filters on it — one spelling."""
        import pathlib

        layer = (
            pathlib.Path(__file__).resolve().parents[4]
            / "layers/node-middleware-python/python/medialake_node_core/s3_helpers.py"
        )
        source = layer.read_text(encoding="utf-8")
        from constructs.data.derived_bucket import DerivedBucket

        assert f'PENDING_TAG_KEY = "{DerivedBucket.PENDING_TAG_KEY}"' in source
        assert f'PENDING_TAG_VALUE = "{DerivedBucket.PENDING_TAG_VALUE}"' in source
        assert f'EPHEMERAL_TAG_KEY = "{DerivedBucket.EPHEMERAL_TAG_KEY}"' in source
        assert f'EPHEMERAL_TAG_VALUE = "{DerivedBucket.EPHEMERAL_TAG_VALUE}"' in source

    def test_ssm_parameters_published(self):
        t = _synth()
        for name in (
            "/ml2/dev/media/derived-bucket-name",
            "/ml2/dev/media/derived-bucket-arn",
        ):
            t.has_resource_properties("AWS::SSM::Parameter", {"Name": name})


class TestDerivedBucketTenantWriteIsolation:
    def test_cross_tenant_write_deny_scopes_writes_only(self):
        stmt = _by_sid(_policy_statements(_synth()), "DenyCrossTenantDerivedWrite")
        assert stmt["Effect"] == "Deny"
        actions = set(stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]])
        assert actions == WRITE_ACTIONS
        # NotResource scopes to the tenant prefix via the PrincipalTag placeholder.
        assert "tenant/${aws:PrincipalTag/TenantId}/*" in json.dumps(stmt["NotResource"])
        # Face crops live under the tenant's own tenants/ root (face-suggest, face-window-detect).
        assert "tenants/${aws:PrincipalTag/TenantId}/*" in json.dumps(stmt["NotResource"])

    def test_untagged_write_deny_exempts_system_writers(self):
        stmt = _by_sid(_policy_statements(_synth()), "DenyUntaggedDerivedWrite")
        assert stmt["Effect"] == "Deny"
        cond = json.dumps(stmt["Condition"])
        assert "aws:PrincipalTag/TenantId" in cond
        assert "CustomS3AutoDeleteObjects" in cond  # cdk destroy can empty the bucket
        assert "pipe-role-" in cond  # per-pipeline execution role
        assert "entities-api-role" in cond  # registry and enrollment crop copies

    def test_trash_purge_exemption_matches_its_generated_role_and_nothing_else(self):
        """The purge role's name is CloudFormation-generated, with the stack name and
        logical id truncated, so the exemption is a name pattern."""
        stmt = _by_sid(_policy_statements(_synth()), "DenyUntaggedDerivedWrite")
        patterns = stmt["Condition"]["StringNotLike"]["aws:PrincipalArn"]
        prefix = "arn:aws:iam::123456789012:role/ml2-dev-"
        for stack_name in ("AssetServiceStack", "AssetServiceStac"):
            role = prefix + stack_name + "-LambdaFactoryTrashPurgeFn-AbCdEfGhIjKl"
            assert any(fnmatchcase(role, p) for p in patterns), role
        for role in (
            prefix + "AssetServiceStac-LambdaFactoryAssetsApiFnF-abcdefghijklm",
            prefix + "ConnectorServiceStac-LambdaFactoryTrashPurgeFn-abcdefghijkl",
            "arn:aws:iam::123456789012:role/ml2-prod-AssetServiceStac-LambdaFactoryTrashPurgeFn-x",
            "arn:aws:iam::123456789012:user/alice",
        ):
            assert not any(fnmatchcase(role, p) for p in patterns), role

    def test_tenant_erasure_exemption_matches_its_generated_role_and_nothing_else(self):
        """The erasure worker deletes a deleted tenant's files, so it carries no tenant tag.
        Its role name is CloudFormation-generated (logical id truncated to 25 characters)."""
        stmt = _by_sid(_policy_statements(_synth()), "DenyUntaggedDerivedWrite")
        patterns = stmt["Condition"]["StringNotLike"]["aws:PrincipalArn"]
        prefix = "arn:aws:iam::123456789012:role/ml2-dev-"
        for stack_name in ("AssetServiceStack", "AssetServiceStac"):
            role = prefix + stack_name + "-LambdaFactoryTenantErasur-AbCdEfGhIjKl"
            assert any(fnmatchcase(role, p) for p in patterns), role
        for role in (
            prefix + "ConnectorServiceStac-LambdaFactoryTenantErasur-abcdefghijkl",
            "arn:aws:iam::123456789012:role/ml2-prod-AssetServiceStac-LambdaFactoryTenantErasur-x",
        ):
            assert not any(fnmatchcase(role, p) for p in patterns), role

    def test_extra_writer_role_patterns_are_exempted(self):
        mc_role = "arn:aws:iam::123456789012:role/ml2-dev-mediaconvert-*"
        stmt = _by_sid(
            _policy_statements(_synth(extra_writer_role_arn_patterns=(mc_role,))),
            "DenyUntaggedDerivedWrite",
        )
        assert mc_role in json.dumps(stmt["Condition"])

    def test_reads_are_not_denied_in_bucket_policy(self):
        # The CloudFront OAC service principal (no TenantId tag) must be able to
        # read; reads are gated by the signed cookie/URL at the edge, not here.
        stmts = _policy_statements(_synth())
        for s in stmts:
            if s.get("Effect") != "Deny":
                continue
            actions = s.get("Action", [])
            actions = actions if isinstance(actions, list) else [actions]
            assert "s3:GetObject" not in actions, f"read denied by {s.get('Sid')}"
