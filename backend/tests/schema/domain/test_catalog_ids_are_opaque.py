"""The seeded catalog obeys the id and type contracts it is seeded through.

Two defects, both introduced by the canonical catalog and both caught here rather than by the
validators that already existed to catch them. Worth stating why the validators did not:
**nothing was calling them on the catalog**. `catalog.py` is authored data, and authored
data reaches `validate_supplied_id` / `validate_field` only on the create path — so a
catalog that could never be seeded looked exactly like a catalog that could.

**1. All 44 ids were readable slugs.** `fld-system-title`, `blk-technical-audio`,
`prf-system-video`. Every one is rejected by `identifiers.validate_supplied_id`, whose own
module docstring names `fld-system-asset-base-title` as the example the opacity check
exists to refuse. This is the exact risk the plan's risk table predicted, in the exact
vector it named: *"one readable `fld-system-audio-sampling-rate` in the seeder normalises
the next, and F.0's prohibition degrades from structural to advisory."* It got as far as
the whole catalog.

**2. Ten fields declared types outside `ALLOWED_FIELD_TYPES`** — `text`, `integer` and a
mis-cased `dateTime`. The first two were the *validator's* fault rather than the
catalog's: they are in the frozen 0.7 contract, in `mapping_generator._PHYSICAL_TYPE` and
in the frontend palette, and were missing only from the authoring gate. `openMap` was
missing too, which meant the extension-slot type the whole extension model is built on could
not be declared at all.

The tests here run the **shipped validators** over the **shipped catalog**, which is the
only formulation that would have caught either. Asserting the id shape with a local regex
would have agreed with whatever the catalog happened to contain.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from domain.catalog import (
    CANONICAL_FIELDS,
    SYSTEM_BLOCKS,
    block_by_namespace,
)
from domain.field_types import ALLOWED_FIELD_TYPES, validate_field
from domain.identifiers import (
    BLOCK_PREFIX,
    FIELD_PREFIX,
    validate_supplied_id,
)
from domain.vocabulary import Origin

#: Types the authoring gate demands constraints for. Named here rather than imported from
#: ``field_types._CONSTRAINTS_REQUIRED`` because importing the private tuple would make
#: this test agree with a widening automatically — the whole point of the carve-out test
#: below is that adding a member is a decision somebody has to make on purpose.

_REPO = Path(__file__).resolve().parents[4]
_SPEC = _REPO / "docs" / "api" / "schema.yaml"


def _validate(supplied: str, prefix: str) -> str:
    """As the platform seeder would: system origin, platform authority."""
    return validate_supplied_id(
        supplied,
        expected_prefix=prefix,
        origin=Origin.SYSTEM,
        has_platform_authority=True,
    )


# ---------------------------------------------------------------------------
# Opacity — run through the real validator, per record
# ---------------------------------------------------------------------------


class TestEveryCatalogIdPassesTheOpacityCheck:
    """Parametrised per record so a failure names the offender. A single loop asserting
    "none rejected" would report one number for forty-four facts."""

    @pytest.mark.parametrize("field", CANONICAL_FIELDS, ids=lambda f: f.name)
    def test_field_id(self, field):
        _validate(field.field_id, FIELD_PREFIX)

    @pytest.mark.parametrize("block", SYSTEM_BLOCKS, ids=lambda b: b.namespace)
    def test_block_id(self, block):
        _validate(block.block_id, BLOCK_PREFIX)


class TestNoCatalogIdIsDerivableFromItsName:
    """Opacity is not the same property as unreadability, and the difference is what
    rules out the tempting fix.

    ``uuid5(namespace, name)`` produces an id no human can parse, so it passes the format
    and opacity checks — and it is still **derived from the name**, so renaming a field
    changes its id and a rename is a breaking change again. That is the harm opaque ids
    removed. These tests assert the property that actually matters: the id and the name
    are independent facts.
    """

    def test_no_id_contains_its_own_name(self):
        offenders = [
            f.name
            for f in CANONICAL_FIELDS
            if f.name.lower() in f.field_id.lower()
            or re.sub(r"(?<!^)(?=[A-Z])", "-", f.name).lower() in f.field_id.lower()
        ]
        assert offenders == [], (
            f"these field ids embed their own name and are therefore derivable: {offenders}"
        )

    def test_no_block_id_contains_its_namespace(self):
        offenders = [
            b.namespace
            for b in SYSTEM_BLOCKS
            if b.namespace.replace(".", "-") in b.block_id or b.namespace in b.block_id
        ]
        assert offenders == [], f"these block ids embed their namespace: {offenders}"

    def test_an_unregistered_name_is_an_import_time_error(self):
        with pytest.raises(KeyError):
            block_by_namespace("technical.nosuchthing")


# ---------------------------------------------------------------------------
# Field types — the catalog against the gate, and the gate against the contract
# ---------------------------------------------------------------------------


def _contract_field_types() -> set[str]:
    text = _SPEC.read_text(encoding="utf-8")
    block = re.search(
        r"^    FieldType:\n\s+type: string\n\s+enum:\n(.*?)\n\s+description:",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert block, "FieldType enum not found in docs/api/schema.yaml"
    return set(re.findall(r"[A-Za-z][A-Za-z0-9]*", block.group(1)))


class TestTheAuthoringGateAcceptsWhatTheContractDeclares:
    """`ALLOWED_FIELD_TYPES` is what `validate_field` refuses on. It carried the V1
    thirteen while the contract, the generator and the UI all carried sixteen — so three
    types were declarable everywhere except at the one place that decides."""

    def test_allowed_types_equal_the_frozen_contract(self):
        contract = _contract_field_types()
        assert contract == ALLOWED_FIELD_TYPES, (
            "the authoring gate and the frozen 0.7 contract disagree.\n"
            f"  gate only:     {sorted(ALLOWED_FIELD_TYPES - contract)}\n"
            f"  contract only: {sorted(contract - ALLOWED_FIELD_TYPES)}\n"
            "A type in the contract but not the gate cannot be authored; a type in the "
            "gate but not the contract is unspecified on the wire."
        )

    @pytest.mark.parametrize("field_type", ["text", "integer", "openMap"])
    def test_the_three_added_types_are_authorable(self, field_type):
        """Named individually because each was blocking something concrete: ``openMap``
        the extension slots, ``text`` the analyzed/keyword distinction, ``integer`` the
        long/double one."""
        assert field_type in ALLOWED_FIELD_TYPES

    def test_open_map_is_what_the_generator_maps_to_flat_object(self):
        """The positive reason ``openMap`` had to be added rather than removed from the
        contract: the generator has its physical mapping."""
        from domain.mapping_generator import _PHYSICAL_TYPE

        assert _PHYSICAL_TYPE["openMap"] == "flat_object"


class TestEveryCatalogFieldPassesTheAuthoringGate:
    """The end-to-end form, minus one documented carve-out.

    Ten fields would have been rejected on **type membership** — nine on
    ``text``/``integer`` and ``analyzedAt`` on a capital ``T``. That is the defect this
    class exists for, and it is now closed.
    """

    @pytest.mark.parametrize("field", CANONICAL_FIELDS, ids=lambda f: f.name)
    def test_the_declared_type_is_in_the_gate(self, field):
        assert field.field_type in ALLOWED_FIELD_TYPES, (
            f"{field.name} declares {field.field_type!r}, which validate_field refuses"
        )

    @pytest.mark.parametrize("field", CANONICAL_FIELDS, ids=lambda f: f.name)
    def test_field_passes_validate_field(self, field):
        """Run through the real gate, not a re-implementation of it.

        **Every** canonical field, with no type excluded. This used to skip the
        constraints-requiring types to route around one field the gate could not accept
        (``timecodeStart``); that exclusion is gone because the gate no longer demands
        instance data from a declaration. A field that declares constraints is validated
        WITH them, so a ``reference`` missing its target still fails here — which is the
        point, since it would also fail to seed.
        """
        declaration = {
            "name": field.name,
            "displayName": field.display_name,
            "type": field.field_type,
        }
        if field.constraints:
            declaration["constraints"] = field.constraints
        validate_field(declaration)

    def test_datetime_is_spelled_lowercase(self):
        """``dateTime`` reads as a spelling preference and behaves as a rejection: the
        gate is an exact set membership test, so one capital letter refuses the field.
        An earlier fix corrected the same slip in the contract; this is the catalog's copy."""
        offenders = [f.name for f in CANONICAL_FIELDS if f.field_type == "dateTime"]
        assert offenders == [], f"these declare `dateTime`, not `datetime`: {offenders}"


class TestTheCatalogCouldBeCreatedThroughItsOwnApi:
    """The seeded catalog is data the API is supposed to be able to produce.

    That sounds like a truism and it was false twice: once every id was a readable slug the
    opacity validator refuses, and once every catalog mount was refused by the mount route.
    Both had one cause: nothing ran the shipped validators over the shipped catalog. Every test
    here runs a real validator over the real records.
    """

    def test_every_catalog_applies_to_passes_the_config_route_validator(self):
        """The seeder writes ``applies_to`` straight from the manifest, so each list must be one
        the config route would accept for that block's scope."""
        from domain.applies_to import validate_applies_to

        checked = 0
        for block in SYSTEM_BLOCKS:
            if block.applies_to:
                assert validate_applies_to(block.scope, list(block.applies_to)) == list(
                    block.applies_to
                ), block.namespace
                checked += 1
        assert checked >= 10, "guards the guard: too few blocks declared an applies_to"

    @pytest.mark.parametrize("block", [b for b in SYSTEM_BLOCKS if b.plane == "asset"])
    def test_only_the_embedded_facets_are_representation_blocks(self, block):
        """``representation`` is for the per-file blocks (embedded standards and technical) only, because the
        block's scope is what the editor keys on to force a facet read-only. An asset block that
        drifted to ``representation`` would silently become non-editable, and an ``embedded.*``
        block that drifted to ``asset`` would silently become client-writable."""
        from domain.catalog import ONTOLOGY_BLOCK_IDS
        from domain.catalog import REPRESENTATION_BLOCK_IDS as _FACETS

        if block.block_id in ONTOLOGY_BLOCK_IDS:
            pytest.skip("entity and relationship blocks are not shown for media types")
        expected = "representation" if block.block_id in _FACETS else "asset"
        assert block.scope == expected, (
            f"{block.namespace} has scope {block.scope!r}; expected {expected!r}"
        )
