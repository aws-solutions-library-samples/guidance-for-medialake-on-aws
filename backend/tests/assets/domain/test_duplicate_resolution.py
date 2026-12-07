"""Duplicate-review resolution validation (pure)."""

import pytest

from assets.domain.duplicate_resolution import (
    ResolutionAction,
    ResolutionError,
    parse_action,
    validate_resolution,
)


class TestParseAction:
    def test_parses_known_actions(self):
        assert parse_action("confirm_link") == ResolutionAction.CONFIRM_LINK
        assert parse_action("discard") == ResolutionAction.DISCARD

    def test_unknown_action_raises(self):
        with pytest.raises(ResolutionError):
            parse_action("frobnicate")

    def test_none_raises(self):
        with pytest.raises(ResolutionError):
            parse_action(None)


class TestValidateResolution:
    def test_within_connector_merge_forbidden_cross_connector(self):
        # Cross-connector guardrail: never available for a cross-connector candidate, not even manually.
        with pytest.raises(ResolutionError, match="cross-connector"):
            validate_resolution(
                ResolutionAction.WITHIN_CONNECTOR_MERGE,
                scope="cross_connector",
                candidate_status="pending",
                has_request_snapshot=True,
            )

    def test_within_connector_merge_allowed_same_connector(self):
        validate_resolution(
            ResolutionAction.WITHIN_CONNECTOR_MERGE,
            scope="same_connector",
            candidate_status="pending",
            has_request_snapshot=True,
        )

    def test_promotion_requires_snapshot(self):
        with pytest.raises(ResolutionError, match="snapshot"):
            validate_resolution(
                ResolutionAction.CONFIRM_LINK,
                scope="same_connector",
                candidate_status="pending",
                has_request_snapshot=False,
            )

    def test_discard_does_not_require_snapshot(self):
        validate_resolution(
            ResolutionAction.DISCARD,
            scope="cross_connector",
            candidate_status="pending",
            has_request_snapshot=False,
        )

    def test_non_pending_candidate_rejected(self):
        with pytest.raises(ResolutionError, match="not pending"):
            validate_resolution(
                ResolutionAction.CONFIRM_LINK,
                scope="same_connector",
                candidate_status="resolved",
                has_request_snapshot=True,
            )
