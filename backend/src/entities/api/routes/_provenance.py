"""The provenance stamp and Activity context for entity-domain writes.

One helper so every write route verifies the claimed run the same way and
builds the same contract stamp (``shared_utilities.provenance.stamp_for_write``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from domain.activity import ActivityContext, IdempotencyClaim
from infra.execution_verifier import PipelineExecutionVerifier

from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.time_utils import utc_iso

_execution_verifier = PipelineExecutionVerifier()


@dataclass
class BatchScope:
    """What one batch operation's writes share.

    The batch handler verifies the envelope's run ONCE and enters a scope per
    operation, so single-route code reused by the batch stamps and records every
    write with the batch's verified run, its batch id and the operation's sequence,
    and carries the operation's idempotency claim on its first write. Outside a
    batch there is no scope and nothing changes.
    """

    batch_id: str
    sequence: int
    run_id: str | None = None
    writer_run: Any = None
    contributions: list[dict[str, Any]] | None = None
    idempotency: IdempotencyClaim | None = None
    _claimed: bool = field(default=False, repr=False)

    def take_idempotency(self) -> IdempotencyClaim | None:
        """The claim, handed to the first write context only."""
        if self._claimed:
            return None
        self._claimed = True
        return self.idempotency


_SCOPE: ContextVar[BatchScope | None] = ContextVar("entity_batch_scope", default=None)


@contextmanager
def batch_scope(scope: BatchScope) -> Iterator[BatchScope]:
    token = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        _SCOPE.reset(token)


def verify_run(ctx, produced_by) -> tuple[str | None, Any]:
    """``(run_id, verified writer run)`` for a claimed run; raises if it does not verify."""
    run_id = (produced_by.run_id if produced_by else None) or None
    if not run_id:
        return None, None
    return run_id, _execution_verifier.verify(ctx.tenant_id, run_id).writer_run


def _text(value) -> str:
    """A context attribute as text; anything that is not a string is absent."""
    return value if isinstance(value, str) else ""


def stamp_for_create(ctx, produced_by, *, derived_from: list[dict] | None = None) -> dict:
    """The stamp for a record this request creates.

    A claimed run is verified against the Pipelines service; the body's
    contributions ride only a run-backed write. Everything else names the
    principal.
    """
    scope = _SCOPE.get()
    if scope is not None:
        # Inside a batch: the envelope's run, verified once; per-operation claims
        # are not accepted.
        run_id, writer_run = scope.run_id, scope.writer_run
        contributions = scope.contributions
    else:
        run_id, writer_run = verify_run(ctx, produced_by)
        contributions = produced_by.contributions if produced_by else None
    return provenance_contract.stamp_for_write(
        principal_type=_text(getattr(ctx, "principal_type", None)) or "user",
        principal_id=_text(getattr(ctx, "principal_id", None)),
        user_id=_text(getattr(ctx, "user_id", None)),
        run_id=run_id,
        verified_writer_run=writer_run,
        contributions=contributions,
        derived_from=derived_from,
        written_at=utc_iso(),
        verified_agent_run=(
            None if run_id else verified_agent_run_for(ctx, source_service="entity-service")
        ),
    )


def activity_context(ctx, produced_by=None, *, stamp: dict | None = None) -> ActivityContext:
    """The Activity context for one write by this request.

    Built from the same provenance stamp the write records, so a row's actor and
    run can never disagree with the data it describes. ``stamp`` is passed when the
    route already built one; otherwise it is built here.
    """
    stamp = stamp if stamp is not None else stamp_for_create(ctx, produced_by)
    scope = _SCOPE.get()
    if scope is not None:
        return ActivityContext(
            stamp=stamp,
            run_id=scope.run_id if stamp.get("writerRun") else None,
            batch_id=scope.batch_id,
            batch_sequence=scope.sequence,
            idempotency=scope.take_idempotency(),
        )
    run_id = (produced_by.run_id if produced_by else None) if stamp.get("writerRun") else None
    return ActivityContext(stamp=stamp, run_id=run_id or None)
