"""Persisted circuit-breaker state machine (pure)."""

from connectors.domain.breaker_state import (
    BreakerConfig,
    BreakerSnapshot,
    BreakerState,
    allows_request,
    record_failure,
    record_short_circuit,
    record_success,
    resolve_state,
)

_CFG = BreakerConfig(failure_threshold=3, recovery_timeout_seconds=30, half_open_successes=2)


class TestTripOpen:
    def test_consecutive_failures_trip_open_at_threshold(self):
        snap = BreakerSnapshot()
        for _ in range(2):
            snap = record_failure(snap, _CFG, now=100.0).snapshot
            assert snap.state == BreakerState.CLOSED.value
        transition = record_failure(snap, _CFG, now=100.0)
        assert transition.changed is True
        assert transition.snapshot.state == BreakerState.OPEN.value
        assert transition.snapshot.opened_at == 100.0

    def test_success_resets_failure_streak(self):
        snap = record_failure(BreakerSnapshot(), _CFG, now=100.0).snapshot
        assert snap.failure_count == 1
        snap = record_success(snap, _CFG, now=101.0).snapshot
        assert snap.state == BreakerState.CLOSED.value
        assert snap.failure_count == 0


class TestOpenBehavior:
    def _open(self) -> BreakerSnapshot:
        return BreakerSnapshot(state=BreakerState.OPEN.value, opened_at=100.0, failure_count=3)

    def test_open_refuses_requests(self):
        assert allows_request(self._open(), _CFG, now=110.0) is False

    def test_open_cools_to_half_open_after_timeout(self):
        assert resolve_state(self._open(), _CFG, now=100.0 + 31) == BreakerState.HALF_OPEN
        # ...and then allows probe requests.
        assert allows_request(self._open(), _CFG, now=100.0 + 31) is True

    def test_short_circuit_bumps_waiting(self):
        snap = record_short_circuit(self._open(), now=105.0)
        assert snap.waiting == 1
        assert snap.state == BreakerState.OPEN.value


class TestHalfOpenRecovery:
    def _half_open(self) -> BreakerSnapshot:
        # An OPEN breaker past its cooldown resolves to HALF_OPEN.
        return BreakerSnapshot(state=BreakerState.OPEN.value, opened_at=100.0)

    def test_half_open_closes_after_enough_successes(self):
        now = 100.0 + 31  # cooled to half-open
        snap = record_success(self._half_open(), _CFG, now=now).snapshot
        assert snap.state == BreakerState.HALF_OPEN.value  # 1st success
        assert snap.half_open_successes == 1
        transition = record_success(snap, _CFG, now=now)  # 2nd success -> close
        assert transition.changed is True
        assert transition.snapshot.state == BreakerState.CLOSED.value

    def test_half_open_failure_reopens(self):
        now = 100.0 + 31
        transition = record_failure(self._half_open(), _CFG, now=now)
        assert transition.changed is True
        assert transition.snapshot.state == BreakerState.OPEN.value
        assert transition.snapshot.opened_at == now


class TestSnapshotSerialization:
    def test_round_trips_through_dict(self):
        snap = BreakerSnapshot(state="open", failure_count=5, opened_at=100.0, waiting=2)
        assert BreakerSnapshot.from_dict(snap.to_dict()) == snap

    def test_from_dict_none_is_closed_default(self):
        assert BreakerSnapshot.from_dict(None).state == BreakerState.CLOSED.value


class TestBreakerView:
    def test_open_snapshot_blocks_replay_and_labels_waiting(self):
        from connectors.domain.breaker_state import breaker_view

        view = breaker_view(
            {"state": "open", "opened_at": 100.0, "waiting": 4}, now=110.0, config=_CFG
        )
        assert view.state == "open"
        assert view.replay_allowed is False
        assert view.label == "OPEN + 4 waiting"

    def test_open_past_cooldown_resolves_half_open(self):
        from connectors.domain.breaker_state import breaker_view

        view = breaker_view({"state": "open", "opened_at": 100.0}, now=100.0 + 31, config=_CFG)
        assert view.state == "half_open"
        assert view.replay_allowed is True

    def test_none_snapshot_is_closed(self):
        from connectors.domain.breaker_state import breaker_view

        view = breaker_view(None, now=100.0)
        assert view.state == "closed"
        assert view.replay_allowed is True
