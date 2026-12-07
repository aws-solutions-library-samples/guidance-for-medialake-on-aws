"""Source currency vocabulary and the re-adopt decision.

Two properties carry the story's ACs:

* an **unknown** answer is never rendered as current, and never offers re-adopt —
  the fail-closed direction, because the reassuring failure is the dangerous one;
* the refusal reason is the **one obstacle the admin can act on next**, which is
  what makes the ordering rule testable rather than decorative.

"""

from __future__ import annotations

import pytest
from domain.view_update_availability import (
    READOPT_REASON_ALREADY_CURRENT,
    READOPT_REASON_DRAFT_IN_PROGRESS,
    READOPT_REASON_NO_LINEAGE,
    READOPT_REASON_SOURCE_DEPRECATED,
    READOPT_REASON_SOURCE_UNAVAILABLE,
    READOPT_REASON_UNSUPPORTED_PLANE,
    READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN,
    SOURCE_UPDATE_AVAILABILITY_CURRENT,
    SOURCE_UPDATE_AVAILABILITY_DEPRECATED,
    SOURCE_UPDATE_AVAILABILITY_NONE,
    SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_UNKNOWN,
    SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_VOCABULARY,
    UNKNOWN_UPDATE_AVAILABILITY,
    SourceUpdateAvailability,
    readopt_decision,
)


def _update_available(**overrides) -> SourceUpdateAvailability:
    facts = {
        "currency": SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
        "plane": "resource",
        "entry_id": "person-entity-view",
        "imported_version": "1.0.0",
        "newest_version": "1.1.0",
    }
    facts.update(overrides)
    return SourceUpdateAvailability(**facts)


class TestVocabulary:
    def test_every_member_is_in_the_ordered_vocabulary(self) -> None:
        assert set(SOURCE_UPDATE_AVAILABILITY_VOCABULARY) == {
            SOURCE_UPDATE_AVAILABILITY_CURRENT,
            SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
            SOURCE_UPDATE_AVAILABILITY_DEPRECATED,
            SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE,
            SOURCE_UPDATE_AVAILABILITY_NONE,
            SOURCE_UPDATE_AVAILABILITY_UNKNOWN,
        }

    def test_unknown_and_none_are_different_answers(self) -> None:
        """ "We could not ask" and "there is no source" must not collapse: one is a
        transient seam failure, the other is a permanent fact about the view."""
        assert SOURCE_UPDATE_AVAILABILITY_UNKNOWN != SOURCE_UPDATE_AVAILABILITY_NONE

    def test_the_unknown_singleton_carries_no_lineage(self) -> None:
        assert UNKNOWN_UPDATE_AVAILABILITY.currency == SOURCE_UPDATE_AVAILABILITY_UNKNOWN
        assert UNKNOWN_UPDATE_AVAILABILITY.has_lineage is False


class TestToDict:
    def test_absent_facts_are_omitted_not_nulled(self) -> None:
        """A null ``newestVersion`` beside ``update-available`` would read as
        "newer, version unknown" — a different and wrong claim."""
        data = SourceUpdateAvailability(currency=SOURCE_UPDATE_AVAILABILITY_UNKNOWN).to_dict()
        assert data == {"currency": SOURCE_UPDATE_AVAILABILITY_UNKNOWN}

    def test_known_facts_are_all_carried(self) -> None:
        assert _update_available().to_dict() == {
            "currency": SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
            "plane": "resource",
            "entry_id": "person-entity-view",
            "imported_version": "1.0.0",
            "newest_version": "1.1.0",
        }


class TestReAdoptAvailable:
    def test_a_newer_readable_release_with_no_draft_is_offered(self) -> None:
        decision = readopt_decision(_update_available(), has_draft=False)
        assert decision.available is True
        assert decision.reason_key is None

    def test_the_offer_carries_the_import_coordinates(self) -> None:
        """The client calls the Templates import route itself, so the server's job
        is to say WHICH release — a client deriving "newest" would re-implement
        eligibility and drift from the answer that authorised the action."""
        decision = readopt_decision(_update_available(), has_draft=False)
        assert (decision.plane, decision.entry_id, decision.version) == (
            "resource",
            "person-entity-view",
            "1.1.0",
        )

    def test_a_refusal_ships_no_usable_target(self) -> None:
        """A disabled control that still carries coordinates is one client bug away
        from performing the action it refused."""
        decision = readopt_decision(_update_available(), has_draft=True)
        assert decision.available is False
        assert (decision.plane, decision.entry_id, decision.version) == (None, None, None)
        assert "plane" not in decision.to_dict()


class TestReAdoptRefusals:
    @pytest.mark.parametrize(
        ("currency", "expected"),
        [
            (
                SourceUpdateAvailability(currency=SOURCE_UPDATE_AVAILABILITY_UNKNOWN),
                READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN,
            ),
            (
                SourceUpdateAvailability(currency=SOURCE_UPDATE_AVAILABILITY_NONE),
                READOPT_REASON_NO_LINEAGE,
            ),
            (
                SourceUpdateAvailability(
                    currency=SOURCE_UPDATE_AVAILABILITY_DEPRECATED, plane="resource", entry_id="e"
                ),
                READOPT_REASON_SOURCE_DEPRECATED,
            ),
            (
                SourceUpdateAvailability(
                    currency=SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE, plane="resource", entry_id="e"
                ),
                READOPT_REASON_SOURCE_UNAVAILABLE,
            ),
            (
                SourceUpdateAvailability(
                    currency=SOURCE_UPDATE_AVAILABILITY_CURRENT, plane="resource", entry_id="e"
                ),
                READOPT_REASON_ALREADY_CURRENT,
            ),
        ],
    )
    def test_each_state_names_its_own_obstacle(self, currency, expected) -> None:
        decision = readopt_decision(currency, has_draft=False)
        assert decision.available is False
        assert decision.reason_key == expected

    def test_lineage_less_update_available_is_treated_as_no_lineage(self) -> None:
        """Damaged data: a status that nudges with no entry to nudge toward."""
        currency = SourceUpdateAvailability(
            currency=SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE, newest_version="2.0.0"
        )
        assert readopt_decision(currency, has_draft=False).reason_key == READOPT_REASON_NO_LINEAGE

    def test_an_unreadable_plane_names_the_limit(self) -> None:
        currency = _update_available(plane="package", entry_id="pkg-1")
        decision = readopt_decision(currency, has_draft=False)
        assert decision.available is False
        assert decision.reason_key == READOPT_REASON_UNSUPPORTED_PLANE

    def test_update_available_without_a_version_fails_closed(self) -> None:
        """ "Import the latest, whatever it is" is not what the admin asked for."""
        currency = _update_available(newest_version=None)
        assert (
            readopt_decision(currency, has_draft=False).reason_key
            == READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN
        )

    def test_an_unpublished_draft_blocks_and_says_so(self) -> None:
        """The import engine's create would collide on ENTITYVIEW-004, be classified
        ``already_created``, and then publish the TENANT'S draft as the release."""
        decision = readopt_decision(_update_available(), has_draft=True)
        assert decision.reason_key == READOPT_REASON_DRAFT_IN_PROGRESS


class TestRefusalOrdering:
    """Permanent obstacles before removable ones — the ordering IS the spec."""

    def test_a_deprecated_source_outranks_a_draft(self) -> None:
        """Otherwise the admin is sent to publish or discard a draft, does it, and
        only then learns the source was retired anyway."""
        currency = SourceUpdateAvailability(
            currency=SOURCE_UPDATE_AVAILABILITY_DEPRECATED, plane="resource", entry_id="e"
        )
        assert (
            readopt_decision(currency, has_draft=True).reason_key
            == READOPT_REASON_SOURCE_DEPRECATED
        )

    def test_an_unavailable_source_outranks_a_draft(self) -> None:
        currency = SourceUpdateAvailability(
            currency=SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE, plane="resource", entry_id="e"
        )
        assert (
            readopt_decision(currency, has_draft=True).reason_key
            == READOPT_REASON_SOURCE_UNAVAILABLE
        )

    def test_already_current_outranks_a_draft(self) -> None:
        currency = SourceUpdateAvailability(
            currency=SOURCE_UPDATE_AVAILABILITY_CURRENT, plane="resource", entry_id="e"
        )
        assert (
            readopt_decision(currency, has_draft=True).reason_key == READOPT_REASON_ALREADY_CURRENT
        )

    def test_an_unknown_currency_outranks_everything(self) -> None:
        """Including no-lineage: with a failed seam we do not know there is none."""
        assert (
            readopt_decision(UNKNOWN_UPDATE_AVAILABILITY, has_draft=True).reason_key
            == READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN
        )

    def test_an_unreadable_plane_outranks_a_draft(self) -> None:
        currency = _update_available(plane="internal_template", entry_id="tpl-1")
        assert (
            readopt_decision(currency, has_draft=True).reason_key
            == READOPT_REASON_UNSUPPORTED_PLANE
        )
