"""Unit tests for the entity-type domain model (pure, no AWS).

Covers :func:`domain.entity_types.merge_entity_types`. The catalog is built
purely from projection rows (no hardcoded defaults): the combined list of
``system``-origin rows (from the reserved SYSTEM partition) and ``tenant``-origin
rows (the caller's own). Rules: system wins on slug collisions, deprecated
tenant rows are dropped (but never remove an active system type), and ordering
is system-first then alphabetical.

"""

from domain.entity_types import (
    ORIGIN_SYSTEM,
    ORIGIN_TENANT,
    STATUS_ACTIVE,
    STATUS_DEPRECATED,
    EntityType,
    merge_entity_types,
)


def _system(slug: str, display: str, *, status: str = STATUS_ACTIVE) -> EntityType:
    return EntityType(
        id=slug,
        display_name=display,
        plural_display_name=display,
        origin=ORIGIN_SYSTEM,
        status=status,
        source_schema_id=f"sch-system-{slug}",
    )


def _tenant(slug: str, display: str, *, status: str = STATUS_ACTIVE) -> EntityType:
    return EntityType(
        id=slug,
        display_name=display,
        plural_display_name=display,
        origin=ORIGIN_TENANT,
        status=status,
        source_schema_id=f"sch-{slug}",
    )


class TestEmpty:
    """No projected rows → empty catalog (no hardcoded defaults)."""

    def test_empty_input_returns_empty_catalog(self):
        assert merge_entity_types([]) == []


class TestSystemTypes:
    """System-origin rows are always kept."""

    def test_system_type_is_returned(self):
        catalog = merge_entity_types([_system("person", "Person")])

        assert [t.id for t in catalog] == ["person"]
        assert catalog[0].origin == ORIGIN_SYSTEM


class TestTenantTypes:
    """Tenant rows are added alongside system types."""

    def test_tenant_type_is_appended(self):
        catalog = merge_entity_types(
            [_system("person", "Person"), _tenant("character", "Character")]
        )

        ids = {t.id for t in catalog}
        assert ids == {"person", "character"}
        character = next(t for t in catalog if t.id == "character")
        assert character.origin == ORIGIN_TENANT
        assert character.source_schema_id == "sch-character"


class TestSystemWins:
    """A tenant row cannot shadow a system type sharing its slug."""

    def test_system_type_wins_over_tenant_same_slug(self):
        catalog = merge_entity_types(
            [_system("person", "Person"), _tenant("person", "Person (Custom)")]
        )

        people = [t for t in catalog if t.id == "person"]
        assert len(people) == 1, "slug must not be duplicated"
        assert people[0].origin == ORIGIN_SYSTEM
        assert people[0].display_name == "Person"


class TestDeprecatedHandling:
    """Deprecated tenant rows are dropped; system stays."""

    def test_deprecated_tenant_type_is_excluded(self):
        catalog = merge_entity_types([_tenant("character", "Character", status=STATUS_DEPRECATED)])

        assert "character" not in {t.id for t in catalog}

    def test_deprecated_tenant_row_does_not_remove_active_system_type(self):
        """A deprecated tenant 'person' must NOT drop the active system 'person'."""
        catalog = merge_entity_types(
            [_system("person", "Person"), _tenant("person", "Person", status=STATUS_DEPRECATED)]
        )

        people = [t for t in catalog if t.id == "person"]
        assert len(people) == 1
        assert people[0].origin == ORIGIN_SYSTEM


class TestOrdering:
    """Catalog is sorted system-first, then alphabetically by display name."""

    def test_system_types_sort_before_tenant_types(self):
        # 'aardvark' is alphabetically first but tenant-origin; 'person' is system.
        catalog = merge_entity_types([_tenant("aardvark", "Aardvark"), _system("person", "Person")])

        origins_in_order = [t.origin for t in catalog]
        first_tenant_index = origins_in_order.index(ORIGIN_TENANT)
        assert all(o == ORIGIN_SYSTEM for o in origins_in_order[:first_tenant_index])

    def test_same_origin_sorted_alphabetically(self):
        # Slugs (ids) and display names are deliberately in different
        # alphabetical orders so this asserts sorting by display_name, not by
        # slug/id: slug order would be apple/mango/zebra, display order Apple/
        # Mango/Zebra maps to ids zebra/apple/mango.
        catalog = merge_entity_types(
            [_tenant("zebra", "Apple"), _tenant("apple", "Mango"), _tenant("mango", "Zebra")]
        )
        assert [t.display_name for t in catalog] == ["Apple", "Mango", "Zebra"]
        assert [t.id for t in catalog] == ["zebra", "apple", "mango"]
