"""The OMC-JSON import plan (``domain/omc_import.py``) — pure, no table.

The conformance fixture is ``qa/fixtures/omc-example/example-feature.omc.json``: a
synthetic production built in the shapes of the MovieLabs OMC-JSON v2.8 example
productions (top-level arrays per class, Context blocks mixing full objects and bare
references, Depictions embedded on the narrative side naming their depicter by
identifier only). It uses no real names.

"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from domain.omc_import import (
    CONTEXT_RULES,
    ENTITY_TYPE_FOR_OMC,
    MAX_MINT_KEY_LENGTH,
    plan_import,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
FIXTURE = REPO_ROOT / "qa" / "fixtures" / "omc-example" / "example-feature.omc.json"
CATALOG_FIELDS = REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog" / "fields.json"
TEMPLATE_SCHEMAS = REPO_ROOT / "extensions" / "templates" / "resources" / "schemas"

V = "https://movielabs.com/omc/json/schema/v2.8"
S = "test"


def _id(value: str, *extra: tuple[str, str]) -> list[dict[str, str]]:
    ids = [{"identifierScope": S, "identifierValue": value}]
    ids += [{"identifierScope": scope, "identifierValue": v} for scope, v in extra]
    return ids


def _ref(value: str) -> dict:
    return {"identifier": _id(value)}


def _obj(entity_type: str, value: str, **fields) -> dict:
    return {"schemaVersion": V, "entityType": entity_type, "identifier": _id(value), **fields}


def _context(**relations) -> list[dict]:
    return [{"schemaVersion": V, "entityType": "Context", "identifier": _id("cxt"), **relations}]


def _by_key(plan):
    return {entity.key[1]: entity for entity in plan.entities}


def _links(plan):
    return {(link.relationship_type, link.source[1], link.target[1]) for link in plan.links}


@pytest.fixture(scope="module")
def fixture_plan():
    return plan_import(json.loads(FIXTURE.read_text(encoding="utf-8")))


class TestTheConformanceFixture:
    def test_every_described_thing_becomes_one_entity_of_its_type(self, fixture_plan):
        types = Counter(entity.entity_type_id for entity in fixture_plan.entities)
        assert types == {
            "feature": 1,
            "narrative-scene": 4,
            "production-scene": 5,
            "narrative-location": 2,
            # The production's record of each place, not a general location.
            "production-location": 4,
            "character": 4,
            # The four contributors who portray a character; the director is linked
            # to nothing the import writes, so it is not minted.
            "person": 4,
            # Tier 2: the porch lantern and the kettle, and a raincoat.
            "narrative-object": 2,
            "narrative-wardrobe": 1,
        }
        assert fixture_plan.problems == []

    def test_relationships_land_on_their_contracts_once_each(self, fixture_plan):
        contracts = Counter(link.relationship_type for link in fixture_plan.links)
        # The fixture states features/featuresIn — and needs/neededBy — from both ends;
        # each pair is ONE link.
        assert contracts == {
            "part-of-production": 4,
            "features-character": 6,
            "set-in": 4,
            "represents": 5,
            "uses-location": 5,
            "depicts": 7,
            "features-object": 2,
            "features-wardrobe": 1,
            "wardrobe-for": 1,
            "needed-by": 1,
        }
        assert fixture_plan.references == []
        assert fixture_plan.skipped_links == []

    def test_one_story_place_is_depicted_by_each_real_place_that_stood_in_for_it(
        self, fixture_plan
    ):
        depicts = {
            (link.source[1], link.metadata.get("description"))
            for link in fixture_plan.links
            if link.relationship_type == "depicts" and link.target[1] == "nloc/lantern-house"
        }
        assert depicts == {
            ("loc/maple-exterior", "house exterior and driveway"),
            ("loc/stage-12", "kitchen interior set"),
        }

    def test_what_is_not_imported_is_counted_not_dropped(self, fixture_plan):
        assert fixture_plan.unmapped == {
            "CreativeWork.contributor.Participant": 5,
            "ProductionScene.uses.Asset": 3,
        }

    def test_the_story_s_objects_and_wardrobe_join_their_scenes_and_character(self, fixture_plan):
        assert {
            ("features-object", "nscn/001", "nprp/lantern"),
            ("features-object", "nscn/002", "nprp/kettle"),
            ("features-wardrobe", "nscn/001", "nwrd/ada-raincoat"),
            # Each in its contract's direction, whichever end OMC stated it from.
            ("wardrobe-for", "nwrd/ada-raincoat", "chr/ada"),
            ("needed-by", "nprp/lantern", "chr/ada"),
        } <= _links(fixture_plan)
        entities = _by_key(fixture_plan)
        assert entities["nprp/lantern"].metadata == {
            "description": (
                "The brass lantern that hangs by the front door; Ada lights it on arrival."
            ),
            "objectType": "prop",
            "quantity": 1,
            "size": "hand-held",
        }
        # A count written as text is read as the count.
        assert entities["nprp/kettle"].metadata["quantity"] == 2
        assert entities["nprp/kettle"].metadata["objectType"] == "set-dressing"
        assert entities["nwrd/ada-raincoat"].entity_type_id == "narrative-wardrobe"

    def test_fields_map_onto_the_package_types(self, fixture_plan):
        entities = _by_key(fixture_plan)
        feature = entities["cw/example-feature"]
        # The release title, not the working title, names it; the other is an alias.
        assert feature.name == "Example Feature"
        assert feature.aliases == ("Project Lantern",)
        assert feature.metadata["runtimeMinutes"] == 92
        assert feature.external_ids == {
            "example-studio": "cw/example-feature",
            "example-registry": "EXR-0001",
        }

        scene = entities["nscn/001"]
        # Top-level fields win over the CreativeWork's embedded copy, which carries
        # only a name and a number.
        assert scene.metadata == {
            "sceneNumber": "1",
            "sceneName": "Arrival",
            "synopsis": "Ada arrives at the house after dark; Biscuit is first to greet her.",
            "slugline": "EXT - NIGHT",
            "intExt": "EXT",
            "timeOfDay": "NIGHT",
        }

        place = entities["loc/stage-12"]
        assert place.entity_type_id == "production-location"
        assert place.metadata["coordinates"] == {"lat": 44.05, "lon": -123.02}
        assert place.metadata["countryCode"] == "US"
        assert place.metadata["address"] == "100 Sample Lane, Springfield, OR, 97477, US"

        house = entities["nloc/lantern-house"]
        assert house.metadata["scriptName"] == "Lantern Family House"

        dog = entities["chr/biscuit"]
        assert dog.metadata["species"] == "Dog"

    def test_a_bare_depicter_reference_takes_its_fields_from_the_contributor_list(
        self, fixture_plan
    ):
        performer = _by_key(fixture_plan)["ptc/performer-1"]
        assert performer.entity_type_id == "person"
        assert performer.name == "Example Performer One"
        assert ("depicts", "ptc/performer-1", "chr/ada") in _links(fixture_plan)

    def test_mint_keys_are_namespaced_identifiers(self, fixture_plan):
        assert _by_key(fixture_plan)["chr/ada"].mint_key == "omc:example-studio:chr/ada"


class TestIdentity:
    def test_identifiers_listed_together_name_one_thing(self):
        plan = plan_import(
            [
                {**_obj("Character", "chr/a"), "identifier": _id("chr/a", ("other", "X-1"))},
                _obj(
                    "NarrativeScene",
                    "nscn/1",
                    sceneNumber="1",
                    Context=_context(
                        features={
                            "Character": [
                                {
                                    "identifier": [
                                        {"identifierScope": "other", "identifierValue": "X-1"}
                                    ]
                                }
                            ]
                        }
                    ),
                ),
            ]
        )
        assert [e.key for e in plan.entities if e.entity_type_id == "character"] == [(S, "chr/a")]
        assert _links(plan) == {("features-character", "nscn/1", "chr/a")}

    def test_an_embedded_object_is_minted_when_something_links_to_it(self):
        plan = plan_import(
            [
                _obj(
                    "NarrativeScene",
                    "nscn/1",
                    Context=_context(
                        features={
                            "Character": [
                                _obj("Character", "chr/a", characterName={"fullName": "Ada"})
                            ]
                        }
                    ),
                )
            ]
        )
        assert _by_key(plan)["chr/a"].name == "Ada"

    def test_an_embedded_object_nothing_links_to_is_not_minted(self):
        plan = plan_import(
            [
                _obj(
                    "CreativeWork",
                    "cw/1",
                    creativeWorkTitle=[{"titleName": "W", "titleType": "release"}],
                    Context=_context(
                        contributor={"Participant": [_obj("Participant", "ptc/1", name="Someone")]}
                    ),
                )
            ]
        )
        assert [e.key[1] for e in plan.entities] == ["cw/1"]
        assert plan.unmapped == {"CreativeWork.contributor.Participant": 1}

    def test_a_reference_described_nowhere_is_left_for_the_tenant(self):
        plan = plan_import(
            [
                _obj(
                    "NarrativeScene",
                    "nscn/1",
                    Context=_context(features={"NarrativeLocation": [_ref("nloc/1")]}),
                )
            ]
        )
        assert [(r.key, r.omc_class) for r in plan.references] == [
            ((S, "nloc/1"), "NarrativeLocation")
        ]
        assert _links(plan) == {("set-in", "nscn/1", "nloc/1")}

    def test_an_object_without_an_identifier_is_refused(self):
        plan = plan_import([{"schemaVersion": V, "entityType": "Character", "characterName": "A"}])
        assert plan.entities == []
        assert "no identifier" in plan.problems[0].message

    def test_an_identifier_too_long_for_a_mint_key_is_refused_with_its_links(self):
        long_value = "x" * MAX_MINT_KEY_LENGTH
        plan = plan_import(
            [
                _obj("Character", long_value, characterName="A"),
                _obj(
                    "NarrativeScene",
                    "nscn/1",
                    Context=_context(features={"Character": [_ref(long_value)]}),
                ),
            ]
        )
        assert [e.key[1] for e in plan.entities] == ["nscn/1"]
        assert plan.links == []
        assert plan.skipped_links[0].reason.startswith("one end could not be imported")

    def test_one_identifier_claimed_by_two_classes_is_reported(self):
        plan = plan_import(
            [_obj("Character", "same", characterName="A"), _obj("NarrativeScene", "same")]
        )
        assert len(plan.entities) == 1
        assert "names a Character and a NarrativeScene" in plan.problems[0].message


class TestDepictions:
    def test_an_embedded_depiction_names_the_holder_as_what_is_depicted(self):
        plan = plan_import(
            [
                _obj(
                    "NarrativeLocation",
                    "nloc/1",
                    name="House",
                    Depiction=[
                        {
                            "depictionType": "depiction",
                            "Depicter": _ref("loc/1"),
                            "description": "exteriors",
                        }
                    ],
                ),
                _obj("ProductionLocation", "loc/1", name="Street"),
            ]
        )
        [link] = plan.links
        assert (link.relationship_type, link.source[1], link.target[1]) == (
            "depicts",
            "loc/1",
            "nloc/1",
        )
        assert link.metadata == {"description": "exteriors"}
        assert link.omc_depiction_type == "depiction"

    def test_a_depiction_held_by_the_depicter_names_what_it_depicts(self):
        plan = plan_import(
            [
                _obj(
                    "ProductionLocation",
                    "loc/1",
                    name="Street",
                    Depiction=[{"Depicts": _ref("nloc/1")}],
                ),
                _obj("NarrativeLocation", "nloc/1", name="House"),
            ]
        )
        assert _links(plan) == {("depicts", "loc/1", "nloc/1")}

    def test_a_free_standing_depiction_needs_both_ends(self):
        plan = plan_import(
            [
                {
                    "schemaVersion": V,
                    "entityType": "Depiction",
                    "Depicter": _ref("loc/1"),
                    "Depicts": _ref("nloc/1"),
                },
                {"schemaVersion": V, "entityType": "Depiction", "Depicts": _ref("nloc/1")},
                _obj("ProductionLocation", "loc/1", name="Street"),
                _obj("NarrativeLocation", "nloc/1", name="House"),
            ]
        )
        assert _links(plan) == {("depicts", "loc/1", "nloc/1")}
        assert "does not name both" in plan.problems[0].message

    def test_an_asset_depicter_is_skipped_with_a_reason(self):
        plan = plan_import(
            [
                _obj(
                    "Character",
                    "chr/1",
                    characterName="A",
                    Depiction=[{"Depicter": {"Asset": [_obj("Asset", "ast/1", name="model")]}}],
                )
            ]
        )
        assert plan.links == []
        assert (
            plan.skipped_links[0].reason == "one end is a Asset, which this import does not create"
        )

    def test_an_organisation_participant_is_never_minted_as_a_person(self):
        organisation = _obj(
            "Participant", "ptc/1", name="A Studio", ParticipantSC={"entityType": "Organization"}
        )
        plan = plan_import(
            [
                organisation,
                _obj(
                    "Character", "chr/1", characterName="A", Depiction=[{"Depicter": _ref("ptc/1")}]
                ),
            ]
        )
        assert [e.entity_type_id for e in plan.entities] == ["character"]
        assert plan.unmapped == {"Participant/Organization": 1}
        assert plan.skipped_links[0].reason.endswith("which this import does not create")


class TestFieldReading:
    @pytest.mark.parametrize(
        ("int_ext", "time", "expected", "warned"),
        [
            ("INT./EXT.", "MOMENTS LATER", {"intExt": "INT-EXT", "timeOfDay": "LATER"}, False),
            ("I/E", "Sunset", {"intExt": "INT-EXT", "timeOfDay": "DUSK"}, False),
            ("Est.", "night", {"intExt": "EST", "timeOfDay": "NIGHT"}, False),
            ("UNDERWATER", "NOON", {}, True),
        ],
    )
    def test_heading_parts_normalise_to_the_closed_vocabularies(
        self, int_ext, time, expected, warned
    ):
        plan = plan_import(
            [
                _obj(
                    "NarrativeScene",
                    "nscn/1",
                    sceneNumber="1",
                    slugline=[
                        {"title": "INT/EXT", "text": int_ext},
                        {"title": "time", "text": time},
                    ],
                )
            ]
        )
        [scene] = plan.entities
        assert scene.name == "Scene 1"
        assert {
            k: scene.metadata[k] for k in ("intExt", "timeOfDay") if k in scene.metadata
        } == expected
        # The heading as written always survives.
        assert scene.metadata["slugline"] == f"{int_ext} - {time}"
        assert bool(scene.warnings) is warned

    @pytest.mark.parametrize(
        ("length", "minutes"),
        [
            ("PT1H32M", 92),
            ("PT5M", 5),
            ("PT90S", 2),
            ("P1DT1M", 1441),
            ("PT0S", None),
            ("90 minutes", None),
        ],
    )
    def test_runtime_reads_iso_8601_durations(self, length, minutes):
        plan = plan_import(
            [
                _obj(
                    "CreativeWork",
                    "cw/1",
                    creativeWorkTitle=[{"titleName": "W"}],
                    approximateLength=length,
                )
            ]
        )
        assert plan.entities[0].metadata.get("runtimeMinutes") == minutes

    def test_coordinates_outside_wgs84_are_left_unset_with_a_warning(self):
        plan = plan_import(
            [
                _obj(
                    "ProductionLocation",
                    "loc/1",
                    name="Nowhere",
                    Location={
                        "address": {"country": "France"},
                        "coordinates": {"latitude": 120, "longitude": 5},
                    },
                )
            ]
        )
        [place] = plan.entities
        assert "coordinates" not in place.metadata
        # Not a two-letter code, so it is the display name, not the facet key.
        assert place.metadata["country"] == "France"
        assert "not a WGS-84 point" in place.warnings[0]

    def test_a_thing_with_no_name_is_named_after_its_identifier(self):
        plan = plan_import([_obj("NarrativeLocation", "nloc/1")])
        assert plan.entities[0].name == "NarrativeLocation nloc/1"
        assert plan.entities[0].warnings == ("has no name of its own; named after its identifier",)

    @pytest.mark.parametrize(
        ("narrative_type", "object_type"),
        [
            ("narrativeProp", "prop"),
            ("narrativeSetDressing", "set-dressing"),
            ("narrativeVehicle", "vehicle"),
            ("narrativeGreenery", "greenery"),
            ("narrativeObject", "object"),
            # Unstated is OMC-JSON's declared default, `narrativeObject`.
            (None, "object"),
        ],
    )
    def test_a_narrative_object_s_subclass_is_its_object_type(self, narrative_type, object_type):
        fields = {"name": "Thing"} | ({"narrativeType": narrative_type} if narrative_type else {})
        [thing] = plan_import([_obj("NarrativeObject", "nobj/1", **fields)]).entities
        assert (thing.entity_type_id, thing.metadata["objectType"]) == (
            "narrative-object",
            object_type,
        )
        assert thing.warnings == ()

    def test_an_unknown_narrative_type_is_left_unset_with_a_warning(self):
        [thing] = plan_import(
            [_obj("NarrativeObject", "nobj/1", name="Thing", narrativeType="narrativeHair")]
        ).entities
        assert "objectType" not in thing.metadata
        assert "narrativeType 'narrativeHair' is not one of" in thing.warnings[0]

    @pytest.mark.parametrize(
        ("quantity", "expected", "warned"),
        [
            (3, 3, False),
            ("12", 12, False),
            (4.0, 4, False),
            ("a dozen", None, True),
            (2.5, None, True),
            (-1, None, True),
            ("", None, False),
        ],
    )
    def test_quantity_is_a_whole_count_or_reported(self, quantity, expected, warned):
        [thing] = plan_import(
            [_obj("NarrativeObject", "nobj/1", name="Thing", quantity=quantity)]
        ).entities
        assert thing.metadata.get("quantity") == expected
        assert any("quantity" in w for w in thing.warnings) is warned

    @pytest.mark.parametrize(
        ("heading", "int_ext", "time"),
        [
            ("INT. LANTERN HOUSE - KITCHEN - DAY", "INT", "DAY"),
            ("INT./EXT. CAR - MOVING - NIGHT", "INT-EXT", "NIGHT"),
            ("I/E HALLWAY - CONTINUOUS", "INT-EXT", "CONTINUOUS"),
            # The last part is not a time of day, so it stays part of the setting.
            ("EXT. ROOF - NORTH SIDE", "EXT", None),
            ("EST. HARBOUR", "EST", None),
        ],
    )
    def test_a_one_line_heading_is_kept_as_written_and_its_parts_read_off_it(
        self, heading, int_ext, time
    ):
        plan = plan_import([_obj("NarrativeScene", "nscn/1", sceneNumber="1", slugline=heading)])
        [scene] = plan.entities
        assert scene.metadata["slugline"] == heading
        assert scene.metadata.get("intExt") == int_ext
        assert scene.metadata.get("timeOfDay") == time
        assert scene.warnings == ()


class TestPayloadProblems:
    def test_problems_name_their_path(self):
        plan = plan_import(["not an object", {"identifier": _id("x")}])
        assert [(p.path, p.message) for p in plan.problems] == [
            ("[0]", "is not an OMC object — skipped"),
            ("[1]", "has no entityType — skipped"),
        ]

    def test_a_foreign_schema_version_is_reported_once(self):
        stamp = "https://movielabs.com/omc/json/schema/v3.0"
        plan = plan_import(
            [
                {**_obj("NarrativeLocation", "nloc/1", name="A"), "schemaVersion": stamp},
                {**_obj("NarrativeLocation", "nloc/2", name="B"), "schemaVersion": stamp},
            ]
        )
        assert len(plan.entities) == 2
        assert [p.message for p in plan.problems] == [
            f"schemaVersion {stamp!r} is not OMC-JSON 2.x; read as 2.8"
        ]


def _catalog_tuple(field_name: str) -> tuple[str, ...]:
    """A field's closed vocabulary from the schema catalog manifest (another domain)."""
    for record in json.loads(CATALOG_FIELDS.read_text(encoding="utf-8"))["fields"]:
        if record["name"] == field_name:
            return tuple(record.get("allowed_values") or ())
    raise AssertionError(f"{field_name} not found in {CATALOG_FIELDS}")


class TestTheMappingMatchesWhatItWritesTo:
    """Cross-domain drift guards: a value the closed field would refuse, or a link the
    contract's endpoints would refuse, would fail every import of that shape."""

    def test_heading_values_are_the_catalog_vocabularies(self):
        from domain import omc_import

        assert set(omc_import._INT_EXT_SPELLINGS.values()) == set(_catalog_tuple("intExt"))
        assert _catalog_tuple("timeOfDay") == omc_import._TIME_OF_DAY

    def test_object_types_are_the_catalog_vocabulary(self):
        from domain import omc_import

        assert set(omc_import._OBJECT_TYPE_BY_NARRATIVE_TYPE.values()) == set(
            _catalog_tuple("objectType")
        )

    def test_every_context_rule_fits_its_contract_endpoints(self):
        contracts = {}
        for body_path in TEMPLATE_SCHEMAS.glob("*-relationship-type/*/body.json"):
            body = json.loads(body_path.read_text(encoding="utf-8"))
            slug = body["namespace"].split(".", 1)[1]
            version = tuple(int(part) for part in body_path.parent.name.split("."))
            if slug not in contracts or version > contracts[slug][0]:
                contracts[slug] = (version, body["relationship"])
        for (holder, _key, referenced), rule in CONTEXT_RULES.items():
            source, target = (holder, referenced) if rule.holder_is_source else (referenced, holder)
            relationship = contracts[rule.relationship_type][1]
            assert ENTITY_TYPE_FOR_OMC[source] in relationship["sourceTypes"], rule
            assert ENTITY_TYPE_FOR_OMC[target] in relationship["targetTypes"], rule
