"""Identity lifecycle rules.

The transitions here are the whole reason ``promote`` / ``verify`` / ``merge``
exist as dedicated routes: the fields are ``systemDefined``, so nothing else can
write them, and what they are allowed to become is a domain rule rather than a
route detail.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import pytest  # noqa: E402
from domain.identity import (  # noqa: E402
    ACTIVE,
    ARCHIVED,
    DRAFT,
    HUMAN_CONFIRMED,
    IDENTITY_KINDS,
    LIFECYCLE_STATES,
    MACHINE_NAMED,
    MERGED,
    NARRATIVE_ENTITY_TYPES,
    UNVERIFIED,
    VERIFICATION_STATES,
    VISIBLE_LIFECYCLE_STATES,
    IdentityTransitionError,
    NotAnIdentityError,
    initial_lifecycle_state,
    require_identity_bearing,
    validate_identity_kind,
    validate_lifecycle_transition,
    validate_verification_transition,
)


class TestVocabularies:
    def test_identity_kinds_are_the_two_real_world_values(self):
        """Two since the narrative types arrived: a character is a TYPE now,
        so the kind says only how far a real identity has been identified."""
        assert {"unknown_recurring_identity", "human_person"} == IDENTITY_KINDS

    @pytest.mark.parametrize("retired", ["fictional_character", "animated_character"])
    def test_the_retired_character_kinds_are_refused(self, retired):
        """Refused rather than quietly accepted: a writer still sending one is minting
        a person row for something that should be a ``character`` entity."""
        with pytest.raises(IdentityTransitionError) as exc:
            validate_identity_kind(retired)
        assert exc.value.code == "ENT_INVALID_IDENTITY_KIND"

    def test_unknown_kind_is_rejected(self):
        with pytest.raises(IdentityTransitionError) as exc:
            validate_identity_kind("persona")
        assert exc.value.code == "ENT_INVALID_IDENTITY_KIND"

    def test_visible_states_exclude_draft_and_merged(self):
        """Drafts are unnamed machine mints and merged rows point elsewhere.

        Both stay in the vocabulary and stay queryable; they are only excluded from
        the DEFAULT view, because in an unattended deployment drafts outnumber
        everything a person curated.
        """
        assert {ACTIVE, ARCHIVED} == VISIBLE_LIFECYCLE_STATES
        assert VISIBLE_LIFECYCLE_STATES < LIFECYCLE_STATES


class TestNarrativeEntitiesAreNotIdentities:
    """A character or a story place lives in a script, not in front of a camera.

    Faces, voices and identity transitions are evidence about a REAL identity, so the
    routes that write them refuse the narrative types by type The person who plays a character carries the evidence; ``depicts`` links them.
    """

    def test_the_narrative_types(self):
        assert {"character", "narrative-location"} == NARRATIVE_ENTITY_TYPES

    @pytest.mark.parametrize("entity_type_id", ["character", "narrative-location"])
    def test_a_narrative_entity_is_refused_with_a_typed_error(self, entity_type_id):
        with pytest.raises(NotAnIdentityError) as exc:
            require_identity_bearing({"entity_id": "e-1", "entity_type_id": entity_type_id})
        assert exc.value.error_code == "ENT_NOT_AN_IDENTITY"
        assert exc.value.status_code == 422
        # The message names the entity, its type and the remedy.
        assert "e-1" in exc.value.message
        assert entity_type_id in exc.value.message
        assert "depicts" in exc.value.message

    def test_a_create_is_refused_by_type_without_naming_an_id(self):
        """A create is refused before the entity exists, so the minted id names nothing
        the caller could look up; the message names the type instead."""
        with pytest.raises(NotAnIdentityError) as exc:
            require_identity_bearing({"entity_type_id": "character"})
        assert exc.value.message.startswith("A character is a narrative entity")
        assert "Entity ''" not in exc.value.message

    @pytest.mark.parametrize("entity_type_id", ["person", "location", "organization", None])
    def test_everything_else_passes(self, entity_type_id):
        """Only the narrative types are refused. Which other types may carry identity
        evidence is not this guard's question, and widening it would change what
        existing deployments accept."""
        require_identity_bearing({"entity_id": "e-1", "entity_type_id": entity_type_id})


class TestLifecycleTransitions:
    def test_draft_becomes_active(self):
        assert validate_lifecycle_transition(DRAFT, ACTIVE) == ACTIVE

    def test_absent_state_is_treated_as_draft(self):
        """An entity created before the identity model has no state at all."""
        assert validate_lifecycle_transition(None, ACTIVE) == ACTIVE

    def test_re_entering_the_same_state_is_a_no_op_success(self):
        """Required, not lenient: a retried ``face-resolve`` chunk re-promotes an
        identity it already promoted, and that must converge rather than fail the
        run."""
        assert validate_lifecycle_transition(ACTIVE, ACTIVE) == ACTIVE
        assert validate_lifecycle_transition(MERGED, MERGED) == MERGED

    def test_nothing_leaves_merged(self):
        """The row exists to keep a handed-out id resolvable. Un-merging it would
        strand every reference that already followed the pointer."""
        for target in (ACTIVE, DRAFT, ARCHIVED):
            with pytest.raises(IdentityTransitionError):
                validate_lifecycle_transition(MERGED, target)

    def test_archived_can_be_restored(self):
        assert validate_lifecycle_transition(ARCHIVED, ACTIVE) == ACTIVE

    def test_active_cannot_go_back_to_draft(self):
        with pytest.raises(IdentityTransitionError):
            validate_lifecycle_transition(ACTIVE, DRAFT)

    def test_unknown_target_state_is_rejected_by_code(self):
        with pytest.raises(IdentityTransitionError) as exc:
            validate_lifecycle_transition(ACTIVE, "retired")
        assert exc.value.code == "ENT_INVALID_LIFECYCLE_STATE"


class TestVerificationTransitions:
    """The one invariant that holds in every review mode, enforced here so every
    future caller inherits it rather than re-implementing it."""

    def test_human_confirmed_requires_a_human(self):
        with pytest.raises(IdentityTransitionError) as exc:
            validate_verification_transition(MACHINE_NAMED, HUMAN_CONFIRMED, by_human=False)
        assert exc.value.code == "ENT_HUMAN_DECISION_REQUIRED"

    def test_human_confirmed_is_allowed_for_a_human(self):
        assert (
            validate_verification_transition(MACHINE_NAMED, HUMAN_CONFIRMED, by_human=True)
            == HUMAN_CONFIRMED
        )

    def test_a_policy_can_reach_machine_named(self):
        """An unattended pipeline naming somebody it recognised tops out here."""
        assert (
            validate_verification_transition(UNVERIFIED, MACHINE_NAMED, by_human=False)
            == MACHINE_NAMED
        )

    def test_machine_cannot_reach_human_confirmed_even_from_unverified(self):
        """The ceiling is on the TARGET state, not on the distance travelled — an
        unattended path must not be able to skip straight to confirmation."""
        with pytest.raises(IdentityTransitionError):
            validate_verification_transition(UNVERIFIED, HUMAN_CONFIRMED, by_human=False)

    def test_confirmed_can_be_disputed_and_reconfirmed(self):
        """Both directions are human judgements about the same evidence."""
        assert (
            validate_verification_transition(HUMAN_CONFIRMED, "disputed", by_human=True)
            == "disputed"
        )
        assert (
            validate_verification_transition("disputed", HUMAN_CONFIRMED, by_human=True)
            == HUMAN_CONFIRMED
        )

    def test_confirmed_cannot_silently_downgrade_to_machine_named(self):
        with pytest.raises(IdentityTransitionError):
            validate_verification_transition(HUMAN_CONFIRMED, MACHINE_NAMED, by_human=True)

    def test_re_entering_the_same_state_is_idempotent(self):
        assert (
            validate_verification_transition(MACHINE_NAMED, MACHINE_NAMED, by_human=False)
            == MACHINE_NAMED
        )

    def test_states_are_the_four_declared_values(self):
        assert {
            "unverified",
            "machine_named",
            "human_confirmed",
            "disputed",
        } == VERIFICATION_STATES


class TestInitialLifecycleState:
    def test_named_creation_is_active(self):
        assert initial_lifecycle_state(identity_kind="human_person", named=True) == ACTIVE

    def test_unnamed_creation_is_draft(self):
        assert initial_lifecycle_state(identity_kind="human_person", named=False) == DRAFT

    def test_unknown_recurring_is_always_a_draft(self):
        """Even carrying a placeholder label like ``Person 7``. The kind says nobody
        has identified this face; the string it was given does not change that."""
        assert (
            initial_lifecycle_state(identity_kind="unknown_recurring_identity", named=True) == DRAFT
        )

    def test_no_kind_falls_back_to_the_name(self):
        """A location, or any entity type with no identity model."""
        assert initial_lifecycle_state(identity_kind=None, named=True) == ACTIVE


class TestVocabulariesMatchTheSeededSchema:
    """Anti-drift pin.

    The vocabularies are duplicated in the Schema Service's block catalog
    (``schema/domain/catalog.py``) because the two ship in different Lambda bundles
    and an import would cross a domain boundary. Duplication is fine; divergence is
    not — the catalog's copy is what validates writes (the ``identityKind`` /
    ``lifecycleState`` / ``verificationState`` enum fields of ``entity.person``), and
    this copy is what the transition routes enforce. If they disagree, one of the two
    silently stops working.

    Read from the catalog manifest rather than by importing the catalog: both packages
    define a top-level ``domain`` module, so importing the catalog into a test that
    already has the entities ``domain`` on ``sys.path`` resolves its imports against
    the wrong package. Comparing declared values is also closer to what this pin is
    actually for.
    """

    #: The catalog field that declares each vocabulary -> the name this test reads it under.
    _CATALOG_FIELDS = {
        "identityKind": "IDENTITY_KINDS",
        "lifecycleState": "IDENTITY_LIFECYCLE_STATES",
        "verificationState": "IDENTITY_VERIFICATION_STATES",
        "nameSource": "NAME_SOURCES",
    }

    @classmethod
    def _seeded_literals(cls) -> dict[str, set[str]]:
        import json

        manifest = (
            Path(__file__).resolve().parents[2].parent
            / "src"
            / "schema"
            / "domain"
            / "catalog"
            / "fields.json"
        )
        fields = {f["name"]: f for f in json.loads(manifest.read_text())["fields"]}
        missing = sorted(name for name in cls._CATALOG_FIELDS if name not in fields)
        assert not missing, f"catalog no longer declares {missing}"
        return {
            label: set(fields[name]["allowed_values"])
            for name, label in cls._CATALOG_FIELDS.items()
        }

    def test_identity_kinds_match(self):
        assert self._seeded_literals()["IDENTITY_KINDS"] == IDENTITY_KINDS

    def test_lifecycle_states_match(self):
        assert self._seeded_literals()["IDENTITY_LIFECYCLE_STATES"] == LIFECYCLE_STATES

    def test_verification_states_match(self):
        assert self._seeded_literals()["IDENTITY_VERIFICATION_STATES"] == VERIFICATION_STATES

    def test_name_sources_are_declared_for_the_lane(self):
        """``nameSource`` is what tells a reader whether ``personId`` is present and
        why. ``human`` is the only value that may accompany
        ``verificationState: human_confirmed``."""
        assert self._seeded_literals()["NAME_SOURCES"] == {
            "celebrity_vote",
            "collection_match",
            "transcript_inference",
            "human",
            # An unattended run bound the row to an identity it MINTED on recurrence: a
            # personId is present but no name was determined. Needs its own value because
            # `none` contradicts the personId beside it and `collection_match` claims a
            # match that never happened.
            "machine_recurrence",
            "none",
            # the speaker's own on-screen name card, and a person recognised
            # by voice (the tenant voice registry or a stored voiceprint).
            "name_card",
            "voice_match",
            # person-faces a speaker named through the on-screen face, and one whose
            # voice and face agree.
            "face_match",
            "voice_face_match",
            # how a participant's name was found, as the participant LINK records it
            # (``has-participant`` declares ``nameSource`` on the edge, and a declared enum is
            # a closed vocabulary): the on-screen name card, a web search that confirmed it, a
            # reviewer's confirmation, the speaker's own turn, a name said in the transcript.
            "lower_third",
            "web_search",
            "confirmed",
            "own_turn",
            "transcript",
        }
