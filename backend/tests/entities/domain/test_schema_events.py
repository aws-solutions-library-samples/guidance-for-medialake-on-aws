"""The Schema Service's block vocabulary, and the id mapping from a namespace.

These are the rules that were missing when a block publish reached none of the Entity
Service's three projections: every consumer named a different publish detail-type, so an
imported entity or relationship type existed in the Schema Service and nowhere else. The
observable failure was two services away — a pipeline node got ``404 Relationship type
'mentions' not found or not published`` — and there was no error between the publish and
that 404, because an EventBridge pattern that matches nothing is silent.

"""

from __future__ import annotations

import pytest
from domain.schema_events import (
    PUBLISH_DETAIL_TYPES,
    RETIRE_DETAIL_TYPES,
    SCHEMA_DETAIL_TYPES,
    VERSION_RETIRE_DETAIL_TYPES,
    namespace_for_type_slug,
    normalise_publish_detail,
    type_slug_for,
)

from shared_utilities.event_constants import EventTypes


class TestTheBlockVocabularyIsTheOnlyOne:
    """The omission that caused the outage, asserted directly."""

    def test_the_block_publish_is_subscribed(self):
        assert PUBLISH_DETAIL_TYPES == (EventTypes.BLOCK_VERSION_PUBLISHED,)

    def test_the_block_retires_are_subscribed(self):
        assert set(RETIRE_DETAIL_TYPES) == {EventTypes.BLOCK_DEPRECATED, EventTypes.BLOCK_ARCHIVED}

    def test_no_record_level_schema_event_is_consumed(self):
        """The record-level ``Schema*`` events have no producer for anything a block
        describes; a consumer still naming one would be listening to nothing."""
        everything = set(SCHEMA_DETAIL_TYPES) | set(VERSION_RETIRE_DETAIL_TYPES)
        assert not {name for name in everything if name.startswith("Schema")}

    def test_the_version_level_retires_are_NOT_type_removals(self):
        """A major retiring is not the type retiring.

        ``BlockVersionDeprecated`` / ``BlockVersionArchived`` withdraw one major while the
        block — and therefore the type — stays in service. Treating them as removals would
        delete a live type's catalog row the moment an old major was tidied up, and the
        symptom would be identical to the bug this module exists to prevent. They are a
        separate tuple, consumed by the type catalog to move ``resolvable_major``.
        """
        assert EventTypes.BLOCK_VERSION_DEPRECATED not in SCHEMA_DETAIL_TYPES
        assert EventTypes.BLOCK_VERSION_ARCHIVED not in SCHEMA_DETAIL_TYPES
        assert set(VERSION_RETIRE_DETAIL_TYPES) == {
            EventTypes.BLOCK_VERSION_DEPRECATED,
            EventTypes.BLOCK_VERSION_ARCHIVED,
        }

    def test_publish_and_retire_do_not_overlap(self):
        assert not set(PUBLISH_DETAIL_TYPES) & set(RETIRE_DETAIL_TYPES)


class TestTheCatalogIdIsBare:
    """``mentions``, not ``relationship.mentions`` — and five things depend on it."""

    @pytest.mark.parametrize(
        ("namespace", "scope", "expected"),
        [
            ("relationship.mentions", "relationship", "mentions"),
            ("relationship.next-in-sequence", "relationship", "next-in-sequence"),
            ("entity.person", "entity", "person"),
            ("entity.review-subject", "entity", "review-subject"),
        ],
    )
    def test_the_family_qualifier_is_dropped(self, namespace, scope, expected):
        assert type_slug_for(namespace, scope) == expected

    def test_a_namespace_without_the_qualifier_is_left_alone(self):
        """Not an unconditional split on the first dot, which would mangle this."""
        assert type_slug_for("mentions", "relationship") == "mentions"
        assert type_slug_for("ontology.mentions", "relationship") == "ontology.mentions"

    def test_a_deeper_namespace_keeps_its_remaining_dots(self):
        """Not "the last segment", which would let two blocks contend for one id.

        ``entity.media.person`` and ``entity.person`` are different blocks; collapsing both
        to ``person`` would make the second silently overwrite the first's catalog row.
        """
        assert type_slug_for("entity.media.person", "entity") == "media.person"
        assert type_slug_for("entity.media.person", "entity") != type_slug_for(
            "entity.person", "entity"
        )

    @pytest.mark.parametrize(
        ("slug", "scope"),
        [("person", "entity"), ("mentions", "relationship"), ("media.person", "entity")],
    )
    def test_the_qualified_form_round_trips(self, slug, scope):
        assert type_slug_for(namespace_for_type_slug(slug, scope), scope) == slug

    def test_re_qualifying_is_idempotent(self):
        """Callers may hold either form; neither may become `entity.entity.person`."""
        assert namespace_for_type_slug("entity.person", "entity") == "entity.person"
        assert namespace_for_type_slug("person", "entity") == "entity.person"


class TestTheInverseIsExactBecauseTheQualifierIsEnforced:
    """One namespace per id, and the reason is an invariant rather than a convention.

    The Schema Service refuses an entity- or relationship-scope block whose namespace does not
    begin with `{scope}.` (`ONTOLOGY_SCOPES`). Without that rule this mapping is ambiguous in
    BOTH directions — `people` and `entity.people` both project to the id `people`, so two
    blocks would contend for one catalog row, each overwriting the other's contract — and
    every caller resolving an id back to a block would have to probe both spellings and treat
    a single 404 as inconclusive.
    """

    def test_the_id_of_a_qualified_namespace_re_qualifies_to_the_same_namespace(self):
        for namespace, scope in (
            ("entity.person", "entity"),
            ("relationship.mentions", "relationship"),
            ("entity.review-subject", "entity"),
        ):
            assert namespace_for_type_slug(type_slug_for(namespace, scope), scope) == namespace

    def test_a_deeper_qualified_namespace_also_round_trips(self):
        assert (
            namespace_for_type_slug(type_slug_for("entity.media.person", "entity"), "entity")
            == "entity.media.person"
        )


class TestNormalisation:
    """One shape reaches the projections, so their rules are written once."""

    def _detail(self, **over):
        detail = {
            "block_id": "blk-1",
            "tenant_id": "t-acme",
            "namespace": "relationship.mentions",
            "scope": "relationship",
            "major": 1,
            "display_name": "Mentions",
            "relationship": {"source_types": ["asset"], "target_types": ["person"]},
        }
        detail.update(over)
        return detail

    def test_a_v2_publish_gains_the_slug_and_the_row_key(self):
        shaped = normalise_publish_detail(EventTypes.BLOCK_VERSION_PUBLISHED, self._detail())
        # `name` is what the catalog stores as `relationship_type_id` — the id the link
        # route matches, and the id the failing pipeline node asked for.
        assert shaped["name"] == "mentions"
        # `schema_id` is the row's SK. Without it the worker raises before projecting.
        assert shaped["schema_id"] == "blk-1"

    def test_the_contract_and_labels_pass_through_untouched(self):
        """They are already snake_case on the event, which is why nothing translates them."""
        shaped = normalise_publish_detail(EventTypes.BLOCK_VERSION_PUBLISHED, self._detail())
        assert shaped["relationship"]["source_types"] == ["asset"]
        assert shaped["display_name"] == "Mentions"
        assert shaped["scope"] == "relationship"

    def test_any_other_detail_is_returned_unchanged(self):
        """Safe to call unconditionally."""
        retire = {"block_id": "blk-1", "tenant_id": "t-acme"}
        assert normalise_publish_detail(EventTypes.BLOCK_ARCHIVED, retire) is retire

    def test_normalising_does_not_mutate_the_caller_s_detail(self):
        """The worker logs the raw envelope; a mutated detail would misreport what arrived."""
        original = self._detail()
        normalise_publish_detail(EventTypes.BLOCK_VERSION_PUBLISHED, original)
        assert "name" not in original

    def test_an_explicit_schema_id_is_not_overwritten(self):
        shaped = normalise_publish_detail(
            EventTypes.BLOCK_VERSION_PUBLISHED, self._detail(schema_id="sch-explicit")
        )
        assert shaped["schema_id"] == "sch-explicit"


class TestTheTwoSchemaDetailTypeTuplesAreDeliberatelyDifferent:
    """Two constants share the name ``SCHEMA_DETAIL_TYPES`` in this package.

    ``domain.schema_events`` owns the union of everything the service reacts to, including
    the presentation-PATCH signal. ``domain.view_drift`` composes a NARROWER tuple —
    publish + retire only — and `revalidate_views` imports that one, because a presentation
    edit changes no field set and therefore invalidates no view binding; subscribing would
    fan a full partition re-check out of every label tweak.

    Both facts are correct and neither is obvious from a call site, so the relationship is
    pinned. Without this, someone importing the wrong one gets either a re-check storm or a
    consumer blind to an event it handles — and both read as working code.
    """

    def test_the_union_includes_the_presentation_signal(self) -> None:
        from domain.schema_events import (
            PRESENTATION_DETAIL_TYPES,
            PUBLISH_DETAIL_TYPES,
            RETIRE_DETAIL_TYPES,
            SCHEMA_DETAIL_TYPES,
        )

        assert set(SCHEMA_DETAIL_TYPES) == set(
            PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES + PRESENTATION_DETAIL_TYPES
        )
        assert set(PRESENTATION_DETAIL_TYPES) <= set(SCHEMA_DETAIL_TYPES)

    def test_view_drift_excludes_the_presentation_signal_on_purpose(self) -> None:
        from domain.schema_events import PRESENTATION_DETAIL_TYPES
        from domain.schema_events import SCHEMA_DETAIL_TYPES as UNION
        from domain.view_drift import SCHEMA_DETAIL_TYPES as DRIFT

        assert not (set(DRIFT) & set(PRESENTATION_DETAIL_TYPES)), (
            "revalidate-views must not re-check a partition because a label changed"
        )
        assert set(DRIFT) < set(UNION), "the drift tuple is a strict subset of the union"

    def test_the_presentation_signal_is_v2_only(self) -> None:
        """V1 had no presentation-edit event; a V1 definition update rode the publish path."""
        from domain.schema_events import PRESENTATION_DETAIL_TYPES

        assert PRESENTATION_DETAIL_TYPES == ("BlockPresentationUpdated",)
