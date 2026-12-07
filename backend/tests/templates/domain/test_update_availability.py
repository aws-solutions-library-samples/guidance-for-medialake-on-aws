"""Update-availability domain rules — SemVer eligibility and disclosure classification.

The route's composition is covered in ``api/test_update_availability_route.py``; this file
pins the two pure rules it composes, and the one constant that must not drift.

"""

from __future__ import annotations

import typing

from domain.models import PublicationState
from domain.update_availability import (
    SourceState,
    UpdateAvailabilityState,
    compare_update_availability,
    newest_eligible_version,
    source_state_for_root,
)


class _Release:
    """Minimal stand-in for the three release record shapes."""

    def __init__(self, version: str, **facts) -> None:
        self.version = version
        for key, value in facts.items():
            setattr(self, key, value)


class TestSourceStateForRoot:
    """One distinction only: deprecation is a lifecycle fact, the rest is visibility.

    The asymmetry is the design. A tenant holding an imported resource already
    knows the entry exists, so telling them its author retired it discloses
    nothing new — and withholding it has a cost they pay. Telling them it was
    *hidden* or that *they were excluded by targeting* discloses a governance
    decision the browse verb refused, so those collapse.
    """

    def test_deprecated_is_named(self) -> None:
        assert source_state_for_root("deprecated") == SourceState.DEPRECATED.value

    def test_draft_is_not_deprecated(self) -> None:
        """An unpublished entry is not a retired one: it never shipped."""
        assert source_state_for_root("draft") == SourceState.UNAVAILABLE.value

    def test_published_root_that_failed_another_gate_is_undifferentiated(self) -> None:
        """The root is published, so it failed availability or targeting — neither
        of which this answer may name."""
        assert source_state_for_root("published") == SourceState.UNAVAILABLE.value

    def test_absent_publication_state_is_undifferentiated(self) -> None:
        """Planes without a root publication_state (internal templates) land here."""
        assert source_state_for_root(None) == SourceState.UNAVAILABLE.value
        assert source_state_for_root("") == SourceState.UNAVAILABLE.value

    def test_unknown_values_do_not_claim_deprecation(self) -> None:
        """Stored garbage must never produce "your source was retired"."""
        assert source_state_for_root("DEPRECATED") == SourceState.UNAVAILABLE.value
        assert source_state_for_root("archived") == SourceState.UNAVAILABLE.value

    def test_the_deprecated_literal_is_a_real_publication_state(self) -> None:
        """The module spells the literal locally to stay pure-domain. If
        ``PublicationState`` ever renames the value, the classifier would silently
        answer ``unavailable`` for every deprecated source — a disclosure that
        quietly stops happening is the hardest kind to notice."""
        assert SourceState.DEPRECATED.value in typing.get_args(PublicationState)

    def test_source_state_is_not_a_mirror_of_publication_state(self) -> None:
        """Two members, three publication states: the enum is what may be SAID."""
        assert len(SourceState) == 2
        assert len(typing.get_args(PublicationState)) == 3


class TestNewestEligibleVersion:
    def test_semver_order_not_write_order(self) -> None:
        releases = [_Release("2.0.0"), _Release("1.9.9"), _Release("10.0.0")]
        assert newest_eligible_version(releases, version_field="version") == "10.0.0"

    def test_unpublished_releases_are_excluded(self) -> None:
        releases = [_Release("1.0.0"), _Release("2.0.0", publication_state="draft")]
        assert newest_eligible_version(releases, version_field="version") == "1.0.0"

    def test_deprecated_releases_are_excluded(self) -> None:
        releases = [_Release("1.0.0"), _Release("2.0.0", is_deprecated=True)]
        assert newest_eligible_version(releases, version_field="version") == "1.0.0"

    def test_unparseable_versions_are_skipped_not_raised(self) -> None:
        releases = [_Release("not-a-version"), _Release("1.0.0")]
        assert newest_eligible_version(releases, version_field="version") == "1.0.0"

    def test_no_eligible_versions_is_none(self) -> None:
        assert newest_eligible_version([], version_field="version") is None


class TestCompareUpdateAvailability:
    def test_strictly_newer_is_update_available(self) -> None:
        assert (
            compare_update_availability("1.0.0", "1.0.1")
            == UpdateAvailabilityState.UPDATE_AVAILABLE.value
        )

    def test_equal_is_current(self) -> None:
        assert (
            compare_update_availability("1.0.0", "1.0.0") == UpdateAvailabilityState.CURRENT.value
        )

    def test_older_newest_is_current(self) -> None:
        assert (
            compare_update_availability("2.0.0", "1.0.0") == UpdateAvailabilityState.CURRENT.value
        )

    def test_damaged_input_resolves_to_the_calm_answer(self) -> None:
        """ "You should update" is the one claim this endpoint must never make
        without being able to defend it."""
        assert compare_update_availability("1.0.0", None) == UpdateAvailabilityState.CURRENT.value
        assert compare_update_availability("junk", "2.0.0") == UpdateAvailabilityState.CURRENT.value
        assert compare_update_availability("1.0.0", "junk") == UpdateAvailabilityState.CURRENT.value
