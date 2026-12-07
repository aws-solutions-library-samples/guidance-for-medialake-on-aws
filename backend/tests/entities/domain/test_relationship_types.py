"""Unit tests for the relationship-type domain model (pure, no AWS).

Covers :func:`domain.relationship_types.merge_relationship_types`: system wins
on slug collisions, deprecated tenant rows are dropped (but never remove an
active system type), ordering is system-first then alphabetical, and the
contract fields survive the merge.

"""

from domain.relationship_types import (
    ORIGIN_SYSTEM,
    ORIGIN_TENANT,
    STATUS_ACTIVE,
    STATUS_DEPRECATED,
    RelationshipType,
    merge_relationship_types,
    relationship_type_from_row,
)


def _system(slug: str, display: str, *, status: str = STATUS_ACTIVE) -> RelationshipType:
    return RelationshipType(
        id=slug,
        display_name=display,
        reverse_label=display,
        origin=ORIGIN_SYSTEM,
        status=status,
        source_schema_id=f"sch-system-{slug}",
    )


def _tenant(
    slug: str,
    display: str,
    *,
    status: str = STATUS_ACTIVE,
    source_types: list[str] | None = None,
    target_types: list[str] | None = None,
    cardinality: str = "many_to_many",
) -> RelationshipType:
    return RelationshipType(
        id=slug,
        display_name=display,
        reverse_label=f"reverse-{slug}",
        source_types=source_types or [],
        target_types=target_types or [],
        cardinality=cardinality,
        origin=ORIGIN_TENANT,
        status=status,
        source_schema_id=f"sch-{slug}",
    )


class TestEmpty:
    def test_empty_input_returns_empty_catalog(self):
        assert merge_relationship_types([]) == []


class TestContractPreserved:
    def test_contract_fields_survive_merge(self):
        catalog = merge_relationship_types(
            [
                _tenant(
                    "memberOf",
                    "Member Of",
                    source_types=["person"],
                    target_types=["organization"],
                    cardinality="many_to_one",
                )
            ]
        )

        assert len(catalog) == 1
        rel = catalog[0]
        assert rel.source_types == ["person"]
        assert rel.target_types == ["organization"]
        assert rel.cardinality == "many_to_one"


class TestSystemWins:
    def test_system_type_wins_over_tenant_same_slug(self):
        catalog = merge_relationship_types(
            [_system("relatedTo", "Related To"), _tenant("relatedTo", "Related (Custom)")]
        )

        matches = [t for t in catalog if t.id == "relatedTo"]
        assert len(matches) == 1
        assert matches[0].origin == ORIGIN_SYSTEM
        assert matches[0].display_name == "Related To"


class TestDeprecatedHandling:
    def test_deprecated_tenant_type_is_excluded(self):
        catalog = merge_relationship_types(
            [_tenant("memberOf", "Member Of", status=STATUS_DEPRECATED)]
        )

        assert "memberOf" not in {t.id for t in catalog}

    def test_deprecated_tenant_row_does_not_remove_active_system_type(self):
        catalog = merge_relationship_types(
            [
                _system("relatedTo", "Related To"),
                _tenant("relatedTo", "Related To", status=STATUS_DEPRECATED),
            ]
        )

        matches = [t for t in catalog if t.id == "relatedTo"]
        assert len(matches) == 1
        assert matches[0].origin == ORIGIN_SYSTEM


class TestOrdering:
    def test_system_types_sort_before_tenant_types(self):
        catalog = merge_relationship_types(
            [_tenant("aardvark", "Aardvark"), _system("relatedTo", "Related To")]
        )

        origins_in_order = [t.origin for t in catalog]
        first_tenant_index = origins_in_order.index(ORIGIN_TENANT)
        assert all(o == ORIGIN_SYSTEM for o in origins_in_order[:first_tenant_index])


class TestEndpointConstraintsFromRow:
    """The RELTYPE# row is the only copy the enforcement path reads, so the
    constraint block has to survive the row → model → merge journey intact."""

    ROW = {
        "relationship_type_id": "portrays",
        "display_name": "Portrays",
        "reverse_label": "portrayedBy",
        "source_types": ["person"],
        "target_types": ["person"],
        "cardinality": "many_to_many",
        "allow_circular": False,
        "endpoint_constraints": {
            "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
            "target": {
                "entity_type_id": "person",
                "fields": {"identityKind": ["fictional_character", "animated_character"]},
            },
        },
        "origin": ORIGIN_SYSTEM,
        "status": STATUS_ACTIVE,
        "source_schema_id": "sch-system-relationship-portrays",
    }

    def test_constraints_are_read_off_the_row(self):
        rel_type = relationship_type_from_row(self.ROW)
        assert rel_type.endpoint_constraints["source"]["fields"] == {
            "identityKind": ["human_person"]
        }
        assert rel_type.endpoint_constraints["target"]["fields"] == {
            "identityKind": ["fictional_character", "animated_character"]
        }

    def test_a_row_without_the_block_yields_an_empty_dict(self):
        # An unconstrained type (the common case) must not become a type whose
        # constraints are None — every caller treats the block as a mapping.
        row = {k: v for k, v in self.ROW.items() if k != "endpoint_constraints"}
        assert relationship_type_from_row(row).endpoint_constraints == {}

    def test_constraints_survive_the_catalog_merge(self):
        catalog = merge_relationship_types([relationship_type_from_row(self.ROW)])
        assert catalog[0].endpoint_constraints == self.ROW["endpoint_constraints"]
