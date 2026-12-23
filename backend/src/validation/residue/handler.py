"""Residue sweep Lambda for the pre-deployment validation stack.

Two callers, one handler:

- ``deploy_start``: the Step Functions ``ResidueCheck`` task, run on the validation
  stack's CloudFormation Create. Removes what an earlier attempt left behind and raises
  :class:`ResidueBlocked` (message naming each resource and its remedy) when something
  cannot be removed without risking data.
- ``teardown_end``: the provider handler, run on the validation stack's CloudFormation
  Delete, after every other stack is gone. Best effort: it reports and never raises.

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

DEPLOY_START = "deploy_start"
TEARDOWN_END = "teardown_end"
PHASES = (DEPLOY_START, TEARDOWN_END)

# Seconds the sweep may spend. Below the Lambda timeout so it reports instead of being killed.
BUDGET_SECONDS = 480

_CLIENT_CONFIG = Config(retries={"max_attempts": 5, "mode": "standard"})


class ResidueBlocked(Exception):
    """Leftovers of a previous deployment that must be dealt with before deploying."""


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
        # This stack is CREATE_IN_PROGRESS / DELETE_IN_PROGRESS while the sweep runs and
        # would otherwise count as a live deployment of the environment.
        exclude_stacks=[os.environ["OWN_STACK_NAME"]],
        bucket_names=buckets,
        table_bucket_name=os.environ.get("TABLE_BUCKET_NAME") or None,
        vector_bucket_name=os.environ.get("VECTOR_BUCKET_NAME") or None,
    )


def handler(event: dict, context: Any) -> dict:
    phase = event.get("phase")
    if phase not in PHASES:
        raise ValueError(f"Unknown phase {phase!r}; expected one of {PHASES}")

    scope = _scope(context)
    logger.info("Residue sweep %s for %s", phase, scope.deployment)
    result = sweep(scope, _client, phase, budget_seconds=BUDGET_SECONDS)

    if phase == DEPLOY_START and (result["blocked"] or result["pending"]):
        # Not logged with the event: the message is the one CloudFormation shows.
        raise ResidueBlocked(format_blocked(result, scope))

    summary = {
        "status": "success",
        "phase": phase,
        "removed_count": len(result["removed"]),
        "pending_count": len(result["pending"]),
        "blocked_count": len(result["blocked"]),
        "skipped_count": len(result["skipped"]),
    }
    logger.info("Residue sweep result: %s", summary)
    # The counts do not say which class could not run, or what was left on purpose.
    if result["skipped"]:
        logger.info("Residue sweep skipped: %s", result["skipped"])
    if result["info"]:
        logger.info("Residue sweep notes: %s", result["info"][:25])
    if phase == TEARDOWN_END:
        # Report-only detail for the CloudFormation Data and the log.
        summary["removed"] = result["removed"][:50]
        summary["left"] = [b["resource"] for b in result["blocked"]][:20] + result["pending"][:20]
    return summary
