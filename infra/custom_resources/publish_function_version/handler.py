"""CloudFormation Custom Resource: publish a Lambda version for a warm function's alias.

``Custom::LambdaPublishedVersion`` replaces ``fn.current_version`` on the
provisioned-concurrency path of ``BaseLambdaConstruct``. CDK named that
``AWS::Lambda::Version`` with a hash that moved whenever an unrelated construct
anywhere in the app changed (CDK's process-global ``Runtime.ALL`` list feeds the
hash of every layer imported by ARN). CloudFormation then created a Version for an
unchanged function and Lambda refused: "A version for this Lambda function exists".

This handler lets Lambda decide instead. ``PublishVersion`` publishes only when
``$LATEST``'s code or configuration differs from the last published version and
otherwise returns that version
(https://docs.aws.amazon.com/lambda/latest/api/API_PublishVersion.html). Calling it
on an unchanged function is therefore harmless: the alias keeps its version.

Create/Update wait for any in-flight function update to finish (publishing during
one fails with ``ResourceConflictException``), then publish and return
``Data.Version``. Delete makes no AWS call: versions go with the function, and a
version an alias still serves must never be deleted.

The Provider framework answers CloudFormation, so failures raise.

Properties:
    FunctionName (required): the function to publish.
    ConfigurationDigest, DeployTimeInputs: not read here. They exist so that
        CloudFormation sends an Update whenever the function's configuration may
        have changed.
"""

import logging
import time

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

lambda_client = boto3.client("lambda")

# Mirrors constants.LambdaPublishedVersion; this handler is packaged alone and
# cannot import the infra constants.
UPDATE_WAIT_SECONDS = 240
POLL_SECONDS = 3


def _code(err: ClientError) -> str:
    return err.response.get("Error", {}).get("Code", "")


def _wait_until_updatable(name: str, deadline: float) -> None:
    """Block while the function is Pending or an update is InProgress."""
    while True:
        config = lambda_client.get_function_configuration(FunctionName=name)
        state = config.get("State")
        status = config.get("LastUpdateStatus")
        if status == "Failed":
            raise RuntimeError(
                f"Cannot publish a version of {name}: its last update failed "
                f"({config.get('LastUpdateStatusReason', 'no reason given')})"
            )
        if state != "Pending" and status != "InProgress":
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Cannot publish a version of {name}: still State={state} "
                f"LastUpdateStatus={status} after {UPDATE_WAIT_SECONDS}s "
                f"({config.get('LastUpdateStatusReason', 'no reason given')})"
            )
        time.sleep(POLL_SECONDS)


def publish(name: str) -> str:
    """Publish ``name`` (or get its unchanged latest version) and return the number."""
    deadline = time.monotonic() + UPDATE_WAIT_SECONDS
    while True:
        _wait_until_updatable(name, deadline)
        try:
            return lambda_client.publish_version(FunctionName=name)["Version"]
        except ClientError as err:
            # An update that started after our read: wait for it and try again.
            if _code(err) != "ResourceConflictException" or time.monotonic() >= deadline:
                raise
            logger.info("Function %s is being updated; retrying publish", name)
            time.sleep(POLL_SECONDS)


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")

    if request_type == "Delete":
        logger.info("Delete: published versions are kept; no change")
        return {"PhysicalResourceId": event["PhysicalResourceId"]}

    props = event.get("ResourceProperties", {}) or {}
    name = props.get("FunctionName")
    if not name:
        raise ValueError("Missing required property: FunctionName")

    version = publish(name)
    old = event.get("OldResourceProperties") or {}
    logger.info(
        "%s: %s is at version %s (digest %s)",
        request_type,
        name,
        version,
        "changed" if old.get("ConfigurationDigest") != props.get("ConfigurationDigest") else "same",
    )
    return {"PhysicalResourceId": name, "Data": {"Version": version}}
