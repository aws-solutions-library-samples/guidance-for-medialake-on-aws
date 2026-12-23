"""CDK synthesis tests for RuntimeDataBucket construct.

Asserts the synthesized CloudFormation template enforces the security
invariants spelled out in the design:

* Block all public access (all four flags set to ``true``).
* KMS bucket encryption with a customer-managed key reference.
* Lifecycle: 30-day transition to ``STANDARD_IA`` and 90-day expiration.
* ``enforce_ssl=True`` emits a bucket policy Deny statement on
  ``aws:SecureTransport = false``.
* Tenant-isolation Deny statements attached as two stable-sid statements
  matching the design's Data Models > S3 Bucket Policy Schema:

  - ``DenyCrossTenantObjectAccess`` — object-level DENY scoped via
    ``NotResource`` using the ``aws:PrincipalTag/TenantId`` placeholder
    plus the system artifact prefixes (``pipeline-nodes/*``,
    ``pipeline-trigger/*``). ``Action`` is restricted to the object-level
    allowlist.
  - ``DenyCrossTenantListBucket`` — bucket-level DENY for
    ``s3:ListBucket`` scoped via the ``s3:prefix`` condition key.

* NO untagged-principal deny statements. A previous revision denied all
  untagged principals behind a role-name-glob exemption whitelist, which
  blocked operators, the CDK deploy principal, presigned URLs signed by
  service Lambdas, and every new system component by default. Untagged
  access is governed by ordinary IAM least privilege; per-tenant scoping
  for the untagged per-pipeline execution roles lives in their identity
  policy (``provisioner._build_s3_data_statements``).

"""

from __future__ import annotations

from typing import Any

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk.assertions import Match, Template

from constructs.data.runtime_data_bucket import (
    RuntimeDataBucket,
    RuntimeDataBucketProps,
)

# Object-level action allowlist from the design's Data Model schema.
OBJECT_LEVEL_ACTION_ALLOWLIST = {
    "s3:GetObject",
    "s3:PutObject",
    "s3:DeleteObject",
    "s3:GetObjectTagging",
    "s3:PutObjectTagging",
    "s3:AbortMultipartUpload",
    "s3:RestoreObject",
}

TENANT_TAG_PLACEHOLDER = "${aws:PrincipalTag/TenantId}"


def _synth() -> Template:
    """Synthesize a minimal stack containing a RuntimeDataBucket."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = Stack(app, "TestRuntimeDataBucketStack", env=env)
    key = kms.Key(stack, "TestKey", enable_key_rotation=True)
    RuntimeDataBucket(
        stack,
        "RuntimeDataBucket",
        props=RuntimeDataBucketProps(
            environment="dev",
            resource_prefix="ml2",
            kms_key=key,
            removal_policy=RemovalPolicy.DESTROY,
        ),
    )
    return Template.from_stack(stack)


def _find_pipeline_bucket_policy_statements(template: Template) -> list[dict[str, Any]]:
    """Return the list of policy statements attached to the pipeline bucket.

    Multiple ``AWS::S3::BucketPolicy`` resources can exist in the same
    stack (e.g., server-access-logs, auto-delete-objects custom resource).
    We select the one whose ``Statement`` list contains any of the
    tenant-isolation sids — that is by construction the pipeline bucket's
    policy.
    """
    policies = template.find_resources("AWS::S3::BucketPolicy")
    assert policies, "expected at least one AWS::S3::BucketPolicy resource"

    target_sids = {
        "DenyCrossTenantObjectAccess",
        "DenyCrossTenantListBucket",
    }
    for resource in policies.values():
        statements = resource["Properties"]["PolicyDocument"]["Statement"]
        sids = {stmt.get("Sid") for stmt in statements}
        if sids & target_sids:
            return statements
    raise AssertionError(
        "expected a BucketPolicy carrying tenant-isolation sids "
        f"{sorted(target_sids)} but none was found"
    )


def _statement_by_sid(statements: list[dict[str, Any]], sid: str) -> dict[str, Any]:
    matches = [s for s in statements if s.get("Sid") == sid]
    assert matches, f"expected a bucket policy statement with Sid={sid!r}"
    assert len(matches) == 1, f"expected exactly one statement with Sid={sid!r}"
    return matches[0]


class TestRuntimeDataBucketSecurity:
    """Bucket hardening — public access, SSL, and KMS encryption."""

    def test_block_public_access_blocks_all_four_flags(self) -> None:
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                },
            },
        )

    def test_bucket_uses_kms_encryption_with_key_reference(self) -> None:
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "BucketEncryption": {
                    "ServerSideEncryptionConfiguration": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "ServerSideEncryptionByDefault": {
                                        "SSEAlgorithm": "aws:kms",
                                        "KMSMasterKeyID": Match.any_value(),
                                    }
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_enforce_ssl_adds_deny_secure_transport_statement(self) -> None:
        """``enforce_ssl=True`` manifests as a Deny-on-HTTP bucket policy."""
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::BucketPolicy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Effect": "Deny",
                                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestRuntimeDataBucketLifecycle:
    """Lifecycle rules — 30-day IA transition + 90-day expiration."""

    def test_lifecycle_configuration_present(self) -> None:
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": Match.object_like(
                    {
                        "Rules": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Id": "PipelineExecutionLifecycle",
                                        "Status": "Enabled",
                                        "ExpirationInDays": 90,
                                        "Transitions": Match.array_with(
                                            [
                                                Match.object_like(
                                                    {
                                                        "StorageClass": "STANDARD_IA",
                                                        "TransitionInDays": 30,
                                                    }
                                                )
                                            ]
                                        ),
                                    }
                                )
                            ]
                        )
                    }
                )
            },
        )

    def test_completion_buffer_prefix_expires(self) -> None:
        """Unclaimed async-job completion events do not accumulate forever.

        The async-job router buffers a completion event under
        ``completion-buffer/`` when it arrives before the wait node has registered
        its pending_jobs row. The wait node checks the buffer within seconds of
        starting, so anything still there after days was never going to be claimed —
        an event for a job no execution was waiting on. Nothing deleted those, for
        any event source.

        This is what makes it safe for the Models Service to publish
        ModelJobCompleted for every async job rather than only pipeline-originated
        ones: an unmatched event now costs a short-lived object, not a permanent one.
        """
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": Match.object_like(
                    {
                        "Rules": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Id": "ExpireAsyncJobCompletionBuffer",
                                        "Status": "Enabled",
                                        "Prefix": "completion-buffer/",
                                        "ExpirationInDays": 7,
                                    }
                                )
                            ]
                        )
                    }
                )
            },
        )

    def test_transient_working_copies_expire_after_two_days(self):
        """A node role cannot delete here, so a tagged working copy is expired instead.

        mediaconvert-submit 2.8.2 tags its repaired copy of a source, the full size of the
        original, with ``medialake:transient=true``. Without this rule it lives 90 days.
        """
        template = _synth()
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": Match.object_like(
                    {
                        "Rules": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Id": "ExpireTransientWorkingCopies",
                                        "Status": "Enabled",
                                        "TagFilters": [
                                            {"Key": "medialake:transient", "Value": "true"}
                                        ],
                                        "ExpirationInDays": 2,
                                    }
                                )
                            ]
                        )
                    }
                )
            },
        )

    def test_the_tag_matches_the_node_that_writes_it(self):
        import glob
        import re
        from pathlib import Path

        from constructs.data.runtime_data_bucket import RuntimeDataBucket

        repo = Path(__file__).resolve().parents[4]
        newest = max(
            glob.glob(str(repo / "extensions/nodes/mediaconvert-submit/*/src/bitstream_repair.py")),
            key=lambda p: tuple(int(x) for x in Path(p).parts[-3].split(".")),
        )
        match = re.search(r'TRANSIENT_TAG = \("([^"]+)", "([^"]+)"\)', Path(newest).read_text())
        assert match, newest
        assert match.groups() == (
            RuntimeDataBucket.TRANSIENT_TAG_KEY,
            RuntimeDataBucket.TRANSIENT_TAG_VALUE,
        )


class TestRuntimeDataBucketTenantIsolation:
    """Tenant-isolation Deny statements.

    The synthesized bucket policy MUST contain two stable-sid DENY
    statements matching the design's Data Models > S3 Bucket Policy
    Schema, and MUST NOT contain untagged-principal denies. Statement-level
    action/resource/condition assertions below mirror the schema exactly.
    """

    def test_both_tenant_isolation_sids_present(self) -> None:
        """Two stable sids exist."""
        statements = _find_pipeline_bucket_policy_statements(_synth())
        sids = [stmt.get("Sid") for stmt in statements]
        assert "DenyCrossTenantObjectAccess" in sids
        assert "DenyCrossTenantListBucket" in sids

    def test_only_two_tenant_isolation_deny_statements(self) -> None:
        """Exactly two tenant-isolation
        DENY sids, no extras beyond the SSL-enforcement statement.

        The pipeline bucket policy carries the SSL-enforcement Deny
        (unnamed/SID varies by CDK version), the auto-delete allow, and
        the two tenant-isolation DENYs. We assert the two tenant-isolation
        sids are unique — there is no ``DenyCrossTenantObjectAccess2``
        drift.
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        tenant_sids = [
            stmt.get("Sid")
            for stmt in statements
            if stmt.get("Sid")
            in {
                "DenyCrossTenantObjectAccess",
                "DenyCrossTenantListBucket",
            }
        ]
        assert len(tenant_sids) == 2
        assert len(set(tenant_sids)) == 2

    def test_no_untagged_principal_deny_statements(self) -> None:
        """Untagged-principal blanket denies must NOT be re-introduced.

        Regression guard for operability: the removed
        ``DenyUntaggedPrincipalsObjects`` / ``DenyUntaggedPrincipalsBucket``
        statements blocked every principal without a ``TenantId`` tag
        behind a role-name-glob exemption whitelist. That denied operators,
        the CDK deploy principal, presigned URLs signed by service Lambdas,
        and each new system component by default — and silently broke once
        when CloudFormation truncated an exempted role name. Untagged
        access is governed by IAM least privilege; per-tenant scoping for
        untagged per-pipeline roles lives in their identity policy
        (``provisioner._build_s3_data_statements``).
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        for stmt in statements:
            sid = stmt.get("Sid") or ""
            assert not sid.startswith("DenyUntagged"), (
                f"Unexpected untagged-principal deny statement {sid!r} — "
                "these block operators/deploy principals and belong in the "
                "per-pipeline role identity policy instead"
            )
            # No statement may key a deny off the ABSENCE of the tenant tag.
            null_block = stmt.get("Condition", {}).get("Null", {})
            assert null_block.get("aws:PrincipalTag/TenantId") != "true", (
                f"Statement {sid!r} denies untagged principals — the bucket "
                "policy must only confine TenantId-tagged principals"
            )

    def test_deny_cross_tenant_object_access_statement_shape(self) -> None:
        """Object-level DENY
        uses the object-level action allowlist and ``NotResource``
        scoping via the ``aws:PrincipalTag/TenantId`` placeholder.
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        stmt = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")

        assert stmt["Effect"] == "Deny"

        # Action: exactly the object-level allowlist, no more, no less.
        actions = set(_as_list(stmt.get("Action")))
        assert actions == OBJECT_LEVEL_ACTION_ALLOWLIST, (
            "DenyCrossTenantObjectAccess Action must equal the object-level "
            f"allowlist. Got: {sorted(actions)}"
        )

        # Resource MUST NOT be present — scoping is via NotResource.
        assert "Resource" not in stmt, (
            "DenyCrossTenantObjectAccess must use NotResource (not Resource) "
            "to scope object-level access by tenant tag"
        )

        # NotResource contains the tenant-tag placeholder plus the
        # system artifact prefixes (tagged tenant-scoped principals must
        # still be able to read node/trigger artifacts).
        not_resources = _as_list(stmt.get("NotResource"))
        assert not_resources, "NotResource must be set"
        joined = "".join(_stringify(r) for r in not_resources)
        assert TENANT_TAG_PLACEHOLDER in joined, (
            f"NotResource must embed {TENANT_TAG_PLACEHOLDER} placeholder. Got: {joined}"
        )
        assert "executions/" in joined, "NotResource must scope to the executions/ prefix"
        assert "pipeline-nodes/*" in joined, (
            f"NotResource must exempt the pipeline-nodes/ system prefix. Got: {joined}"
        )
        assert "pipeline-trigger/*" in joined, (
            f"NotResource must exempt the pipeline-trigger/ system prefix. Got: {joined}"
        )
        # The wait node reads its tenant's completion buffer at registration.
        assert f"completion-buffer/{TENANT_TAG_PLACEHOLDER}/*" in joined, (
            f"NotResource must exempt the tenant's completion-buffer/ prefix. Got: {joined}"
        )

        # Condition: Null on the tenant tag = "false" (only applies when
        # principal has the tag).
        null_conditions = stmt.get("Condition", {}).get("Null", {})
        assert null_conditions.get("aws:PrincipalTag/TenantId") == "false"

        # Principal: AWS = "*" (AnyPrincipal).
        principal = stmt.get("Principal", {})
        assert _as_list(principal.get("AWS")) == ["*"]

    def test_deny_cross_tenant_object_access_actions_are_subset_of_allowlist(
        self,
    ) -> None:
        """Every action in the DENY
        statement is a member of the object-level action allowlist,
        never a bucket-level action.
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        stmt = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")
        actions = set(_as_list(stmt.get("Action")))
        assert actions.issubset(OBJECT_LEVEL_ACTION_ALLOWLIST), (
            "Object-level DENY must not include bucket-level actions. "
            f"Offenders: {sorted(actions - OBJECT_LEVEL_ACTION_ALLOWLIST)}"
        )
        # Specifically, bucket-level ListBucket must never appear here.
        assert "s3:ListBucket" not in actions
        assert "s3:GetBucketLocation" not in actions

    def test_deny_cross_tenant_list_bucket_statement_shape(self) -> None:
        """Bucket-level DENY scopes
        ``s3:ListBucket`` via both the ``Null`` tenant-tag condition and
        the ``s3:prefix`` ``StringNotLike`` condition. Resource must be
        the bucket ARN (no ``/*`` suffix).
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        stmt = _statement_by_sid(statements, "DenyCrossTenantListBucket")

        assert stmt["Effect"] == "Deny"
        assert _as_list(stmt.get("Action")) == ["s3:ListBucket"]

        # Resource: exactly the bucket ARN (no /* suffix).
        resources = _as_list(stmt.get("Resource"))
        assert len(resources) == 1, (
            f"ListBucket Resource must be a single bucket ARN, got {resources}"
        )
        resource_str = _stringify(resources[0])
        assert "/*" not in resource_str, (
            "DenyCrossTenantListBucket Resource must be the bucket ARN "
            f"with NO /* suffix. Got: {resource_str}"
        )

        # Condition: both Null and StringNotLike must be present.
        conditions = stmt.get("Condition", {})
        null_conditions = conditions.get("Null", {})
        assert null_conditions.get("aws:PrincipalTag/TenantId") == "false"

        string_not_like = conditions.get("StringNotLike", {})
        prefix_values = _as_list(string_not_like.get("s3:prefix"))
        assert prefix_values, (
            "DenyCrossTenantListBucket must carry a StringNotLike condition on s3:prefix"
        )
        joined_prefix = "".join(_stringify(p) for p in prefix_values)
        assert TENANT_TAG_PLACEHOLDER in joined_prefix, (
            f"s3:prefix condition must embed {TENANT_TAG_PLACEHOLDER}. Got: {joined_prefix}"
        )
        assert "executions/" in joined_prefix
        # A missing buffer key must answer 404 (NoSuchKey), which needs ListBucket on it.
        assert f"completion-buffer/{TENANT_TAG_PLACEHOLDER}/*" in joined_prefix

        # Principal: AWS = "*".
        principal = stmt.get("Principal", {})
        assert _as_list(principal.get("AWS")) == ["*"]

    @staticmethod
    def _denied_for(patterns: list[str], key: str, tenant: str) -> bool:
        """Whether a TenantId-tagged principal is denied ``key`` (it matches no carve-out)."""
        import fnmatch

        resolved = [p.replace(TENANT_TAG_PLACEHOLDER, tenant) for p in patterns]
        return not any(fnmatch.fnmatchcase(key, p) for p in resolved)

    def test_pipeline_state_overflow_is_reachable_for_its_own_tenant_only(self) -> None:
        """Pipeline-state overflow bodies (spec pipeline-state-live-entities): a
        TenantId-tagged pipeline role may reach ``pipeline-state/{own tenant}/…`` and
        not another tenant's, for objects and for listing."""
        statements = _find_pipeline_bucket_policy_statements(_synth())
        objects = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")
        # NotResource entries are Fn::Join tokens (bucket ARN + key pattern): keep
        # the key part of each, which is what the request key is matched against.
        stringified = [_stringify(r) for r in _as_list(objects.get("NotResource"))]
        assert any(f"/pipeline-state/{TENANT_TAG_PLACEHOLDER}/*" in r for r in stringified)
        key_patterns = [
            r[r.index("pipeline-state/") :] for r in stringified if "pipeline-state/" in r
        ]
        own = "pipeline-state/tenant-a/pipe-1/pipeline/ab/3-n.json"
        other = "pipeline-state/tenant-b/pipe-1/pipeline/ab/3-n.json"
        assert not self._denied_for(key_patterns, own, "tenant-a")
        assert self._denied_for(key_patterns, other, "tenant-a")

        listing = _statement_by_sid(statements, "DenyCrossTenantListBucket")
        prefixes = [
            _stringify(p) for p in _as_list(listing["Condition"]["StringNotLike"]["s3:prefix"])
        ]
        assert f"pipeline-state/{TENANT_TAG_PLACEHOLDER}/*" in prefixes
        assert not self._denied_for(prefixes, "pipeline-state/tenant-a/pipe-1/", "tenant-a")
        assert self._denied_for(prefixes, "pipeline-state/tenant-b/pipe-1/", "tenant-a")

    def test_run_artifacts_are_reachable_for_their_own_tenant_only(self) -> None:
        """Run artifacts (``artifact_io``, ``tenants/{tenant}/runs/{run}/…``): a
        TenantId-tagged pipeline role may reach its own tenant's run prefix and not
        another tenant's, nor the tenant's other ``tenants/`` keys."""
        statements = _find_pipeline_bucket_policy_statements(_synth())
        objects = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")
        stringified = [_stringify(r) for r in _as_list(objects.get("NotResource"))]
        key_patterns = [r[r.index("tenants/") :] for r in stringified if "/tenants/" in r]
        assert key_patterns == [f"tenants/{TENANT_TAG_PLACEHOLDER}/runs/*"]
        own = "tenants/tenant-a/runs/run-1/artifacts/voiceprints/part-00000.jsonl.gz"
        assert not self._denied_for(key_patterns, own, "tenant-a")
        assert self._denied_for(key_patterns, own.replace("tenant-a", "tenant-b"), "tenant-a")
        assert self._denied_for(key_patterns, "tenants/tenant-a/assets/a-1/x", "tenant-a")

        listing = _statement_by_sid(statements, "DenyCrossTenantListBucket")
        prefixes = [
            _stringify(p) for p in _as_list(listing["Condition"]["StringNotLike"]["s3:prefix"])
        ]
        assert f"tenants/{TENANT_TAG_PLACEHOLDER}/runs/*" in prefixes

    def test_the_expiration_states_its_pipeline_state_coupling(self) -> None:
        """Pipeline-state validation reads the expiration; the constant says so."""
        import inspect

        from constructs.data import runtime_data_bucket

        source = inspect.getsource(runtime_data_bucket)
        assert "Pipeline-state coupling" in source
        assert RuntimeDataBucket.EXPIRATION_DAYS == 90

    def test_no_role_name_glob_exemptions_in_policy(self) -> None:
        """No statement may exempt principals by role-name glob.

        Regression guard: the old untagged-principal denies exempted
        system roles via ``StringNotLike`` on ``aws:PrincipalArn``
        (``CustomS3AutoDeleteObjects*``, ``pipe-role-*``, the async
        router). CloudFormation truncates role names to IAM's 64-char
        cap, which silently broke one of those globs and denied the
        async router's terminal-event writes. The simplified policy must
        not carry any principal-ARN exemption machinery.
        """
        statements = _find_pipeline_bucket_policy_statements(_synth())
        for stmt in statements:
            conditions = stmt.get("Condition", {})
            for operator_block in conditions.values():
                if isinstance(operator_block, dict):
                    assert "aws:PrincipalArn" not in operator_block, (
                        f"Statement {stmt.get('Sid')!r} carries a principal-ARN "
                        "exemption — the simplified policy must not whitelist "
                        "roles by name glob"
                    )


class TestRuntimeDataBucketSsmParameters:
    """SSM parameters for cross-stack bucket lookup."""

    def test_ssm_name_parameter_published(self) -> None:
        template = _synth()
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/ml2/dev/runtime-data/bucket-name"},
        )

    def test_ssm_arn_parameter_published(self) -> None:
        template = _synth()
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/ml2/dev/runtime-data/bucket-arn"},
        )


def _as_list(value: object) -> list[object]:
    """Normalize a string-or-list CloudFormation field to a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _stringify(value: object) -> str:
    """Flatten a CloudFormation intrinsic (e.g. ``Fn::Join``) to a string.

    The tenant ARN is synthesized as ``{"Fn::Join": ["", [...]]}`` because
    it interpolates the bucket ARN. We join all string parts so assertions
    can look for the ``${aws:PrincipalTag/TenantId}`` placeholder without
    caring about the CloudFormation structure.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_stringify(item) for item in value)
    if isinstance(value, dict):
        return "".join(_stringify(v) for v in value.values())
    return ""


def _synth_with(**props: Any) -> Template:
    app = App()
    stack = Stack(app, "S", env=Environment(account="123456789012", region="us-east-1"))
    RuntimeDataBucket(
        stack,
        "RuntimeDataBucket",
        props=RuntimeDataBucketProps(
            environment="dev",
            resource_prefix="ml2",
            kms_key=kms.Key(stack, "K"),
            removal_policy=RemovalPolicy.DESTROY,
            **props,
        ),
    )
    return Template.from_stack(stack)


class TestSharedPrefixes:
    """The bucket also holds agent runs, model output and webhook bodies."""

    def test_agent_runs_are_reachable_for_their_own_tenant_only(self) -> None:
        statements = _find_pipeline_bucket_policy_statements(_synth())
        objects = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")
        stringified = [_stringify(r) for r in _as_list(objects.get("NotResource"))]
        key_patterns = [r[r.index("agent-runs/") :] for r in stringified if "/agent-runs/" in r]
        assert key_patterns == [f"agent-runs/{TENANT_TAG_PLACEHOLDER}/*"]
        own = "agent-runs/tenant-a/run-1/model-calls/0/request.json"
        assert not TestRuntimeDataBucketTenantIsolation._denied_for(key_patterns, own, "tenant-a")
        assert TestRuntimeDataBucketTenantIsolation._denied_for(
            key_patterns, own.replace("tenant-a", "tenant-b"), "tenant-a"
        )

        listing = _statement_by_sid(statements, "DenyCrossTenantListBucket")
        prefixes = [
            _stringify(p) for p in _as_list(listing["Condition"]["StringNotLike"]["s3:prefix"])
        ]
        assert f"agent-runs/{TENANT_TAG_PLACEHOLDER}/*" in prefixes

    def test_models_and_webhooks_have_no_tenant_tag_carve_out(self) -> None:
        """A TenantId-tagged principal (a per-pipeline role) is denied there, for objects and listing."""
        statements = _find_pipeline_bucket_policy_statements(_synth())
        objects = _statement_by_sid(statements, "DenyCrossTenantObjectAccess")
        listing = _statement_by_sid(statements, "DenyCrossTenantListBucket")
        everything = " ".join(
            [_stringify(r) for r in _as_list(objects.get("NotResource"))]
            + [_stringify(p) for p in _as_list(listing["Condition"]["StringNotLike"]["s3:prefix"])]
        )
        assert "models/" not in everything
        assert "prompts/" not in everything
        assert "webhooks/" not in everything

    def test_cors_serves_presigned_media_to_the_browser(self) -> None:
        _synth().has_resource_properties(
            "AWS::S3::Bucket",
            {
                "CorsConfiguration": {
                    "CorsRules": [
                        Match.object_like(
                            {
                                "AllowedMethods": ["GET", "HEAD"],
                                "AllowedOrigins": ["*"],
                                "ExposedHeaders": [
                                    "Content-Range",
                                    "Content-Length",
                                    "Accept-Ranges",
                                    "Content-Type",
                                    "ETag",
                                ],
                            }
                        )
                    ]
                }
            },
        )

    def test_webhooks_prefix_expires_at_the_delivery_retention(self) -> None:
        _synth_with(webhook_retention_days=30).has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": {
                    "Rules": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Id": "ExpireWebhookBodies",
                                    "Prefix": "webhooks/",
                                    "ExpirationInDays": 30,
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_no_webhooks_rule_when_the_service_is_off(self) -> None:
        template = _synth_with(webhook_retention_days=None)
        rules = next(iter(template.find_resources("AWS::S3::Bucket").values()))["Properties"][
            "LifecycleConfiguration"
        ]["Rules"]
        assert "ExpireWebhookBodies" not in [r["Id"] for r in rules]

    def test_retention_longer_than_the_working_artifact_expiry_is_rejected(self) -> None:
        import pytest

        with pytest.raises(
            ValueError, match=r"delivery_retention_days.*working_artifact_expiration_days"
        ):
            _synth_with(expiration_days=14, webhook_retention_days=30)
        # Equal is fine: the two rules then expire the object together.
        _synth_with(expiration_days=30, webhook_retention_days=30)

    def test_prompt_payloads_expire_with_the_execution_records(self) -> None:
        _synth_with(prompt_payload_retention_days=60).has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": {
                    "Rules": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Id": "ExpirePromptPayloads",
                                    "Prefix": "prompts/",
                                    "ExpirationInDays": 60,
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_prompt_retention_longer_than_the_working_artifact_expiry_is_rejected(self) -> None:
        import pytest

        with pytest.raises(ValueError, match=r"invocations_warm_total_days.*prompt payloads"):
            _synth_with(expiration_days=30, prompt_payload_retention_days=90)
        _synth_with(expiration_days=90, prompt_payload_retention_days=90)
