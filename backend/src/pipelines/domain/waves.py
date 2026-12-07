"""Wave (synthetic Parallel container) presentation logic — pure domain.

A "wave" is not an authored pipeline node: the ASL compiler groups
independent DAG nodes at the same topological level into a synthetic
``Parallel`` state named ``Wave_{i}`` so they run concurrently
(``SfnGenerator.detect_waves`` / ``wave_membership``). The step projection
records those container states like any other step, so the read side needs a
little domain logic to present them honestly:

- :func:`derive_wave_status` — repairs a container row whose lifecycle closure
  event was lost (rows persisted before the ``ParallelStateExited`` mapping
  shipped are stuck ``running`` forever). Derivation is strict: it only
  overrides when EVERY member has a step row, so a genuinely in-flight wave
  (a member not yet started has no row) is never falsely closed.
"""

from __future__ import annotations

# Statuses that count as "this member is done" for wave closure.
_TERMINAL = frozenset({"succeeded", "failed", "timed_out", "aborted", "skipped", "reused"})

# Failure severities, most severe first — the wave inherits the worst one.
_FAILURE_ORDER = ("failed", "timed_out", "aborted")


def derive_wave_status(
    persisted_status: str,
    member_statuses: list[str],
    member_count: int,
) -> str:
    """Return the presentation status for a wave container row.

    Args:
        persisted_status: The container row's stored status.
        member_statuses: Statuses of the member step rows found (latest
            attempt each).
        member_count: How many members the wave has per the pipeline
            definition — derivation requires a row for every one.

    Returns:
        The derived status when the container can be honestly closed or is
        provably still running; otherwise ``persisted_status`` unchanged.
    """
    if not member_statuses or len(member_statuses) < member_count:
        # A member hasn't started (no row) — nothing to repair honestly.
        return persisted_status

    if any(s == "running" for s in member_statuses):
        return "running"

    if all(s in _TERMINAL for s in member_statuses):
        for failure in _FAILURE_ORDER:
            if failure in member_statuses:
                return failure
        return "succeeded"

    return persisted_status
