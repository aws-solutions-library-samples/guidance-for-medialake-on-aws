"""Persisted Asset Service circuit-breaker state machine — pure, no I/O.

The connector Worker routes its Asset Service calls through a circuit breaker so a struggling
Asset Service is not hammered: after enough consecutive failures the breaker OPENs and calls
fail fast (the SQS message redrives instead of piling load on). After a cooldown it HALF-OPENs
to probe recovery, then CLOSEs on success.

Each Worker instance keeps a local breaker (fast, no per-call read) and snapshots its state to
a shared store **only on transitions**, so the API can render the fleet-visible state
(closed / half-open / open + N waiting) and gate replay/bulk actions. This module is the pure
state machine over a plain dict snapshot; persistence lives in the Worker/repository layer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "closed"
    HALF_OPEN = "half_open"
    OPEN = "open"


@dataclass(frozen=True)
class BreakerConfig:
    failure_threshold: int = 5  # consecutive failures before OPEN
    recovery_timeout_seconds: int = 30  # OPEN -> HALF_OPEN cooldown
    half_open_successes: int = 3  # HALF_OPEN -> CLOSED after this many successes


@dataclass
class BreakerSnapshot:
    """Serializable breaker state (persisted verbatim; all fields plain scalars)."""

    state: str = BreakerState.CLOSED.value
    failure_count: int = 0
    half_open_successes: int = 0
    opened_at: float = 0.0  # epoch seconds when the breaker last OPENed
    waiting: int = 0  # requests short-circuited since it OPENed (for "OPEN + N waiting")
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> BreakerSnapshot:
        if not data:
            return cls()
        return cls(
            state=str(data.get("state", BreakerState.CLOSED.value)),
            failure_count=int(data.get("failure_count", 0) or 0),
            half_open_successes=int(data.get("half_open_successes", 0) or 0),
            opened_at=float(data.get("opened_at", 0.0) or 0.0),
            waiting=int(data.get("waiting", 0) or 0),
            updated_at=float(data.get("updated_at", 0.0) or 0.0),
        )


def resolve_state(snap: BreakerSnapshot, config: BreakerConfig, now: float) -> BreakerState:
    """Effective state, applying the OPEN -> HALF_OPEN cooldown transition."""
    state = BreakerState(snap.state)
    if state is BreakerState.OPEN and (now - snap.opened_at) >= config.recovery_timeout_seconds:
        return BreakerState.HALF_OPEN
    return state


def allows_request(snap: BreakerSnapshot, config: BreakerConfig, now: float) -> bool:
    """True if a call may proceed (CLOSED or HALF_OPEN); False while OPEN (fail fast)."""
    return resolve_state(snap, config, now) is not BreakerState.OPEN


@dataclass
class Transition:
    """Result of applying an outcome: the new snapshot + whether the state band changed."""

    snapshot: BreakerSnapshot
    changed: bool


def record_success(snap: BreakerSnapshot, config: BreakerConfig, now: float) -> Transition:
    """Apply a successful call. HALF_OPEN closes after enough successes; CLOSED resets counters."""
    effective = resolve_state(snap, config, now)
    if effective is BreakerState.HALF_OPEN:
        successes = snap.half_open_successes + 1
        if successes >= config.half_open_successes:
            return Transition(
                BreakerSnapshot(state=BreakerState.CLOSED.value, updated_at=now), changed=True
            )
        return Transition(
            BreakerSnapshot(
                state=BreakerState.HALF_OPEN.value,
                half_open_successes=successes,
                opened_at=snap.opened_at,
                updated_at=now,
            ),
            changed=snap.state != BreakerState.HALF_OPEN.value,
        )
    # CLOSED (or an OPEN that just cooled to HALF_OPEN handled above): reset failure streak.
    changed = snap.state != BreakerState.CLOSED.value or snap.failure_count != 0
    return Transition(BreakerSnapshot(state=BreakerState.CLOSED.value, updated_at=now), changed)


def record_failure(snap: BreakerSnapshot, config: BreakerConfig, now: float) -> Transition:
    """Apply a failed call. Trips OPEN at the threshold (from CLOSED) or on any HALF_OPEN failure."""
    effective = resolve_state(snap, config, now)
    if effective is BreakerState.HALF_OPEN:
        # A probe failed → straight back to OPEN.
        return Transition(
            BreakerSnapshot(
                state=BreakerState.OPEN.value,
                failure_count=snap.failure_count + 1,
                opened_at=now,
                updated_at=now,
            ),
            changed=True,
        )
    if effective is BreakerState.OPEN:
        # Already open — count the short-circuited/failed attempt as "waiting".
        return Transition(
            BreakerSnapshot(
                state=BreakerState.OPEN.value,
                failure_count=snap.failure_count + 1,
                opened_at=snap.opened_at,
                waiting=snap.waiting + 1,
                updated_at=now,
            ),
            changed=False,
        )
    # CLOSED: increment; trip OPEN at the threshold.
    failures = snap.failure_count + 1
    if failures >= config.failure_threshold:
        return Transition(
            BreakerSnapshot(
                state=BreakerState.OPEN.value, failure_count=failures, opened_at=now, updated_at=now
            ),
            changed=True,
        )
    return Transition(
        BreakerSnapshot(state=BreakerState.CLOSED.value, failure_count=failures, updated_at=now),
        changed=False,
    )


def breaker_view(snapshot_data: dict | None, now: float, config: BreakerConfig | None = None):
    """Build the presentation ``BreakerView`` from a persisted snapshot (applies cooldown).

    Returns a ``domain.trace.BreakerView`` (closed / half-open / open + N waiting) with
    ``replay_allowed`` False only while effectively OPEN — the single source the API uses for
    the Debug Console header and the replay/bulk gate.
    """
    from domain.trace import BreakerView  # local import avoids any module-load coupling

    config = config or BreakerConfig()
    snap = BreakerSnapshot.from_dict(snapshot_data)
    state = resolve_state(snap, config, now)
    waiting = snap.waiting if state is BreakerState.OPEN else 0
    return BreakerView(state=state.value, waiting=waiting)


def record_short_circuit(snap: BreakerSnapshot, now: float) -> BreakerSnapshot:
    """A call was refused while OPEN — bump the waiting counter (no band change)."""
    return BreakerSnapshot(
        state=snap.state,
        failure_count=snap.failure_count,
        half_open_successes=snap.half_open_successes,
        opened_at=snap.opened_at,
        waiting=snap.waiting + 1,
        updated_at=now,
    )
