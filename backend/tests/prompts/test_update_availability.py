"""Tests for compute_prompt_update_availability — standalone integer version lag."""

from __future__ import annotations

from domain.update_availability import compute_prompt_update_availability

from shared_utilities.update_availability import RemedyKind, UpdateAvailabilityState


def test_behind_latest_is_update_available_new_version() -> None:
    ua = compute_prompt_update_availability(pinned_version=1, latest_version=3)
    assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
    assert ua.current_version == "1"
    assert ua.latest_version == "3"
    assert ua.remedy is not None
    assert ua.remedy.kind == RemedyKind.NEW_VERSION
    assert ua.remedy.suggested_version == "3"


def test_at_latest_is_current() -> None:
    ua = compute_prompt_update_availability(pinned_version=3, latest_version=3)
    assert ua.state == UpdateAvailabilityState.CURRENT


def test_none_operands_are_current() -> None:
    assert compute_prompt_update_availability(pinned_version=None, latest_version=3).state == (
        UpdateAvailabilityState.CURRENT
    )
    assert compute_prompt_update_availability(pinned_version=1, latest_version=None).state == (
        UpdateAvailabilityState.CURRENT
    )
