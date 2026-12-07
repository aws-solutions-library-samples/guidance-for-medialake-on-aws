"""Step Functions control plane. The ONLY module that talks to Step Functions.

Two rules make this module small on purpose:

1. **No read path may consult Step Functions**. There is no
   ``DescribeExecution`` and no ``GetExecutionHistory`` here, and there will not be:
   every observable fact about an import is read from the job item, so the API and
   the UI can never render two disagreeing answers. ``execution_arn`` is persisted
   purely so ``StopExecution`` has an argument.
2. **Starting is best-effort against an already-durable record.** The job exists
   before the execution does. A start that fails leaves an addressable job in
   ``pending`` that a retry can drive, rather than an execution nobody can find or a
   500 that loses the submission the user just made.

State input carries **references only**: job id, tenant, and the plan's
resource ids. Never the plan, the variables or a resource body — Step Functions caps
task and execution payloads at 256 KiB, which is tighter than the job item's own
budget, and execution history is not a place variable values should accumulate.

"""

from __future__ import annotations

import json
import os
from enum import StrEnum
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "IMPORT_STATE_MACHINE_ARN_VAR",
    "ROLLBACK_STATE_MACHINE_ARN_VAR",
    "RunMode",
    "execution_name",
    "start_import",
    "start_reactivate",
    "start_rollback",
    "stop_execution",
]

#: Step Functions execution names are capped at 80 characters and reject a handful of
#: characters. Job ids are 25-char lowercase hex-and-underscore, so `import-{id}-v{n}`
#: is comfortably inside the cap — asserted in the tests rather than assumed, because
#: exceeding it would be a silent start failure of exactly the kind this module's
#: swallowed exception hides.
_MAX_EXECUTION_NAME = 80


class RunMode(StrEnum):
    """Which phases of the import machine an execution runs.

    A **cross-boundary contract** with the state machine definition in
    ``infra/stacks/templates_service_stack.py``: the ``ReactivateOrProceed`` choice
    compares ``$.mode`` against these exact strings, and a mismatch is silent — the
    choice falls through to its default and a reactivation runs the creation phases.
    Asserted against the synthesized definition in the infra tests.
    """

    #: The whole machine: plan, create every level, activate, finalize.
    IMPORT = "import"
    #: Plan, then straight to activation, then finalize. Creates nothing.
    REACTIVATE = "reactivate"


def execution_name(job_id: str, *, attempt: int | None = None, prefix: str = "import") -> str:
    """The execution name for one attempt at one job.

    ``attempt`` absent (or ``0``) yields the bare ``{prefix}-{job_id}``, which is what
    makes a duplicated *submit* collide and be rejected. A retry passes the job's
    current version, which advances on every write, so each attempt gets its own name.
    """
    name = f"{prefix}-{job_id}" if not attempt else f"{prefix}-{job_id}-v{attempt}"
    return name[:_MAX_EXECUTION_NAME]


IMPORT_STATE_MACHINE_ARN_VAR = "IMPORT_STATE_MACHINE_ARN"

#: Rollback runs on its **own** machine. Two unrelated flows branched inside one
#: machine is worse than two machines: every state would carry a "which direction am I
#: going" flag, and the two retriers and failure vocabularies would sit on top of each
#: other.
ROLLBACK_STATE_MACHINE_ARN_VAR = "ROLLBACK_STATE_MACHINE_ARN"

_sfn: Any = None


def _client() -> Any:
    global _sfn
    if _sfn is None:
        _sfn = boto3.client("stepfunctions")
    return _sfn


def start_import(
    *,
    tenant_id: str,
    job_id: str,
    attempt: int | None = None,
    mode: str = RunMode.IMPORT.value,
    name_prefix: str = "import",
) -> str | None:
    """Start the import machine for one job; return its execution ARN or ``None``.

    Returns ``None`` — rather than raising — when the machine is not configured or
    the start fails. On the *submit* path the job is still ``pending`` at this point,
    so the honest outcome is a job that has not started yet, not a lost submission.
    The failure is logged at ``error`` so it is visible rather than silent.

    The execution name is derived from the job id, which is already unique and
    time-sortable, so a duplicated submit cannot start two executions over one
    record — Step Functions rejects a duplicate execution name outright.

    ``attempt`` is what makes a RETRY possible. A retry reuses the job id, so with a
    name derived from the id alone the second start hit ``ExecutionAlreadyExists``
    against the *first* execution, the bare ``except`` below swallowed it, and this
    returned ``None`` — after the retry route had already transitioned the job to
    ``in_progress`` and claimed the retry lock. The job then sat in ``in_progress``
    forever with no execution behind it and no way out, because a second retry loses
    the CAS against that very state. Found live: retry did nothing, visibly nothing,
    on every job.

    So retries pass the job's post-transition ``version``, which advances on every
    write, and the name becomes ``import-{job_id}-v{version}``. The duplicate-submit
    guard is untouched (the submit path passes no attempt and keeps the bare name),
    and a doubled retry at one version is already impossible — the action lock CAS
    rejects it before this is reached.
    """
    machine_arn = os.environ.get(IMPORT_STATE_MACHINE_ARN_VAR, "").strip()
    if not machine_arn:
        logger.error(
            "Import state machine is not configured; the job will not start",
            extra={"env": IMPORT_STATE_MACHINE_ARN_VAR, "job_id": job_id},
        )
        return None

    # Two references and nothing else. Everything the machine needs —
    # the plan, the levels, the resource ids, the variables — is on the job item and
    # is read by the plan task, so no fact travels twice and none of it enters
    # execution history.
    #
    # `mode` is the exception, and it is not a fact about the import: it is which
    # phases *this execution* runs. It cannot come from the job item, because the item
    # holds the job and a job can be driven more than one way over its lifetime.
    # Always present, never omitted — the machine's choice compares it, and an absent
    # key would make every reactivation fall through to the creation phases.
    payload = {"job_id": job_id, "tenant_id": tenant_id, "mode": str(mode)}

    try:
        response = _client().start_execution(
            stateMachineArn=machine_arn,
            name=execution_name(job_id, attempt=attempt, prefix=name_prefix),
            input=json.dumps(payload),
        )
    except Exception:  # noqa: BLE001 — a start failure must not lose the job
        logger.exception("Failed to start the import execution", extra={"job_id": job_id})
        return None

    execution_arn = response.get("executionArn")
    logger.info(
        "Import execution started",
        extra={"job_id": job_id, "execution_arn": execution_arn},
    )
    return execution_arn


def start_reactivate(*, tenant_id: str, job_id: str, attempt: int) -> str | None:
    """Start an **activation-only** run of the import machine over an existing job.

    The same machine rather than a third one, because reactivation is not a different
    flow — it is the *same* activation phase, over the same frozen plan, in the same
    dependency order (which is why it cannot be a flat loop over the inactive rows: one
    resource's activation can need another's, which is the whole reason
    ``ActivateEverythingCreated`` iterates levels). A second machine would be a second
    copy of that ordering, and the copy would be the one that drifts.

    The creation phases are skipped by ``mode``, not by relying on the create task's
    already-created short-circuit. That short-circuit is real, but it only covers rows
    that *landed*: a reactivation of a ``partial_failed`` job would otherwise re-attempt
    its failed rows and quietly become a retry the user did not ask for.

    ``attempt`` is required, not optional: reactivation only ever runs over a job that
    already has an execution, so a name without the attempt would collide with it and
    the start would fail silently. Pass the post-transition ``version``.
    """
    return start_import(
        tenant_id=tenant_id,
        job_id=job_id,
        attempt=attempt,
        mode=RunMode.REACTIVATE.value,
        name_prefix="reactivate",
    )


def start_rollback(*, tenant_id: str, job_id: str) -> str | None:
    """Start the rollback machine for one job; return its execution ARN or ``None``.

    Same two references and the same best-effort contract as :func:`start_import`, for
    the same reason: the transition into ``rolling back`` is already written when this is
    called, so a failed start leaves a job whose lock is held and whose recovery is
    another rollback request — not a lost user action.

    The execution name is ``rollback-{job_id}``, distinct from the import's so both can
    exist for one job over its lifetime, and unique so a duplicated request cannot start
    two rollbacks over one record: Step Functions rejects a repeated execution name, which
    is a second guard behind the action lock rather than a replacement for it.
    """
    machine_arn = os.environ.get(ROLLBACK_STATE_MACHINE_ARN_VAR, "").strip()
    if not machine_arn:
        logger.error(
            "Rollback state machine is not configured; the rollback will not start",
            extra={"env": ROLLBACK_STATE_MACHINE_ARN_VAR, "job_id": job_id},
        )
        return None

    try:
        response = _client().start_execution(
            stateMachineArn=machine_arn,
            name=f"rollback-{job_id}",
            input=json.dumps({"job_id": job_id, "tenant_id": tenant_id}),
        )
    except Exception:  # noqa: BLE001 — a start failure must not lose the request
        logger.exception("Failed to start the rollback execution", extra={"job_id": job_id})
        return None

    execution_arn = response.get("executionArn")
    logger.info(
        "Rollback execution started",
        extra={"job_id": job_id, "execution_arn": execution_arn},
    )
    return execution_arn


def stop_execution(execution_arn: str, *, reason: str = "cancelled") -> bool:
    """Stop an execution. Returns whether the stop call succeeded.

    ``StopExecution`` stops *scheduling*; a task already in flight completes. That is
    why cancel is a job transition first and this call second, and why the cancel
    path must accept a resource-created write that lands after the transition.
    This call also **never releases the action lock** — the drain
    does.
    """
    if not execution_arn:
        return False
    try:
        _client().stop_execution(executionArn=execution_arn, cause=reason, error=reason)
    except Exception:  # noqa: BLE001 — an already-ended execution is not an error
        logger.warning(
            "Could not stop the execution; it may already have ended",
            extra={"execution_arn": execution_arn},
        )
        return False
    return True


def reset_client() -> None:
    """Test isolation seam."""
    global _sfn
    _sfn = None
