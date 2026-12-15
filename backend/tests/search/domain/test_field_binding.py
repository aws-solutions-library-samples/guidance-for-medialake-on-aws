"""Field-binding resolver tests — the Bug 1 / 1c / 1d regression gates.

Each test names the bug or plan gate it pins, so a future refactor that
reintroduces name-derivation fails with an explanation rather than a diff.
"""

from __future__ import annotations

import pytest
from domain import field_binding as fb
from domain.field_binding import FieldBinding, Operation
from infra import content_kinds as ck


def _mappings(projection: str) -> dict:
    """The baseline mappings of a channel's kind (``contracts/indexes``)."""
    import json

    family, kind = ck.kind_of(projection)
    path = ck._BASELINE_DIR / f"{family.value}.baseline.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    return document["kinds"][kind.value]["mappings"]


def _binding(field_id="fld-system-asset-title", **kw):
    defaults = {
        "projection": ck.PROJECTION_ASSET,
        "projection_revision": 1,
        "mapping_type": "keyword",
        "operation_fields": {Operation.FACET: "title.keyword"},
    }
    defaults.update(kw)
    return FieldBinding(field_id=field_id, **defaults)


class TestPerOperationResolution:
    """Plan F.0: a clause resolves ONLY through an activated binding."""

    def test_unbound_field_resolves_to_none_never_a_derived_name(self):
        projection = fb.BindingProjection(projection="asset", revision=1, manifest_hash="h")
        assert projection.resolve("fld-system-asset-contentDate", Operation.FACET) is None

    def test_same_field_targets_different_physical_fields_per_operation(self):
        binding = _binding(
            mapping_type="text",
            operation_fields={
                Operation.KEYWORD: "title",
                Operation.FACET: "title.keyword",
                Operation.SORT: "title.keyword",
            },
        )
        assert binding.field_for(Operation.KEYWORD) == "title"
        assert binding.field_for(Operation.FACET) == "title.keyword"

    def test_unsupported_operation_is_fail_closed(self):
        binding = _binding(operation_fields={Operation.FACET: "title.keyword"})
        assert binding.supports(Operation.SORT) is False
        assert binding.field_for(Operation.SORT) is None


class TestBug1cTagsKeyword:
    """Bug 1c: `.keyword` existence is a MAPPING property, not derivable.

    An earlier cleanup re-aimed these at the mapping **directly**. They used to assert the
    same facts through `validate_binding`, which had no production caller and is now
    deleted — so the gate was reporting on a reconciliation nothing performed. The
    mapping facts are the durable part, and the "not derivable" half is now enforced
    at the source by the generator (`schema/domain/mapping_generator`),
    where `.keyword` exists *because* `exact` was declared.
    """

    def test_a_bare_keyword_field_really_has_no_subfield(self):
        """`collection_ids` is a bare keyword. The old convention would have produced
        `collection_ids.keyword`, which does not exist — and silently matched nothing."""
        leaf = _mappings(ck.PROJECTION_ASSET)["properties"]["collection_ids"]
        assert leaf["type"] == "keyword"
        assert "fields" not in leaf

    def test_tags_really_does_have_one(self):
        """So a facet on `tags.keyword` resolves — the asymmetry with `collection_ids` is
        exactly why no rule can derive whether the sub-field is there."""
        leaf = _mappings(ck.PROJECTION_ASSET)["properties"]["tags"]
        assert leaf["type"] == "text"
        assert leaf["fields"]["keyword"]["type"] == "keyword"

    def test_the_two_fields_disagree_which_is_the_whole_point(self):
        """Both are string-ish and one has a sub-field. A convention keyed on type
        cannot be right for both, which is Bug 1c."""
        properties = _mappings(ck.PROJECTION_ASSET)["properties"]
        assert ("fields" in properties["tags"]) != ("fields" in properties["collection_ids"])


class TestBug1dSortIndependentOfFacets:
    """Bug 1d: a sort's type must not be resolved from the facet surface."""

    def test_sort_only_field_carries_its_own_mapping_type(self):
        binding = _binding(
            field_id="fld-system-asset-bitrate",
            mapping_type="double",
            operation_fields={Operation.SORT: "metadata.bitrate"},
        )
        # The unmapped_type comes from the PHYSICAL type, with no facet involved.
        assert binding.unmapped_type() == "double"
        assert binding.supports(Operation.FACET) is False

    def test_keyword_unmapped_type_is_not_assumed_for_numerics(self):
        assert _binding(mapping_type="float").unmapped_type() == "double"
        assert _binding(mapping_type="date").unmapped_type() == "date"


class TestEmptyProjectionIsNotUsable:
    """Plan E.4: no bindings ⇒ 503, never a title-only fallback."""

    def test_empty_projection_resolves_nothing(self):
        assert fb.EMPTY_PROJECTION.resolve("fld-system-asset-title", Operation.KEYWORD) is None
        assert fb.EMPTY_PROJECTION.supported(Operation.KEYWORD) == []
        assert fb.EMPTY_PROJECTION.field_count() == 0


class TestMappingIntegrity:
    """The projections themselves must satisfy the invariants the plan locked."""

    @pytest.mark.parametrize("projection", ck.PROJECTION_IDS)
    def test_no_kind_uses_dynamic_true(self, projection):
        mappings = _mappings(projection)
        assert mappings["dynamic"] is False
        # metadata is an explicit container, never dynamic: true.
        assert mappings["properties"]["metadata"]["dynamic"] is False

    def test_entity_identifiers_are_text_plus_keyword_not_bare_keyword(self):
        """Plan D.5: keyword-only would break `nm0000123` → `imdb:nm0000123`."""
        props = _mappings(ck.PROJECTION_ENTITY)["properties"]
        for name in ("name", "aliases", "external_id_values"):
            assert props[name]["type"] == "text", name
            assert "keyword" in props[name]["fields"], name

    def test_entity_external_ids_is_on_the_flat_rung(self):
        """`flat_object`, not `enabled: False`.

        It was stored-for-display and wholly unqueryable, so an operator who knew a
        partner's id could not find the entity by it. `flat_object` solves the same
        field-explosion problem — **one** mapping entry however many keys — without
        giving up queryability. Measured: 27 keys inside a slot reported 8 total field
        entries against a limit of 30.
        """
        external_ids = _mappings(ck.PROJECTION_ENTITY)["properties"]["external_ids"]
        assert external_ids == {"type": "flat_object"}
        assert "enabled" not in external_ids

    def test_the_tokenised_id_list_survives_beside_it(self):
        """`external_id_values` feeds the identity-resolution join and is not replaced.

        That join needs ANALYSED text (it concatenates name + aliases + ids into one
        whitespace-delimited query and relies on tokenisation); the flat slot gives
        exact dot-path lookup. Two different needs, two fields — dropping either
        breaks a real path.
        """
        props = _mappings(ck.PROJECTION_ENTITY)["properties"]
        assert props["external_id_values"]["type"] == "text"

    def test_segment_projection_has_no_asset_version(self):
        """Plan F.3: the asset domain has no asset-level version to emit."""
        assert "asset_version" not in _mappings(ck.PROJECTION_SEGMENT)["properties"]

    def test_segment_projection_has_no_segment_revision(self):
        """Plan F.3: segment_id IS the content identity (uuid5 over payload)."""
        assert "segment_revision" not in _mappings(ck.PROJECTION_SEGMENT)["properties"]

    def test_segment_projection_carries_only_the_display_projection(self):
        """The four display columns are mirrored to the top level; a
        lane's own fields (language, sentiment, shotType, …) are NOT hand-mapped here. They
        arrive under ``metadata.{namespace}`` through the indexes reconciler for
        ``plane == "segment"``, from the block's generated mapping — the same path a
        tenant-authored lane takes, so neither needs a mappings edit to be queryable."""
        props = _mappings(ck.PROJECTION_SEGMENT)["properties"]
        for name in ("label", "speaker", "confidence", "notes"):
            assert name in props, name
        for lane_column in ("language", "translated", "sentiment", "personId", "shotType", "bpm"):
            assert lane_column not in props, lane_column
        assert "text" not in props  # there is deliberately no `text` field
        # The container the block mappings are added into: closed and empty at ship time.
        assert props["metadata"] == {"type": "object", "dynamic": False, "properties": {}}

    def test_no_rights_or_embargo_columns_anywhere(self):
        """Plan A.4: rights are an ordinary tenant namespace, never structural."""
        for projection in ck.PROJECTION_IDS:
            props = _mappings(projection)["properties"]
            leaked = [k for k in props if "rights" in k.lower() or "embargo" in k.lower()]
            assert leaked == [], (projection, leaked)
