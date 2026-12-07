"""Agent run store bucket.

Holds the large, content-bearing parts of an agent run outside DynamoDB:

* ``runs/{tenant_id}/{run_id}/model-calls/{sequence}/request.json`` and
  ``response.json``;
* tool payloads over 64 KB at
  ``runs/{tenant_id}/{run_id}/tool-calls/{toolCallId}/arguments.json`` and
  ``result.json`` (recorded in the run-store ``ref``).

Built like :class:`PipelineDataBucket`: public access blocked, SSL enforced,
SSE-KMS with the platform key, unversioned, and the stack's removal policy.
Its bucket policy carries the same two tenant-tag deny statements, pointed at
``runs/${aws:PrincipalTag/TenantId}/`` with no system carve-outs, so a
principal tagged ``TenantId`` reaches only its own tenant's runs. Only agents
roles get grants, scoped to ``runs/*``; untagged principals are governed
by their identity policies.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass(frozen=True)
class AgentRunStoreBucketProps:
    environment: str
    resource_prefix: str
    kms_key: kms.IKey
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: ``infrastructure.s3.working_artifact_expiration_days`` (90 by default).
    expiration_days: int | None = None


class AgentRunStoreBucket(Construct):
    """``{prefix}-{env}-agent-runs-{account7}-{region}``."""

    RUNS_PREFIX = "runs/"
    TRANSITION_TO_IA_DAYS = 30
    EXPIRATION_DAYS = 90

    def __init__(
        self, scope: Construct, construct_id: str, *, props: AgentRunStoreBucketProps
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)

        self._bucket = s3.Bucket(
            self,
            "AgentRunStoreBucket",
            bucket_name=ResourceNames.bucket_name(
                "agent-runs",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=props.kms_key,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="RunStoreLifecycle",
                    enabled=True,
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INFREQUENT_ACCESS,
                            transition_after=Duration.days(self.TRANSITION_TO_IA_DAYS),
                        ),
                    ],
                    expiration=Duration.days(props.expiration_days or self.EXPIRATION_DAYS),
                ),
                s3.LifecycleRule(
                    id="AbortIncompleteMultipartUploads",
                    enabled=True,
                    abort_incomplete_multipart_upload_after=Duration.days(1),
                ),
            ],
        )
        self._attach_tenant_isolation_policy()
        self._create_ssm_parameters()

    def _attach_tenant_isolation_policy(self) -> None:
        """Confine ``TenantId``-tagged principals to ``runs/{their tenant}/``.

        Two statements because S3 rejects ``s3:prefix`` on object actions:
        an object-level deny through ``NotResource``, and a ``ListBucket``
        deny through ``s3:prefix``. Unlike the pipeline-data bucket there are
        no system prefixes to carve out.
        """
        bucket_arn = self._bucket.bucket_arn
        tenant_path = f"{self.RUNS_PREFIX}${{aws:PrincipalTag/TenantId}}/*"
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantObjectAccess",
                effect=iam.Effect.DENY,
                actions=[
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:GetObjectTagging",
                    "s3:PutObjectTagging",
                    "s3:AbortMultipartUpload",
                    "s3:RestoreObject",
                ],
                not_resources=[f"{bucket_arn}/{tenant_path}"],
                principals=[iam.AnyPrincipal()],
                conditions={"Null": {"aws:PrincipalTag/TenantId": "false"}},
            )
        )
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyCrossTenantListBucket",
                effect=iam.Effect.DENY,
                actions=["s3:ListBucket"],
                resources=[bucket_arn],
                principals=[iam.AnyPrincipal()],
                conditions={
                    "Null": {"aws:PrincipalTag/TenantId": "false"},
                    "StringNotLike": {"s3:prefix": [tenant_path]},
                },
            )
        )

    def _create_ssm_parameters(self) -> None:
        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.agents_run_store_bucket_name(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_name,
            description="Media Lake agent run store bucket name",
        )
        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.agents_run_store_bucket_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._bucket.bucket_arn,
            description="Media Lake agent run store bucket ARN",
        )

    @property
    def bucket(self) -> s3.IBucket:
        return self._bucket
