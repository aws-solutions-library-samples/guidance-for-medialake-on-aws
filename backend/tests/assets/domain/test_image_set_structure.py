"""A responsive thumbnail ladder must be a registrable representation.

`image_set` was the structure the shipped `default-image-pipeline` template
configured and the QA notes described from the day the ladder landed
("registered as an `image_set` thumbnail representation"), and it was missing from
`RepresentationStructure`. So every ladder registration was rejected:

    400 BAD_REQUEST 'image_set' is not a valid RepresentationStructure

and the registering client never checked the status, so the node logged
DERIVE_COMPLETED and the pipeline went green with no representation created. The
image pipeline reported 8/8 steps succeeded while producing only
`source/original` and `proxy/viewing`.

A ladder is deliberately NOT resolvable to one component: the consumer emits every
rung as an `img srcset` and the browser picks by slot width and DPR, so
`primary_role` returns None and a single-component resolve says "read .components
instead" rather than handing back an arbitrary resolution.
"""

from __future__ import annotations

import pytest

from assets.domain.representation import RepresentationStructure
from assets.domain.roles import (
    ComponentSlot,
    Role,
    RoleError,
    assert_role_allowed,
    legal_slots,
    primary_role,
)


def test_image_set_is_a_representation_structure() -> None:
    assert RepresentationStructure("image_set") is RepresentationStructure.IMAGE_SET


def test_image_set_carries_resolution_variants() -> None:
    """Each rung is the same still at a different long edge — a variant."""
    assert legal_slots(RepresentationStructure.IMAGE_SET) == frozenset({ComponentSlot.VARIANT})


@pytest.mark.parametrize("role", ["variant.400", "variant.800", "variant"])
def test_a_ladder_rung_role_is_allowed(role: str) -> None:
    assert (
        assert_role_allowed(role, RepresentationStructure.IMAGE_SET).slot is ComponentSlot.VARIANT
    )


@pytest.mark.parametrize("role", ["primary", "index", "sheet", "manifest"])
def test_a_non_variant_role_is_refused_on_an_image_set(role: str) -> None:
    """The vocabulary stays closed: a ladder holds variants, nothing else."""
    with pytest.raises(RoleError):
        assert_role_allowed(role, RepresentationStructure.IMAGE_SET)


def test_a_ladder_has_no_single_primary_component() -> None:
    """Two rungs, no entry point — the caller must read them all.

    Returning one would hand an arbitrary resolution to a caller that asked for
    "the thumbnail", which is exactly what srcset exists to avoid.
    """
    roles = [Role.parse("variant.400"), Role.parse("variant.800")]
    assert primary_role(RepresentationStructure.IMAGE_SET, roles) is None


def test_ladder_rungs_are_distinct_components() -> None:
    """Identity is (representation_id, role), so tiers must not collide.

    If they did, a re-run would upsert every tier onto one component and the ladder
    would collapse to a single image.
    """
    from assets.domain.roles import component_id_for

    a = component_id_for("rep-1", "variant.400")
    b = component_id_for("rep-1", "variant.800")
    assert a != b
    # And stable, so a re-run upserts rather than duplicating.
    assert a == component_id_for("rep-1", "variant.400")
