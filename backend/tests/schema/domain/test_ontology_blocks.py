"""The platform's entity and relationship types are catalog blocks.

`person`, `location` and the four relationship types used to be seeded as legacy schema
records by their own seeder. They are now blocks in `catalog.py`, seeded by the one catalog
seeder, with kebab-case namespaces carrying their family qualifier.

The oracle is `fixtures/ontology-seeder-baseline.json`, captured from the legacy seeder
before the port (tasks.md): the field names, key policies and relationship contracts
a fresh account had. A field that went missing in the port would make an existing entity
write fail validation, and a contract that changed would change which links are legal.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.catalog import (
    CANONICAL_FIELDS,
    EMBEDDED_BLOCK_IDS,
    IDENTITY_KINDS,
    IDENTITY_LIFECYCLE_STATES,
    IDENTITY_VERIFICATION_STATES,
    ONTOLOGY_BLOCK_IDS,
    SEGMENT_BLOCK_IDS,
    SYSTEM_BLOCKS,
    CatalogBlock,
    block_by_namespace,
    field_by_id,
    field_by_name,
    profile_by_name,
)
from domain.records import RelationshipSpec
from domain.vocabulary import ONTOLOGY_NAMESPACE_PATTERN

_BASELINE = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "ontology-seeder-baseline.json").read_text(
        encoding="utf-8"
    )
)

#: Legacy type name -> block namespace. The relationship names move to kebab-case;
#: the entity names keep their spelling under the `entity.` qualifier.
_ENTITY_NAMESPACES = {
    "person": "entity.person",
    "location": "entity.location",
    "narrative-location": "entity.narrative-location",
    "character": "entity.character",
    "production-location": "entity.production-location",
}
_RELATIONSHIP_NAMESPACES = {
    "partOf": "relationship.part-of",
    "depicts": "relationship.depicts",
    "sameAs": "relationship.same-as",
    "basedIn": "relationship.based-in",
}


def _field_names(block: CatalogBlock) -> set[str]:
    return {field_by_id(fid).name for fid in block.field_ids}


class TestTheOntologyBlocksExist:
    @pytest.mark.parametrize(
        "namespace",
        [*_ENTITY_NAMESPACES.values(), *_RELATIONSHIP_NAMESPACES.values()],
    )
    def test_each_is_a_kebab_namespaced_asset_plane_block(self, namespace):
        block = block_by_namespace(namespace)
        assert block.major == 1
        assert block.plane == "asset"
        assert ONTOLOGY_NAMESPACE_PATTERN.fullmatch(block.namespace)
        assert block.scope == namespace.split(".", 1)[0]
        assert block.block_id in ONTOLOGY_BLOCK_IDS

    def test_the_ontology_id_list_is_exactly_the_nine(self):
        ontology = [b for b in SYSTEM_BLOCKS if b.scope in ("entity", "relationship")]
        assert tuple(b.block_id for b in ontology) == ONTOLOGY_BLOCK_IDS
        assert len(ONTOLOGY_BLOCK_IDS) == 9
        assert not set(ONTOLOGY_BLOCK_IDS) & set(EMBEDDED_BLOCK_IDS)
        assert not set(ONTOLOGY_BLOCK_IDS) & set(SEGMENT_BLOCK_IDS)

    def test_no_media_profile_mounts_an_ontology_block(self):
        """Ontology blocks describe entities and edges, not media; a profile mounting one
        would put person fields on every video."""
        for name in ("video", "image", "audio", "document"):
            try:
                profile = profile_by_name(name)
            except KeyError:
                continue
            mounted = {m.block_id for m in profile.mounts}
            assert not mounted & set(ONTOLOGY_BLOCK_IDS), name

    def test_every_ontology_block_keeps_the_default_extension_slot(self):
        for block_id in ONTOLOGY_BLOCK_IDS:
            assert next(b for b in SYSTEM_BLOCKS if b.block_id == block_id).extension_slot == "ext"


class TestTheEntityTypesMatchTheBaseline:
    @pytest.mark.parametrize(("legacy", "namespace"), sorted(_ENTITY_NAMESPACES.items()))
    def test_field_names_match_the_legacy_seeder(self, legacy, namespace):
        expected = set(_BASELINE["entityTypes"][legacy]["fields"])
        assert _field_names(block_by_namespace(namespace)) == expected

    @pytest.mark.parametrize(("legacy", "namespace"), sorted(_ENTITY_NAMESPACES.items()))
    def test_key_policy_matches(self, legacy, namespace):
        block = block_by_namespace(namespace)
        assert list(block.key_policy) == _BASELINE["entityTypes"][legacy]["keyPolicy"]

    @pytest.mark.parametrize("namespace", sorted(_ENTITY_NAMESPACES.values()))
    def test_presentation_points_at_declared_fields(self, namespace):
        block = block_by_namespace(namespace)
        names = _field_names(block)
        presentation = block.presentation
        assert presentation is not None
        assert presentation.title_field in names
        assert presentation.subtitle_field in names
        assert presentation.thumbnail_field in names
        assert set(presentation.list_columns) <= names
        assert set(presentation.facet_order) <= names
        assert block.display_name and presentation.plural_display_name

    def test_person_requires_a_name_and_a_kind(self):
        assert set(block_by_namespace("entity.person").required) == {"name", "identityKind"}

    def test_the_identity_fields_are_not_hand_editable(self):
        """The entity service's transition routes are the only writers."""
        for name in ("identityKind", "lifecycleState", "verificationState", "mergedInto"):
            assert field_by_name(name).editable is False, name

    def test_the_identity_vocabularies_are_the_enum_values(self):
        assert tuple(field_by_name("identityKind").allowed_values) == IDENTITY_KINDS
        assert tuple(field_by_name("lifecycleState").allowed_values) == IDENTITY_LIFECYCLE_STATES
        assert (
            tuple(field_by_name("verificationState").allowed_values) == IDENTITY_VERIFICATION_STATES
        )


class TestTheRelationshipTypesMatchTheBaseline:
    @pytest.mark.parametrize(("legacy", "namespace"), sorted(_RELATIONSHIP_NAMESPACES.items()))
    def test_edge_field_names_match(self, legacy, namespace):
        expected = set(_BASELINE["relationshipTypes"][legacy]["fields"])
        assert _field_names(block_by_namespace(namespace)) == expected

    @pytest.mark.parametrize(("legacy", "namespace"), sorted(_RELATIONSHIP_NAMESPACES.items()))
    def test_the_contract_matches(self, legacy, namespace):
        expected = _BASELINE["relationshipTypes"][legacy]["relationship"]
        actual = block_by_namespace(namespace).relationship.model_dump(mode="json")
        assert {key: actual[key] for key in expected} == expected

    def test_part_of_is_the_hierarchy(self):
        hierarchies = [
            b.namespace for b in SYSTEM_BLOCKS if b.relationship and b.relationship.hierarchy
        ]
        assert hierarchies == ["relationship.part-of"]

    def test_reverse_labels_stay_display_strings(self):
        """Kebab-casing renames namespaces, not labels."""
        assert block_by_namespace("relationship.part-of").relationship.reverse_label == "hasPart"
        assert block_by_namespace("relationship.same-as").relationship.reverse_label == "sameAs"


class TestTheCanonicalFieldsAreAdded:
    _NEW = (
        "identityKind",
        "lifecycleState",
        "verificationState",
        "mergedInto",
        "birthDate",
        "nationality",
        "keyArt",
        "locationType",
        "region",
        "address",
        "coordinates",
        "timezone",
        "countryCode",
        "locality",
        "postalCode",
        "placeId",
        "placeProvider",
        "placeType",
        "mapView",
        "creditedAs",
        "evidenceRef",
        "locationRole",
    )

    def test_the_twenty_two_new_fields_each_appear_once(self):
        names = [f.name for f in CANONICAL_FIELDS]
        assert len(self._NEW) == 22
        for name in self._NEW:
            assert names.count(name) == 1, name

    def test_a_geo_point_is_neither_filterable_nor_sortable(self):
        coordinates = field_by_name("coordinates")
        assert coordinates.field_type == "geoPoint"
        assert not coordinates.filterable and not coordinates.sortable


class TestTheOntologyInvariantsAreEnforced:
    """The constructor refuses the shapes that would publish a type the entity service
    cannot project."""

    _ID = "blk-00000000-0000-4000-8000-0000000000aa"

    def _spec(self, **over):
        base = {
            "source_types": ["person"],
            "target_types": ["person"],
            "cardinality": "many_to_many",
            "reverse_label": "x",
        }
        base.update(over)
        return RelationshipSpec(**base)

    def test_a_camel_case_relationship_namespace_is_refused(self):
        with pytest.raises(ValueError, match="must match"):
            CatalogBlock(
                block_id=self._ID,
                namespace="relationship.partOf",
                major=1,
                plane="asset",
                scope="relationship",
                field_ids=(),
                relationship=self._spec(),
            )

    def test_an_ontology_block_on_the_segment_plane_is_refused(self):
        with pytest.raises(ValueError, match="asset plane"):
            CatalogBlock(
                block_id=self._ID,
                namespace="entity.thing",
                major=1,
                plane="segment",
                scope="entity",
                field_ids=(),
            )

    def test_a_relationship_block_needs_a_complete_contract(self):
        with pytest.raises(ValueError, match="no relationship spec"):
            CatalogBlock(
                block_id=self._ID,
                namespace="relationship.thing",
                major=1,
                plane="asset",
                scope="relationship",
                field_ids=(),
            )
        with pytest.raises(Exception, match="targetType"):
            CatalogBlock(
                block_id=self._ID,
                namespace="relationship.thing",
                major=1,
                plane="asset",
                scope="relationship",
                field_ids=(),
                relationship=self._spec(target_types=[]),
            )

    def test_only_entity_blocks_carry_a_key_policy(self):
        with pytest.raises(ValueError, match="key policy"):
            CatalogBlock(
                block_id=self._ID,
                namespace="acme.thing",
                major=1,
                plane="asset",
                field_ids=(),
                key_policy=("name",),
            )

    def test_a_non_relationship_block_may_not_carry_a_contract(self):
        with pytest.raises(ValueError, match="relationship spec"):
            CatalogBlock(
                block_id=self._ID,
                namespace="entity.thing",
                major=1,
                plane="asset",
                scope="entity",
                field_ids=(),
                relationship=self._spec(),
            )

    def test_an_ontology_block_may_not_declare_a_presentation_group(self):
        with pytest.raises(ValueError, match="presentation group"):
            CatalogBlock(
                block_id=self._ID,
                namespace="entity.thing",
                major=1,
                plane="asset",
                scope="entity",
                field_ids=(),
                presentation_group="Embedded",
            )

    def test_an_unknown_scope_is_refused(self):
        with pytest.raises(ValueError, match="scope"):
            CatalogBlock(
                block_id=self._ID,
                namespace="acme.thing",
                major=1,
                plane="asset",
                scope="media",
                field_ids=(),
            )

    def test_a_required_field_outside_the_block_is_refused(self):
        with pytest.raises(ValueError, match="requires"):
            CatalogBlock(
                block_id=self._ID,
                namespace="entity.thing",
                major=1,
                plane="asset",
                scope="entity",
                field_ids=(field_by_name("name").field_id,),
                required=("slug",),
            )
