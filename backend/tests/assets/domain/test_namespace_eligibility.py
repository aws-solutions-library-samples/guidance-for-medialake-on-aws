"""Registry-derived segment lane eligibility.

The behaviour worth pinning is not the boolean algebra — it is the four claims the
design rests on:

1. *eligible* and *indexed* are different gates, and the four shipped lanes land on
   both sides of the split;
2. an UNKNOWN namespace raises rather than defaulting, because both defaults are
   silent corpus-wide lies;
3. the indexed gate keys on the granularity policy's ``text_fields``, NOT on the
   ``searchable`` flag — which every seeded segment schema carries via
   ``_SEGMENT_DEFAULTS`` and which therefore cannot exclude anything;
4. a lane that gains a text field becomes indexed with no code change.

"""

from __future__ import annotations

import pytest
from domain.namespace_eligibility import (
    EMPTY_ELIGIBILITY,
    NamespaceEligibility,
    NamespaceEligibilityProjection,
    NamespaceEligibilityUnknown,
    analyzed_leaves,
    eligibility_from_block_publish,
)


def _lane(
    namespace: str = "audio.transcript",
    *,
    scope: str = "asset",
    grain: str = "segment",
    status: str = "active",
    is_output_contract: bool = False,
    queryable_fields: tuple[str, ...] = ("label", "notes", "confidence"),
    text_fields: tuple[str, ...] = ("label", "notes"),
    revision: int = 1,
) -> NamespaceEligibility:
    return NamespaceEligibility(
        namespace=namespace,
        scope=scope,
        grain=grain,
        status=status,
        is_output_contract=is_output_contract,
        queryable_fields=queryable_fields,
        text_fields=text_fields,
        revision=revision,
    )


class TestTheTwoGatesAreDifferent:
    """Collapsing eligible into indexed is what made the old allowlist wrong."""

    def test_a_lane_with_text_is_both_eligible_and_indexed(self):
        lane = _lane()
        assert lane.is_eligible is True
        assert lane.is_indexed is True
        assert lane.why_not_indexed() is None

    def test_a_lane_with_queryable_fields_but_no_text_is_eligible_not_indexed(self):
        """``video.shots`` today. Its rows could never be RETRIEVED.

        A segment row enters a result set by being retrieved by a channel, and a
        lexical channel needs an analyzed text surface. Keyword-only rows can
        narrow a candidate set they can never join, so writing ~6x the transcript
        document count buys nothing.
        """
        shots = _lane(
            "video.shots",
            queryable_fields=("shotIndex", "shotType", "syncPop", "flashFrame"),
            text_fields=(),
        )
        assert shots.is_eligible is True
        assert shots.is_indexed is False
        assert "no text_fields" in (shots.why_not_indexed() or "")

    def test_the_indexed_set_is_a_subset_of_the_eligible_set(self):
        projection = NamespaceEligibilityProjection(
            entries={
                "audio.transcript": _lane("audio.transcript"),
                "video.shots": _lane("video.shots", text_fields=()),
                "dormant.lane": _lane("dormant.lane", status="withdrawn"),
            }
        )
        assert projection.eligible_namespaces() == ("audio.transcript", "video.shots")
        assert projection.indexed_namespaces() == ("audio.transcript",)


class TestTheFourShippedLanes:
    """The seeder governs four lanes; the allowlist this replaces admitted two.

    That drift is the whole reason for this phase: a shipped face pipeline and a
    shipped shot pipeline wrote lanes search silently never saw.
    """

    def test_three_of_the_four_are_indexed_and_shots_is_not(self):
        projection = NamespaceEligibilityProjection(
            entries={
                # The three coalescing lanes each nominate text_fields.
                "audio.transcript": _lane("audio.transcript", text_fields=("label", "notes")),
                "audio.speaker-turns": _lane("audio.speaker-turns", text_fields=("label", "notes")),
                "appearances.people": _lane("appearances.people", text_fields=("label", "notes")),
                # video.shots is 1:1 and nominates none.
                "video.shots": _lane(
                    "video.shots",
                    queryable_fields=("shotIndex", "shotType", "syncPop"),
                    text_fields=(),
                ),
            }
        )
        assert projection.indexed_namespaces() == (
            "appearances.people",
            "audio.speaker-turns",
            "audio.transcript",
        )
        assert len(projection.eligible_namespaces()) == 4

    def test_appearances_people_is_indexed_which_the_old_allowlist_withheld(self):
        """This is the phase's proof: no mapping change, only the gate."""
        people = _lane("appearances.people", text_fields=("label", "notes"))
        assert people.is_indexed is True


class TestUnknownIsNotNotIndexed:
    def test_an_unknown_namespace_raises_rather_than_defaulting(self):
        """Both defaults are silent and corpus-wide.

        "Index nothing" empties search; "index everything" floods it with shots.
        Neither is a state an operator would notice, so neither is allowed.
        """
        projection = NamespaceEligibilityProjection(entries={"audio.transcript": _lane()})
        with pytest.raises(NamespaceEligibilityUnknown, match="refusing to guess"):
            projection.is_indexed("something.new")

    def test_the_empty_projection_raises_for_every_namespace(self):
        with pytest.raises(NamespaceEligibilityUnknown):
            EMPTY_ELIGIBILITY.is_indexed("audio.transcript")

    def test_a_recorded_but_unqueryable_lane_answers_false_rather_than_raising(self):
        """Recorded-and-not-indexed is a DIFFERENT state from never-heard-of.

        The first is an answer with a reason; the second is an absence of
        information. Conflating them would hide a projection that never ran.
        """
        projection = NamespaceEligibilityProjection(
            entries={"empty.lane": _lane("empty.lane", queryable_fields=(), text_fields=())}
        )
        assert projection.is_indexed("empty.lane") is False


class TestWhatDisqualifiesALane:
    @pytest.mark.parametrize(
        ("kwargs", "expected_fragment"),
        [
            ({"grain": "whole"}, "not 'asset'/'segment'"),
            ({"scope": "entity"}, "not 'asset'/'segment'"),
            ({"status": "withdrawn"}, "status is 'withdrawn'"),
            ({"is_output_contract": True}, "output contract"),
            ({"queryable_fields": ()}, "no queryable field"),
            ({"text_fields": ()}, "no text_fields"),
        ],
    )
    def test_each_disqualification_names_itself(self, kwargs, expected_fragment):
        """The skip must be EXPLAINABLE.

        The allowlist logged "outside the projected set", which named no cause and
        pointed at no fix — an operator could not tell a withdrawn lane from a lane
        that simply was never on the list.
        """
        lane = _lane(**kwargs)
        assert lane.is_indexed is False
        assert expected_fragment in (lane.why_not_indexed() or "")

    def test_an_output_contract_is_never_indexed_even_with_text(self):
        """A contract constrains what a producer may emit; it stores nothing.

        So there are no rows to index, and a lane for one would be an empty
        promise — the same reason ``hosts_versioned_metadata`` refuses to mint it.
        """
        contract = _lane("track-cue-observation-schema", is_output_contract=True)
        assert contract.is_eligible is False
        assert contract.is_indexed is False


class TestGainingATextFieldNeedsNoCodeChange:
    def test_a_lane_becomes_indexed_the_day_its_mapping_gains_a_text_leaf(self):
        """SPEC 7.4's promise, asserted on the block publish path.

        The ONLY difference between these two entries is the published mapping. No
        allowlist edit, no deploy.
        """
        before = eligibility_from_block_publish(
            namespace="video.shots",
            plane="segment",
            revision=1,
            mapping={"properties": {"shotType": {"type": "keyword"}}},
            queryable_fields=["shotType"],
        )
        after = eligibility_from_block_publish(
            namespace="video.shots",
            plane="segment",
            revision=2,
            mapping={"properties": {"shotType": {"type": "keyword"}, "summary": {"type": "text"}}},
            queryable_fields=["shotType", "summary"],
        )
        assert before.is_eligible is True and before.is_indexed is False
        assert after.is_indexed is True


class TestTheSearchableFlagCannotBeTheGate:
    def test_every_seeded_lane_declares_searchable_label_and_notes(self):
        """Why ``text_fields`` is the discriminator and ``searchable`` is not.

        ``_SEGMENT_DEFAULTS`` injects ``label`` and ``notes`` as
        ``searchable=True`` into EVERY seeded segment schema, ``video.shots``
        included. A gate keyed on "declares a searchable field" is therefore true
        of every lane that exists and can never exclude anything.

        Both lanes below carry the injected pair as queryable. Only the authored
        policy tells them apart.
        """
        injected = ("confidence", "label", "notes")
        transcript = _lane(
            "audio.transcript", queryable_fields=injected, text_fields=("label", "notes")
        )
        shots = _lane(
            "video.shots",
            queryable_fields=(*injected, "shotType"),
            text_fields=(),
        )
        assert "label" in transcript.queryable_fields
        assert "label" in shots.queryable_fields
        assert transcript.is_indexed is True
        assert shots.is_indexed is False


# ---------------------------------------------------------------------------
# V2 — a block publish states a mapping, not a text_fields list
# ---------------------------------------------------------------------------


class TestTheV2BuilderReadsTheMappingRatherThanADeclaration:
    """A V1 publish carries an authored ``textFields`` list. A V2 block carries none: a field
    declares a type and a capability, and the physical mapping is DERIVED from that. So the V2
    equivalent of "this lane has a retrieval text surface" is a property of the mapping."""

    def test_an_analyzed_leaf_makes_the_lane_indexed(self):
        entry = eligibility_from_block_publish(
            namespace="scenes.mood",
            plane="segment",
            revision=1_000_000,
            mapping={"properties": {"mood": {"type": "text"}}},
            queryable_fields=["mood"],
        )
        assert entry.is_segment_lane is True
        assert entry.is_eligible is True
        assert entry.is_indexed is True
        assert entry.text_fields == ("mood",)

    def test_a_keyword_only_mapping_is_eligible_but_not_indexed(self):
        """No lexical channel can match a keyword, so the lane's rows could only ever narrow a
        candidate set they can never join."""
        entry = eligibility_from_block_publish(
            namespace="marketing.campaign",
            plane="segment",
            revision=1_000_000,
            mapping={"properties": {"region": {"type": "keyword"}}},
            queryable_fields=["region"],
        )
        assert entry.is_eligible is True
        assert entry.is_indexed is False

    def test_a_declared_capability_cannot_override_the_mapping(self):
        """The mapping is what the index can actually serve. A field the author declared
        free-text but that generated a keyword is not a retrieval surface."""
        entry = eligibility_from_block_publish(
            namespace="scenes.mood",
            plane="segment",
            revision=1_000_000,
            mapping={"properties": {"mood": {"type": "keyword"}}},
            queryable_fields=["mood"],
        )
        assert entry.text_fields == ()
        assert entry.is_indexed is False

    def test_an_asset_plane_block_is_not_a_segment_lane(self):
        entry = eligibility_from_block_publish(
            namespace="marketing.campaign",
            plane="asset",
            revision=1_000_000,
            mapping={"properties": {"region": {"type": "text"}}},
            queryable_fields=["region"],
        )
        assert entry.is_segment_lane is False
        assert entry.is_eligible is False
        assert "not 'asset'/'segment'" in entry.why_not_indexed()

    def test_a_block_is_never_an_output_contract(self):
        """Output contracts are a V1 schema kind; V2 replaced them with node manifests, which
        mint no namespace at all."""
        entry = eligibility_from_block_publish(
            namespace="scenes.mood",
            plane="segment",
            revision=1_000_000,
            mapping={"properties": {"mood": {"type": "text"}}},
            queryable_fields=["mood"],
        )
        assert entry.is_output_contract is False

    def test_no_queryable_field_is_explainable_rather_than_unknown(self):
        entry = eligibility_from_block_publish(
            namespace="scenes.mood",
            plane="segment",
            revision=1_000_000,
            mapping={},
            queryable_fields=[],
        )
        assert entry.is_eligible is False
        assert entry.why_not_indexed() == "the namespace declares no queryable field"


class TestAnalyzedLeaves:
    def test_nested_objects_are_descended(self):
        """A block's fields may be one level down or several depending on how the namespace was
        authored; stopping at the first level would report a lane with only nested text as
        having no text surface."""
        mapping = {
            "properties": {
                "scene": {"properties": {"mood": {"type": "text"}}},
                "region": {"type": "keyword"},
            }
        }
        assert analyzed_leaves(mapping) == ("scene.mood",)

    def test_a_text_fields_subfield_is_not_a_second_surface(self):
        """A sub-field is the same field indexed a second way, so counting it would double the
        reported surface for one authored field."""
        mapping = {
            "properties": {"mood": {"type": "text", "fields": {"keyword": {"type": "keyword"}}}}
        }
        assert analyzed_leaves(mapping) == ("mood",)

    def test_leaves_are_sorted(self):
        mapping = {"properties": {"z": {"type": "text"}, "a": {"type": "text"}}}
        assert analyzed_leaves(mapping) == ("a", "z")

    @pytest.mark.parametrize("empty", [None, {}, {"properties": None}, {"properties": []}])
    def test_a_mapping_with_no_properties_has_no_leaves(self, empty):
        assert analyzed_leaves(empty) == ()
