"""The ``segment`` block carried on ``SchemaVersionPublished``.

This block is what lets the Asset Service decide whether a lane's segments belong
in the search index without reading the Schema Service back. Two claims matter:

1. ``textFields`` comes from the POLICY, not from the fields' ``searchable`` flag —
   because ``_SEGMENT_DEFAULTS`` injects searchable ``label``/``notes`` into every
   seeded segment schema, so a searchable-derived gate can never withhold a lane;
2. a stored-only field does not make an otherwise-unqueryable lane look queryable.

"""

from __future__ import annotations

from domain.granularity_policy import GranularityPolicy, segment_event_block


def _field(name: str, **flags: object) -> dict[str, object]:
    """A wire-shaped field record. Defaults mirror ``FieldDefinition``'s."""
    base: dict[str, object] = {
        "name": name,
        "keyword_eligible": "none",
        "facet_eligible": False,
        "inline_filter_eligible": False,
        "value_suggest_eligible": False,
        "searchable": False,
        "filterable": False,
        "sortable": False,
    }
    base.update(flags)
    return base


#: What the type seeder injects into EVERY segment schema (``_SEGMENT_DEFAULTS``).
_INJECTED = [
    _field("label", searchable=True),
    _field("confidence", filterable=True),
    _field("notes", searchable=True),
]


class TestTheQueryableGate:
    def test_a_stored_only_field_is_not_queryable(self):
        """Otherwise a lane of inert fields would read as eligible.

        Eligibility means "some clause could target this lane". A field no clause
        can reach must not contribute to that.
        """
        block = segment_event_block(fields=[_field("internalRef"), _field("rawBlob")], policy=None)
        assert block["queryableFields"] == []

    def test_any_single_capability_is_enough(self):
        """The gate asks "could ANY clause target this", so one yes answers it."""
        for flag in (
            {"searchable": True},
            {"filterable": True},
            {"sortable": True},
            {"facet_eligible": True},
            {"inline_filter_eligible": True},
            {"value_suggest_eligible": True},
            {"keyword_eligible": "fullText"},
            {"keyword_eligible": "exactOnly"},
        ):
            block = segment_event_block(fields=[_field("f", **flag)], policy=None)
            assert block["queryableFields"] == ["f"], flag

    def test_names_are_sorted_so_two_projections_of_one_publish_match(self):
        block = segment_event_block(
            fields=[_field("zeta", searchable=True), _field("alpha", searchable=True)],
            policy=None,
        )
        assert block["queryableFields"] == ["alpha", "zeta"]

    def test_model_objects_and_wire_dicts_read_identically(self):
        """The seeder calls this with one shape and the route with the other."""

        class _Obj:
            name = "speaker"
            keyword_eligible = "fullText"
            searchable = True
            filterable = True
            sortable = False
            facet_eligible = False
            inline_filter_eligible = False
            value_suggest_eligible = False

        from_obj = segment_event_block(fields=[_Obj()], policy=None)
        from_dict = segment_event_block(
            fields=[
                _field("speaker", keyword_eligible="fullText", searchable=True, filterable=True)
            ],
            policy=None,
        )
        assert from_obj["queryableFields"] == from_dict["queryableFields"] == ["speaker"]


class TestTheTextGateComesFromThePolicy:
    def test_a_policy_with_text_fields_yields_them(self):
        block = segment_event_block(
            fields=_INJECTED,
            policy=GranularityPolicy(
                enabled=True,
                target_duration_ms=20_000,
                text_fields=["notes", "label"],
            ),
        )
        assert block["textFields"] == ["label", "notes"]

    def test_no_policy_yields_no_text_fields_despite_searchable_label_and_notes(self):
        """``video.shots`` today, and the crux of the whole design.

        The lane declares searchable ``label`` and ``notes`` because the seeder
        injects them into every segment schema. It is still not indexed, because it
        nominates no field as a retrieval text surface. A gate keyed on
        ``searchable`` would have admitted it — and every other lane — always.
        """
        block = segment_event_block(fields=_INJECTED, policy=None)
        assert "label" in block["queryableFields"]
        assert "notes" in block["queryableFields"]
        assert block["textFields"] == []

    def test_a_disabled_policy_can_still_nominate_text(self):
        """Coalescing and text-surface are independent decisions.

        A 1:1 lane still assembles its phrase surface from ``text_fields``, so
        ``enabled=False`` must not imply "no text". Tying them would silently
        un-index any future 1:1 lane that has real text — the exact silent
        emptiness this design removes.
        """
        block = segment_event_block(
            fields=[*_INJECTED, _field("summary", searchable=True)],
            policy=GranularityPolicy(enabled=False, text_fields=["summary"]),
        )
        assert block["textFields"] == ["summary"]


class TestTheOutputContractFlag:
    def test_a_contract_is_marked_so_the_consumer_can_refuse_it(self):
        block = segment_event_block(fields=_INJECTED, policy=None, is_output_contract=True)
        assert block["isOutputContract"] is True

    def test_a_storage_schema_is_not(self):
        block = segment_event_block(fields=_INJECTED, policy=None)
        assert block["isOutputContract"] is False


class TestTheFourSeededLanes:
    """End-to-end shape check against what the type seeder actually declares."""

    def test_the_three_coalescing_lanes_are_indexable_and_shots_is_not(self):
        transcript = segment_event_block(
            fields=[
                *_INJECTED,
                _field("speaker", searchable=True, filterable=True),
                _field("language", filterable=True),
                _field("translated", filterable=True),
            ],
            policy=GranularityPolicy(
                enabled=True, target_duration_ms=20_000, text_fields=["label", "notes"]
            ),
        )
        shots = segment_event_block(
            fields=[
                *_INJECTED,
                _field("shotIndex", filterable=True, sortable=True),
                _field("shotType", filterable=True),
                _field("syncPop", filterable=True),
                _field("flashFrame", filterable=True),
                _field("recurrenceGroup", filterable=True),
            ],
            policy=None,
        )
        # Both are queryable, so both are ELIGIBLE.
        assert transcript["queryableFields"] and shots["queryableFields"]
        # Only one nominates a retrieval text surface, so only one is INDEXED.
        assert transcript["textFields"] == ["label", "notes"]
        assert shots["textFields"] == []


class TestTheCatalogLanesProduceABlock:
    """Run the real seeded catalog through the real builder.

    The legacy type seeder that emitted this block on its own ``SchemaVersionPublished`` is
    gone; the lanes it seeded are catalog blocks now, so
    the split is asserted over those.
    """

    def test_every_seeded_segment_lane_produces_a_usable_block(self):
        from domain.catalog import SYSTEM_BLOCKS, field_by_id

        segments = [b for b in SYSTEM_BLOCKS if str(b.plane) == "segment"]
        assert segments

        indexed, eligible_only = [], []
        for lane in segments:
            block = segment_event_block(
                fields=[field_by_id(field_id) for field_id in lane.field_ids],
                policy=lane.granularity_policy,
            )
            # Every seeded lane is queryable — they all carry the injected defaults.
            assert block["queryableFields"], lane.namespace
            (indexed if block["textFields"] else eligible_only).append(lane.namespace)

        # The coalescing lanes index; the lanes whose source grain IS their retrieval grain
        # are eligible only. This is the split the deleted two-namespace allowlist got wrong
        # in both directions.
        assert sorted(indexed) == [
            "appearances.people",
            "audio.speaker-turns",
            "audio.transcript",
            # Subtitles reuse the transcript policy verbatim, so they inherit its
            # text_fields and land on the indexed side.
            "text.subtitles",
        ]
        assert "video.shots" in eligible_only
        assert all(ns == "video.shots" or ns.startswith("reframe.crop.") for ns in eligible_only), (
            eligible_only
        )
