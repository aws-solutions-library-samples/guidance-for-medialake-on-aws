"""Residue sweep for the deprovision stack's CloudFormation Delete (``teardown_start``).

This is the ``isComplete`` handler of the deprovision custom resource's async provider.
The provider framework calls it every poll interval until it returns ``IsComplete``
true or its total timeout passes, so emptying a very large bucket can span many
15-minute Lambda runs. Each call is a stateless sweep: it removes what is left and
reports what is still pending, so a poll (or a retried delete) resumes where the
last one stopped.

Only Delete does anything. At this point every other stack is still live, so the
sweep removes just what CloudFormation cannot delete itself: S3 Tables tables and
namespaces, S3 Vectors indexes, and the objects of buckets whose stack template
deletes them (``DeletionPolicy`` Delete or absent). The buckets themselves stay
with CloudFormation, and Retain buckets are never emptied.

The sweep code lives in the ``deployment_residue`` Lambda layer.
"""

import logging
import os
from typing import Any

import boto3
from botocore.config import Config

from deployment_residue import Scope, format_blocked, sweep

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TEARDOWN_START = "teardown_start"

_CLIENT_CONFIG = Config(retries={"max_attempts": 5, "mode": "standard"})


class ResidueBlocked(Exception):
    """Something that cannot be removed without risking data; the Delete fails with this."""


def _client(service: str, region: str) -> Any:
    return boto3.client(service, region_name=region, config=_CLIENT_CONFIG)


def _scope(context: Any) -> Scope:
    account = context.invoked_function_arn.split(":")[4]
    prefix = os.environ["RESOURCE_PREFIX"]
    environment = os.environ["ENVIRONMENT"]
    home_region = os.environ["HOME_REGION"]
    # PLATFORM_BUCKET_NAMES holds the bucket name segments. The account and region
    # are not known at synth time (they may be tokens), so the names are built here.
    segments = [s for s in os.environ.get("PLATFORM_BUCKET_NAMES", "").split(",") if s]
    buckets = [f"{prefix}-{environment}-{s}-{account[:7]}-{home_region}" for s in segments]
    return Scope(
        prefix,
        environment,
        home_region=home_region,
        account=account,
        # This stack is DELETE_IN_PROGRESS while the sweep runs and must not count as a
        # live deployment of the environment.
        exclude_stacks=[os.environ["OWN_STACK_NAME"]],
        bucket_names=buckets,
        table_bucket_name=os.environ.get("TABLE_BUCKET_NAME") or None,
        vector_bucket_name=os.environ.get("VECTOR_BUCKET_NAME") or None,
    )


def handler(event: dict, context: Any) -> dict:
    """``isComplete`` entry point of ``cr.Provider``: return ``{"IsComplete": bool}``."""
    request_type = event.get("RequestType")
    if request_type != "Delete":
        logger.info("%s request: the residue sweep runs only on Delete", request_type)
        return {"IsComplete": True}

    scope = _scope(context)
    budget = int(os.environ.get("RESIDUE_BUDGET_SECONDS", "720"))
    logger.info("Residue sweep %s for %s", TEARDOWN_START, scope.deployment)
    result = sweep(scope, _client, TEARDOWN_START, budget_seconds=budget)

    logger.info(
        "Residue sweep result: removed=%d pending=%d blocked=%d skipped=%d",
        len(result["removed"]),
        len(result["pending"]),
        len(result["blocked"]),
        len(result["skipped"]),
    )
    if result["blocked"]:
        # The message is the one CloudFormation shows for the failed Delete.
        raise ResidueBlocked(format_blocked(result, scope))
    if result["pending"]:
        logger.info("Still pending, polling again: %s", result["pending"][:20])
        return {"IsComplete": False}
    return {"IsComplete": True}
