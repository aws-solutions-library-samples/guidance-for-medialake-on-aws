"""The view-definition contract and the code that reads it must agree, both directions.

Two shipped defects, mirror images of each other, both in this one contract:

1. **Declared and read by nothing.** ``section.style.variant`` is a free-form string whose
   schema description claims it is "validated against the registry at the semantic stage".
   There is no such registry and no such rule — ``view_semantics.py`` contains no style
   rules at all — and no renderer reads it. It sat inside a closed ``style`` object whose
   ``additionalProperties: false`` shape is the enforcement that no raw style value can
   be smuggled through, so a free-text member was a hole in the exact invariant the object
   exists for.

2. **Read and declared by nothing.** The asset renderers read ``bindings.previewSize`` and
   ``bindings.pageSize`` (``assetSectionModel.assetPageSize`` / ``assetPreviewSize``), but
   ``COMPONENT_CONTRACTS`` declared neither for ``asset-gallery`` or ``asset-table``. So the
   semantic validator emitted ENTITYVIEW-029 "unknown binding key" against two keys the
   runtime genuinely uses: tuning an asset section's page size validated *with a warning*,
   which made the keys readable-but-unauthorable.

## Why these live in one test module

Both are the same failure: the contract is in one tree and its readers are in another, and
nothing read both. That is also why neither was caught by a unit test on either side — each
side is internally consistent. The tests below read the contract AND locate its readers, so
a future property that is declared-but-inert, or read-but-undeclared, fails here.

"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from domain.view_semantics import COMPONENT_CONTRACTS, MAX_PAGE_SIZE, validate_semantics

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CONTRACT = _REPO_ROOT / "contracts" / "entity-view-definition" / "view-definition.schema.json"
_FRONTEND_SRC = _REPO_ROOT / "frontend" / "src"

#: The RUNTIME renderer tree, and deliberately only that.
#:
#: An inspector control reading ``style?.density`` to populate a select is not evidence that
#: anything DRAWS the preset — which is the state ``density`` was once in
#: ("validated and inert") and the state ``variant`` was in. Scanning
#: ``features/entity-view-builder`` too would let an authoring control alone satisfy the
#: rule, so the scan is scoped to the renderer that has to honour the value.
_RENDERER_SRC = _FRONTEND_SRC / "features" / "entities" / "view-renderer"


def _style_objects() -> list[tuple[str, dict]]:
    """Every ``style`` preset object in the contract, as ``(json path, schema)``.

    ALL of them, not the first: a second ``style`` object could otherwise declare an inert
    preset and never be scanned. There is one today, and the count is asserted below so
    that a new one arrives as a visible decision rather than as silent non-coverage.
    """
    schema = json.loads(_CONTRACT.read_text(encoding="utf-8"))
    found: list[tuple[str, dict]] = []

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict) and isinstance(props.get("style"), dict):
                found.append((f"{path}.properties.style", props["style"]))
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    walk(schema, "$")
    return found


def _declared_presets() -> list[tuple[str, str]]:
    """``(json path, preset name)`` for every preset any ``style`` object declares."""
    return sorted(
        (path, preset)
        for path, style in _style_objects()
        for preset in (style.get("properties") or {})
    )


def _renderer_sources() -> list[Path]:
    """Every runtime renderer source, excluding tests (a test may name a dead key)."""
    out: list[Path] = []
    for pattern in ("**/*.ts", "**/*.tsx"):
        for path in _RENDERER_SRC.glob(pattern):
            if "__tests__" in path.parts or path.name.endswith((".test.ts", ".test.tsx")):
                continue
            out.append(path)
    return out


def test_the_contract_and_the_renderer_tree_were_actually_found():
    """Guards the path arithmetic. Every scan below is vacuous on an empty read."""
    assert _CONTRACT.is_file(), f"contract not at {_CONTRACT}"
    assert _declared_presets(), "no style presets found — the contract walk is wrong"
    sources = _renderer_sources()
    assert len(sources) > 20, f"only {len(sources)} renderer sources — the glob is wrong"


def test_the_contract_declares_exactly_one_style_object():
    """Pins the count the parametrisation covers.

    Not a rule about design — a tripwire. A second ``style`` object is fine, but it must
    arrive with someone having read this module, because the presets it declares get held
    to the reader rule below and its closure gets checked.
    """
    paths = [path for path, _ in _style_objects()]
    assert paths == ["$.$defs.section.properties.style"], paths


@pytest.mark.parametrize(("path", "preset"), _declared_presets(), ids=lambda v: v)
def test_every_declared_style_preset_has_a_renderer_that_reads_it(path: str, preset: str):
    """A closed preset object may only declare presets the RENDERER actually reads.

    ``style`` is the no-raw-style enforcement surface: the closed shape is what stops a raw style
    value being smuggled in. A member nothing reads does not just sit inert — it invites an
    author to set it, and its schema description is then a promise the platform does not
    keep. ``variant``'s description claimed semantic-stage registry validation that had
    never existed.

    The readers all spell it ``section.style?.<preset>``, so that is what is searched for,
    within the renderer tree only — see {@link _RENDERER_SRC} for why the inspector does
    not count as a reader.
    """
    needle = f"style?.{preset}"
    readers = [
        source.relative_to(_REPO_ROOT)
        for source in _renderer_sources()
        if needle in source.read_text(encoding="utf-8")
    ]
    assert readers, (
        f"{path} declares `{preset}` and no runtime renderer source reads `{needle}`. "
        "Either give it a reader or remove it from the closed preset object — a "
        "declared-but-inert preset is an authoring trap, and its description is a promise "
        "nothing keeps. An inspector control alone does not count: that is precisely the "
        "'validated and inert' state this rule exists to catch."
    )


@pytest.mark.parametrize(
    ("path", "style"), _style_objects(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_every_style_object_stays_closed(path: str, style: dict):
    """The property that makes the reader rule worth enforcing.

    If ``style`` were open, "every declared preset has a reader" would stop being the whole
    statement — an author could pass any key at all. Checks the schema keyword rather than
    the prose description, because the description is not what jsonschema enforces.
    """
    assert style.get("additionalProperties") is False, (
        f"{path} is not closed (additionalProperties="
        f"{style.get('additionalProperties')!r}). The closed shape IS the enforcement "
        "that no property here can carry a raw style value."
    )


# ---------------------------------------------------------------------------
# Direction 2: a binding key a renderer reads must be declared by the contract
# ---------------------------------------------------------------------------

#: `bindings.<key>` reads in the asset section model, which is where the two undeclared
#: keys were found. Matches the `section.bindings?.pageSize` form the readers use.
_BINDING_READ = re.compile(r"bindings\?\.([A-Za-z_][A-Za-z0-9_]*)")

#: The one binding key an asset section reads through a SHARED reader rather than through
#: its own model: `sectionSkeletons.previewSizeOf` resolves `previewSize` for every
#: list-rendering section, asset ones included, and is documented as its only reader.
#:
#: Named explicitly instead of scanning `sectionSkeletons.ts` wholesale, because that file
#: serves every component — it also reads `bindings?.fields`, which belongs to
#: `field-group` (declared there as a `field_binding`) and not to the asset components. A
#: whole-file scan attributes every component's keys to whichever contract is under test.
_SHARED_ASSET_BINDING_READS = ("previewSize",)


def _asset_binding_reads() -> set[str]:
    """Binding keys an asset section's readers actually pull off ``bindings``."""
    model = _FRONTEND_SRC / "features/entities/view-renderer/assets/assetSectionModel.ts"
    assert model.is_file(), f"reader moved: {model}"
    keys = set(_BINDING_READ.findall(model.read_text(encoding="utf-8")))

    skeletons = _FRONTEND_SRC / "features/entities/view-renderer/sectionSkeletons.ts"
    assert skeletons.is_file(), f"shared reader moved: {skeletons}"
    skeleton_text = skeletons.read_text(encoding="utf-8")
    for key in _SHARED_ASSET_BINDING_READS:
        assert f"bindings?.{key}" in skeleton_text, (
            f"`{key}` is listed as a shared asset binding read but "
            f"{skeletons.name} no longer reads it — re-check the attribution"
        )
        keys.add(key)
    return keys


def test_the_asset_binding_readers_were_actually_found():
    """Guards the regex. An empty match set makes the next test vacuous."""
    keys = _asset_binding_reads()
    assert keys, "no `bindings?.<key>` reads found — the regex or the file paths moved"
    assert {"previewSize", "pageSize"} <= keys, (
        f"the two keys this module is about are no longer read: found {sorted(keys)}"
    )


@pytest.mark.parametrize("component", ["asset-gallery", "asset-table"])
def test_asset_components_declare_every_binding_key_their_renderer_reads(component: str):
    """The mirror of the style rule: a key the runtime reads must be declared.

    Undeclared, the key collects ENTITYVIEW-029 on every definition that sets it — so the
    platform warns about its own supported authoring. Declared, the warning is available
    again for a key that really is a typo.
    """
    contract = COMPONENT_CONTRACTS[component]
    declared = (
        set(contract.field_bindings)
        | set(contract.namespace_bindings)
        | set(contract.opaque_bindings)
        | set(contract.numeric_bindings)
    )
    undeclared = sorted(_asset_binding_reads() - declared)
    assert not undeclared, (
        f"{component}'s renderer reads {undeclared} off `bindings` and the contract "
        f"declares {sorted(declared)}. The semantic validator will emit ENTITYVIEW-029 "
        "for each, so a correctly-authored section collects a warning."
    )


def _asset_definition(bindings: dict) -> dict:
    """A minimal definition holding one asset-gallery section with the given bindings."""
    return {
        "entityTypeId": "person",
        "sections": [
            {
                "id": "assets",
                "component": "asset-gallery",
                "title": "Assets",
                "bindings": bindings,
            }
        ],
    }


class TestTheWarningIsGoneForRealPayloads:
    """The end-to-end statement, through the validator rather than the contract table."""

    def test_a_tuned_asset_section_validates_without_an_unknown_binding_warning(self):
        findings = validate_semantics(_asset_definition({"previewSize": 4, "pageSize": 25}))
        unknown = [f for f in findings if f.code == "ENTITYVIEW-029"]
        assert not unknown, (
            "tuning an asset section's preview/page size still warns: "
            f"{[(f.field, f.message) for f in unknown]}"
        )

    def test_a_genuine_typo_on_an_asset_section_still_warns(self):
        """The reason declaring the keys is not the same as silencing the rule."""
        findings = validate_semantics(_asset_definition({"pagesize": 25}))
        unknown = [f for f in findings if f.code == "ENTITYVIEW-029"]
        assert [f.field for f in unknown] == ["sections.0.bindings.pagesize"], (
            f"expected exactly the typo to warn, got {[f.field for f in findings]}"
        )

    @pytest.mark.parametrize("bad", ["25", 0, -1, 2.5, None])
    def test_a_numeric_binding_that_is_not_a_positive_integer_is_refused(self, bad):
        """Declaring the keys must not open a silent-drop hole.

        The readers guard with ``positiveInt`` (``typeof === 'number' && isInteger && > 0``)
        and fall back to the default, so an authored ``"25"`` or ``0`` would render as the
        default with nothing said. Declaring the keys as merely *opaque* would have traded a
        false warning for that silent drop, which is the failure mode ``offers_rows``
        already exists to prevent elsewhere in this table.
        """
        findings = validate_semantics(_asset_definition({"pageSize": bad}))
        shapes = [f for f in findings if f.field == "sections.0.bindings.pageSize"]
        assert shapes, f"`pageSize: {bad!r}` was accepted; findings: {findings}"

    def test_true_is_not_a_page_size_even_though_python_calls_it_an_int(self):
        """``bool`` is an ``int`` subclass, so a naive check reads ``true`` as 1."""
        findings = validate_semantics(_asset_definition({"pageSize": True}))
        assert [f.field for f in findings if f.rule == "binding-shape"] == [
            "sections.0.bindings.pageSize"
        ], f"`pageSize: True` was accepted; findings: {findings}"


class TestTheCeilingsThatKeepAPublishedDefinitionHonest:
    """A value that validates and then renders as something else is the defect.

    Both rules here were relationship-only, so the asset channel — the ONE channel an
    asset section has — had neither. An asset section could publish ``pageSize: 500``
    (rendered as 100, and a 400 from the route on ``View all``) or
    ``previewSize: 50, pageSize: 10`` (rendered as 10) with nothing said either time.
    """

    def test_a_page_size_over_the_route_ceiling_is_refused(self):
        findings = validate_semantics(_asset_definition({"pageSize": 101}))
        shapes = [f for f in findings if f.field == "sections.0.bindings.pageSize"]
        assert shapes, f"`pageSize: 101` was accepted; findings: {findings}"
        assert "at most 100" in shapes[0].message

    def test_the_ceiling_itself_is_still_accepted(self):
        """An off-by-one here would refuse the largest legal page."""
        findings = validate_semantics(_asset_definition({"pageSize": MAX_PAGE_SIZE}))
        assert not [f for f in findings if f.field == "sections.0.bindings.pageSize"], findings

    def test_a_preview_larger_than_its_page_is_refused_on_the_asset_channel(self):
        findings = validate_semantics(_asset_definition({"previewSize": 50, "pageSize": 10}))
        assert [(f.code, f.field) for f in findings if f.rule == "preview-within-page"] == [
            ("ENTITYVIEW-018", "sections.0.bindings.previewSize")
        ], findings

    def test_the_asset_channel_reads_the_same_pagesize_default_as_the_contract(self):
        """``previewSize: 30`` with no ``pageSize`` exceeds the contract's default of 25.

        jsonschema does not inject defaults, so an omitted ``pageSize`` has to be read as
        25 rather than as "unknown" — the same correction the relationship rule already
        carries, and it matters more here because the asset channel has no schema default
        to fall back on at all.
        """
        findings = validate_semantics(_asset_definition({"previewSize": 30}))
        assert [f.rule for f in findings if f.rule == "preview-within-page"] == [
            "preview-within-page"
        ], findings

    @pytest.mark.parametrize("bad", [0, -1, True])
    def test_an_invalid_page_size_does_not_also_blame_previewsize(self, bad):
        """One wrong value produces one finding, against the key that is wrong.

        Comparing ``previewSize`` against a ``pageSize`` of ``0`` would report
        ``previewSize 5 exceeds pageSize 0`` — a derived finding naming the innocent key,
        which is what sends an author to fix the wrong line.
        """
        findings = validate_semantics(_asset_definition({"previewSize": 5, "pageSize": bad}))
        assert [f.field for f in findings if f.rule == "preview-within-page"] == [], findings
        assert [f.field for f in findings if f.rule == "binding-shape"] == [
            "sections.0.bindings.pageSize"
        ], findings

    def test_the_page_size_ceiling_agrees_with_the_route_that_enforces_it(self):
        """The number has three homes; this is the one that can be asserted in-process.

        The domain does not import the API layer, so ``MAX_PAGE_SIZE`` is mirrored rather
        than shared. A mirror that can drift is only safe if something compares them.
        """
        route = _REPO_ROOT / "backend" / "src" / "entities" / "api" / "routes" / "section_common.py"
        text = route.read_text(encoding="utf-8")
        assert f"MAX_PAGE_SIZE = {MAX_PAGE_SIZE}" in text, (
            f"the domain mirrors MAX_PAGE_SIZE = {MAX_PAGE_SIZE}, and "
            f"{route.name} no longer agrees — a definition would validate and then 400"
        )

    def test_the_page_size_ceiling_agrees_with_the_contract_it_mirrors(self):
        """And with ``relationshipProfile.pageSize.maximum``, the declared half."""
        schema = json.loads(_CONTRACT.read_text(encoding="utf-8"))
        maxima: list[int] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                if node.get("description", "").startswith("Rows per page"):
                    maxima.append(node["maximum"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(schema)
        assert maxima, "no `pageSize` declaration found in the contract — path arithmetic moved"
        assert set(maxima) == {MAX_PAGE_SIZE}, (
            f"the contract declares pageSize maximum {maxima} and the domain mirrors "
            f"{MAX_PAGE_SIZE}"
        )


# ---------------------------------------------------------------------------
# The empty-handling flags: declared, read, and honoured by the same components
# ---------------------------------------------------------------------------


def _schema() -> dict:
    return json.loads(_CONTRACT.read_text(encoding="utf-8"))


def test_the_empty_handling_flags_are_declared_on_the_section_and_the_page():
    schema = _schema()
    section = schema["$defs"]["section"]["properties"]
    for flag in ("hideEmptyFields", "hideWhenEmpty"):
        assert section[flag]["type"] == "boolean", flag
    defaults = schema["properties"]["sectionDefaults"]
    assert defaults["additionalProperties"] is False
    assert set(defaults["properties"]) == {"hideEmptyFields", "hideWhenEmpty"}
    assert defaults.get("required") is None


def test_the_renderer_reads_the_empty_handling_flags_through_one_resolver():
    """A declared flag nothing reads is an authoring trap, the same rule as style presets."""
    sources = {source.name: source.read_text(encoding="utf-8") for source in _renderer_sources()}
    resolver = sources["sectionFlags.ts"]
    for name in ("section.hideEmptyFields", "section.hideWhenEmpty"):
        assert name in resolver, name
    assert "pageDefaults?.hideEmptyFields" in resolver
    assert "pageDefaults?.hideWhenEmpty" in resolver
    # The page object is what feeds `pageDefaults`: the composition passes the body's block.
    assert "body?.sectionDefaults" in sources["ViewComposition.tsx"]


def test_the_metadata_table_declares_the_fields_binding_the_renderer_reads():
    contract = COMPONENT_CONTRACTS["metadata-table"]
    assert "fields" in (
        *contract.field_bindings,
        *contract.opaque_bindings,
    )
    # `sectionFieldEntries` is the one reader; it must keep reading `bindings.fields`.
    model = _RENDERER_SRC / "metadata" / "metadataSectionModel.ts"
    assert "bindings?.fields" in model.read_text(encoding="utf-8")


def test_the_builder_offers_each_flag_exactly_where_the_server_honours_it():
    """The inspector's two component sets mirror the contract table, by name."""
    capabilities = (
        _FRONTEND_SRC / "features" / "entity-view-builder" / "model" / "componentCapabilities.ts"
    ).read_text(encoding="utf-8")

    def declared(const: str) -> set[str]:
        match = re.search(rf"export const {const}[^=]*=\s*new Set\(\[(.*?)\]\)", capabilities, re.S)
        assert match, const
        return set(re.findall(r"'([a-z-]+)'", match.group(1)))

    assert declared("HIDE_EMPTY_FIELDS_COMPONENTS") == {
        key for key, c in COMPONENT_CONTRACTS.items() if c.honours_hide_empty_fields
    }
    assert declared("HIDE_WHEN_EMPTY_COMPONENTS") == {
        key for key, c in COMPONENT_CONTRACTS.items() if c.honours_hide_when_empty
    }


# ---------------------------------------------------------------------------
# Layout: every new contract value has a reader
# ---------------------------------------------------------------------------


def test_the_layout_vocabulary_is_declared_and_each_value_has_a_renderer_reader():
    schema = _schema()
    presets = schema["properties"]["columns"]["enum"]
    assert presets == ["one", "two", "three", "wide-left", "wide-right"]
    group = schema["properties"]["groups"]["items"]["properties"]["columns"]
    assert group["enum"] == presets
    placement = next(
        branch
        for branch in schema["$defs"]["section"]["properties"]["placement"]["oneOf"]
        if "zone" in branch.get("properties", {})
    )["properties"]
    assert placement["zone"]["enum"] == ["a", "b", "c"]
    assert placement["span"]["enum"] == [1, 2, 3]
    assert schema["$defs"]["section"]["properties"]["style"]["properties"]["span"]["enum"] == [
        1,
        2,
        3,
    ]

    layout = (_RENDERER_SRC / "layout.ts").read_text(encoding="utf-8")
    for preset in presets:
        assert f"'{preset}'" in layout, f"layout.ts never mentions the '{preset}' preset"
    assert "body?.columns" in (_RENDERER_SRC / "ViewComposition.tsx").read_text(encoding="utf-8")
    assert "group.columns" in layout or "band.group.columns" in (
        _RENDERER_SRC / "ContentRegion.tsx"
    ).read_text(encoding="utf-8")


def test_the_backend_preset_table_matches_the_contract():
    from domain.view_semantics import COLUMN_PRESET_ZONES

    assert set(COLUMN_PRESET_ZONES) == set(_schema()["properties"]["columns"]["enum"])
