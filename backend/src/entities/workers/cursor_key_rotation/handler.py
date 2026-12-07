"""Secrets Manager rotation for the entity cursor key.

The key is an opaque HMAC secret with no downstream system to update, so the four
rotation steps reduce to: stage a new random value as ``AWSPENDING``, then promote it
to ``AWSCURRENT``. Secrets Manager moves the old value to ``AWSPREVIOUS``, which
``infra.cursors`` still accepts, so cursors issued before a rotation keep working
until the next one.
"""

from __future__ import annotations

from typing import Any

import boto3
from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

logger = Logger()

KEY_LENGTH = 64


def _client() -> Any:
    return boto3.client("secretsmanager")


def _create(client: Any, arn: str, token: str) -> None:
    try:
        client.get_secret_value(SecretId=arn, VersionId=token, VersionStage="AWSPENDING")
        return  # a retried createSecret: the pending value already exists
    except (
        client.exceptions.ResourceNotFoundException,
        client.exceptions.InvalidRequestException,
    ):
        pass  # no pending value staged for this token yet
    value = client.get_random_password(PasswordLength=KEY_LENGTH, ExcludePunctuation=True)[
        "RandomPassword"
    ]
    client.put_secret_value(
        SecretId=arn, ClientRequestToken=token, SecretString=value, VersionStages=["AWSPENDING"]
    )


def _finish(client: Any, arn: str, token: str) -> None:
    versions = client.describe_secret(SecretId=arn)["VersionIdsToStages"]
    current = next((v for v, stages in versions.items() if "AWSCURRENT" in stages), None)
    if current != token:
        client.update_secret_version_stage(
            SecretId=arn,
            VersionStage="AWSCURRENT",
            MoveToVersionId=token,
            RemoveFromVersionId=current,
        )
    # Moving AWSCURRENT leaves AWSPENDING on the promoted version. Take it off, also on a
    # retried finishSecret, so the next rotation does not start from a version that is
    # both current and pending.
    if "AWSPENDING" in versions.get(token, []):
        client.update_secret_version_stage(
            SecretId=arn, VersionStage="AWSPENDING", RemoveFromVersionId=token
        )


@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    arn, token, step = event["SecretId"], event["ClientRequestToken"], event["Step"]
    client = _client()
    stages = client.describe_secret(SecretId=arn).get("VersionIdsToStages", {})
    if token not in stages:
        raise ValueError("rotation token is not a version of this secret")
    if "AWSCURRENT" in stages[token] and step != "finishSecret":
        logger.info("version is already current; nothing to do", extra={"step": step})
        return
    if step == "createSecret":
        _create(client, arn, token)
    elif step in ("setSecret", "testSecret"):
        return  # no downstream system holds this key
    elif step == "finishSecret":
        _finish(client, arn, token)
    else:
        raise ValueError(f"unknown rotation step {step!r}")
    logger.info("cursor key rotation step done", extra={"step": step})
