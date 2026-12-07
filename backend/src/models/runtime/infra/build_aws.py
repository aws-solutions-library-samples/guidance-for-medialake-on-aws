"""AWS reads and hand-offs of the model-build workflow.

Thin adapters the resolver and finalizer use; every client is created lazily so importing
this module opens nothing, and each one is injectable for the moto tests:

* :class:`ArtifactObjects` — ``HeadObject``/``GetObjectAttributes``/``GetObject`` on the
  ``modelctl-artifacts`` bucket, always by exact key and version;
* :class:`CodeBuildBuilds` — ``BatchGetBuilds`` for one build ID;
* :class:`EcrImages` — the digest an immutable tag resolves to (``DescribeImages``);
* :class:`LambdaRoleManagerClient` — the synchronous ``delete`` call to the role manager
  (the finalizer holds no IAM permission of its own);
* :class:`StepFunctionsBuildStarter` — ``StartExecution`` of ``modelctl-build`` for
  ``modelctl-api`` (install and upgrade hand-off, replacing the direct worker invoke).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from botocore.exceptions import ClientError

__all__ = [
    "BUILD_STATE_MACHINE_ENV",
    "ArtifactObjects",
    "BuildStartError",
    "CodeBuildBuilds",
    "EcrImages",
    "LambdaRoleManagerClient",
    "RoleManagerError",
    "StepFunctionsBuildStarter",
]

BUILD_STATE_MACHINE_ENV = "MODELCTL_BUILD_STATE_MACHINE_ARN"


def _client(service: str, client: Any) -> Any:
    if client is not None:
        return client
    import boto3  # noqa: PLC0415 — lazily, so importing this module opens no client

    return boto3.client(service)


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


class ArtifactObjects:
    """Exact-version reads on the artifacts bucket (the verifier's actions)."""

    def __init__(self, bucket: str, client: Any = None) -> None:
        self.bucket = bucket
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("s3", self._client)
        return self._client

    def attributes(self, key: str, version_id: str) -> dict[str, Any] | None:
        """``GetObjectAttributes`` for one version (``None`` when it does not exist)."""
        try:
            return self.client.get_object_attributes(
                Bucket=self.bucket,
                Key=key,
                VersionId=version_id,
                ObjectAttributes=["Checksum", "ObjectSize", "ObjectParts"],
            )
        except ClientError as exc:
            if _code(exc) in ("NoSuchKey", "NoSuchVersion", "404", "NotFound"):
                return None
            raise

    def head(self, key: str, version_id: str, *, part_number: int | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "VersionId": version_id,
            "ChecksumMode": "ENABLED",
        }
        if part_number is not None:
            kwargs["PartNumber"] = part_number
        return self.client.head_object(**kwargs)

    def get_bytes(self, key: str, version_id: str | None = None) -> bytes | None:
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if version_id:
            kwargs["VersionId"] = version_id
        try:
            return self.client.get_object(**kwargs)["Body"].read()
        except ClientError as exc:
            if _code(exc) in ("NoSuchKey", "NoSuchVersion", "404"):
                return None
            raise

    def put_json(self, key: str, value: Any) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=json.dumps(value, sort_keys=True, indent=2).encode("utf-8"),
            ContentType="application/json",
        )

    def get_json(self, key: str) -> dict[str, Any] | None:
        body = self.get_bytes(key)
        if body is None:
            return None
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError(f"s3://{self.bucket}/{key} is not a JSON object")
        return value


class CodeBuildBuilds:
    def __init__(self, client: Any = None) -> None:
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("codebuild", self._client)
        return self._client

    def get(self, build_id: str) -> dict[str, Any] | None:
        builds = self.client.batch_get_builds(ids=[build_id]).get("builds") or []
        return builds[0] if builds else None


class EcrImages:
    def __init__(self, repository: str, client: Any = None) -> None:
        self.repository = repository
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("ecr", self._client)
        return self._client

    def digest_for_tag(self, tag: str) -> str | None:
        try:
            details = (
                self.client.describe_images(
                    repositoryName=self.repository, imageIds=[{"imageTag": tag}]
                ).get("imageDetails")
                or []
            )
        except ClientError as exc:
            if _code(exc) == "ImageNotFoundException":
                return None
            raise
        return details[0].get("imageDigest") if details else None


class RoleManagerError(RuntimeError):
    """The role manager refused or failed the ``delete``."""


class LambdaRoleManagerClient:
    """Synchronous ``{"action": "delete", "roleName"}`` to the role-manager Lambda."""

    def __init__(self, function_name: str, client: Any = None) -> None:
        self._function_name = function_name
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("lambda", self._client)
        return self._client

    def delete(self, role_name: str) -> None:
        out = self.client.invoke(
            FunctionName=self._function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps({"action": "delete", "roleName": role_name}).encode("utf-8"),
        )
        if out.get("FunctionError"):
            raise RoleManagerError(f"role manager failed: {out['Payload'].read()[:500]!r}")


class BuildStartError(RuntimeError):
    """Step Functions did not accept the build execution."""


class StepFunctionsBuildStarter:
    """``StartExecution`` named by the run ID, so a replayed request starts nothing new."""

    def __init__(self, state_machine_arn: str, client: Any = None) -> None:
        self._arn = state_machine_arn
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("stepfunctions", self._client)
        return self._client

    def start(self, request: Mapping[str, Any]) -> None:
        if not self._arn:
            raise BuildStartError(f"{BUILD_STATE_MACHINE_ENV} is not set")
        try:
            self.client.start_execution(
                stateMachineArn=self._arn,
                name=str(request["runId"]),
                input=json.dumps(dict(request), separators=(",", ":"), sort_keys=True),
            )
        except ClientError as exc:
            # The same name means this run was already started (an exact replay).
            if _code(exc) == "ExecutionAlreadyExists":
                return
            raise


class HubTokenWriter:
    """``PutSecretValue`` on the deployment Hub import token secret.

    Write-only by construction: this class has no read method, and the API role is granted
    ``secretsmanager:PutSecretValue`` on the exact ARN and nothing that returns a value.
    """

    def __init__(self, secret_arn: str, client: Any = None) -> None:
        self.secret_arn = secret_arn
        self._client = client

    @property
    def client(self) -> Any:
        self._client = _client("secretsmanager", self._client)
        return self._client

    def write(self, value: str) -> None:
        self.client.put_secret_value(SecretId=self.secret_arn, SecretString=value)
