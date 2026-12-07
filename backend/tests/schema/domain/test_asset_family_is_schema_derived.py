"""The asset family opens.

The rule this breaks is stated, not incidental: the module used to say the asset keys
"must NOT change with schema flags". That produced a specific daily failure — a tenant who
added `sampleRate` to a mounted block could filter and facet on it in **search** and could
not write `#asset:sampleRate:48000`. The mention grammar was the only surface in the
product unable to see the tenant's own metadata.

The *intended* divergence was between the mention contract and search exposure, and that
survives. Being unable to **name** a field that demonstrably exists was not a considered
consequence of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.capabilities import (
    _ASSET_INTRINSIC_KEYS,
    _ASSET_KEYS,
    build_asset_family_keys,
    build_capabilities_document,
)


@dataclass(frozen=True)
class ResolvedField:
    """Test double for one resolved field, as the capabilities port duck-types it.

    The legacy ``domain.resolver.ResolvedField`` was deleted with the V1 model; the
    document builder reads fields by attribute (``getattr``), so any object with these
    attributes serves. Kept local so the test does not depend on a deleted module.
    """

    field_id: str
    name: str
    display_name: str
    field_type: str
    required: bool
    source_schema_id: str
    source_version: str
    system_defined: bool
    order: int
    description: str = ""
    constraints: dict | None = None
    default_value: object = None
    group: str | None = None
    searchable: bool = True
    filterable: bool = False
    editable: bool = True
    sortable: bool = False
    match_strategies: tuple[str, ...] | list[str] = ()
    subtype: str | None = None
    access: dict | None = None
    keyword_eligible: str = "none"
    facet_eligible: bool = False
    inline_filter_eligible: bool = False
    value_suggest_eligible: bool = False
    result_return_eligible: str = "always"
    allowed_operators: tuple[str, ...] | list[str] = ()


def _field(name: str, field_type: str = "number", **kwargs) -> ResolvedField:
    return ResolvedField(
        field_id=kwargs.pop("field_id", f"fld-{name}"),
        name=name,
        display_name=kwargs.pop("display_name", name),
        field_type=field_type,
        required=kwargs.pop("required", False),
        source_schema_id=kwargs.pop("source_schema_id", "sch-1"),
        source_version=kwargs.pop("source_version", "1.0.0"),
        system_defined=kwargs.pop("system_defined", False),
        order=kwargs.pop("order", 0),
        editable=kwargs.pop("editable", True),
        searchable=kwargs.pop("searchable", False),
        filterable=kwargs.pop("filterable", True),
        sortable=kwargs.pop("sortable", False),
        match_strategies=kwargs.pop("match_strategies", ["exact"]),
        **kwargs,
    )


class _Port:
    """Minimal capabilities port, optionally answering the asset composition."""

    def __init__(self, asset_fields: list[ResolvedField] | None = None, *, explode: bool = False):
        self._asset_fields = asset_fields
        self._explode = explode

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        return []

    def resolve_fields(self, *args: Any, **kwargs: Any) -> list[ResolvedField]:
        return []

    if True:  # the optional method, present only when fields were supplied

        def resolve_asset_fields(self, tenant_id: str) -> list[ResolvedField]:
            if self._explode:
                raise RuntimeError("composition unavailable")
            if self._asset_fields is None:
                raise AttributeError("not configured")
            return self._asset_fields


class _PortWithoutAssetFields:
    """A pre-9.2 adapter that never grew the optional method."""

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        return []

    def resolve_fields(self, *args: Any, **kwargs: Any) -> list[ResolvedField]:
        return []


# --------------------------------------------------------------------------- #
# The intrinsic kernel
# --------------------------------------------------------------------------- #


class TestTheIntrinsicKernel:
    def test_the_five_original_keys_survive(self) -> None:
        """They are index-native columns that exist whatever any block declares, so
        opening the family must not cost them."""
        assert {"id", "type", "externalId", "title", "filename"} <= set(_ASSET_INTRINSIC_KEYS)

    def test_the_content_hash_is_addressable(self) -> None:
        """AC. "Find me the asset with this digest" is where a duplicate
        investigation starts, and it was answerable only by search."""
        assert "contentHash" in _ASSET_INTRINSIC_KEYS

    def test_the_content_hash_is_filterable_but_not_searchable(self) -> None:
        """It is derived from the bytes, and free-text over a hex digest matches nothing
        useful."""
        entry = _ASSET_INTRINSIC_KEYS["contentHash"]
        assert entry["filterable"] is True
        assert entry["searchable"] is False
        assert entry["editable"] is False

    def test_the_old_name_still_resolves(self) -> None:
        """Renaming in the same change that alters the meaning would make the diff read
        as a rename when it is a semantic change."""
        assert _ASSET_KEYS is _ASSET_INTRINSIC_KEYS

    def test_the_keys_are_structural_only(self) -> None:
        """The data-leak guard is unaffected by opening the family."""
        for entry in _ASSET_INTRINSIC_KEYS.values():
            assert set(entry) == {
                "match",
                "editable",
                "searchable",
                "filterable",
                "sortable",
                "type",
            }
            assert "allowedValues" not in entry


# --------------------------------------------------------------------------- #
# Derivation
# --------------------------------------------------------------------------- #


class TestDerivation:
    def test_no_fields_yields_the_kernel(self) -> None:
        assert set(build_asset_family_keys()) == set(_ASSET_INTRINSIC_KEYS)

    def test_a_mounted_block_field_becomes_addressable(self) -> None:
        """The failure the story exists to fix: `#asset:sampleRate:48000`."""
        keys = build_asset_family_keys([_field("sampleRate")])
        assert "sampleRate" in keys
        assert keys["sampleRate"]["filterable"] is True

    def test_the_kernel_is_kept_alongside_derived_fields(self) -> None:
        keys = build_asset_family_keys([_field("sampleRate")])
        assert {"id", "title", "contentHash", "sampleRate"} <= set(keys)

    def test_a_derived_field_overrides_a_same_named_intrinsic(self) -> None:
        """Matches `_build_entity_type_entry`'s rule — the compiled capability truth wins.
        Silently keeping the intrinsic would make the document describe a field
        the artifact does not have."""
        keys = build_asset_family_keys([_field("title", field_type="string", sortable=False)])
        assert keys["title"]["sortable"] is False

    def test_the_returned_map_is_not_the_module_table(self) -> None:
        """Two callers must not share one mutable dict — the same aliasing bug that was
        hit with the reference sub-shape."""
        first = build_asset_family_keys()
        first["title"]["sortable"] = "mutated"
        assert _ASSET_INTRINSIC_KEYS["title"]["sortable"] is True
        assert build_asset_family_keys()["title"]["sortable"] is True

    def test_the_key_set_grows_it_never_shrinks(self) -> None:
        """The substantive contract change, and it is one-directional: keys appear as
        blocks are mounted. A consumer enumerating the five it remembers will ignore the
        rest rather than fail — which is why 9.3's readers move in the same epic."""
        before = set(build_asset_family_keys())
        after = set(build_asset_family_keys([_field("sampleRate"), _field("loudness")]))
        assert before < after


# --------------------------------------------------------------------------- #
# Wiring, and degrading safely until the catalog is seeded
# --------------------------------------------------------------------------- #


class TestTheDocumentWiring:
    def test_derived_fields_reach_the_document(self) -> None:
        document = build_capabilities_document("t1", _Port([_field("sampleRate")]))
        assert "sampleRate" in document["resolvableTypes"]["asset"]["keys"]

    def test_an_adapter_without_the_optional_method_still_works(self) -> None:
        """Requiring it would force every adapter to grow a stub returning `[]` — the
        same behaviour spelled three times and three places for it to drift."""
        document = build_capabilities_document("t1", _PortWithoutAssetFields())
        assert set(document["resolvableTypes"]["asset"]["keys"]) == set(_ASSET_INTRINSIC_KEYS)

    def test_a_broken_composition_degrades_to_the_kernel(self) -> None:
        """Same degradation rule the entity types already follow: one broken schema must
        not sink the whole document."""
        document = build_capabilities_document("t1", _Port(explode=True))
        keys = document["resolvableTypes"]["asset"]["keys"]
        assert set(keys) == set(_ASSET_INTRINSIC_KEYS)

    def test_the_asset_family_is_still_always_present(self) -> None:
        document = build_capabilities_document("t1", _PortWithoutAssetFields())
        assert "asset" in document["resolvableTypes"]

    def test_the_grammar_block_is_unchanged(self) -> None:
        """`#{type}:{key}:{value}` already expresses the new keys; only the key SET
        grew."""
        document = build_capabilities_document("t1", _Port([_field("sampleRate")]))
        assert document["grammar"]["sigil"] == "#"


class TestTheOldRuleIsGone:
    def test_the_docstring_no_longer_claims_the_keys_are_fixed(self) -> None:
        """The AC is that the rule is broken DELIBERATELY, so the text that stated it
        cannot be left contradicting the code."""
        import domain.capabilities as module

        assert "must NOT change with schema flags" not in module.__doc__

    def test_the_docstring_explains_what_replaced_it(self) -> None:
        import domain.capabilities as module

        assert "intrinsic kernel PLUS mounted block fields" in module.__doc__
        assert "growing" in module.__doc__

    def test_the_mention_versus_search_divergence_is_still_stated(self) -> None:
        """Only the "cannot be named" half was wrong. Search exposure is still decided by
        the tenant's search profile, and dropping that distinction would be a different
        and larger change."""
        import domain.capabilities as module

        assert "search profile" in module.__doc__
