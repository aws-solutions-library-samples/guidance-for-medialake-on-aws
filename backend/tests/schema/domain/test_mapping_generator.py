"""The mapping generator, and the three bugs it makes unreachable.

The binding layer exists to reconcile a field declaration with a physical mapping.
This generator removes the reconciliation problem instead of solving it again: the
mapping is *derived*, so there is no second artifact to disagree with. The three
documented binding bugs are therefore tested as **unreachable**, not as defended
against — a defence can be bypassed, a derivation cannot.
"""

from __future__ import annotations

import pytest
from domain.capability import RUNG_BOUND, RUNG_FLAT, RUNG_RESIDUAL
from domain.identifiers import FIELD_PREFIX, mint_id
from domain.mapping_generator import (
    EditClass,
    FieldSearchDeclaration,
    array_item_type,
    classify_edit,
    generate_field_mapping,
    generate_namespace_mapping,
    mapping_for_block_major,
    promoted_sibling_path,
)
from domain.records import BlockFieldReference, Capability, Field


def _declare(**kwargs) -> FieldSearchDeclaration:
    return FieldSearchDeclaration(
        name=kwargs.pop("name", "loudness"),
        field_type=kwargs.pop("field_type", "string"),
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# The declaration is capabilities, not a physical type
# --------------------------------------------------------------------------- #


class TestTheDeclarationIsAboutPurpose:
    def test_free_text_alone_yields_analysed_text_with_no_keyword(self) -> None:
        """No `.keyword`, so an exact filter is impossible rather than silently analysed.

        That is the honest outcome for a field nobody declared as exact.
        """
        mapping = generate_field_mapping(_declare(field_type="text", free_text=True))
        # `copy_to` the scoring spine is part of being free-text: the query path reads one
        # field, so a `text` mapping that does not feed it is analysed and unreachable.
        assert mapping == {"type": "text", "copy_to": "search_text"}
        assert "fields" not in mapping

    def test_exact_alone_yields_a_keyword(self) -> None:
        mapping = generate_field_mapping(_declare(field_type="string", exact=True))
        assert mapping["type"] == "keyword"

    def test_both_yields_text_plus_an_exact_subfield(self) -> None:
        mapping = generate_field_mapping(_declare(field_type="text", free_text=True, exact=True))
        assert mapping["type"] == "text"
        assert mapping["fields"]["keyword"]["type"] == "keyword"

    def test_the_author_never_names_a_physical_type(self) -> None:
        """Asking an author to choose `text` vs `keyword` is asking for a Lucene
        decision to get a product outcome — which is how the two drifted apart."""
        fields = set(FieldSearchDeclaration.__dataclass_fields__)
        assert "physical_type" not in fields
        assert "analyzer" not in fields
        assert {"free_text", "exact", "facet", "sort"} <= fields


# --------------------------------------------------------------------------- #
# Bug 1c — `.keyword` exists BECAUSE `exact` was declared
# --------------------------------------------------------------------------- #


class TestBug1cKeywordByConvention:
    def test_the_subfield_is_absent_when_exact_is_not_declared(self) -> None:
        assert "fields" not in generate_field_mapping(
            _declare(field_type="text", free_text=True, exact=False)
        )

    def test_the_subfield_is_present_when_exact_is_declared(self) -> None:
        mapping = generate_field_mapping(_declare(field_type="text", free_text=True, exact=True))
        assert "keyword" in mapping["fields"]

    def test_nothing_appends_a_name_suffix_by_convention(self) -> None:
        """The generator returns a mapping, not a path.

        Bug 1c was code appending `.keyword` to a field NAME by convention; a
        generator that never produces a path cannot do that.
        """
        mapping = generate_field_mapping(_declare(field_type="string", exact=True))
        assert ".keyword" not in repr(mapping)


# --------------------------------------------------------------------------- #
# Bug 1d — sortable-not-filterable is unrepresentable
# --------------------------------------------------------------------------- #


class TestBug1dSortableNotFilterable:
    @pytest.mark.parametrize("capability", ["exact", "facet", "sort"])
    def test_any_exact_capability_yields_the_same_physical_shape(self, capability) -> None:
        """All three need an exact term, and all three read one source.

        So a mapping that supports sort and not filter cannot be produced.
        """
        mapping = generate_field_mapping(_declare(field_type="string", **{capability: True}))
        assert mapping["type"] == "keyword"

    def test_declaring_sort_implies_the_exact_term_it_needs(self) -> None:
        assert _declare(field_type="string", sort=True).needs_keyword is True

    def test_declaring_facet_implies_it_too(self) -> None:
        assert _declare(field_type="string", facet=True).needs_keyword is True

    def test_declaring_none_of_them_does_not(self) -> None:
        assert _declare(field_type="text", free_text=True).needs_keyword is False


# --------------------------------------------------------------------------- #
# Bug 1 — no second spelling to disagree with
# --------------------------------------------------------------------------- #


class TestBug1CaseDrift:
    def test_the_generator_emits_the_name_it_was_given(self) -> None:
        """camelCase-vs-snake_case was two independently-authored spellings.

        The generated property key IS the declared name, so there is no second one.
        """
        mapping = generate_namespace_mapping(
            [_declare(name="sampleRate", field_type="number", exact=True)],
            extension_slot=None,
        )
        assert set(mapping["properties"]) == {"sampleRate"}

    def test_it_does_not_normalise_the_name(self) -> None:
        """Normalising here would reintroduce the second spelling on the other side."""
        mapping = generate_namespace_mapping(
            [_declare(name="sample_rate", field_type="number")], extension_slot=None
        )
        assert "sample_rate" in mapping["properties"]
        assert "sampleRate" not in mapping["properties"]


# --------------------------------------------------------------------------- #
# Physical types
# --------------------------------------------------------------------------- #


class TestPhysicalTypes:
    @pytest.mark.parametrize(
        ("field_type", "expected"),
        [
            ("number", "double"),
            ("integer", "long"),
            ("boolean", "boolean"),
            ("date", "date"),
            # Lowercase, matching `field_types.ALLOWED_FIELD_TYPES` and every stored
            # record. An earlier fix corrected the contract, which had said `dateTime`.
            ("datetime", "date"),
            # `geoPoint` maps to OpenSearch's native `geo_point`, which is what makes a
            # distance filter expressible. It is the sole member of `GEO_FIELD_TYPES`.
            ("geoPoint", "geo_point"),
            ("enum", "keyword"),
        ],
    )
    def test_scalar_types_map_to_their_physical_equivalents(self, field_type, expected) -> None:
        assert generate_field_mapping(_declare(field_type=field_type))["type"] == expected

    def test_an_unknown_type_is_refused_rather_than_guessed(self) -> None:
        """A guessed type is how a numeric field ends up sorting lexicographically —
        silently wrong rather than broken."""
        with pytest.raises(ValueError, match="unknown type"):
            generate_field_mapping(_declare(field_type="nonesuch"))

    def test_a_keyword_carries_ignore_above(self) -> None:
        """Lucene refuses a term over 32 766 bytes and FAILS THE WHOLE DOCUMENT.

        An unbounded keyword on author-supplied text turns one long value into a lost
        row.
        """
        mapping = generate_field_mapping(_declare(field_type="string", exact=True))
        assert mapping["ignore_above"] == 256

    def test_an_author_may_raise_the_cap(self) -> None:
        mapping = generate_field_mapping(
            _declare(field_type="string", exact=True, ignore_above=512)
        )
        assert mapping["ignore_above"] == 512

    def test_a_structural_type_keeps_its_platform_fixed_shape(self) -> None:
        """The compiler declares the sub-shape; emitting it here too would put one
        shape in two places."""
        for field_type in ("timecode", "timerange", "boundingBox"):
            assert generate_field_mapping(_declare(field_type=field_type)) == {"type": "object"}

    def test_text_declared_without_free_text_becomes_a_keyword(self) -> None:
        """The author wants it stored and exactly matchable, so `keyword` is truthful."""
        mapping = generate_field_mapping(_declare(field_type="text", exact=True))
        assert mapping["type"] == "keyword"


class TestReferenceIsAnObjectNotAKeyword:
    """A `reference` stores `{targetBlockId, targetFieldId}` as DATA.

    Mapping it to a bare `keyword` hands OpenSearch a dict for a keyword field, which
    is a `mapper_parsing_exception` that fails **the whole document** — one reference
    field would silently cost the entire row.
    """

    def test_it_generates_the_pointer_sub_shape(self) -> None:
        mapping = generate_field_mapping(_declare(field_type="reference", exact=True))
        assert mapping["type"] == "object"
        assert set(mapping["properties"]) == {"targetBlockId", "targetFieldId"}

    def test_both_pointer_halves_are_exactly_matchable(self) -> None:
        """The pointer is resolved by id, never analysed."""
        mapping = generate_field_mapping(_declare(field_type="reference"))
        assert mapping["properties"]["targetBlockId"]["type"] == "keyword"
        assert mapping["properties"]["targetFieldId"]["type"] == "keyword"

    def test_it_is_not_dynamic(self) -> None:
        """There is no third key a reference could grow."""
        assert generate_field_mapping(_declare(field_type="reference"))["dynamic"] is False

    def test_the_returned_properties_are_not_the_module_table(self) -> None:
        """Two reference fields must not share one mutable dict."""
        first = generate_field_mapping(_declare(name="a", field_type="reference"))
        second = generate_field_mapping(_declare(name="b", field_type="reference"))
        first["properties"]["targetBlockId"]["type"] = "mutated"
        assert second["properties"]["targetBlockId"]["type"] == "keyword"


class TestArrayHasNoPhysicalTypeOfItsOwn:
    """Arrays are implicit in OpenSearch — any field type holds one natively.

    So an array's mapping IS its item's mapping, and guessing `keyword` is the same
    mistake as guessing for an unknown type: a numeric array would sort
    lexicographically.
    """

    def test_an_array_maps_as_its_item_type(self) -> None:
        mapping = generate_field_mapping(
            _declare(field_type="array", item_type="integer", facet=True)
        )
        assert mapping["type"] == "long"

    def test_an_array_of_strings_keeps_the_exact_term(self) -> None:
        mapping = generate_field_mapping(
            _declare(field_type="array", item_type="string", exact=True)
        )
        assert mapping["type"] == "keyword"

    def test_capabilities_carry_through_to_the_item_mapping(self) -> None:
        """An array of free-text-and-exact items still gets the sub-field."""
        mapping = generate_field_mapping(
            _declare(field_type="array", item_type="text", free_text=True, exact=True)
        )
        assert mapping["type"] == "text"
        assert "keyword" in mapping["fields"]

    def test_an_array_without_an_item_type_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no item_type"):
            generate_field_mapping(_declare(field_type="array"))

    def test_an_array_of_arrays_is_refused(self) -> None:
        """OpenSearch flattens nested arrays, so the inner one is not a distinct level
        and the declaration would not mean what it says."""
        with pytest.raises(ValueError, match="array of arrays"):
            generate_field_mapping(_declare(field_type="array", item_type="array"))


class TestEveryContractFieldTypeIsHandled:
    """A `FieldType` the generator does not know raises at generation time.

    So the contract's enum and this table have to stay in step — otherwise adding a
    type to the contract makes every block containing it uncompilable, and the failure
    arrives as a `ValueError` from a mapping build rather than as a review comment.
    """

    @staticmethod
    def _contract_field_types() -> set[str]:
        import re
        from pathlib import Path

        spec = Path(__file__).resolve().parents[3].parent / "docs/api/schema.yaml"
        text = spec.read_text(encoding="utf-8")
        block = re.search(
            r"^    FieldType:\n\s+type: string\n\s+enum:\n(.*?)\n\s+description:",
            text,
            re.MULTILINE | re.DOTALL,
        )
        assert block, "FieldType enum not found in docs/api/schema.yaml"
        return set(re.findall(r"[A-Za-z][A-Za-z0-9]*", block.group(1)))

    def test_the_contract_enum_is_covered_exactly(self) -> None:
        from domain.mapping_generator import _PHYSICAL_TYPE

        contract = self._contract_field_types()
        assert contract, "parsed no field types — the parser drifted from the spec"
        assert contract == set(_PHYSICAL_TYPE), (
            "FieldType enum and the generator's table disagree; "
            f"contract-only={contract - set(_PHYSICAL_TYPE)} "
            f"generator-only={set(_PHYSICAL_TYPE) - contract}"
        )

    def test_every_contract_type_generates_or_asks_for_an_item_type(self) -> None:
        for field_type in self._contract_field_types():
            declaration = _declare(
                field_type=field_type,
                item_type="string" if field_type == "array" else None,
            )
            assert generate_field_mapping(declaration)["type"]


class TestTheContractCapabilityBridge:
    """One translation, in one place.

    A second hand-maintained correspondence between the contract's vocabulary and this
    module's would be a fresh instance of exactly the drift Bug 1 was.
    """

    def test_filterable_yields_both_exact_and_facet(self) -> None:
        """A facet is a terms aggregation over the same exact term the filter uses.

        Separating them here would let a field be filterable but not facetable, which
        is Bug 1d's shape again.
        """
        declaration = FieldSearchDeclaration.from_capability(
            name="codec", field_type="string", capability={"filterable": True}
        )
        assert declaration.exact is True
        assert declaration.facet is True

    def test_sortable_maps_to_sort(self) -> None:
        declaration = FieldSearchDeclaration.from_capability(
            name="duration", field_type="number", capability={"sortable": True}
        )
        assert declaration.sort is True

    def test_searchable_with_an_analysed_strategy_is_free_text(self) -> None:
        declaration = FieldSearchDeclaration.from_capability(
            name="title",
            field_type="text",
            capability={"searchable": True, "matchStrategies": ["phrase"]},
        )
        assert declaration.free_text is True

    def test_searchable_with_term_only_is_not_free_text(self) -> None:
        """`term` is an exact match, not free text — only analysed strategies imply an
        analysed field."""
        declaration = FieldSearchDeclaration.from_capability(
            name="codec",
            field_type="string",
            capability={"searchable": True, "matchStrategies": ["term"]},
        )
        assert declaration.free_text is False

    def test_an_empty_capability_declares_nothing(self) -> None:
        declaration = FieldSearchDeclaration.from_capability(
            name="notes", field_type="text", capability={}
        )
        assert (declaration.free_text, declaration.exact, declaration.facet) == (
            False,
            False,
            False,
        )
        assert declaration.needs_keyword is False

    def test_the_bridge_carries_the_rung_ceiling(self) -> None:
        declaration = FieldSearchDeclaration.from_capability(
            name="ext",
            field_type="openMap",
            capability={"filterable": True, "sortable": True},
            rung=RUNG_FLAT,
        )
        assert generate_field_mapping(declaration) == {"type": "flat_object"}


# --------------------------------------------------------------------------- #
# The rungs are ceilings on the generated mapping
# --------------------------------------------------------------------------- #


class TestTheRungsBoundTheMapping:
    def test_an_openmap_generates_one_flat_object_entry(self) -> None:
        assert generate_field_mapping(_declare(field_type="openMap")) == {"type": "flat_object"}

    def test_a_flat_rung_field_generates_a_flat_object_whatever_it_declared(self) -> None:
        """A flat-rung field cannot be given facet or sort however it was declared,
        and the mapping must not imply otherwise."""
        mapping = generate_field_mapping(
            _declare(field_type="string", rung=RUNG_FLAT, exact=True, facet=True, sort=True)
        )
        assert mapping == {"type": "flat_object"}

    def test_a_flat_object_gets_no_fields_block(self) -> None:
        """A `fields` block on a `flat_object` is not supported, and `copy_to` cannot
        source from one — which is why the generator writes the extension text explicitly."""
        mapping = generate_field_mapping(_declare(field_type="openMap", exact=True))
        assert "fields" not in mapping
        assert "copy_to" not in mapping

    def test_a_residual_field_is_declared_but_disabled(self) -> None:
        """`enabled: False` rather than omitted, so a later promotion is a mapping
        change with a visible before state rather than an addition out of nowhere."""
        assert generate_field_mapping(_declare(rung=RUNG_RESIDUAL)) == {
            "type": "object",
            "enabled": False,
        }

    def test_the_bound_rung_is_the_default(self) -> None:
        assert _declare().rung == RUNG_BOUND


# --------------------------------------------------------------------------- #
# The namespace block the binding layer could never target
# --------------------------------------------------------------------------- #


class TestTheNamespaceBlock:
    def test_it_produces_the_properties_the_old_block_left_empty(self) -> None:
        """`_metadata_block`'s docstring claimed binding-derived merging that NO code
        performed — segment and entity `metadata` ship with empty properties, which is
        why ~31 declared asset fields could never be bound: gate 3 required a physical
        target and there was none."""
        mapping = generate_namespace_mapping(
            [
                _declare(name="title", field_type="text", free_text=True, exact=True),
                _declare(name="sampleRate", field_type="number", facet=True),
            ],
            extension_slot=None,
        )
        assert set(mapping["properties"]) == {"title", "sampleRate"}
        assert mapping["properties"]["sampleRate"]["type"] == "double"

    def test_dynamic_false_is_kept(self) -> None:
        """With a generator there is no reason to let OpenSearch infer, and inference
        is what produces a field per distinct key across all tenants."""
        mapping = generate_namespace_mapping([], extension_slot=None)
        assert mapping["dynamic"] is False

    def test_the_extension_slot_is_one_flat_object_entry(self) -> None:
        mapping = generate_namespace_mapping([], extension_slot="ext")
        assert mapping["properties"]["ext"] == {"type": "flat_object"}

    def test_a_sealed_block_emits_no_slot(self) -> None:
        mapping = generate_namespace_mapping([], extension_slot=None)
        assert mapping["properties"] == {}


# --------------------------------------------------------------------------- #
# Promotion adds a TYPED SIBLING, it does not retype
# --------------------------------------------------------------------------- #


class TestPromotionIsASearchPlaneOperation:
    def test_the_promoted_path_is_a_sibling_of_the_slot(self) -> None:
        """A `flat_object` CANNOT carry typed sub-properties, so "the same path, now
        typed" is not expressible — the earlier wording had no implementable meaning."""
        assert promoted_sibling_path("technical.audio", "loudness") == (
            "technical.audio.ext_bound.loudness"
        )

    def test_the_stored_path_is_untouched_by_promotion(self) -> None:
        """The value stays at `{blockPath}.{slot}.{key}`, still validated by the
        compiled artifact — the metadata API and the write path do not move."""
        promoted = promoted_sibling_path("technical.audio", "loudness")
        assert promoted != "technical.audio.ext.loudness"
        assert promoted.startswith("technical.audio.")

    def test_a_root_mounted_block_promotes_at_the_top_level(self) -> None:
        assert promoted_sibling_path("", "loudness") == "ext_bound.loudness"

    def test_a_custom_slot_name_is_honoured(self) -> None:
        assert promoted_sibling_path("a.b", "x", slot="extras") == "a.b.extras_bound.x"


# --------------------------------------------------------------------------- #
# Additive vs breaking, decided by what Lucene will accept
# --------------------------------------------------------------------------- #


class TestEditClassification:
    def test_a_new_field_is_additive(self) -> None:
        assert classify_edit(None, _declare()) is EditClass.ADDITIVE

    def test_an_identical_declaration_is_a_no_op(self) -> None:
        before = _declare(field_type="string", exact=True)
        after = _declare(field_type="string", exact=True)
        assert classify_edit(before, after) is EditClass.NO_OP

    def test_a_physical_type_change_is_breaking(self) -> None:
        """No amount of care makes a `keyword` into a `long` in place."""
        before = _declare(field_type="string", exact=True)
        after = _declare(field_type="integer", exact=True)
        assert classify_edit(before, after) is EditClass.BREAKING

    def test_gaining_free_text_is_breaking(self) -> None:
        """It changes whether the field is analysed, and analysis is baked in at
        write time."""
        before = _declare(field_type="text", exact=True)
        after = _declare(field_type="text", exact=True, free_text=True)
        assert classify_edit(before, after) is EditClass.BREAKING

    def test_losing_free_text_is_breaking_too(self) -> None:
        before = _declare(field_type="text", free_text=True)
        after = _declare(field_type="text", exact=True)
        assert classify_edit(before, after) is EditClass.BREAKING

    def test_gaining_an_exact_subfield_is_additive(self) -> None:
        """A new sub-field is a new mapping entry, not a change to an existing one."""
        before = _declare(field_type="text", free_text=True)
        after = _declare(field_type="text", free_text=True, exact=True)
        assert classify_edit(before, after) is EditClass.ADDITIVE

    def test_removing_a_capability_is_additive_because_the_mapping_stays(self) -> None:
        """The mapping cannot be reclaimed, so nothing physical changes — the OFFER is
        what is withdrawn, and that asymmetry is surfaced in the UI rather than
        discovered."""
        before = _declare(field_type="text", free_text=True, exact=True)
        after = _declare(field_type="text", free_text=True)
        assert classify_edit(before, after) is EditClass.ADDITIVE

    def test_narrowing_ignore_above_is_additive(self) -> None:
        """It does not re-analyse existing documents."""
        before = _declare(field_type="string", exact=True, ignore_above=512)
        after = _declare(field_type="string", exact=True, ignore_above=256)
        assert classify_edit(before, after) is EditClass.ADDITIVE

    def test_promoting_from_flat_to_bound_is_breaking(self) -> None:
        """`flat_object` to a typed field is a type change, which is why promotion
        needs a reindex of that namespace for that tenant."""
        before = _declare(field_type="string", rung=RUNG_FLAT)
        after = _declare(field_type="string", rung=RUNG_BOUND, exact=True)
        assert classify_edit(before, after) is EditClass.BREAKING

    def test_the_three_classes_are_exhaustive(self) -> None:
        assert {c.value for c in EditClass} == {"additive", "breaking", "no_op"}


# --------------------------------------------------------------------------- #
# An array's item type, whichever way ``constraints.items`` spells it
# --------------------------------------------------------------------------- #


class TestArrayItemType:
    @pytest.mark.parametrize(
        ("constraints", "expected"),
        [
            ({"items": "timecode"}, "timecode"),
            ({"items": {"type": "timecode"}}, "timecode"),
            ({"items": {"$ref": "#/$defs/x"}}, None),
            ({"items": ""}, None),
            ({}, None),
            (None, None),
        ],
    )
    def test_reads_a_name_or_a_schema(self, constraints, expected) -> None:
        assert array_item_type(constraints) == expected

    def test_both_spellings_produce_one_mapping(self) -> None:
        def mapping(items):
            field = Field(
                field_id=mint_id(FIELD_PREFIX),
                type="array",
                owner_tenant_id="t-map",
                constraints={"items": items},
                capability_floor=Capability(filterable=True),
            )
            physical, queryable, _ = mapping_for_block_major(
                namespace_extension_slot=None,
                references=[BlockFieldReference(field_id=field.field_id, name="occursAt")],
                resolved_fields=[field],
            )
            return physical, queryable

        assert mapping("timecode") == mapping({"type": "timecode"})
        assert mapping("string") == mapping({"type": "string"})
