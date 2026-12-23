"""Every seeded segment field must be QUERYABLE, not merely stored.

A segment document carries a lane's validated payload under ``metadata.{namespace}``, and
a query addresses a field at ``metadata.{namespace}.{field}`` through its block binding.
Three things make that path real, and nothing in the code forces them to agree:

1. the **schema catalog** declares the field on a ``plane == "segment"`` block and the
   seeder derives the block major's ``metadata.{namespace}`` mapping with
   ``mapping_for_block_major`` — one derivation, shared with tenant-authored majors;
2. the **assets indexer** writes the WHOLE payload under ``metadata.{namespace}`` (no
   per-lane allow-list to extend);
3. the **search mapping** keeps ``metadata`` as the block-mapping container
   (``dynamic: false`` with no hand-written lane properties), so what
   ``apply_block_mapping`` adds for ``plane == "segment"`` is the only mapping a lane
   field has, and a field the block does not declare queryable is unqueryable by design.

The failure modes this guards: the indexer growing back a hand-maintained promotion
tuple (which cannot serve a tenant's lane and once failed every lane on one missing
attribute), the mapping growing back hand-written lane columns beside the display
projection (two copies of each seeded schema), and the generator producing nothing for
a seeded segment field (silently unqueryable). It spans domains by loading each module
from its own path because the three services deliberately do not import one another.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "src"
_LAYER = Path(__file__).resolve().parents[3] / "layers" / "shared-utilities" / "python"

#: Platform-injected and projected outside the payload: the OTIO range is mapped as
#: `time_range` (enabled: false) with derived `start_ms`/`end_ms`, and the indexer
#: leaves it out of ``metadata.{namespace}`` on purpose.
_HANDLED_OUTSIDE_PAYLOAD = {"timerange"}

#: The four display columns every segment document mirrors to the top level, for
#: lane-agnostic readers. Anything else at the top level that names a payload field is
#: a hand-written lane column creeping back.
_DISPLAY_PROJECTION = {"label", "notes", "confidence", "speaker"}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _with_schema_path():
    original = list(sys.path)
    sys.path.insert(0, str(_SRC / "schema"))
    sys.path.insert(0, str(_LAYER))
    for stale in [m for m in sys.modules if m.startswith(("domain", "infra", "workers"))]:
        del sys.modules[stale]
    return original


def _restore(original):
    sys.path[:] = original
    for stale in [m for m in sys.modules if m.startswith(("domain", "infra", "workers"))]:
        del sys.modules[stale]


@pytest.fixture(scope="module")
def seeded_segment_blocks() -> list:
    """Every ``plane == "segment"`` block in the V2 catalog."""
    original = _with_schema_path()
    try:
        from domain.catalog import SYSTEM_BLOCKS  # noqa: PLC0415

        return [b for b in SYSTEM_BLOCKS if b.plane == "segment"]
    finally:
        _restore(original)


@pytest.fixture(scope="module")
def generated_mappings(seeded_segment_blocks) -> dict[str, tuple[dict, list[str], set[str]]]:
    """namespace -> (generated ``metadata.{ns}`` mapping, queryable field names, the names of
    the fields that carry an index flag), derived
    the way the seeder derives them before emitting ``BlockVersionPublished``: a
    ``BlockFieldReference`` per catalog field and a ``Field`` record built by the seeder's
    own ``_capability_floor``, through the one shared ``mapping_for_block_major``."""
    original = _with_schema_path()
    try:
        from domain.catalog import CANONICAL_FIELDS  # noqa: PLC0415
        from domain.mapping_generator import mapping_for_block_major  # noqa: PLC0415
        from domain.records import BlockFieldReference, Field  # noqa: PLC0415
        from domain.vocabulary import Origin  # noqa: PLC0415
        from workers.seed_catalog.handler import _capability_floor  # noqa: PLC0415

        by_id = {f.field_id: f for f in CANONICAL_FIELDS}
        out: dict[str, tuple[dict, list[str], set[str]]] = {}
        for block in seeded_segment_blocks:
            references = [
                BlockFieldReference(field_id=fid, name=by_id[fid].name, required=False)
                for fid in block.field_ids
                if fid in by_id
            ]
            records = [
                Field(
                    field_id=by_id[fid].field_id,
                    type=by_id[fid].field_type,
                    origin=Origin.SYSTEM,
                    display_name=by_id[fid].display_name,
                    constraints=dict(by_id[fid].constraints),
                    capability_floor=_capability_floor(by_id[fid]),
                    immutable=True,
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-01T00:00:00Z",
                    created_by="test",
                )
                for fid in block.field_ids
                if fid in by_id
            ]
            mapping, queryable, _ = mapping_for_block_major(
                references=references,
                resolved_fields=records,
            )
            flagged = {
                record_name
                for record_name, floor in (
                    (by_id[fid].name, _capability_floor(by_id[fid]))
                    for fid in block.field_ids
                    if fid in by_id
                )
                if floor.searchable or floor.filterable or floor.sortable
            }
            out[block.namespace] = (mapping, queryable, flagged)
        return out
    finally:
        _restore(original)


@pytest.fixture(scope="module")
def indexer_models():
    return _load("_seg_models", _SRC / "assets" / "workers" / "index_segments" / "models.py")


@pytest.fixture(scope="module")
def segment_mapping() -> dict:
    import json

    baseline = _SRC.parents[1] / "contracts" / "indexes" / "assets.baseline.json"
    return json.loads(baseline.read_text(encoding="utf-8"))["kinds"]["segment"]


def test_seeded_segment_blocks_exist(seeded_segment_blocks):
    """Guard against the fixture silently resolving nothing and passing vacuously."""
    assert seeded_segment_blocks, "no seeded plane=segment blocks were found"


def test_every_flagged_seeded_segment_field_gets_a_generated_mapping(
    seeded_segment_blocks, generated_mappings
):
    """The one derivation produces a ``metadata.{ns}.{field}`` entry for every declared field
    that carries an index flag, so the field has a path a binding can point at."""
    missing: list[str] = []
    for block in seeded_segment_blocks:
        mapping, _, flagged = generated_mappings[block.namespace]
        properties = (mapping or {}).get("properties") or {}
        for field in block.fields:
            if field.name in _HANDLED_OUTSIDE_PAYLOAD or field.name not in flagged:
                continue
            if field.name not in properties:
                missing.append(f"{block.namespace}.{field.name}")
    assert not missing, (
        "flagged seeded segment fields produce no generated mapping entry, so no binding can "
        f"ever address them: {missing}"
    )


def test_an_unflagged_seeded_segment_field_is_stored_only(
    seeded_segment_blocks, generated_mappings
):
    """Only a named field with an index flag is indexed. A field with none (the crop
    rectangle of a reframe lane) is stored and gets no path, so the index does not grow a
    column nothing can search, filter or sort on."""
    typed: list[str] = []
    unflagged = 0
    for block in seeded_segment_blocks:
        mapping, _, flagged = generated_mappings[block.namespace]
        properties = (mapping or {}).get("properties") or {}
        for field in block.fields:
            if field.name in _HANDLED_OUTSIDE_PAYLOAD or field.name in flagged:
                continue
            unflagged += 1
            if field.name in properties:
                typed.append(f"{block.namespace}.{field.name}")
    assert unflagged, "no unflagged seeded segment field was found; this guard is vacuous"
    assert not typed, f"unflagged seeded segment fields were given an index path: {typed}"


def test_indexer_has_no_per_lane_promotion_list(indexer_models):
    """The indexer mirrors ONLY the display projection; the payload rides
    ``metadata.{namespace}`` whole. A ``PAYLOAD_FIELDS`` allow-list is the thing this
    plan deleted — it cannot serve a tenant's lane and once stopped every lane indexing."""
    assert not hasattr(indexer_models, "PAYLOAD_FIELDS")
    assert set(indexer_models.DISPLAY_FIELDS) == _DISPLAY_PROJECTION
    from dataclasses import fields as dc_fields  # noqa: PLC0415

    top_level = {f.name for f in dc_fields(indexer_models.SegmentIndexDocument)}
    lane_columns = {
        "language",
        "translated",
        "sentiment",
        "personId",
        "nameSource",
        "shotIndex",
        "shotType",
        "syncPop",
        "flashFrame",
        "recurrenceGroup",
        "regionIndex",
        "bpm",
        "unknownLabel",
        "model",
        "modelVersion",
    }
    assert not (top_level & lane_columns), sorted(top_level & lane_columns)


def test_search_mapping_has_only_the_display_projection_at_top_level(
    seeded_segment_blocks, segment_mapping
):
    """No seeded lane field is hand-mapped at the top level beyond the display
    projection. A lane field's mapping arrives through ``apply_block_mapping`` under
    ``metadata``; a hand-written copy here is a second schema that drifts."""
    properties = set(segment_mapping["mappings"]["properties"])
    seeded_fields = {
        f.name
        for block in seeded_segment_blocks
        for f in block.fields
        if f.name not in _HANDLED_OUTSIDE_PAYLOAD
    }
    hand_mapped = (properties & seeded_fields) - _DISPLAY_PROJECTION
    assert not hand_mapped, sorted(hand_mapped)
    assert properties >= _DISPLAY_PROJECTION


def test_the_segment_mapping_is_not_dynamic(segment_mapping):
    """The premise: under ``dynamic: false`` the generated block mapping is the only way
    a lane field becomes queryable, which is exactly the single path this plan wants."""
    assert segment_mapping["mappings"]["dynamic"] is False


def test_the_metadata_block_is_the_block_mapping_container(segment_mapping):
    """``metadata`` ships closed and empty: ``apply_block_mapping`` adds each published
    block's ``metadata.{namespace}`` sub-mapping at runtime (``index_for_plane("segment")``),
    and a field no block declares queryable stays unqueryable by design."""
    metadata = segment_mapping["mappings"]["properties"]["metadata"]
    assert metadata["dynamic"] is False
    assert not metadata.get("properties")


# ---------------------------------------------------------------------------
# Lane leaves that other domains KEY ON must be exact-valued in the generated mapping
# ---------------------------------------------------------------------------

#: (namespace, field, expected mapping type). ``personId``/``nameSource`` because erasure
#: and the rollup ledger filter on them; the ``video.shots`` leaves because FILTER/FACET/
#: SORT bind only to a doc-valued type — a `text` leaf would make a filter for
#: ``shotType: "static"`` compare against analyzer tokens and silently match nothing.
_EXACT_VALUED_LEAVES = (
    ("appearances.people", "personId", "keyword"),
    ("appearances.people", "nameSource", "keyword"),
    # ``long``, not the hand mapping's former ``integer``: the shared generator maps every
    # schema ``integer`` to ``long`` so a seeded and a tenant lane agree, and the invariant
    # that matters here is "exact-valued and bindable", not the doc-values width.
    ("video.shots", "shotIndex", "long"),
    ("video.shots", "shotType", "keyword"),
    ("video.shots", "syncPop", "boolean"),
    ("video.shots", "flashFrame", "boolean"),
    ("video.shots", "recurrenceGroup", "keyword"),
)


@pytest.mark.parametrize(("namespace", "field", "expected"), _EXACT_VALUED_LEAVES)
def test_keyed_on_lane_leaves_are_exact_valued_in_the_generated_mapping(
    generated_mappings, namespace, field, expected
):
    mapping, queryable, _flagged = generated_mappings[namespace]
    props = (mapping or {}).get("properties") or {}
    assert field in props, f"{namespace}.{field} has no generated mapping"
    assert props[field]["type"] == expected, (namespace, field, props[field])
    assert field in queryable, f"{namespace}.{field} is mapped but not declared queryable"


def test_shot_type_is_not_analyzed(generated_mappings):
    mapping, _, _flagged = generated_mappings["video.shots"]
    assert "fields" not in mapping["properties"]["shotType"]
