"""Run the residue classes for one phase.

``sweep`` removes, ``scan`` reports what ``sweep`` would remove with no mutating call.
Both return ``{removed|wouldRemove, pending, blocked, skipped, info}``.

Class-by-phase table (plan section 3):

=================  ===============  ===============  ============
class              teardown_start   teardown_end     deploy_start
=================  ===============  ===============  ============
1 dead stacks      yes (no          yes              yes, even live
                   DELETE_FAILED)
2 EdgeStack        -                yes              yes
3/4 WAF            -                yes              yes
5 WAF log groups   -                yes              yes
6 ACM              -                yes              yes
7 SSM edge         -                yes              yes
8 CloudFront       -                yes              yes
9 EventsV2 bus     -                one attempt      waits, then blocks
10 S3 Tables       tables+ns        all              empty only
11 S3 Vectors      indexes          all              no indexes only
12 KMS alias       -                alias + key      alias
13 S3 buckets      empty (policy    delete empty     delete empty,
                   Delete only)                      block non-empty
14 DynamoDB/IAM    -                report           block
15 tagged          -                report           block
=================  ===============  ===============  ============

Every class except the stacks is skipped while a deployment of this env is live in
the home region, except at ``teardown_start`` where the live stacks are the point.
``teardown_end`` never raises: whatever fails lands in ``skipped``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from botocore.exceptions import UnknownServiceError

from . import classes as k
from .classes import DEPLOY_START, TEARDOWN_END, TEARDOWN_START, Ctx, OutOfBudget
from .result import error_code, is_access_denied, is_unsupported_region
from .scope import Scope

logger = logging.getLogger(__name__)

PHASES = (TEARDOWN_START, TEARDOWN_END, DEPLOY_START)

_ALL = PHASES
_LATE = (TEARDOWN_END, DEPLOY_START)

# Dependency order: stacks first, data stores last.
CLASSES: list[tuple[str, Callable[[Ctx], None], tuple[str, ...]]] = [
    ("stack", k.cls_dead_stacks, _ALL),
    ("EdgeStack", k.cls_edge_stack, _LATE),
    ("CloudFront policy", k.cls_cloudfront_policies, _LATE),
    ("WAF ACL", k.cls_waf, _LATE),
    ("WAF log group", k.cls_waf_logs, _LATE),
    ("ACM certificate", k.cls_acm, _LATE),
    ("EventsV2 bus", k.cls_buses_v2, _LATE),
    ("S3 Tables bucket", k.cls_s3_tables, _ALL),
    ("S3 Vectors bucket", k.cls_s3_vectors, _ALL),
    ("KMS alias", k.cls_kms_aliases, _LATE),
    ("SSM parameter", k.cls_ssm_edge, _LATE),
    ("S3 bucket", k.cls_s3_buckets, _ALL),
    ("DynamoDB table", k.cls_dynamodb, _LATE),
    ("IAM role/policy", k.cls_iam, _LATE),
    ("tagged resource", k.cls_tagged, _LATE),
]

_CONFLICT_MARKERS = (
    "NotEmpty",
    "InUse",
    "Conflict",
    "Associated",
    "Invalid",
    "Dependen",
    "Lock",
    "Protect",
)


def _is_conflict(exc: Exception) -> bool:
    code = error_code(exc)
    return any(m in code for m in _CONFLICT_MARKERS)


def _run(
    scope: Scope, c: Callable, phase: str, budget_seconds: float, dry: bool, bus_wait_seconds: float
) -> Ctx:
    if phase not in PHASES:
        raise ValueError(f"Unknown phase {phase!r}; expected one of {PHASES}")
    ctx = Ctx(scope, c, phase, budget_seconds, dry, bus_wait_seconds)
    never_raise = phase == TEARDOWN_END
    for label, fn, phases in CLASSES:
        if phase not in phases:
            continue
        try:
            ctx.tick()
            if phase != TEARDOWN_START and label != "stack" and ctx.live:
                continue  # a live deployment must not be touched or blocked
            fn(ctx)
        except OutOfBudget:
            ctx.result.pending.append(f"{label} (time budget exhausted)")
            break
        except Exception as exc:
            if is_unsupported_region(exc):
                continue  # no endpoint here: nothing of this kind exists
            if isinstance(exc, UnknownServiceError) or is_access_denied(exc):
                ctx.result.skip(label)
                continue
            if never_raise:
                logger.warning(
                    "residue class %s failed: %s", label, error_code(exc) or type(exc).__name__
                )
                ctx.result.skip(f"{label} ({error_code(exc) or type(exc).__name__})")
                continue
            if not _is_conflict(exc):
                raise
            ctx.result.block(
                f"{label} sweep failed ({error_code(exc) or type(exc).__name__})",
                "retry; remove the leftovers of this class by hand if it persists",
            )
    return ctx


def sweep(
    scope: Scope,
    client_factory: Callable,
    phase: str,
    budget_seconds: float = 600,
    bus_wait_seconds: float = 120,
) -> dict[str, Any]:
    """Remove this deployment's leftovers. ``client_factory(service, region)`` returns a boto3 client."""
    return _run(
        scope, client_factory, phase, budget_seconds, False, bus_wait_seconds
    ).result.as_dict()


def scan(
    scope: Scope, client_factory: Callable, phase: str = DEPLOY_START, budget_seconds: float = 120
) -> dict[str, Any]:
    """What ``sweep`` would do, with no mutating call: ``wouldRemove`` replaces ``removed``."""
    return _run(scope, client_factory, phase, budget_seconds, True, 0).result.as_dict(dry_run=True)
