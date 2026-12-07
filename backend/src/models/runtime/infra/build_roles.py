"""The ephemeral CodeBuild service role for one staging run.

The only code that creates IAM roles for the model runtime. Each staging run gets
``{prefix}-{env}-modelctl-build-<runHash>``:

* **boundary** ``modelctl-runtime-boundary`` (the Lambda's own ``CreateRole`` permission
  requires exactly it, and it cannot change or remove a boundary);
* **trust** ``codebuild.amazonaws.com`` only, conditioned on ``aws:SourceAccount`` and
  ``aws:SourceArn`` = the exact staging project ARN, so no other project (and no other
  account's CodeBuild) can assume it;
* **identity policy** naming only this run's source asset object, the staging project's
  log streams, ``models-staging/<runId>/*``, the one Version's bundle subtree
  ``models/<iid>/<version>/bundles/sha256/*`` (the digest is unknown until the build
  hashes every file, so the subtree of that Version is the narrowest fixed scope), the
  lease release under it, and the artifact key through S3 for those two prefixes only.
  The Hub import secret is never granted to this role.

The role is registered as ``iam_role`` under ``PLATFORM`` **before** it is created
(AGENTS.md runtime resource registration: a role holding the CloudFormation-managed
boundary would otherwise block ``cdk destroy``), and the ``delete`` path removes the
policy, the role and the registry row. A role left by a crashed workflow is swept by the
deprovision sweeper from that row.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

from ..errors import ErrorCode, StateError
from ..state.bundle import build_role_name, bundles_subtree, staging_prefix

__all__ = [
    "BUILD_ROLE_POLICY_NAME",
    "REGISTRY_SERVICE",
    "BuildRoleManager",
    "BuildRoleSettings",
    "run_policy",
    "trust_policy",
]

logger = Logger(child=True)

#: The registry ``service`` of every deployment-wide model row (same as the driver's).
REGISTRY_SERVICE = "models"
BUILD_ROLE_POLICY_NAME = "run-scope"
TAG_DEPLOYMENT = "medialake:deployment"
TAG_RESOURCE_OWNER = "medialake:resource-owner"
RESOURCE_OWNER_VALUE = "runtime-models"


@dataclass(frozen=True)
class BuildRoleSettings:
    """Deployment facts the role manager receives from its environment (CDK)."""

    resource_prefix: str
    environment: str
    partition: str
    region: str
    account_id: str
    boundary_arn: str
    staging_project_arn: str
    staging_log_group_arn: str
    artifacts_bucket: str
    kms_key_arn: str
    source_bucket: str
    source_key: str
    #: The deployment Hub import token secret; empty when the deployment has none.
    hub_token_secret_arn: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> BuildRoleSettings:
        return cls(
            resource_prefix=env["RESOURCE_PREFIX"],
            environment=env["ENVIRONMENT"],
            partition=env.get("AWS_PARTITION", "aws"),
            region=env["AWS_REGION"],
            account_id=env["MODELCTL_ACCOUNT_ID"],
            boundary_arn=env["MODELCTL_BOUNDARY_ARN"],
            staging_project_arn=env["MODELCTL_STAGING_PROJECT_ARN"],
            staging_log_group_arn=env["MODELCTL_STAGING_LOG_GROUP_ARN"],
            artifacts_bucket=env["MODELCTL_ARTIFACTS_BUCKET"],
            kms_key_arn=env["MODELCTL_KMS_KEY_ARN"],
            source_bucket=env["MODELCTL_BUILD_SOURCE_BUCKET"],
            source_key=env["MODELCTL_BUILD_SOURCE_KEY"],
            hub_token_secret_arn=env.get("MODELCTL_HUB_TOKEN_SECRET_ARN", ""),
        )

    @property
    def role_name_pattern(self) -> re.Pattern[str]:
        return re.compile(
            rf"^{re.escape(self.resource_prefix)}-{re.escape(self.environment)}"
            r"-modelctl-build-[0-9a-f]{16}$"
        )

    def role_arn(self, role_name: str) -> str:
        return f"arn:{self.partition}:iam::{self.account_id}:role/{role_name}"

    def s3_arn(self, key: str = "") -> str:
        return f"arn:{self.partition}:s3:::{self.artifacts_bucket}" + (f"/{key}" if key else "")


def trust_policy(settings: BuildRoleSettings) -> dict[str, Any]:
    """``codebuild.amazonaws.com`` from this account's staging project only."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "codebuild.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {
                        "aws:SourceAccount": settings.account_id,
                        "aws:SourceArn": settings.staging_project_arn,
                    }
                },
            }
        ],
    }


def _source_and_log_statements(settings: BuildRoleSettings) -> list[dict[str, Any]]:
    """What every staging-project run needs: its source asset and its own log streams."""
    source_bucket = f"arn:{settings.partition}:s3:::{settings.source_bucket}"
    return [
        {
            "Sid": "SourceAsset",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:GetObjectVersion"],
            "Resource": [f"{source_bucket}/{settings.source_key}"],
        },
        {
            # CodeBuild's S3 source download also reads the bucket's ACL and location.
            "Sid": "SourceAssetBucket",
            "Effect": "Allow",
            "Action": ["s3:GetBucketAcl", "s3:GetBucketLocation"],
            "Resource": [source_bucket],
        },
        {
            "Sid": "StagingLogStreams",
            "Effect": "Allow",
            "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
            "Resource": [f"{settings.staging_log_group_arn}:log-stream:*"],
        },
    ]


def _token_statements(settings: BuildRoleSettings) -> list[dict[str, Any]]:
    """Read the Hub import token by exact ARN, and decrypt it through Secrets Manager only."""
    if not settings.hub_token_secret_arn:
        raise ValueError("this deployment has no Hub import token secret")
    return [
        {
            "Sid": "HubImportToken",
            "Effect": "Allow",
            "Action": ["secretsmanager:GetSecretValue"],
            "Resource": [settings.hub_token_secret_arn],
        },
        {
            "Sid": "HubImportTokenKey",
            "Effect": "Allow",
            "Action": ["kms:Decrypt"],
            "Resource": [settings.kms_key_arn],
            "Condition": {
                "StringEquals": {
                    "kms:ViaService": f"secretsmanager.{settings.region}.amazonaws.com",
                    "kms:EncryptionContext:SecretARN": settings.hub_token_secret_arn,
                }
            },
        },
    ]


def run_policy(
    settings: BuildRoleSettings,
    *,
    run_id: str,
    installation_id: str,
    version: str,
    with_token: bool = False,
) -> dict[str, Any]:
    """The run scope: source, logs, scratch prefix, one Version's bundles."""
    scratch = staging_prefix(run_id)
    bundles = bundles_subtree(installation_id, version)
    statements: list[dict[str, Any]] = [
        *_source_and_log_statements(settings),
        {
            "Sid": "RunScratch",
            "Effect": "Allow",
            "Action": [
                "s3:PutObject",
                "s3:GetObject",
                "s3:AbortMultipartUpload",
                "s3:ListMultipartUploadParts",
            ],
            "Resource": [settings.s3_arn(f"{scratch}*")],
        },
        {
            "Sid": "BundleWriteAndVerify",
            "Effect": "Allow",
            "Action": [
                "s3:PutObject",
                "s3:GetObject",
                "s3:GetObjectVersion",
                "s3:GetObjectAttributes",
                "s3:GetObjectVersionAttributes",
                "s3:AbortMultipartUpload",
                "s3:ListMultipartUploadParts",
            ],
            "Resource": [settings.s3_arn(f"{bundles}*")],
        },
        {
            # Only the multipart lease is ever deleted (released); weights never are.
            "Sid": "BundleLeaseRelease",
            "Effect": "Allow",
            "Action": ["s3:DeleteObject"],
            "Resource": [settings.s3_arn(f"{bundles}_leases/*")],
        },
        {
            # GenerateDataKey and Decrypt (multipart and checksum reads need
            # both), through S3 only, for these two prefixes only (no Bucket Keys, so
            # the encryption context is the object ARN).
            "Sid": "ArtifactsKeyThroughS3",
            "Effect": "Allow",
            "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
            "Resource": [settings.kms_key_arn],
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{settings.region}.amazonaws.com"},
                "StringLike": {
                    "kms:EncryptionContext:aws:s3:arn": [
                        settings.s3_arn(f"{scratch}*"),
                        settings.s3_arn(f"{bundles}*"),
                    ]
                },
            },
        },
    ]
    if with_token:
        statements += _token_statements(settings)
    return {"Version": "2012-10-17", "Statement": statements}


def preflight_policy(
    settings: BuildRoleSettings, *, run_id: str, with_token: bool
) -> dict[str, Any]:
    """A ``modelctl-preflight`` run: source, logs, its own scratch prefix, and
    the Hub import token by exact ARN only when the run uses it. No bundle write at all, so a
    preflight cannot stage weights even if its build were subverted.
    """
    scratch = staging_prefix(run_id)
    statements: list[dict[str, Any]] = _source_and_log_statements(settings)
    statements += [
        {
            "Sid": "RunResult",
            "Effect": "Allow",
            "Action": ["s3:PutObject"],
            "Resource": [settings.s3_arn(f"{scratch}*")],
        },
        {
            "Sid": "ArtifactsKeyThroughS3",
            "Effect": "Allow",
            "Action": ["kms:GenerateDataKey"],
            "Resource": [settings.kms_key_arn],
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{settings.region}.amazonaws.com"},
                "StringLike": {
                    "kms:EncryptionContext:aws:s3:arn": [settings.s3_arn(f"{scratch}*")]
                },
            },
        },
    ]
    if with_token:
        statements += _token_statements(settings)
    return {"Version": "2012-10-17", "Statement": statements}


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def _document(value: Any) -> Any:
    """IAM returns policy documents decoded by boto3, or URL-encoded JSON strings."""
    if isinstance(value, str):
        from urllib.parse import unquote  # noqa: PLC0415

        return json.loads(unquote(value))
    return value


class BuildRoleManager:
    """Create, register and delete the per-run CodeBuild role."""

    def __init__(
        self,
        settings: BuildRoleSettings,
        *,
        iam: Any = None,
        registry: Any = None,
        registry_table: str | None = None,
    ) -> None:
        self._settings = settings
        self._iam = iam
        self._registry = registry
        self._registry_table = registry_table

    @property
    def iam(self) -> Any:
        if self._iam is None:
            import boto3  # noqa: PLC0415 — lazily, so importing this module opens no client

            self._iam = boto3.client("iam")
        return self._iam

    @property
    def registry(self) -> Any:
        if self._registry is None:
            self._registry = RuntimeResourceRegistry(
                table_name=self._registry_table, region=self._settings.region
            )
        return self._registry

    def role_name(self, run_id: str) -> str:
        s = self._settings
        return build_role_name(s.resource_prefix, s.environment, run_id)

    def create(
        self, *, run_id: str, installation_id: str, version: str, with_token: bool = False
    ) -> dict[str, str]:
        """Register, then create the role with the boundary, then put the run policy."""
        policy = run_policy(
            self._settings,
            run_id=run_id,
            installation_id=installation_id,
            version=version,
            with_token=with_token,
        )
        return self._create(
            run_id, policy, parent=installation_id, extra={"version": version, "token": with_token}
        )

    def create_preflight(
        self, *, run_id: str, preflight_id: str, with_token: bool
    ) -> dict[str, str]:
        """The role a ``VET_ONLY`` or ``TOKEN_CHECK`` build runs as."""
        policy = preflight_policy(self._settings, run_id=run_id, with_token=with_token)
        return self._create(
            run_id, policy, parent=preflight_id, extra={"purpose": "preflight", "token": with_token}
        )

    def _create(
        self, run_id: str, policy: dict[str, Any], *, parent: str, extra: dict[str, Any]
    ) -> dict[str, str]:
        s = self._settings
        name = self.role_name(run_id)
        arn = s.role_arn(name)
        # Registered BEFORE creation: a role that exists without a row is the one the
        # sweeper can never find.
        self.registry.register_platform(
            service=REGISTRY_SERVICE,
            resource_type=ResourceType.IAM_ROLE,
            physical_id=name,
            arn=arn,
            region=s.region,
            account_id=s.account_id,
            permissions_boundary_arn=s.boundary_arn,
            parent_entity_id=parent,
            extra={"run_id": run_id, **extra},
        )
        try:
            self.iam.create_role(
                RoleName=name,
                AssumeRolePolicyDocument=json.dumps(trust_policy(s)),
                PermissionsBoundary=s.boundary_arn,
                Description=f"Ephemeral model staging role for run {run_id}",
                Tags=[
                    {"Key": TAG_DEPLOYMENT, "Value": f"{s.resource_prefix}-{s.environment}"},
                    {"Key": TAG_RESOURCE_OWNER, "Value": RESOURCE_OWNER_VALUE},
                ],
            )
        except ClientError as exc:
            if _code(exc) != "EntityAlreadyExists":
                self._deregister(name)
                raise
            self._require_same_role(name)
        self.iam.put_role_policy(
            RoleName=name,
            PolicyName=BUILD_ROLE_POLICY_NAME,
            PolicyDocument=json.dumps(policy),
        )
        logger.info("build role ready", extra={"role_name": name, "run_id": run_id})
        return {"roleName": name, "roleArn": arn}

    def _require_same_role(self, name: str) -> None:
        """A retry of the same run may find its role; anything else is never adopted."""
        role = self.iam.get_role(RoleName=name)["Role"]
        boundary = (role.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn")
        trust = _document(role.get("AssumeRolePolicyDocument"))
        if boundary != self._settings.boundary_arn or trust != trust_policy(self._settings):
            raise StateError(
                ErrorCode.NAME_CONFLICT,
                f"role {name} exists with another boundary or trust; it is never adopted",
            )

    def delete(self, role_name: str) -> dict[str, Any]:
        """Remove the run policy, the role and the registry row (each idempotent)."""
        if not self._settings.role_name_pattern.match(role_name or ""):
            raise StateError(
                ErrorCode.NAME_INVALID, f"{role_name!r} is not this deployment's build role"
            )
        for call in (
            lambda: self.iam.delete_role_policy(
                RoleName=role_name, PolicyName=BUILD_ROLE_POLICY_NAME
            ),
            lambda: self.iam.delete_role(RoleName=role_name),
        ):
            try:
                call()
            except ClientError as exc:
                if _code(exc) != "NoSuchEntity":
                    raise
        self._deregister(role_name)
        logger.info("build role deleted", extra={"role_name": role_name})
        return {"roleName": role_name, "deleted": True}

    def _deregister(self, role_name: str) -> None:
        self.registry.deregister_platform(
            service=REGISTRY_SERVICE, resource_type=ResourceType.IAM_ROLE, physical_id=role_name
        )
