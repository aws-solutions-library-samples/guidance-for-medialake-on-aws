"""Service identity migration — move every runtime-pinned caller onto the identity proof.

The custom authorizer verifies a service caller's signed identity
(``X-ML-Identity-Proof``) and binds its role by tags. CloudFormation-deployed callers
get the new code and tags with the deploy itself; three kinds of caller do NOT,
because their code or role is created at runtime:

* per-pipeline node roles and the tenant trigger roles (tags written at CreateRole
  only), and the node/trigger Lambdas themselves (layer versions and trigger artifact
  pinned at pipeline deploy);
* per-connector Worker roles (tags written at CreateRole only) and the Worker code
  (the connector version it was provisioned or upgraded to).

Until the authorizer ENFORCES, a proof-less call still takes the pre-proof header
path (``backend/src/auth/custom_authorizer/enforcement.py``). This custom resource is
what ends that window. It runs once per environment, at the very end of the deploy
(its stack depends on every other stack):

1. tags every runtime pipeline / connector role of this deployment with the
   deployment pair the authorizer requires (``media_lake_resource_prefix`` /
   ``media_lake_env``);
2. redeploys every deployed pipeline (the pipelines fleet-redeploy worker);
3. upgrades every S3 connector on the 3.x line to the version that sends the proof
   (the connector provisioning worker, ``action=upgrade``);
4. waits for the redeploys to settle, then writes ``mode = enforcing`` — one-way.

Run as a Provider-framework resource with ``isComplete`` polling, so the wait does
not hold one Lambda for the whole fleet. Progress lives in the auth table
(``CONFIG#SERVICE_IDENTITY`` / ``MIGRATION``), since each poll is a fresh invoke.
A Delete never downgrades anything.

Environment: ``RESOURCE_PREFIX``, ``ENVIRONMENT``, ``AUTH_TABLE_NAME``,
``CONNECTORS_TABLE_NAME``, ``FLEET_REDEPLOY_FN_ARN``, ``CONNECTOR_PROVISIONING_FN_ARN``,
``S3_TARGET_VERSION``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ENFORCEMENT_KEY = {"PK": "CONFIG#SERVICE_IDENTITY", "SK": "ENFORCEMENT"}
PROGRESS_KEY = {"PK": "CONFIG#SERVICE_IDENTITY", "SK": "MIGRATION"}

PIPELINE_MANAGER = "PipelineProvisioner"
CONNECTOR_MANAGER = "medialake-connector-service"
DEPLOYMENT_PREFIX_TAG = "media_lake_resource_prefix"
DEPLOYMENT_ENV_TAG = "media_lake_env"

#: Pipeline statuses that mean "a deploy is still running".
_TRANSIENT = frozenset(
    {
        "initializing",
        "validating",
        "provisioning",
        "creating_resources",
        "processing_nodes",
        "building_asl",
        "creating_state_machine",
        "creating_event_rules",
        "finalizing",
    }
)

#: Connector upgrades per poll — each is a synchronous worker invoke (~10-30 s).
_UPGRADES_PER_POLL = 8

#: The provisioning worker's own timeout is 300 s. Its invokes are waited on for longer
#: than that and never retried (a retry after a client-side timeout would start a
#: second upgrade of the same connector while the first still runs).
_WORKER_WAIT_S = 330

#: A poll starts another upgrade only while one more could still finish in this Lambda.
_RESERVE_MS = (_WORKER_WAIT_S + 30) * 1000

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

_iam = None
_lambda = None
_ddb = None


def _clients() -> tuple[Any, Any, Any]:
    global _iam, _lambda, _ddb  # noqa: PLW0603
    if _iam is None:
        _iam = boto3.client("iam")
        _lambda = boto3.client(
            "lambda",
            config=Config(read_timeout=_WORKER_WAIT_S, retries={"total_max_attempts": 1}),
        )
        _ddb = boto3.resource("dynamodb")
    return _iam, _lambda, _ddb


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


# --------------------------------------------------------------------------- #
# Runtime role tags
# --------------------------------------------------------------------------- #


def tag_runtime_roles(iam: Any, prefix: str, environment: str) -> dict[str, int]:
    """Add the deployment pair to this deployment's runtime pipeline/connector roles."""
    stems = (f"{prefix}-{environment}-pipe-role-", f"{prefix}-{environment}-connector-")
    tagged = already = foreign = 0
    for page in iam.get_paginator("list_roles").paginate():
        for role in page.get("Roles", []):
            name = role["RoleName"]
            if not name.startswith(stems):
                continue
            tags = {
                t["Key"]: t["Value"]
                for tp in iam.get_paginator("list_role_tags").paginate(RoleName=name)
                for t in tp.get("Tags", [])
            }
            if tags.get("ManagedBy") not in (PIPELINE_MANAGER, CONNECTOR_MANAGER):
                foreign += 1
                continue
            if (
                tags.get(DEPLOYMENT_PREFIX_TAG) == prefix
                and tags.get(DEPLOYMENT_ENV_TAG) == environment
            ):
                already += 1
                continue
            iam.tag_role(
                RoleName=name,
                Tags=[
                    {"Key": DEPLOYMENT_PREFIX_TAG, "Value": prefix},
                    {"Key": DEPLOYMENT_ENV_TAG, "Value": environment},
                ],
            )
            tagged += 1
    return {"tagged": tagged, "alreadyTagged": already, "notManaged": foreign}


# --------------------------------------------------------------------------- #
# Connectors to upgrade
# --------------------------------------------------------------------------- #


def _version_tuple(version: str) -> tuple[int, int, int] | None:
    match = _SEMVER.match(version or "")
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def connectors_to_upgrade(table: Any, target: str) -> tuple[list[dict], list[dict]]:
    """``(upgrade, unreachable)``: S3 Workers below ``target`` on its major line.

    A Worker on an older MAJOR (1.x/2.x) cannot be moved within its line and is
    reported instead — an upgrade across a major is a breaking change the
    connector's owner decides on.
    """
    target_tuple = _version_tuple(target)
    if target_tuple is None:
        raise RuntimeError(f"S3_TARGET_VERSION {target!r} is not x.y.z")
    upgrade: list[dict] = []
    other_major: list[dict] = []
    kwargs: dict[str, Any] = {
        "FilterExpression": "begins_with(deployed_version, :s3) AND attribute_exists(lambda_function_name)",
        "ExpressionAttributeValues": {":s3": "s3#"},
        "ProjectionExpression": "tenant_id, connector_id, deployed_version, #s",
        "ExpressionAttributeNames": {"#s": "status"},
    }
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            if str(item.get("status", "")) == "deleted":
                continue
            version = str(item.get("deployed_version", "")).split("#", 1)[-1]
            current = _version_tuple(version)
            ref = {
                "tenantId": str(item.get("tenant_id", "")),
                "connectorId": str(item.get("connector_id", "")),
                "from": version,
            }
            if not (ref["tenantId"] and ref["connectorId"]) or current is None:
                continue
            if current[0] != target_tuple[0]:
                other_major.append(ref)
            elif current < target_tuple:
                upgrade.append(ref)
        if "LastEvaluatedKey" not in page:
            return upgrade, other_major
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


# --------------------------------------------------------------------------- #
# Provider entry points
# --------------------------------------------------------------------------- #


def _invoke(lambda_client: Any, arn: str, payload: dict) -> dict:
    response = lambda_client.invoke(
        FunctionName=arn, InvocationType="RequestResponse", Payload=json.dumps(payload).encode()
    )
    body = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        raise RuntimeError(f"{arn} failed: {json.dumps(body)[:800]}")
    return body


def _enforcing(auth_table: Any) -> bool:
    item = auth_table.get_item(Key=ENFORCEMENT_KEY).get("Item") or {}
    return item.get("mode") == "enforcing"


def on_event(event: dict, _context: Any) -> dict:
    request = event.get("RequestType")
    physical_id = event.get("PhysicalResourceId") or "service-identity-migration"
    if request == "Delete":
        return {"PhysicalResourceId": physical_id}

    iam, lambda_client, ddb = _clients()
    auth_table = ddb.Table(_env("AUTH_TABLE_NAME"))
    if _enforcing(auth_table):
        logger.info("Already enforcing; nothing to migrate")
        auth_table.put_item(
            Item={**PROGRESS_KEY, "state": "done", "pipelines": [], "connectors": []}
        )
        return {"PhysicalResourceId": physical_id}

    prefix, environment = _env("RESOURCE_PREFIX"), _env("ENVIRONMENT")
    roles = tag_runtime_roles(iam, prefix, environment)
    logger.info("Runtime role tags converged: %s", roles)

    fleet = _invoke(
        lambda_client,
        _env("FLEET_REDEPLOY_FN_ARN"),
        {"action": "start", "actor": "service-identity-migration"},
    )
    upgrade, other_major = connectors_to_upgrade(
        ddb.Table(_env("CONNECTORS_TABLE_NAME")), _env("S3_TARGET_VERSION")
    )
    logger.info(
        "Migration started: %d pipelines redeploying, %d skipped, %d connectors to upgrade, "
        "%d connectors on another major",
        len(fleet.get("started", [])),
        len(fleet.get("skipped", [])),
        len(upgrade),
        len(other_major),
    )
    auth_table.put_item(
        Item={
            **PROGRESS_KEY,
            "state": "running",
            "startedAt": int(time.time()),
            "roles": roles,
            "pipelines": fleet.get("started", []),
            "pipelinesSkipped": fleet.get("skipped", []),
            "connectors": upgrade,
            "connectorsDone": [],
            "connectorsFailed": [],
            "connectorsOtherMajor": other_major,
        }
    )
    return {"PhysicalResourceId": physical_id}


def _time_left_ms(context: Any) -> float:
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return float(remaining()) if callable(remaining) else float("inf")


def is_complete(event: dict, context: Any) -> dict:
    if event.get("RequestType") == "Delete":
        return {"IsComplete": True}
    _iam_client, lambda_client, ddb = _clients()
    auth_table = ddb.Table(_env("AUTH_TABLE_NAME"))
    progress = auth_table.get_item(Key=PROGRESS_KEY).get("Item") or {}
    if progress.get("state") == "done":
        return {"IsComplete": True, "Data": {"Mode": "enforcing"}}

    # Connectors: a bounded batch per poll.
    pending: list[dict] = list(progress.get("connectors") or [])
    done: list[dict] = list(progress.get("connectorsDone") or [])
    failed: list[dict] = list(progress.get("connectorsFailed") or [])
    attempted = 0
    for ref in pending[:_UPGRADES_PER_POLL]:
        if attempted and _time_left_ms(context) < _RESERVE_MS:
            break
        attempted += 1
        try:
            result = _invoke(
                lambda_client,
                _env("CONNECTOR_PROVISIONING_FN_ARN"),
                {
                    "action": "upgrade",
                    "tenantId": ref["tenantId"],
                    "connectorId": ref["connectorId"],
                    "targetVersion": _env("S3_TARGET_VERSION"),
                    "userId": "service-identity-migration",
                },
            )
            (failed if result.get("status") == "failed" else done).append({**ref, **result})
        except (BotoCoreError, ClientError, RuntimeError, ValueError) as exc:
            logger.error("Connector upgrade failed: %s %s", ref, exc)
            failed.append({**ref, "error": str(exc)[:400]})
    pending = pending[attempted:]

    # Pipelines: wait until no redeploy is still running.
    started = list(progress.get("pipelines") or [])
    settled = True
    statuses: list[dict] = []
    if started:
        statuses = _invoke(
            lambda_client, _env("FLEET_REDEPLOY_FN_ARN"), {"action": "status", "pipelines": started}
        ).get("pipelines", [])
        settled = not any(s.get("status") in _TRANSIENT for s in statuses)

    if pending or not settled:
        auth_table.update_item(
            Key=PROGRESS_KEY,
            UpdateExpression="SET connectors = :p, connectorsDone = :d, connectorsFailed = :f",
            ExpressionAttributeValues={":p": pending, ":d": done, ":f": failed},
        )
        return {"IsComplete": False}

    failed_pipelines = [s for s in statuses if s.get("status") not in ("deployed", "missing")]
    auth_table.put_item(Item={**ENFORCEMENT_KEY, "mode": "enforcing", "since": int(time.time())})
    auth_table.put_item(
        Item={
            **progress,
            **PROGRESS_KEY,
            "state": "done",
            "connectors": [],
            "connectorsDone": done,
            "connectorsFailed": failed,
            "pipelinesNotDeployed": failed_pipelines,
            "finishedAt": int(time.time()),
        }
    )
    logger.info(
        "Service identity ENFORCING. pipelines=%d (not deployed: %d) connectors upgraded=%d "
        "failed=%d other-major=%d",
        len(started),
        len(failed_pipelines),
        len(done),
        len(failed),
        len(progress.get("connectorsOtherMajor") or []),
    )
    return {
        "IsComplete": True,
        "Data": {
            "Mode": "enforcing",
            "PipelinesRedeployed": str(len(started)),
            "PipelinesNotDeployed": str(len(failed_pipelines)),
            "ConnectorsUpgraded": str(len(done)),
            "ConnectorsFailed": str(len(failed)),
        },
    }
