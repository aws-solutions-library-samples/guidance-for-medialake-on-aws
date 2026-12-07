"""Connectivity hard-gate predicate + actionable hints."""

from __future__ import annotations

from connectors.domain.connectivity import STEP_HINTS, connectivity_passed, hint_for


class TestConnectivityPassed:
    def test_passes_same_account_all_ok(self):
        # can_assume_role=None → no cross-account role (N/A), not a failure.
        assert (
            connectivity_passed(
                can_assume_role=None,
                can_list_bucket=True,
                can_read_objects=True,
                event_bridge_configured=True,
            )
            is True
        )

    def test_passes_cross_account_role_assumable(self):
        assert (
            connectivity_passed(
                can_assume_role=True,
                can_list_bucket=True,
                can_read_objects=True,
                event_bridge_configured=True,
            )
            is True
        )

    def test_fails_when_role_not_assumable(self):
        assert (
            connectivity_passed(
                can_assume_role=False,
                can_list_bucket=True,
                can_read_objects=True,
                event_bridge_configured=True,
            )
            is False
        )

    def test_fails_when_cannot_list_bucket(self):
        assert (
            connectivity_passed(
                can_assume_role=None,
                can_list_bucket=False,
                can_read_objects=True,
                event_bridge_configured=True,
            )
            is False
        )

    def test_fails_when_cannot_read_objects(self):
        assert (
            connectivity_passed(
                can_assume_role=None,
                can_list_bucket=True,
                can_read_objects=False,
                event_bridge_configured=True,
            )
            is False
        )

    def test_fails_when_eventbridge_not_configured(self):
        # Without EventBridge, no S3 events ever arrive — activation must be blocked.
        assert (
            connectivity_passed(
                can_assume_role=None,
                can_list_bucket=True,
                can_read_objects=True,
                event_bridge_configured=False,
            )
            is False
        )


class TestHints:
    def test_every_check_step_has_an_actionable_hint(self):
        for step in ("assumeRole", "listBucket", "readObject", "eventBridge"):
            assert hint_for(step)
            assert step in STEP_HINTS

    def test_unknown_step_has_no_hint(self):
        assert hint_for("nope") == ""
