"""Extension slots, the four surfaces, and the three rungs.

Three properties carry the weight here:

* **The flat-rung guard is at authoring time**, because it cannot be anywhere else.
  Verified on OpenSearch 3.3.0 that a `range` on a `flat_object` matched `-23.0`
  against `gte: -20` (ASCII comparison) and a `terms` agg returned empty buckets with
  no error — two silent failures and one unreadable one, so by query time there is no
  signal left.
* **A slot mount binds relatively** so one authored mount materialises
  at *every* mount of its parent, and a parent mount added later is inherited with no
  tenant action. The absolute-path reading fails both.
* **A near-miss slot name is worse than a wrong one**: it mounts, writes land, and the
  values are invisible to the parent's compiled artifact.
"""

from __future__ import annotations

import pytest
from domain.capability import (
    RUNG_BOUND,
    RUNG_FLAT,
    RUNG_RESIDUAL,
    RUNGS,
    FlatRungCapabilityRefused,
    RungCapabilityRefused,
    assert_capabilities_within_rung,
    capabilities_for_rung,
    rung_for_field_type,
)
from domain.identifiers import BLOCK_PREFIX, MOUNT_PREFIX, mint_id
from domain.records import Block, Mount
from domain.vocabulary import Cardinality, Plane

TENANT = "t-1"


def _block(namespace: str, **kwargs) -> Block:
    return Block(
        block_id=kwargs.pop("block_id", mint_id(BLOCK_PREFIX)),
        namespace=namespace,
        plane=kwargs.pop("plane", Plane.ASSET),
        owner_tenant_id=kwargs.pop("owner_tenant_id", TENANT),
        **kwargs,
    )


def _mount(block: Block, **kwargs) -> Mount:
    return Mount(
        mount_id=kwargs.pop("mount_id", mint_id(MOUNT_PREFIX)),
        block_id=block.block_id,
        major=kwargs.pop("major", 1),
        cardinality=kwargs.pop("cardinality", Cardinality.ONE),
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# The flat-rung ceiling, enforced at authoring time
# --------------------------------------------------------------------------- #


class TestTheRungCeilings:
    def test_there_are_exactly_three_rungs(self) -> None:
        assert RUNGS == (RUNG_RESIDUAL, RUNG_FLAT, RUNG_BOUND)

    def test_the_flat_rung_cannot_filter_sort_facet_or_range(self) -> None:
        flat = capabilities_for_rung(RUNG_FLAT)
        assert flat["filterable"] is False
        assert flat["sortable"] is False
        assert flat["facetable"] is False
        assert flat["rangeable"] is False

    def test_the_flat_rung_CAN_still_be_searched(self) -> None:
        """Free text works — the values reach the story-5.6 concatenated field."""
        assert capabilities_for_rung(RUNG_FLAT)["searchable"] is True

    def test_the_bound_rung_can_do_everything(self) -> None:
        bound = capabilities_for_rung(RUNG_BOUND)
        assert all(bound.values())

    def test_the_residual_rung_reports_not_searchable_rather_than_empty(self) -> None:
        """A field that says searchable and matches nothing is worse than one that
        says it is not searchable."""
        assert capabilities_for_rung(RUNG_RESIDUAL)["searchable"] is False

    def test_an_unknown_rung_gets_the_most_restrictive_answer(self) -> None:
        """Guessing generously is how a capability gets promised that nothing delivers."""
        assert capabilities_for_rung("nonsense") == capabilities_for_rung(RUNG_RESIDUAL)

    def test_the_ceiling_table_cannot_be_mutated_through_the_accessor(self) -> None:
        """It is read by the compiler, the guard and the projection.

        A mutation in one would silently change the others.
        """
        first = capabilities_for_rung(RUNG_FLAT)
        first["filterable"] = True
        assert capabilities_for_rung(RUNG_FLAT)["filterable"] is False


class TestRungAssignment:
    def test_openmap_is_the_flat_rung_by_definition(self) -> None:
        """That is what the type MEANS — the author-facing name for `flat_object`."""
        assert rung_for_field_type("openMap") == RUNG_FLAT

    def test_a_key_inside_an_extension_slot_is_flat(self) -> None:
        """The slot itself is the single mapping entry."""
        assert rung_for_field_type("number", is_extension_slot_key=True) == RUNG_FLAT

    def test_a_declared_typed_field_is_bound(self) -> None:
        for field_type in ("string", "number", "dateTime", "enum", "timerange"):
            assert rung_for_field_type(field_type) == RUNG_BOUND, field_type

    def test_residual_is_never_a_default(self) -> None:
        """It is what a field BECOMES when a tenant stores something undeclared —
        not an authoring choice."""
        assert RUNG_RESIDUAL not in {
            rung_for_field_type(t) for t in ("string", "number", "openMap")
        }


class TestTheAuthoringTimeGuard:
    def test_a_flat_field_asking_to_be_filterable_is_refused(self) -> None:
        with pytest.raises(FlatRungCapabilityRefused) as exc:
            assert_capabilities_within_rung(field_name="loudness", rung=RUNG_FLAT, filterable=True)
        assert "loudness" in str(exc.value)

    @pytest.mark.parametrize("capability", ["filterable", "sortable", "facetable", "rangeable"])
    def test_each_unavailable_capability_is_refused_individually(self, capability) -> None:
        with pytest.raises(FlatRungCapabilityRefused) as exc:
            assert_capabilities_within_rung(
                field_name="loudness", rung=RUNG_FLAT, **{capability: True}
            )
        assert capability in exc.value.requested

    def test_the_refusal_explains_WHY_and_names_the_promotion_path(self) -> None:
        """The author's actual question is "then how do I get this"."""
        with pytest.raises(FlatRungCapabilityRefused) as exc:
            assert_capabilities_within_rung(field_name="loudness", rung=RUNG_FLAT, facetable=True)
        message = str(exc.value)
        assert "ASCII" in message
        assert "silently" in message
        assert "Promote" in message

    def test_a_flat_field_asking_only_to_be_searchable_is_allowed(self) -> None:
        allowed = assert_capabilities_within_rung(
            field_name="loudness", rung=RUNG_FLAT, searchable=True
        )
        assert allowed["searchable"] is True
        assert allowed["filterable"] is False

    def test_a_bound_field_may_ask_for_everything(self) -> None:
        allowed = assert_capabilities_within_rung(
            field_name="loudness",
            rung=RUNG_BOUND,
            filterable=True,
            sortable=True,
            facetable=True,
            rangeable=True,
        )
        assert all(allowed.values())

    def test_a_request_for_nothing_returns_nothing_rather_than_the_ceiling(self) -> None:
        """The result is the request, narrowed — not the rung's ceiling.

        Returning the ceiling would silently *grant* capabilities the author did not
        ask for, which on the bound rung means every field becomes facetable by
        omission.
        """
        allowed = assert_capabilities_within_rung(field_name="x", rung=RUNG_BOUND, searchable=False)
        assert allowed == {
            "searchable": False,
            "filterable": False,
            "sortable": False,
            "facetable": False,
            "rangeable": False,
        }

    def test_the_residual_rung_refuses_searchable_with_its_OWN_explanation(self) -> None:
        """The flat-rung explanation would send the author after a promotion that is
        not the fix — a residual field is not indexed at all."""
        with pytest.raises(RungCapabilityRefused) as exc:
            assert_capabilities_within_rung(field_name="x", rung=RUNG_RESIDUAL, searchable=True)
        message = str(exc.value)
        assert "not indexed at all" in message
        assert "ASCII" not in message
        assert exc.value.rung == RUNG_RESIDUAL


# --------------------------------------------------------------------------- #
# A slot mount binds RELATIVELY
# --------------------------------------------------------------------------- #


# The slot-binding and four-surface tests went with ``domain.extension_surfaces``, which
# no route called. Extension-slot mounts are validated
# by ``conflicts.validate_mount_authoring`` and composed by ``mount_table``.
