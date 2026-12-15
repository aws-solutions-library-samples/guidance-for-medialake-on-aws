"""The ``model-runtime`` step set: deploy, update or delete a location's foundation.

Runs in the satellite manager because it alone uses a satellite's provisioning role. The runtime
builds the template (``models/runtime/foundation/template.py``) and sends it here; this module never
builds or edits it. ``step`` selects what to do:

* ``lookup``: the region's ``com.amazonaws.<region>.s3`` prefix list id (the template's egress);
* ``stage_code``: copy the location code zips (agent, gateway, runtime layer), each named by its
  SHA-256, from home's ``artifacts`` bucket into the satellite's shared artifact bucket under
  ``layers/modelctl/location-code/``, the same path layers and connectors take (``sync_artifacts``);
* ``apply`` (the default): **advance** the stack once. No stack → ``CreateStack``; a finished
  stack whose deployed template (``GetTemplate``) differs → ``UpdateStack``; in progress →
  ``in_progress``; finished → ``complete`` with the stack outputs, or ``failed`` with the status
  reason. The comparison is on the template itself, never a stack tag: stack tags propagate to
  every resource, so a changing tag would retag the whole foundation on each update;
* ``delete``: delete the stack, ``in_progress`` until it is gone, then remove the location code
  from the shared artifact bucket (that prefix only; the bucket belongs to the satellite).

CloudFormation runs as ``{prefix}-{env}-modelctl-foundation-deployer`` (``RoleARN``), never as the
provisioning role. Non-PLATFORM satellites and the primary account and region are refused. Every
step is idempotent: replaying an applied template, a staged zip or a finished delete changes
nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "")
PRIMARY_ARTIFACT_BUCKET = os.environ.get("PRIMARY_ARTIFACT_BUCKET", "")
CODE_PREFIX = "layers/modelctl/location-code/"
PLATFORM_TENANT = "PLATFORM"

_IN_PROGRESS_SUFFIX = "_IN_PROGRESS"
_FAILED = {
    "CREATE_FAILED",
    "ROLLBACK_COMPLETE",
    "ROLLBACK_FAILED",
    "DELETE_FAILED",
    "UPDATE_FAILED",
    "IMPORT_ROLLBACK_COMPLETE",
    "IMPORT_ROLLBACK_FAILED",
}
_COMPLETE = {"CREATE_COMPLETE", "UPDATE_COMPLETE", "IMPORT_COMPLETE"}
_STEP_FIELDS = {
    "lookup": ("satellite_id", "account_id", "region"),
    "stage_code": ("satellite_id", "account_id", "region", "code_bucket", "keys"),
    "apply": (
        "satellite_id",
        "account_id",
        "region",
        "stack_name",
        "template_body",
        "deployer_role_arn",
    ),
    "delete": ("satellite_id", "account_id", "region", "stack_name", "code_bucket"),
}
_CODE_KEY = re.compile(r"^layers/modelctl/location-code/(agent|gateway|runtime)/[0-9a-f]{64}\.zip$")


class FoundationRefused(ValueError):
    """The request cannot be applied (wrong owner, primary account+region, bad input)."""


def _credentials(provisioning_role_arn: str | None, external_id: str | None, satellite_id: str):
    """The satellite's provisioning role, or ``None`` for a same-account satellite."""
    if not provisioning_role_arn:
        return None
    kwargs: dict[str, Any] = {
        "RoleArn": provisioning_role_arn,
        "RoleSessionName": f"ml-model-foundation-{satellite_id}"[:64],
        "DurationSeconds": 900,
    }
    if external_id:
        kwargs["ExternalId"] = external_id
    creds = boto3.client("sts").assume_role(**kwargs)["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


def _check(event: dict[str, Any]) -> None:
    step = event.get("step", "apply")
    if step not in _STEP_FIELDS:
        raise FoundationRefused(f"unknown step {step!r}")
    for field in _STEP_FIELDS[step]:
        if not event.get(field):
            raise FoundationRefused(f"{field} is required")
    if event.get("tenant_id") != PLATFORM_TENANT:
        raise FoundationRefused("model foundations are deployed only for PLATFORM satellites")
    if event["account_id"] == PRIMARY_ACCOUNT_ID and event["region"] == PRIMARY_REGION:
        raise FoundationRefused(
            "refusing to deploy a model foundation into the primary account and region"
        )
    if step == "apply" and not str(event["deployer_role_arn"]).startswith(
        f"arn:aws:iam::{event['account_id']}:role/"
    ):
        raise FoundationRefused("the deployer role must be in the location account")
    if step in ("stage_code", "delete"):
        # Not the foundation's own ``…-modelctl-artifacts-…`` bucket, which a bare
        # ``-artifacts-`` pattern would also match.
        expected = rf"(?!.*-modelctl-)[a-z0-9-]+-artifacts-{event['account_id']}-{event['region']}"
        if not re.fullmatch(expected, str(event["code_bucket"])):
            raise FoundationRefused("the code bucket is not this satellite's artifact bucket")
    if step == "stage_code":
        keys = event["keys"]
        if not isinstance(keys, list) or not all(_CODE_KEY.fullmatch(str(k)) for k in keys):
            raise FoundationRefused(
                "keys are layers/modelctl/location-code/{agent|gateway|runtime}/<sha256>.zip"
            )
        if not PRIMARY_ARTIFACT_BUCKET:
            raise FoundationRefused("PRIMARY_ARTIFACT_BUCKET is not set")


def _applied(cfn: Any, name: str) -> Any:
    """The template the stack runs now, as a value (``GetTemplate`` may return a string)."""
    body = cfn.get_template(StackName=name, TemplateStage="Original")["TemplateBody"]
    return json.loads(body) if isinstance(body, str) else body


def _same_tags(stack: dict[str, Any], tags: list[dict[str, str]]) -> bool:
    return sorted((t["Key"], t["Value"]) for t in stack.get("Tags", [])) == sorted(
        (t["Key"], t["Value"]) for t in tags
    )


def _outputs(stack: dict[str, Any]) -> dict[str, str]:
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def lookup(event: dict[str, Any], ec2: Any) -> dict[str, Any]:
    name = f"com.amazonaws.{event['region']}.s3"
    lists = ec2.describe_managed_prefix_lists(
        Filters=[{"Name": "prefix-list-name", "Values": [name]}]
    )["PrefixLists"]
    if len(lists) != 1:
        return {"status": "failed", "reason": f"expected one {name} prefix list, got {len(lists)}"}
    return {"status": "complete", "s3_prefix_list_id": lists[0]["PrefixListId"]}


def _present(s3: Any, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True


def stage_code(event: dict[str, Any], primary_s3: Any, s3: Any) -> dict[str, Any]:
    """Copy each zip from home's artifact bucket, after checking the hash it is named by.

    A key already in the satellite bucket is left alone: it is content-addressed, so it can only
    hold the same bytes.
    """
    staged, present = [], []
    for key in sorted(event["keys"]):
        if _present(s3, event["code_bucket"], key):
            present.append(key)
            continue
        body = primary_s3.get_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=key)["Body"].read()
        if hashlib.sha256(body).hexdigest() != key.rsplit("/", 1)[1].removesuffix(".zip"):
            raise FoundationRefused(f"{key} does not match its content")
        s3.put_object(Bucket=event["code_bucket"], Key=key, Body=body)
        staged.append(key)
    return {"status": "complete", "staged": staged, "present": present}


def _remove_code(s3: Any, bucket: str) -> None:
    """Delete the location code prefix from the satellite's artifact bucket, nothing else."""
    try:
        while True:
            keys = [
                {"Key": o["Key"]}
                for o in s3.list_objects_v2(Bucket=bucket, Prefix=CODE_PREFIX).get("Contents", [])
            ]
            if not keys:
                return
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys})
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchBucket":
            raise


def delete(event: dict[str, Any], cfn: Any, s3: Any) -> dict[str, Any]:
    """Delete the stack, then the location code; ``complete`` once both are gone.

    The code goes last: the stack's functions reference it until the stack is deleted.
    """
    name = event["stack_name"]
    try:
        stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as exc:
        if "does not exist" not in str(exc):
            raise
        stack = {"StackStatus": "DELETE_COMPLETE"}
    status = stack["StackStatus"]
    if status == "DELETE_COMPLETE":
        _remove_code(s3, event["code_bucket"])
        return {"status": "complete", "stack_status": status}
    if status.endswith(_IN_PROGRESS_SUFFIX):
        return {"status": "in_progress", "stack_status": status}
    # A DELETE_FAILED stack (VPC network interfaces still releasing) is simply retried.
    cfn.delete_stack(StackName=name)
    logger.info("model foundation delete started", extra={"stack": name, "from": status})
    return {"status": "in_progress", "stack_status": "DELETE_IN_PROGRESS"}


def advance(event: dict[str, Any], cfn: Any) -> dict[str, Any]:
    """Advance the foundation stack once; ``{status, stack_status, outputs?, reason?}``."""
    _check(event)
    name, body = event["stack_name"], event["template_body"]
    tags = [{"Key": k, "Value": v} for k, v in sorted((event.get("tags") or {}).items())]
    common = {
        "StackName": name,
        "TemplateBody": body,
        "RoleARN": event["deployer_role_arn"],
        "Capabilities": ["CAPABILITY_NAMED_IAM"],
        "Tags": tags,
    }
    try:
        stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as exc:
        if "does not exist" not in str(exc):
            raise
        cfn.create_stack(**common, OnFailure="DELETE", EnableTerminationProtection=False)
        logger.info("model foundation create started", extra={"stack": name})
        return {"status": "in_progress", "stack_status": "CREATE_IN_PROGRESS"}
    status = stack["StackStatus"]
    if status.endswith(_IN_PROGRESS_SUFFIX):
        return {"status": "in_progress", "stack_status": status}
    if status == "UPDATE_ROLLBACK_FAILED":
        # A rollback that could not finish blocks every later update until it is continued.
        cfn.continue_update_rollback(StackName=name, RoleARN=event["deployer_role_arn"])
        logger.info("model foundation rollback continued", extra={"stack": name})
        return {"status": "in_progress", "stack_status": "UPDATE_ROLLBACK_IN_PROGRESS"}
    if status in _COMPLETE or status == "UPDATE_ROLLBACK_COMPLETE":
        if (
            status in _COMPLETE
            and _applied(cfn, name) == json.loads(body)
            and _same_tags(stack, tags)
        ):
            return {"status": "complete", "stack_status": status, "outputs": _outputs(stack)}
        try:
            cfn.update_stack(**common)
        except ClientError as exc:
            if "No updates are to be performed" in str(exc):
                return {"status": "complete", "stack_status": status, "outputs": _outputs(stack)}
            raise
        logger.info("model foundation update started", extra={"stack": name})
        return {"status": "in_progress", "stack_status": "UPDATE_IN_PROGRESS"}
    if status in _FAILED:
        return {
            "status": "failed",
            "stack_status": status,
            "reason": str(stack.get("StackStatusReason") or status)[:1000],
        }
    return {
        "status": "failed",
        "stack_status": status,
        "reason": f"unexpected stack status {status}",
    }


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    """``{"action": "MODEL_RUNTIME", "step": ..., ...}`` from the home location worker."""
    step = event.get("step", "apply")
    try:
        _check(event)
        credentials = _credentials(
            event.get("provisioning_role_arn"), event.get("external_id"), event["satellite_id"]
        )
        region, creds = event["region"], credentials or {}
        if step == "lookup":
            result = lookup(event, boto3.client("ec2", region_name=region, **creds))
        elif step == "stage_code":
            result = stage_code(
                event,
                boto3.client("s3", region_name=PRIMARY_REGION),
                boto3.client("s3", region_name=region, **creds),
            )
        elif step == "delete":
            result = delete(
                event,
                boto3.client("cloudformation", region_name=region, **creds),
                boto3.client("s3", region_name=region, **creds),
            )
        else:
            result = advance(event, boto3.client("cloudformation", region_name=region, **creds))
    except FoundationRefused as exc:
        logger.warning("model foundation refused", extra={"step": step, "reason": str(exc)})
        return {"status": "refused", "reason": str(exc)}
    logger.info(
        "model foundation step",
        extra={
            "satellite_id": event["satellite_id"],
            "step": step,
            "status": result["status"],
            "stack_status": result.get("stack_status", ""),
        },
    )
    return result
