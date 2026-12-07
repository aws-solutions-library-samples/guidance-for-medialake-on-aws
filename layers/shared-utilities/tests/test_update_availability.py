"""Tests for the shared UpdateAvailability contract.

These pin the invariants every consuming surface depends on: a
nudge only exists with a target, an unavailable source discloses no version
facts, and the wire is camelCase. If one breaks, some resource's screen would
claim "there is a newer version" it cannot back up.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from shared_utilities.update_availability import (
    RemedyKind,
    SourceState,
    UpdateAvailability,
    UpdateAvailabilityRemedy,
    UpdateAvailabilityState,
)


class TestConstructors:
    def test_current_is_calm_and_carries_no_target(self) -> None:
        ua = UpdateAvailability.current(current_version="1.2.0")
        assert ua.state == UpdateAvailabilityState.CURRENT
        assert ua.current_version == "1.2.0"
        assert ua.latest_version is None
        assert ua.remedy is None

    def test_no_lineage_carries_nothing(self) -> None:
        ua = UpdateAvailability.no_lineage()
        assert ua.state == UpdateAvailabilityState.NO_LINEAGE
        assert ua.current_version is None
        assert ua.latest_version is None
        assert ua.remedy is None

    def test_source_unavailable_carries_only_why(self) -> None:
        ua = UpdateAvailability.source_unavailable(SourceState.DEPRECATED)
        assert ua.state == UpdateAvailabilityState.SOURCE_UNAVAILABLE
        assert ua.source_state == SourceState.DEPRECATED
        assert ua.latest_version is None
        assert ua.current_version is None


class TestInvariants:
    def test_update_available_requires_latest_version(self) -> None:
        with pytest.raises(ValidationError, match="requires latest_version"):
            UpdateAvailability(state=UpdateAvailabilityState.UPDATE_AVAILABLE)

    def test_non_current_state_must_not_carry_latest_version(self) -> None:
        with pytest.raises(ValidationError, match="must not carry latest_version"):
            UpdateAvailability(state=UpdateAvailabilityState.CURRENT, latest_version="2.0.0")

    def test_source_unavailable_must_not_carry_current_version(self) -> None:
        with pytest.raises(ValidationError, match="must not carry current_version"):
            UpdateAvailability(
                state=UpdateAvailabilityState.SOURCE_UNAVAILABLE,
                source_state=SourceState.UNAVAILABLE,
                current_version="1.0.0",
            )

    def test_source_unavailable_must_not_carry_remedy(self) -> None:
        with pytest.raises(ValidationError, match="must not carry a remedy"):
            UpdateAvailability(
                state=UpdateAvailabilityState.SOURCE_UNAVAILABLE,
                source_state=SourceState.UNAVAILABLE,
                remedy=UpdateAvailabilityRemedy(kind=RemedyKind.TEMPLATE_UPDATE),
            )

    def test_only_source_unavailable_may_carry_source_state(self) -> None:
        with pytest.raises(ValidationError, match="must not carry source_state"):
            UpdateAvailability(
                state=UpdateAvailabilityState.CURRENT,
                source_state=SourceState.DEPRECATED,
            )

    def test_no_lineage_must_not_carry_remedy(self) -> None:
        with pytest.raises(ValidationError, match="no version facts or remedy"):
            UpdateAvailability(
                state=UpdateAvailabilityState.NO_LINEAGE,
                remedy=UpdateAvailabilityRemedy(kind=RemedyKind.NEW_VERSION),
            )


class TestUpdateAvailableAnswers:
    def test_template_update_answer_round_trips_camel_case(self) -> None:
        ua = UpdateAvailability(
            state=UpdateAvailabilityState.UPDATE_AVAILABLE,
            current_version="1.2.0",
            latest_version="1.4.0",
            has_breaking_changes=False,
            remedy=UpdateAvailabilityRemedy(
                kind=RemedyKind.TEMPLATE_UPDATE, source_job_id="job-123"
            ),
        )
        wire = ua.model_dump(mode="json", by_alias=True, exclude_none=True)
        assert wire == {
            "state": "update_available",
            "currentVersion": "1.2.0",
            "latestVersion": "1.4.0",
            "hasBreakingChanges": False,
            "remedy": {"kind": "template_update", "sourceJobId": "job-123"},
        }

    def test_node_version_bump_carries_breaking_and_migration(self) -> None:
        ua = UpdateAvailability(
            state=UpdateAvailabilityState.UPDATE_AVAILABLE,
            current_version="1.0.0",
            latest_version="2.0.0",
            has_breaking_changes=True,
            deprecated=True,
            deprecation_message="use v2",
            remedy=UpdateAvailabilityRemedy(
                kind=RemedyKind.NODE_VERSION_BUMP,
                suggested_version="2.0.0",
                migration={"renameFields": {"old": "new"}},
            ),
        )
        wire = ua.model_dump(mode="json", by_alias=True, exclude_none=True)
        assert wire["remedy"]["kind"] == "node_version_bump"
        assert wire["remedy"]["suggestedVersion"] == "2.0.0"
        assert wire["remedy"]["migration"] == {"renameFields": {"old": "new"}}
        assert wire["deprecated"] is True
        assert wire["deprecationMessage"] == "use v2"


class TestVocabularyStability:
    def test_state_values_match_the_established_wire_strings(self) -> None:
        # These strings are the wire contract shared with the frontend and with
        # the pre-existing templates answer; changing one silently breaks a chip.
        assert [s.value for s in UpdateAvailabilityState] == [
            "current",
            "update_available",
            "no_lineage",
            "source_unavailable",
        ]

    def test_remedy_kinds_are_the_documented_set(self) -> None:
        assert {k.value for k in RemedyKind} == {
            "template_update",
            "node_version_bump",
            "new_version",
            "connector_upgrade",
        }


class TestComputePinnedVersionAvailability:
    """The generic pinned-vs-latest compute agents/prompts/schemas share."""

    def test_newer_latest_is_update_available_new_version(self) -> None:
        from shared_utilities.update_availability import compute_pinned_version_availability

        ua = compute_pinned_version_availability(pinned_version="1.0.0", latest_version="1.2.0")
        assert ua.state == UpdateAvailabilityState.UPDATE_AVAILABLE
        assert ua.latest_version == "1.2.0"
        assert ua.has_breaking_changes is False
        assert ua.remedy is not None
        assert ua.remedy.kind == RemedyKind.NEW_VERSION
        assert ua.remedy.suggested_version == "1.2.0"

    def test_major_bump_is_breaking(self) -> None:
        from shared_utilities.update_availability import compute_pinned_version_availability

        ua = compute_pinned_version_availability(pinned_version="1.9.9", latest_version="2.0.0")
        assert ua.has_breaking_changes is True

    def test_equal_or_older_or_unparseable_is_current(self) -> None:
        from shared_utilities.update_availability import compute_pinned_version_availability

        for pinned, latest in [("2.0.0", "2.0.0"), ("2.0.0", "1.0.0"), ("junk", "2.0.0")]:
            ua = compute_pinned_version_availability(pinned_version=pinned, latest_version=latest)
            assert ua.state == UpdateAvailabilityState.CURRENT

    def test_honours_a_caller_supplied_remedy_kind(self) -> None:
        from shared_utilities.update_availability import compute_pinned_version_availability

        ua = compute_pinned_version_availability(
            pinned_version="1.0.0",
            latest_version="1.1.0",
            remedy_kind=RemedyKind.CONNECTOR_UPGRADE,
        )
        assert ua.remedy is not None
        assert ua.remedy.kind == RemedyKind.CONNECTOR_UPGRADE
