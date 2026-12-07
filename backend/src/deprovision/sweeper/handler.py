"""Runtime Resource Sweeper Lambda for the Deprovision Stack.

Invoked by a CloudFormation Custom Resource on stack ``Delete`` (and optionally
on-demand). It reads runtime-resource records from every service DynamoDB table
and deletes the underlying AWS resources in dependency-safe order, so that
``cdk destroy`` does not leave orphaned, non-CloudFormation-managed resources
behind (e.g. per-pipeline IAM roles still attached to a permissions-boundary
policy that then blocks stack deletion).

Resources are recorded by services via
``shared_utilities.runtime_registry.RuntimeResourceRegistry`` and removed here
by ``shared_utilities.resource_sweeper``.

Environment:
    SERVICE_TABLE_NAMES: Comma-separated list of service DynamoDB table names
        to sweep.
    PROTECTED_PHYSICAL_IDS: Optional comma-separated physical ids the sweeper
        must never delete (e.g. its own Lambda/role).
    AWS_REGION: Provided by the Lambda runtime.

"""

from __future__ import annotations

import logging
import os

from shared_utilities.resource_sweeper import sweep_tables, verify_tables

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def _table_names() -> list[str]:
    """Parse the comma-separated service table names from the environment."""
    raw = os.environ.get("SERVICE_TABLE_NAMES", "")
    return [t.strip() for t in raw.split(",") if t.strip()]


def _protected_ids() -> set[str]:
    """Parse the comma-separated protected physical ids from the environment."""
    raw = os.environ.get("PROTECTED_PHYSICAL_IDS", "")
    return {t.strip() for t in raw.split(",") if t.strip()}


def run_sweep(*, clear_registry: bool = True) -> dict:
    """Enumerate service tables and delete all recorded runtime resources.

    Args:
        clear_registry: Remove the registry row for each resource that was
            deleted. True for a real teardown. A verification run that wants the
            rows left behind as evidence passes False — the sweep otherwise
            erases exactly what a post-hoc check would diff against.

    Returns:
        The sweep result dictionary (status, counts, deleted/already_absent/
        failed lists). ``already_absent`` is reported separately from
        ``deleted`` on purpose: a resource that was not there to delete is not a
        successful deletion, and for one that was just provisioned it means the
        registry record's identifier is wrong.
    """
    table_names = _table_names()
    protected = _protected_ids()
    region = os.environ.get("AWS_REGION", "us-east-1")

    logger.info(
        "Starting runtime resource sweep",
        extra={"tables": table_names, "protected": sorted(protected)},
    )

    if not table_names:
        logger.warning("No SERVICE_TABLE_NAMES configured; nothing to sweep")
        return {
            "status": "success",
            "deleted_count": 0,
            "already_absent_count": 0,
            "failed_count": 0,
            "deleted": [],
            "already_absent": [],
            "failed": [],
            "scanned_tables": [],
            "missing_tables": [],
        }

    result = sweep_tables(
        table_names, region=region, protected=protected, clear_registry=clear_registry
    )
    logger.info("Sweep finished", extra=result.to_dict())
    return result.to_dict()


def run_verify() -> dict:
    """Report on every recorded runtime resource WITHOUT deleting anything.

    Read-only and repeatable, so it is safe against a live environment. This is
    the check that makes deployed teardown verifiable at all: a delete that
    returns "not found" is indistinguishable from a successful one after the
    fact, so a record with a wrong identifier reads as a clean teardown. Probing
    first turns that into an ``absent`` verdict on a resource the caller knows it
    created, and a ``denied`` verdict predicts an AccessDenied delete without
    causing one.
    """
    table_names = _table_names()
    region = os.environ.get("AWS_REGION", "us-east-1")

    logger.info("Starting runtime resource verification", extra={"tables": table_names})

    if not table_names:
        logger.warning("No SERVICE_TABLE_NAMES configured; nothing to verify")
        return {
            "status": "ok",
            "counts": {"exists": 0, "absent": 0, "denied": 0, "unknown": 0},
            "scanned_tables": [],
            "missing_tables": [],
            "exists": [],
            "absent": [],
            "denied": [],
            "unknown": [],
        }

    return verify_tables(table_names, region=region)


def handler(event: dict, context) -> dict:  # noqa: ARG001
    """Lambda entry point.

    Invocation shapes:

    - ``{"action": "verify"}`` → READ-ONLY report, deletes nothing. Safe against
      a live environment.
    - ``{"action": "sweep", "clear_registry": false}`` → sweep but leave the
      registry rows as evidence for a post-sweep check.
    - Anything else (including the CloudFormation Custom Resource provider's
      ``{"action": "sweep", "trigger": "cfn_delete"}``) → full destructive sweep
      with registry clearing. Unrecognised events keep the historical behaviour
      deliberately: the Delete-time provider must never be turned into a no-op
      by a payload change.
    """
    event = event or {}
    action = str(event.get("action", "")).lower()
    logger.info(
        "Sweeper invoked",
        extra={"action": action or "(default: sweep)", "event_keys": sorted(event.keys())},
    )

    if action == "verify":
        return run_verify()

    # Only an explicit `false` opts out; a missing key means clear, so the
    # teardown path cannot accidentally start leaving rows behind.
    clear_registry = event.get("clear_registry", True) is not False
    return run_sweep(clear_registry=clear_registry)
