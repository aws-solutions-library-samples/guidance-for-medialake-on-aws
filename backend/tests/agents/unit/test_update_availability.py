"""Tests for compute_skill_update_availability — pinned skill lag.

Pins the selector rule: TRACK_LATEST never lags; a PINNED assignment behind the
skill's current version nudges with a new_version remedy.
"""

from __future__ import annotations

from domain.update_availability import compute_skill_update_availability

from shared_utilities.update_availability import RemedyKind, UpdateAvailabilityState


class TestSkillUpdateAvailability:
    def test_track_latest_never_lags(self) -> None:
        ua = compute_skill_update_availability(
            selector="track_latest", pinned_version=None, current_version="3.0.0"
        )
        assert ua.state == UpdateAvailabilityState.CURRENT

    def test_pinned_behind_current_nudges_new_version(self) -> None:
        ua = compute_skill_update_availability(
            selector="pinned", pinned_version="1.0.0", current_version="1.3.0"
        )
        assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
        assert ua.latest_version == "1.3.0"
        assert ua.remedy is not None
        assert ua.remedy.kind == RemedyKind.NEW_VERSION

    def test_pinned_major_bump_is_breaking(self) -> None:
        ua = compute_skill_update_availability(
            selector="pinned", pinned_version="1.0.0", current_version="2.0.0"
        )
        assert ua.has_breaking_changes is True

    def test_pinned_at_current_is_current(self) -> None:
        ua = compute_skill_update_availability(
            selector="pinned", pinned_version="2.0.0", current_version="2.0.0"
        )
        assert ua.state == UpdateAvailabilityState.CURRENT
