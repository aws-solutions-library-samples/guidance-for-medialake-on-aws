"""Tests for compute_node_update_availability — the node → shared-DTO mapping.

Pins the two rules the canvas and the list both depend on: breaking is a MAJOR
change, and a deprecated-but-latest node still nudges (with a remedy that points
somewhere). These are the ACs the shared chip renders from.
"""

from __future__ import annotations

from domain.update_availability import compute_node_update_availability

from shared_utilities.update_availability import RemedyKind, UpdateAvailabilityState


class TestNoUpdate:
    def test_same_version_is_current_with_no_remedy(self) -> None:
        ua = compute_node_update_availability(current_version="1.2.0", latest_version="1.2.0")
        assert ua.state == UpdateAvailabilityState.CURRENT
        assert ua.remedy is None
        assert ua.latest_version is None

    def test_older_latest_is_current(self) -> None:
        # Catalog pointer somehow behind the instance: never nudge backwards.
        ua = compute_node_update_availability(current_version="2.0.0", latest_version="1.0.0")
        assert ua.state == UpdateAvailabilityState.CURRENT

    def test_unparseable_versions_stay_calm(self) -> None:
        ua = compute_node_update_availability(current_version="junk", latest_version="2.0.0")
        assert ua.state == UpdateAvailabilityState.CURRENT


class TestUpdateAvailable:
    def test_minor_bump_is_non_breaking_update(self) -> None:
        ua = compute_node_update_availability(current_version="1.0.0", latest_version="1.4.0")
        assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
        assert ua.latest_version == "1.4.0"
        assert ua.has_breaking_changes is False
        assert ua.remedy is not None
        assert ua.remedy.kind == RemedyKind.NODE_VERSION_BUMP
        assert ua.remedy.suggested_version == "1.4.0"

    def test_major_bump_is_breaking(self) -> None:
        ua = compute_node_update_availability(current_version="1.9.9", latest_version="2.0.0")
        assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
        assert ua.has_breaking_changes is True

    def test_update_carries_migration_when_supplied(self) -> None:
        ua = compute_node_update_availability(
            current_version="1.0.0",
            latest_version="2.0.0",
            migration={"renameFields": {"old": "new"}},
        )
        assert ua.remedy is not None
        assert ua.remedy.migration == {"renameFields": {"old": "new"}}


class TestDeprecated:
    def test_deprecated_but_latest_still_nudges(self) -> None:
        ua = compute_node_update_availability(
            current_version="2.0.0",
            latest_version="2.0.0",
            deprecated=True,
            deprecation_message="use the new node",
        )
        # Still 'current' (nothing newer) but flagged deprecated with a remedy,
        # which is what makes the shared chip render the deprecation notice.
        assert ua.state == UpdateAvailabilityState.CURRENT
        assert ua.deprecated is True
        assert ua.deprecation_message == "use the new node"
        assert ua.remedy is not None
        assert ua.remedy.kind == RemedyKind.NODE_VERSION_BUMP

    def test_deprecated_and_outdated_reports_update_available(self) -> None:
        ua = compute_node_update_availability(
            current_version="1.0.0",
            latest_version="2.0.0",
            deprecated=True,
        )
        assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
        assert ua.deprecated is True
        assert ua.has_breaking_changes is True
