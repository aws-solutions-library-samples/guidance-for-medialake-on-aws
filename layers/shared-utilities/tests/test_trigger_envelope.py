"""The canonical trigger envelope's SUBJECT model (trigger-output/3).

A subject is a platform ``Ref`` — an asset, an entity, or an asset segment (asset + extent)
— carrying optional provenance and a metadata selection beside it. These pin:

* the shorthand producers (``subject_asset_ids`` / ``subject_entity_ids``) emit exactly the
  ``Ref`` wire shape, so a shipped connector needs no change to be a /3 producer;
* ``subject_ids`` means ASSET ids — assets and asset segments, which belong to an asset —
  and never an entity, because every existing caller reads it that way;
* a subject must name SOMETHING, must name ONE thing, and must carry no location: the
  guards that drop an assetless ``ObjectIngested`` and refuse a leaked URI still fire, in
  the same words;
* a /2 producer (a subject without ``kind``) is refused by name, so a missed migration is a
  message rather than a silent misread.
"""

from __future__ import annotations

import pytest
from shared_utilities.refs import SubjectInput, parse_subject_input
from shared_utilities.trigger_envelope import (
    SUBJECT_REF_KEYS,
    TRIGGER_OUTPUT_SCHEMA,
    OriginKind,
    TriggerEnvelopeError,
    build_envelope,
    parse_envelope,
    require_subject,
    subject_asset_ids,
    subject_entity_ids,
    subject_ids,
    subject_inputs,
    subject_refs,
    subject_segment_refs,
)

ASSET = "01a08f1bfeaf_226ea97843c4"
ENTITY = "entity-2cec58b3-44e2-4063-9e16-9823bc1b3872"
SEGMENT = {
    "kind": "asset_segment",
    "assetId": ASSET,
    "extent": {
        "kind": "time_range",
        "timeRange": {"start_time": {"value": 80, "rate": 1}, "duration": {"value": 25, "rate": 1}},
    },
}


class TestBuild:
    def test_an_asset_subject_is_a_ref(self):
        env = build_envelope(origin=OriginKind.SERVICE_EVENT, subject_asset_ids=[ASSET])
        assert env["schema"] == TRIGGER_OUTPUT_SCHEMA == "trigger-output/3"
        assert env["subject"] == {"kind": "asset", "assetId": ASSET}
        assert env["subjects"] == [{"kind": "asset", "assetId": ASSET}]
        assert subject_ids(parse_envelope(env)) == [ASSET]
        assert subject_asset_ids(env) == [ASSET]
        assert subject_entity_ids(env) == []

    def test_an_entity_subject_is_a_ref(self):
        env = build_envelope(origin=OriginKind.SERVICE_EVENT, subject_entity_ids=[ENTITY])
        assert env["subject"] == {"kind": "entity", "entityId": ENTITY}
        parse_envelope(env)
        assert subject_entity_ids(env) == [ENTITY]
        # An entity is NOT an asset, and asset-shaped code must not be handed one.
        assert subject_ids(env) == []

    def test_an_asset_segment_subject_with_provenance_and_versions(self):
        subject = {
            **SEGMENT,
            "provenance": [{"namespace": "editorial.stories", "version": 7, "rowId": "seg-3"}],
            "metadata": {"versions": {"editorial.stories": 7, "audio.transcript": 4}},
        }
        env = build_envelope(origin=OriginKind.RUN_GROUP, subjects=[subject])
        parse_envelope(env)
        wire = env["subject"]
        assert wire["kind"] == "asset_segment" and wire["assetId"] == ASSET
        assert wire["extent"]["kind"] == "time_range"
        assert wire["provenance"][0]["rowId"] == "seg-3"
        assert wire["metadata"]["versions"] == {"editorial.stories": 7, "audio.transcript": 4}
        # Belongs to its asset for every asset-shaped reader…
        assert subject_ids(env) == [ASSET]
        # …but is not a WHOLE asset.
        assert subject_asset_ids(env) == []
        assert [r.asset_id for r in subject_segment_refs(env)] == [ASSET]
        parsed = subject_inputs(env)[0]
        assert isinstance(parsed, SubjectInput) and parsed.metadata is not None
        assert parsed.metadata.versions == {"editorial.stories": 7} | {"audio.transcript": 4}

    def test_a_parsed_subject_input_is_accepted_directly(self):
        env = build_envelope(
            origin=OriginKind.MANUAL,
            subjects=[parse_subject_input({"ref": {"kind": "asset", "assetId": ASSET}})],
        )
        assert env["subject"] == {"kind": "asset", "assetId": ASSET}

    def test_order_is_subjects_then_assets_then_entities(self):
        env = build_envelope(
            origin=OriginKind.MANUAL,
            subjects=[SEGMENT],
            subject_asset_ids=[ASSET],
            subject_entity_ids=[ENTITY],
        )
        assert [s["kind"] for s in subject_refs(env)] == ["asset_segment", "asset", "entity"]

    def test_no_subject_at_all_stays_expressible_and_empty(self):
        env = build_envelope(origin=OriginKind.SCHEDULE)
        assert env["subject"] is None
        assert env["subjects"] == []
        assert subject_ids(env) == [] and subject_entity_ids(env) == []


class TestParse:
    def test_a_subject_naming_nothing_is_refused(self):
        """The assetless-ObjectIngested guard, in its general form."""
        env = build_envelope(origin=OriginKind.CONNECTOR)
        env["subjects"] = [{}]
        env["subject"] = {}
        with pytest.raises(TriggerEnvelopeError, match="must carry one of"):
            parse_envelope(env)

    def test_a_subject_naming_two_things_is_refused(self):
        env = build_envelope(origin=OriginKind.MANUAL)
        env["subjects"] = [{"assetId": ASSET, "entityId": ENTITY}]
        env["subject"] = env["subjects"][0]
        with pytest.raises(TriggerEnvelopeError, match="exactly one thing"):
            parse_envelope(env)

    def test_a_trigger_output_2_subject_is_refused_by_name(self):
        """A subject with an id and no `kind` is a /2 producer that missed the migration."""
        env = build_envelope(origin=OriginKind.MANUAL)
        env["subjects"] = [{"assetId": ASSET}]
        env["subject"] = env["subjects"][0]
        with pytest.raises(TriggerEnvelopeError, match="trigger-output/2 producer"):
            parse_envelope(env)

    @pytest.mark.parametrize("leak", ["uri", "s3_uri", "storageLocation", "bucket"])
    def test_a_location_on_the_subject_is_still_refused(self, leak):
        """The rule the schema exists for: a subject is a REFERENCE, never a location."""
        env = build_envelope(origin=OriginKind.MANUAL, subject_entity_ids=[ENTITY])
        env["subjects"][0][leak] = "s3://bucket/key"
        env["subject"] = env["subjects"][0]
        with pytest.raises(TriggerEnvelopeError, match="a subject is a REFERENCE"):
            parse_envelope(env)

    def test_a_namespace_smuggled_onto_a_segment_subject_is_refused(self):
        """Provenance is not identity — it goes in `provenance`, never on the ref."""
        env = build_envelope(origin=OriginKind.MANUAL, subjects=[SEGMENT])
        env["subjects"][0]["namespace"] = "editorial.stories"
        env["subject"] = env["subjects"][0]
        with pytest.raises(TriggerEnvelopeError, match="provenance is not identity"):
            parse_envelope(env)

    def test_a_zero_length_segment_is_refused(self):
        bad = {
            "kind": "asset_segment",
            "assetId": ASSET,
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 1, "rate": 1},
                    "duration": {"value": 0, "rate": 1},
                },
            },
        }
        with pytest.raises(TriggerEnvelopeError, match="invalid subject"):
            build_envelope(origin=OriginKind.MANUAL, subjects=[bad])

    def test_the_schema_marker_is_still_required(self):
        env = build_envelope(origin=OriginKind.MANUAL, subject_entity_ids=[ENTITY])
        env["schema"] = "trigger-output/2"
        with pytest.raises(TriggerEnvelopeError, match="unsupported trigger envelope schema"):
            parse_envelope(env)


class TestRequireSubject:
    def test_it_means_an_asset_and_says_so_when_there_is_none(self):
        entity_only = build_envelope(origin=OriginKind.SERVICE_EVENT, subject_entity_ids=[ENTITY])
        with pytest.raises(TriggerEnvelopeError, match="require a subject asset"):
            require_subject(entity_only)
        assert require_subject(build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=[ASSET]))

    def test_an_asset_segment_satisfies_it_with_its_owning_asset(self):
        env = build_envelope(origin=OriginKind.RUN_GROUP, subjects=[SEGMENT])
        assert require_subject(env) == ASSET


def test_the_ref_keys_are_the_single_source_of_truth():
    """One id key per kind; `extent` rides beside `assetId` on a segment."""
    assert SUBJECT_REF_KEYS == ("assetId", "entityId")
