"""The seeded content bindings must target fields that actually exist.

``validate_binding`` gate 3 (plan F.1) rejects a binding whose physical target is
absent from the projection mapping. A seeded binding that fails it does not fail
loudly at deploy: the profile publishes DEGRADED, the control renders against
nothing, and the search silently returns no matches for that field.

Each binding validates against the projection that HOLDS its field, resolved by
``_projections_of``: asset field ids against ``ASSET_SEARCH_MAPPING``, segment field ids
against ``SEGMENT_SEARCH_MAPPING``, and the shared ``content.*`` spine against all three,
because the seed writes those bindings into every projection. The publish gate resolves a
profile the same way, so a binding checked against the wrong mapping is a binding that
publishes degraded.

That per-kind resolution is what replaced the unified index. A binding validated against
the wrong projection is the failure this file exists to catch, and it is now MORE likely
than before rather than less — there are three mappings to pick from instead of one.

The mapping has specific traps this guards, all of which the seeder's comments
record having been hit before:

* ``notes`` is ``text`` with NO ``.keyword`` sub-field, so a ``notes.keyword``
  facet would match nothing.
* ``speaker`` / ``document_kind`` / ``namespace`` / ``asset_type`` / ``status`` are
  BARE keywords, so a derived ``<field>.keyword`` would match nothing either.
* ``status`` is the OWNING asset's lifecycle state on BOTH kinds. While the segment
  plane called it ``asset_status``, the mandatory lifecycle exclusion — a
  ``must_not`` on ``status`` — excluded nothing at all on segments, because under
  ``dynamic: false`` a ``must_not`` on an absent field matches no documents and
  therefore removes none. Every moment of a trashed asset stayed searchable.

Physical targets are therefore spelled out verbatim in the seed (plan F.0 forbids
deriving them), and this test is what keeps them honest against the mapping.

"""

from __future__ import annotations

import ast
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_HANDLER = REPO_ROOT / "infra" / "custom_resources" / "seed_search_profile" / "handler.py"
BASELINES = REPO_ROOT / "contracts" / "indexes"

#: Each search channel id and the (baseline family, kind) whose mapping holds its fields.
_CHANNEL_KINDS = {
    "asset": ("assets", "asset"),
    "segment": ("assets", "segment"),
    "entity": ("entities", "entity"),
}


def _kind_mapping(projection: str) -> dict:
    """The content-index baseline mapping (``{"mappings": ...}``) of a channel's kind."""
    import json

    family, kind = _CHANNEL_KINDS[projection]
    document = json.loads((BASELINES / f"{family}.baseline.json").read_text(encoding="utf-8"))
    return {"mappings": document["kinds"][kind]["mappings"]}


SHARED_LAYER = REPO_ROOT / "layers" / "shared-utilities" / "python"

#: Aggregatable leaf types — what a facet, sort or exact filter needs.
AGGREGATABLE = {"keyword", "long", "integer", "float", "double", "boolean", "date"}

#: The execution-side profile model. The seeder cannot import it — it runs as a Lambda
#: with no domain layer — so the numbers it needs are restated in its own source, and a
#: restated number drifts. Read the real one instead of trusting the copy.
SEARCH_PROFILE_DOMAIN = REPO_ROOT / "backend" / "src" / "search" / "domain" / "profile.py"


def _domain_constant(name: str):
    return next(
        ast.literal_eval(stmt.value)
        for stmt in ast.parse(SEARCH_PROFILE_DOMAIN.read_text(encoding="utf-8")).body
        if isinstance(stmt, ast.Assign)
        and isinstance(stmt.targets[0], ast.Name)
        and stmt.targets[0].id == name
    )


def _seed_constants() -> dict:
    """Every module-level constant and helper, without importing the handler.

    The handler imports boto3 at module scope and builds a DynamoDB resource, so a
    real import would need AWS credentials. Instead its top-level ASSIGN and
    FUNCTIONDEF statements are re-executed in an empty namespace: that evaluates the
    f-strings the binding ids are built from — which ``ast.literal_eval`` cannot do —
    while still refusing to run anything that needs a runtime (the ``dynamodb =
    boto3.resource(...)`` assignment raises NameError and is skipped).

    FunctionDefs are included for two reasons, and the first one is load-bearing:
    ``_CONTENT_BINDINGS`` is built by CALLING ``_merge_bindings``, so an
    Assign-only reader would silently leave it out of the namespace and every test
    over it would vacuously pass. The second is that it lets the tests below invoke
    ``_profile_item`` and ``_bindings_item`` for real and assert on the actual item,
    rather than string-matching the source.

    Order matters: the statements run top-to-bottom in one shared namespace, so a
    constant built from an earlier one resolves.
    """
    tree = ast.parse(SEED_HANDLER.read_text(encoding="utf-8"))
    # `_now()` is the only stdlib dependency the item builders have; seeding it here
    # means the builders are callable without importing the handler.
    namespace: dict[str, object] = {"datetime": datetime, "UTC": UTC}
    for node in tree.body:
        is_assign = isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        # Annotated module constants are AnnAssign, not Assign — omitting them would
        # drop constants the item builders close over.
        is_ann_assign = isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        is_func = isinstance(node, ast.FunctionDef)
        if not (is_assign or is_ann_assign or is_func):
            continue
        module = ast.Module(body=[node], type_ignores=[])
        try:
            exec(compile(module, "<seed-constants>", "exec"), namespace)  # noqa: S102
        except Exception:  # noqa: BLE001 — anything needing a runtime is not a constant
            continue
    return namespace


def _seed_constant(name: str):
    """Read one module-level constant or helper out of the handler."""
    namespace = _seed_constants()
    assert name in namespace, f"{name} not found in {SEED_HANDLER.name}"
    return namespace[name]


@pytest.fixture(scope="module")
def seed() -> dict:
    return _seed_constants()


@pytest.fixture(scope="module")
def projection_properties() -> dict[str, dict]:
    """Each projection's property map, keyed by projection id.

    Three now, not one. A binding must be validated against the projection that holds
    its field — validating every binding against a single mapping was correct only while
    one index held every kind, and doing it now would reject every segment binding for
    being absent from the asset mapping.
    """
    return {
        projection: _kind_mapping(projection)["mappings"]["properties"]
        for projection in _CHANNEL_KINDS
    }


@pytest.fixture(scope="module")
def content_mapping_properties(projection_properties) -> dict:
    """Back-compat alias for the asset projection, which most assertions here read."""
    return projection_properties["asset"]


def _mapping_leaf(properties: dict, physical_field: str) -> dict | None:
    """Resolve a dotted physical field, including a ``.keyword`` multi-field."""
    parts = physical_field.split(".")
    current = properties
    spec: dict | None = None
    for index, part in enumerate(parts):
        if part not in current and index > 0 and spec is not None:
            sub = (spec.get("fields") or {}).get(part)
            return sub if isinstance(sub, dict) else None
        spec = current.get(part)
        if not isinstance(spec, dict):
            return None
        current = spec.get("properties") or {}
    return spec


# ---------------------------------------------------------------------------
# The merged binding set
# ---------------------------------------------------------------------------


def test_the_seed_declares_one_merged_binding_set(seed):
    """Guard against the ast reader silently returning nothing.

    Specifically load-bearing here: ``_CONTENT_BINDINGS`` is produced by a function
    CALL, which the previous Assign-only reader could not evaluate, so its absence
    would have made every test below pass over an empty list.
    """
    bindings = seed["_CONTENT_BINDINGS"]
    assert isinstance(bindings, list)
    # The union of the asset, technical, segment and spine groups.
    assert len(bindings) >= 30, len(bindings)


def test_the_merged_set_has_no_duplicate_field_ids(seed):
    """``BindingProjection`` resolves by field id, so a duplicate makes which
    binding wins depend on iteration order — and the loser's operations vanish."""
    ids = [b["field_id"] for b in seed["_CONTENT_BINDINGS"]]
    duplicates = sorted({field_id for field_id in ids if ids.count(field_id) > 1})
    assert not duplicates, f"duplicate field ids in the merged set: {duplicates}"


def test_merging_unions_operations_rather_than_overwriting(seed):
    """``asset.assetType`` is faceted on both planes and additionally feeds
    suggestions from the asset side. Concatenating the groups would drop `suggest`."""
    merged = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
    asset_type = merged["asset.assetType"]
    assert set(asset_type["operations"]) >= {"facet", "filter", "suggest"}


def test_merging_refuses_a_conflicting_physical_target(seed):
    """The failure mode this exists to catch: two planes naming one field
    differently. A silent winner would mean the lifecycle facet filtering one kind
    and not the other — so a conflict must fail the DEPLOY, not a query."""
    merge = seed["_merge_bindings"]
    left = [{"field_id": "f", "mapping_type": "keyword", "operations": {"filter": "status"}}]
    right = [{"field_id": "f", "mapping_type": "keyword", "operations": {"filter": "asset_status"}}]
    with pytest.raises(ValueError, match="cannot mean both"):
        merge(left, right)


def test_merging_refuses_a_conflicting_mapping_type(seed):
    """One logical field cannot be both a keyword and a float: the control type and
    the aggregation are both chosen from it."""
    merge = seed["_merge_bindings"]
    left = [{"field_id": "f", "mapping_type": "keyword", "operations": {"facet": "x"}}]
    right = [{"field_id": "f", "mapping_type": "float", "operations": {"facet": "x"}}]
    with pytest.raises(ValueError, match="declares mapping_type"):
        merge(left, right)


def _segment_block_fields(scope: str | None = None) -> dict[str, set[str]]:
    """namespace -> field names of the V2 catalog blocks of one kind.

    By default every ``plane == "segment"`` block; with ``scope="representation"`` every
    per-file block (the source file's named values, indexed on the asset document).

    A block field's mapping is generated from its block at runtime
    (the indexes reconciler adds ``metadata.{namespace}``), so it is absent from the static
    projection; that the generator produces an entry for every catalog field is pinned by
    ``backend/tests/architecture/test_segment_field_queryability.py``.
    """
    original = list(sys.path)
    sys.path.insert(0, str(REPO_ROOT / "backend" / "src" / "schema"))
    sys.path.insert(0, str(REPO_ROOT / "layers" / "shared-utilities" / "python"))
    shadowed = {m: sys.modules.pop(m) for m in list(sys.modules) if m.split(".")[0] == "domain"}
    try:
        from domain.catalog import SYSTEM_BLOCKS  # noqa: PLC0415

        return {
            b.namespace: {f.name for f in b.fields}
            for b in SYSTEM_BLOCKS
            if (b.scope == scope if scope else b.plane == "segment")
        }
    finally:
        for m in [m for m in sys.modules if m.split(".")[0] == "domain"]:
            del sys.modules[m]
        sys.modules.update(shadowed)
        sys.path[:] = original


def _block_bound(physical: str, blocks: dict[str, set[str]]) -> bool:
    """True when ``physical`` is ``metadata.{namespace}.{field}`` of a seeded segment block."""
    if not physical.startswith("metadata."):
        return False
    rest = physical[len("metadata.") :]
    return any(
        rest.startswith(f"{ns}.") and rest[len(ns) + 1 :] in fields for ns, fields in blocks.items()
    )


def test_every_seeded_binding_targets_a_mapped_field(seed, projection_properties):
    """Checked against the ROWS the seed actually writes, projection by projection — not
    against a prefix guess of where a field goes — so a field bound on two media projections
    (the entity-link fields, search projection) is validated against BOTH mappings. The segment
    projection once lacked the entity fields its binding named, and the lane compiled
    `match_none` for every entity filter."""
    missing: list[str] = []
    segment_blocks = _segment_block_fields()
    per_file_blocks = _segment_block_fields("representation")
    for projection in seed["PROJECTIONS"]:
        properties = projection_properties[projection]
        for binding in seed["_bindings_item"]("t-1", projection)["bindings"]:
            for operation, physical in binding["operations"].items():
                if projection == "segment" and _block_bound(physical, segment_blocks):
                    continue
                if projection == "asset" and _block_bound(physical, per_file_blocks):
                    continue
                if _mapping_leaf(properties, physical) is None:
                    missing.append(
                        f"{binding['field_id']}.{operation} -> {physical} ({projection})"
                    )
    assert not missing, (
        "seeded bindings target physical fields absent from the projection that holds "
        "their field, so validate_binding gate 3 rejects them and the profile publishes "
        "degraded:\n  " + "\n  ".join(missing)
    )


def test_facet_and_sort_targets_are_aggregatable(seed, content_mapping_properties):
    """A facet or sort on an analyzed ``text`` field is the specific silent failure
    this guards: it needs a ``keyword`` (or numeric/boolean/date) target, not the
    analyzed field."""
    offenders: list[str] = []
    for binding in seed["_CONTENT_BINDINGS"]:
        for operation in ("facet", "sort", "filter"):
            physical = binding["operations"].get(operation)
            if not physical:
                continue
            leaf = _mapping_leaf(content_mapping_properties, physical)
            if leaf and leaf.get("type") not in AGGREGATABLE:
                offenders.append(
                    f"{binding['field_id']}.{operation} -> {physical} is {leaf.get('type')}"
                )
    assert not offenders, "facet/sort/filter targets must be aggregatable:\n  " + "\n  ".join(
        offenders
    )


def test_keyword_search_targets_are_analyzed_text(seed, content_mapping_properties):
    """The mirror image, and a hard requirement of ``combined_fields`` rather than a
    preference: the query answers ``400 … does not support [combined_fields]`` for a
    keyword field. It is also why `speaker` is bound for facet/filter and not keyword
    even though Schema marks it searchable."""
    offenders: list[str] = []
    for binding in seed["_CONTENT_BINDINGS"]:
        physical = binding["operations"].get("keyword")
        if not physical:
            continue
        leaf = _mapping_leaf(content_mapping_properties, physical)
        if leaf and leaf.get("type") != "text":
            offenders.append(f"{binding['field_id']} -> {physical} is {leaf.get('type')}")
    assert not offenders, "keyword-search targets must be analyzed text:\n  " + "\n  ".join(
        offenders
    )


def test_the_segment_lifecycle_field_is_named_status(seed):
    """The regression guard for the lifecycle hole.

    ``_EXCLUDED_STATUSES`` is applied as a ``must_not`` on ``status`` for every
    query and every kind. Under ``dynamic: false`` a ``must_not`` on an ABSENT field
    excludes nothing, so while segments carried ``asset_status`` a trashed asset
    disappeared from search while all of its moments stayed fully searchable.
    """
    targets = {
        physical
        for binding in seed["_CONTENT_BINDINGS"]
        for physical in binding["operations"].values()
    }
    assert "asset_status" not in targets, (
        "no binding may target `asset_status`: segments carry the owning asset's "
        "lifecycle state under `status`, the same name the asset plane uses"
    )
    merged = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
    assert merged["asset.status"]["operations"] == {"facet": "status", "filter": "status"}


def test_the_kind_discriminator_is_bound_under_a_kind_neutral_id(seed):
    """It discriminates EVERY kind — `asset` as much as `observation`/`chunk`, and
    `entity` when entities join — so a `segment.` prefix would need renaming, and a
    renamed field id orphans every profile that referenced it (owner decision 3)."""
    merged = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
    assert "content.documentKind" in merged
    assert "segment.documentKind" not in merged
    assert merged["content.documentKind"]["operations"]["filter"] == "document_kind"


def test_the_spine_is_bound_for_keyword_search_only(seed):
    """``search_text`` is the one field with one set of collection statistics, which
    is what makes a PHRASE comparable across kinds — ``combined_fields`` has no
    phrase support at all. An exact term over a concatenation of a filename and a
    transcript is meaningless, so it gets no facet/sort/filter target."""
    merged = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
    spine = merged["content.searchText"]
    assert spine["operations"] == {"keyword": "search_text"}
    assert spine["mapping_type"] == "text"


# ---------------------------------------------------------------------------
# What the profile exposes
# ---------------------------------------------------------------------------


class TestSeededProfileExposesWhatItBinds:
    """A binding alone does not make a field usable.

    Found live: all 14 technical bindings resolved correctly and `POST /search/query`
    STILL returned every document for `duration >= 1_000_000_000`. The query
    builder's filterable set is exactly the profile's facet list
    (`allowed = {b.field_id for b in profile.facets}`), so a bound-but-unexposed
    field is not a rejected filter — it is a silently absent one.
    """

    def test_every_technical_binding_is_exposed_as_a_facet_or_a_sort(self, seed):
        bound = {b["field_id"] for b in seed["_TECHNICAL_BINDINGS"]}
        exposed = {f["field_id"] for f in seed["_FACETS"]} | {s["field_id"] for s in seed["_SORTS"]}
        unreachable = bound - exposed
        assert not unreachable, (
            f"bound but unreachable through the profile path: {sorted(unreachable)}"
        )

    def test_every_facet_has_a_facet_binding(self, seed):
        """A facet without a FACET target degrades on EVERY query (`build_aggregations`
        omits it and records `projectionBindingMissing`), so seeding one would make
        the plan's degradation list permanent noise."""
        ops = {b["field_id"]: set(b["operations"]) for b in seed["_CONTENT_BINDINGS"]}
        missing = [
            f["field_id"] for f in seed["_FACETS"] if "facet" not in ops.get(f["field_id"], ())
        ]
        assert not missing, f"facets with no facet binding: {missing}"

    def test_every_sort_has_a_sort_binding(self, seed):
        """Bug 1d: a sort with no target was advertised and then ignored."""
        ops = {b["field_id"]: set(b["operations"]) for b in seed["_CONTENT_BINDINGS"]}
        missing = [
            s["field_id"] for s in seed["_SORTS"] if "sort" not in ops.get(s["field_id"], ())
        ]
        assert not missing, f"sorts with no sort binding: {missing}"

    def test_every_keyword_field_has_a_keyword_binding(self, seed):
        ops = {b["field_id"]: set(b["operations"]) for b in seed["_CONTENT_BINDINGS"]}
        missing = [
            k["field_id"]
            for k in seed["_KEYWORD_FIELDS"]
            if "keyword" not in ops.get(k["field_id"], ())
        ]
        assert not missing, f"keyword fields with no keyword binding: {missing}"

    def test_every_inline_command_and_suggest_field_is_bound(self, seed):
        """An inline command naming an unbound field puts a dead entry in the slash
        menu; a suggest field with no SUGGEST target returns nothing forever."""
        ops = {b["field_id"]: set(b["operations"]) for b in seed["_CONTENT_BINDINGS"]}
        for command in seed["_INLINE_COMMANDS"]:
            for field_id in command["fieldIds"]:
                assert "filter" in ops.get(field_id, ()), (
                    f"inline command {command['commandId']} names {field_id}, "
                    "which has no filter binding"
                )
        for field_id in seed["_SUGGEST_FIELD_IDS"]:
            assert "suggest" in ops.get(field_id, ()), f"{field_id} has no suggest binding"

    def test_numeric_facets_use_a_range_control_and_keywords_a_multiselect(self, seed):
        """A multiselect over a float duration buckets raw values and is useless."""
        types = {b["field_id"]: b.get("mapping_type") for b in seed["_CONTENT_BINDINGS"]}
        numeric = {"long", "float", "double", "integer"}
        for facet in seed["_FACETS"]:
            mapping_type = types.get(facet["field_id"])
            if mapping_type in numeric:
                assert facet["control"] == "range", (
                    f"{facet['field_id']} is {mapping_type}; a multiselect is wrong"
                )
            elif mapping_type == "keyword":
                assert facet["control"] == "multiselect", facet["field_id"]

    def test_the_facets_span_both_kinds(self, seed):
        """The Epic C acceptance criterion: a filter on an asset field and a filter on
        a segment field both apply in ONE request, which they can only do if both are
        exposed by the one profile."""
        exposed = {f["field_id"] for f in seed["_FACETS"]}
        assert "asset.assetType" in exposed
        assert "segment.namespace" in exposed
        assert "content.documentKind" in exposed, (
            "the kind facet is where the per-kind counts come from"
        )

    def test_the_result_type_facet_is_a_multiselect_not_a_hidden_filter(self, seed):
        """In a blended list this is the control a user reaches for first."""
        kind_facets = [f for f in seed["_FACETS"] if f["field_id"] == "content.documentKind"]
        assert kind_facets and kind_facets[0]["control"] == "multiselect"


class TestSeededKeywordFields:
    """``combined_fields`` constraints, verified against the live cluster rather than
    the docs — which state the opposite and are wrong."""

    def test_every_boost_is_at_least_one(self, seed):
        """A weight below 1.0 is not "less important", it is a 400: ``weight must be
        greater or equal to 1``. The docs claim 0.0–1.0 decreases relevance."""
        offenders = [k["field_id"] for k in seed["_KEYWORD_FIELDS"] if float(k["boost"]) < 1.0]
        assert not offenders, f"combined_fields rejects a weight below 1.0: {offenders}"

    def test_the_fields_span_both_kinds(self, seed):
        """One clause over one index with one IDF is what makes an asset's score and a
        moment's score comparable. Splitting the fields per kind would reintroduce the
        incomparability the projection merge removed."""
        ids = {k["field_id"] for k in seed["_KEYWORD_FIELDS"]}
        assert "asset.title" in ids
        assert any("segment-transcript-label" in field_id for field_id in ids)

    def test_every_keyword_field_is_bound_to_an_analyzed_text_field(self, seed):
        """Plan E2, checked where the gate cannot reach.

        The seeder writes a PUBLISHED profile straight to DynamoDB, so it goes round the
        publish gate entirely — the one path by which a profile the gate would reject can
        still exist. A single `keyword`-mapped field here 400s every search in every
        freshly-seeded environment, and the error names the cluster, not the seed.

        Not the same check as ``test_keyword_search_targets_are_analyzed_text``, which
        resolves each target against the real MAPPING. The gate reads the binding's
        DECLARED ``mapping_type`` — the attribute that is stored and re-validated — so a
        declaration that disagrees with the mapping is invisible to a mapping-based test
        and blocks the profile anyway. This is the gate's own view of the seeded row.
        """
        bindings = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
        offenders = {}
        for kf in seed["_KEYWORD_FIELDS"]:
            binding = bindings[kf["field_id"]]
            target = binding["operations"].get("keyword")
            # The parent's type is not enough on its own: a `text` field's `.keyword`
            # leaf is unanalyzed and fails identically, while the mapping above it reads
            # as correct.
            if binding.get("mapping_type") != "text" or (target or "").endswith(".keyword"):
                offenders[kf["field_id"]] = (binding.get("mapping_type"), target)
        assert not offenders, f"term scoring needs analyzed text: {offenders}"

    def test_the_seeded_field_count_fits_the_clause_budget(self, seed):
        """Plan E3. Both numbers are the seed's own, so the product is knowable here —
        whereas exceeding it 400s at query time for the user."""
        budget = _domain_constant("MAX_CLAUSE_BUDGET")
        estimate = len(seed["_KEYWORD_FIELDS"]) * seed["_SYNTAX"]["maxTerms"]
        assert estimate <= budget, f"{estimate} clauses past the {budget} the cluster accepts"

    def test_the_spine_is_not_also_a_weighted_field(self, seed):
        """``search_text`` is the ``copy_to`` target of every field beside it, so
        listing it in the same ``combined_fields`` clause would count every title term
        twice — once through ``title^3`` and once through the copy inside the spine."""
        ids = {k["field_id"] for k in seed["_KEYWORD_FIELDS"]}
        assert "content.searchText" not in ids


# ---------------------------------------------------------------------------
# The written items
# ---------------------------------------------------------------------------


class TestSeededItems:
    """Assert on the actual items the seeder writes, not on its source text."""

    def test_there_is_one_profile_and_it_targets_every_kind(self, seed):
        """Assets, moments AND entities: the entity lens (plan E.2) adds the third kind,
        served by its own channel and kept in its own rail rather than fused."""
        item = seed["_profile_item"]("t-1")
        assert item["profile_id"] == "system-content-search"
        assert item["targets"] == ["assets", "segments", "entities"]
        assert item["status"] == "published"

    def test_the_unified_profile_is_the_tenant_default(self, seed):
        """It replaces the asset profile that WAS the default, so if it were not the
        default every search would keep resolving the retired asset-only surface."""
        item = seed["_profile_item"]("t-1")
        assert item["is_tenant_default"] is True
        assert seed["_default_pointer_item"]("t-1")["profile_id"] == item["profile_id"]

    def test_the_seeded_profile_states_its_merge_policy(self, seed):
        """Both repositories default a missing attribute to merging-on at 30 s, so
        omitting these behaves identically TODAY and diverges silently the day the default
        changes. Stated also means visible: the GET representation shows the operator a
        policy they can turn off, rather than a merge with no switch anywhere."""
        item = seed["_profile_item"]("t-1")
        assert item["merge_moments"] is True
        # A string, because DynamoDB rejects Python floats outright.
        assert item["max_moment_span_seconds"] == "30.0"
        assert item["moment_adjacency_score_epsilon"] == "0.05"
        assert item["moment_adjacency_gap_seconds"] == "0.25"

    def test_the_seeded_profile_returns_one_row_per_moment(self, seed):
        """Per-segment is the seeded default, and it is the setting most worth pinning.

        A clip vector always carries a time span, so a semantic match is always a match at
        a moment; ``asset`` granularity computes that span and discards it, leaving the
        user to scrub a 90-minute programme for the 6 seconds that matched. Seeding
        ``segment`` is what makes the interval reach the player.

        Asserted as a literal rather than through the enum: the seeder writes a bare
        string because it cannot import the domain layer, and the point is that the string
        it writes is one the readers recognise.
        """
        item = seed["_profile_item"]("t-1")
        assert item["semantic_granularity"] == "segment"

    def test_the_seeded_span_matches_the_domain_default(self, seed):
        """The seeder cannot import the domain layer, so the value is restated — and a
        restated constant drifts. A seeded span the domain does not agree with would
        publish cleanly and merge on a threshold nobody chose."""
        assert seed["_MAX_MOMENT_SPAN_SECONDS"] == _domain_constant(
            "DEFAULT_MAX_MOMENT_SPAN_SECONDS"
        )

    def test_the_seeded_adjacency_thresholds_match_the_domain_defaults(self, seed):
        """Same drift risk as the span, with a worse failure mode: these two decide how
        many rows one asset yields, so a copy that drifted low would fragment every
        continuous moment into a page of near-identical rows — which reads as a relevance
        problem, not as a constant that got out of step."""
        assert seed["_MOMENT_ADJACENCY_SCORE_EPSILON"] == _domain_constant(
            "DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON"
        )
        assert seed["_MOMENT_ADJACENCY_GAP_SECONDS"] == _domain_constant(
            "DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS"
        )

    def test_the_seeded_profile_states_its_fusion_settings(self, seed):
        """Same reasoning as the merge policy: both readers default a missing block, so
        omitting it behaves identically today and re-tunes every seeded tenant the day a
        default changes."""
        fusion = seed["_profile_item"]("t-1")["fusion"]
        assert fusion["strategy"] == "rrf"
        assert fusion["rrf_k"] == 60
        assert fusion["depth"] == 300

    def test_no_channel_weights_are_seeded(self, seed):
        """Absence means every channel weighs 1.0. Seeding an explicit 1.0 per channel
        would present untuned values as deliberate ones, and an operator reading the
        profile could not tell which weights someone had actually chosen."""
        assert seed["_profile_item"]("t-1")["fusion"]["channel_weights"] == {}

    def test_the_seeded_profile_states_its_diversity_cap(self, seed):
        item = seed["_profile_item"]("t-1")
        assert item["max_rows_per_asset"] == 3

    def test_rerank_ships_disabled(self, seed):
        """The whole reason the setting lives on the profile: turning it on is an edit an
        operator makes and can undo, not a deploy. Seeded ON, every tenant that never asked
        for a per-query model call would pay its latency and its bill from the first deploy,
        and the fused order is already a good answer."""
        assert seed["_profile_item"]("t-1")["rerank"]["enabled"] is False

    def test_rerank_seeds_no_model_reference(self, seed):
        """There is no model the platform can assume a tenant has entitled. A guess would
        either fail the publish gate on every deploy or point at something nobody chose."""
        assert seed["_profile_item"]("t-1")["rerank"]["model_ref"] is None

    def test_the_rerank_parameters_are_stated_even_though_it_is_off(self, seed):
        """Written rather than omitted so an operator opening the profile sees the stage
        exists and what it would run at. An absent block reads as a feature the build does
        not have."""
        rerank = seed["_profile_item"]("t-1")["rerank"]
        assert rerank["depth"] == 100
        assert rerank["timeout_ms"] == 2000

    @pytest.mark.parametrize(
        ("seeded", "domain"),
        [
            ("_RRF_K", "DEFAULT_RRF_K"),
            ("_FUSION_DEPTH", "DEFAULT_FUSION_DEPTH"),
            ("_MAX_ROWS_PER_ASSET", "DEFAULT_MAX_ROWS_PER_ASSET"),
            ("_RERANK_DEPTH", "DEFAULT_RERANK_DEPTH"),
            ("_RERANK_TIMEOUT_MS", "DEFAULT_RERANK_TIMEOUT_MS"),
        ],
    )
    def test_the_seeded_fusion_constants_match_the_domain_defaults(self, seed, seeded, domain):
        """The seeder cannot import the domain layer, so these are restated — and a
        restated constant drifts. A drifted fusion default seeds a value the publish gate
        accepts, so the profile looks tuned while the number came from a stale copy."""
        assert seed[seeded] == _domain_constant(domain)

    @pytest.mark.parametrize("projection", ["asset", "segment", "entity"])
    def test_one_bindings_row_is_written_per_projection(self, seed, projection):
        """A single unified row cannot serve the split: the query path resolves bindings
        for the projection it is about to search, so a row named `content-search` is a
        row nobody looks up — and an absent binding projection reports every field as
        unbound, publishing a correct profile as `blocked`."""
        item = seed["_bindings_item"]("t-1", projection)
        assert item["SK"] == f"BINDINGPROJECTION#{projection}#000001"
        assert item["projection"] == projection
        assert item["manifest_hash"] == f"seed:{projection}-000001"

    def test_the_rows_partition_the_bindings_by_kind(self, seed):
        """Every seeded binding lands in exactly one kind's row — plus the shared
        `content.*` fields, which every projection maps."""
        rows = {p: seed["_bindings_item"]("t-1", p)["bindings"] for p in seed["PROJECTIONS"]}
        shared = {
            b["field_id"] for b in seed["_CONTENT_BINDINGS"] if b["field_id"].startswith("content.")
        }
        assert shared, "expected the discriminator/spine bindings to be shared"
        for projection, bindings in rows.items():
            ids = {b["field_id"] for b in bindings}
            assert shared <= ids, f"{projection} is missing the shared bindings"

        # The entity-link fields are written identically onto asset AND segment documents
        # by one resolver, so they are bound on both media projections.
        media_wide = set(seed["_MEDIA_WIDE_FIELDS"])
        for projection in seed["_MEDIA_PROJECTIONS"]:
            assert media_wide <= {b["field_id"] for b in rows[projection]}, projection
        assert not (media_wide & {b["field_id"] for b in rows["entity"]})

        kind_specific = {
            projection: {b["field_id"] for b in bindings} - shared - media_wide
            for projection, bindings in rows.items()
        }
        # Disjoint: a binding routed to two kinds would be resolved against a mapping
        # that does not have its field.
        seen: set[str] = set()
        for ids in kind_specific.values():
            assert not (seen & ids), seen & ids
            seen |= ids
        # And complete: nothing is dropped on the floor.
        assert seen | shared | media_wide == {b["field_id"] for b in seed["_CONTENT_BINDINGS"]}

    def test_asset_facets_filter_moments_too(self, seed):
        """Segment documents carry the asset's type, status and provenance projection, so
        the segment row must bind them; otherwise an Asset Type filter removes every
        moment from a blended search instead of narrowing it."""
        segment = {b["field_id"]: b for b in seed["_bindings_item"]("t-1", "segment")["bindings"]}
        for field_id, physical in (
            ("asset.assetType", "asset_type"),
            ("asset.status", "status"),
            ("asset.origin", "provenance.origin"),
            ("asset.generatedByProvider", "provenance.provider_ids"),
            ("asset.generatedByModel", "provenance.model_names"),
        ):
            assert segment[field_id]["operations"]["filter"] == physical, field_id

    def test_every_media_wide_binding_targets_a_field_both_media_mappings_declare(self, seed):
        def declared(mapping, dotted):
            node = mapping["mappings"]
            for part in dotted.split("."):
                node = (node.get("properties") or {}).get(part)
                if node is None:
                    return False
            return True

        for projection in ("asset", "segment"):
            mapping = _kind_mapping(projection)
            rows = {b["field_id"]: b for b in seed["_bindings_item"]("t-1", projection)["bindings"]}
            for field_id in seed["_MEDIA_WIDE_FIELDS"]:
                for physical in rows[field_id]["operations"].values():
                    assert declared(mapping, physical.removesuffix(".keyword")), (
                        projection,
                        field_id,
                        physical,
                    )

    def test_no_per_kind_profile_or_binding_row_survives(self, seed):
        """Two profiles over two projections is exactly what Epic C removes: while
        they exist the field catalog reports three projections and the picker offers
        surfaces that read indexes nothing writes any more."""
        source = SEED_HANDLER.read_text(encoding="utf-8")
        for name in ("_segment_profile_item", "_segment_bindings_item"):
            assert f"def {name}" not in source, f"{name} must be gone, not just unused"

    def test_every_seeded_row_is_tenant_partitioned(self, seed):
        for builder in ("_profile_item", "_default_pointer_item"):
            assert seed[builder]("t-1")["PK"] == "TENANT#t-1"
        for projection in seed["PROJECTIONS"]:
            assert seed["_bindings_item"]("t-1", projection)["PK"] == "TENANT#t-1"


class TestTheSeededChannels:
    """One lexical channel per projection, routed by the same rule the
    binding rows use — so a field cannot be listed in one place and bound in another."""

    def test_keyword_fields_split_across_the_three_projections(self, seed):
        channels = {c["projection"]: c for c in seed["_channels"]()}
        assert set(channels) == {"asset", "segment", "entity"}
        by_projection = [
            {f["field_id"] for f in channels[p]["keyword_fields"]} for p in sorted(channels)
        ]
        # Pairwise disjoint, and every seeded field lands somewhere.
        for i, a in enumerate(by_projection):
            for b in by_projection[i + 1 :]:
                assert not (a & b)
        assert set().union(*by_projection) == {f["field_id"] for f in seed["_KEYWORD_FIELDS"]}

    def test_each_field_is_in_the_channel_whose_index_holds_it(self, seed):
        for channel in seed["_channels"]():
            for field in channel["keyword_fields"]:
                assert seed["_projection_of"](field["field_id"]) == channel["projection"]

    def test_every_lexical_channel_helper_stays_lexical(self, seed):
        """``_channels()`` is the LEXICAL set only.

        It used to be the whole set, with the reasoning that "the seed cannot
        honestly declare a vector channel: no vector read path is active". That is no
        longer true — the vector plane has a query path — so the semantic channels
        are declared separately by ``_vector_channels()`` and this helper keeps its
        single responsibility: one lexical channel per projection that has a bound
        keyword field.
        """
        assert {c["kind"] for c in seed["_channels"]()} == {"lexical"}

    def test_the_profile_stores_no_search_mode(self, seed):
        """DERIVED from the channels. A stored value would be a second
        authority for one fact, and a disagreement would be invisible."""
        item = seed["_profile_item"]("t-1")
        assert "search_mode" not in item
        assert "keyword_fields" not in item
        # Three lexical (asset, segment, entity) + five vector (three video families,
        # one image, one audio). The mode derives to `hybrid` from this set.
        assert len(item["channels"]) == 8

    def test_the_profile_declares_a_vector_channel_for_every_media_kind(self, seed):
        """All three families, not just the transcript.

        Declaring only ``video-text-segment`` would make "semantic search" quietly
        mean "search only what was said" — the same narrowing that made the retired
        provider default suppress transcription. A video's visual content, its
        audio, and its speech are three different questions.
        """
        item = seed["_profile_item"]("t-1")
        vector = [c for c in item["channels"] if c["kind"] == "vector"]
        assert [c["route_alias"] for c in vector] == [
            "video-visual-segment",
            "video-audio-segment",
            "video-text-segment",
            "image-visual-asset",
            "audio-segment",
        ]

    def test_every_vector_channel_pins_a_route_never_an_index(self, seed):
        """A route alias survives a revision cutover; an index id does not.

        Minting ``vec-osm-0001-r002`` and repointing the route is the sanctioned way
        to change geometry. A channel holding the old index id would keep querying
        the retired index while every other reader followed the route.
        """
        item = seed["_profile_item"]("t-1")
        for channel in [c for c in item["channels"] if c["kind"] == "vector"]:
            assert channel["route_alias"], channel["channel_id"]
            assert channel["index_id"] is None, channel["channel_id"]

    def test_every_vector_channel_states_the_encoder_that_built_the_index(self, seed):
        """Without the model, the query path cannot embed in the same space.

        A query embedded by a different encoder does not error — it produces cosine
        scores that are numbers without being distances, so it ranks confidently and
        wrongly. The dimension is stated for the same reason: a width mismatch is a
        well-formed k-NN query that matches nothing.
        """
        item = seed["_profile_item"]("t-1")
        for channel in [c for c in item["channels"] if c["kind"] == "vector"]:
            assert channel["model_id"] == "twelvelabs.marengo-embed-3-0-v1:0"
            assert channel["model_version"] == "3.0"
            assert channel["dimensions"] == 512

    def test_a_vector_channel_binds_no_keyword_fields(self, seed):
        """The kinds have different inputs by construction: a lexical channel needs
        bound text, a vector channel needs a route and a query embedding. Keyword
        fields on a vector channel would be meaningless and would inflate the
        profile's reported searchable field set."""
        item = seed["_profile_item"]("t-1")
        for channel in [c for c in item["channels"] if c["kind"] == "vector"]:
            assert channel["keyword_fields"] == []

    def test_the_semantic_toggle_is_offered_now_that_a_read_path_exists(self, seed):
        """It was False while a visible switch would have done nothing. With vector
        channels declared and a query path deployed, hiding it would withhold the
        capability instead."""
        assert seed["_profile_item"]("t-1")["show_semantic_toggle"] is True

    def test_vector_hits_join_back_to_the_asset_projection(self, seed):
        """ASSET, not segment — and this is a corrected assumption, not a preference.

        A clip vector carries an ``asset_id`` and a time span but NO ``segment_id``,
        while ``segment`` documents are schema-namespace markers keyed by one.
        Verified on a live deployment: the embedded video had 9 vectors and
        ``segments: 0``, so a channel pointed at ``segment`` would join to
        nothing and look exactly like "semantic search returns no results".
        """
        item = seed["_profile_item"]("t-1")
        for channel in [c for c in item["channels"] if c["kind"] == "vector"]:
            assert channel["projection"] == "asset"

    def test_a_projection_with_no_seeded_field_gets_no_channel(self, seed):
        """An empty channel declares an index the profile retrieves nothing from, which
        surfaces as a queried index that can never contribute a row.

        `entity` USED to be the example here; it now has seeded keyword fields
        (`entity.name`, `entity.aliases`) and therefore a channel. The rule is checked
        structurally instead: every channel has at least one field, and every projection
        with a field has a channel.
        """
        channels = {c["projection"]: c for c in seed["_channels"]()}
        assert all(c["keyword_fields"] for c in channels.values())
        with_fields = {seed["_projection_of"](f["field_id"]) for f in seed["_KEYWORD_FIELDS"]}
        assert set(channels) == with_fields


class TestSeedRefreshSemantics:
    """Bindings are platform-derived; profiles are operator-authored.

    Verified live: bumping SeedRevision left the asset projection with its original
    6 bindings because every row went through `_put_if_absent`, so every declared
    media field stayed unbindable even after the mapping and projection landed.
    """

    def _seed_store_body(self) -> str:
        source = SEED_HANDLER.read_text(encoding="utf-8")
        return source[source.index("def _seed_store(") :]

    def test_binding_rows_use_the_seed_owned_refresh_path(self):
        for line in self._seed_store_body().splitlines():
            if "_bindings_item(" in line and "_put_if" in line:
                assert "_put_if_seed_owned" in line, (
                    f"the bindings row must refresh, not put-if-absent: {line.strip()}"
                )

    def test_profile_writes_never_clobber_an_edited_profile(self):
        """A profile is authored in the UI, so the seed may refresh only its own
        untouched copy — never a revision an administrator has edited."""
        for line in self._seed_store_body().splitlines():
            if "_profile_item(" in line and "_put_if" in line:
                assert "_put_if_unedited" in line, (
                    f"a profile must not be written unconditionally: {line.strip()}"
                )

    def test_no_row_is_written_or_deleted_unconditionally(self):
        """An operator's edits must survive every redeploy.

        Every path is CONDITIONAL — bindings on seed ownership, profiles on being
        unedited, the pointer on still naming a seeded profile — so an unguarded
        `put_item`/`delete_item` in the orchestration would be the one way to
        silently revert or destroy a curated profile.
        """
        for line in self._seed_store_body().splitlines():
            assert "table.put_item(" not in line, (
                f"writes must go through a conditional helper: {line.strip()}"
            )
            assert "table.delete_item(" not in line, (
                f"deletes must go through a conditional helper: {line.strip()}"
            )

    def test_the_refresh_is_conditional_on_seed_ownership(self):
        """An activation-written revision carries a content hash, not `seed:`, and
        must never be clobbered by a platform refresh."""
        source = SEED_HANDLER.read_text(encoding="utf-8")
        assert "begins_with(manifest_hash, :seed_prefix)" in source
        assert '":seed_prefix": "seed:"' in source

    def test_the_seeded_profile_refreshes_only_while_unedited(self):
        source = SEED_HANDLER.read_text(encoding="utf-8")
        assert "revision = :seed_revision" in source
        assert '":seed_revision": 1' in source

    def test_seeded_bindings_carry_the_seed_manifest_prefix(self, seed):
        """The refresh condition is only meaningful if the seed's own row matches it."""
        for projection in seed["PROJECTIONS"]:
            assert seed["_bindings_item"]("t-1", projection)["manifest_hash"].startswith("seed:")


class TestLegacyRetirement:
    """The two per-kind surfaces have to GO, and conditionally.

    Retirement is part of the Epic C acceptance criterion — "the field catalog
    reports one projection" — not tidying. But an administrator who edited the old
    asset profile expressed an intent, and deleting their work to complete a
    migration is not the platform's call.
    """

    def test_the_pointer_is_repointed_off_a_legacy_profile(self):
        """Put-if-absent would be wrong in an invisible way: every deployed
        environment already has a pointer naming `system-asset-keyword`, so the
        unified profile would be published and correct while every search kept
        resolving the retired one — and then resolving nothing once it was deleted."""
        source = SEED_HANDLER.read_text(encoding="utf-8")
        assert "profile_id IN (:legacy_asset, :legacy_segment, :unified)" in source

    def test_the_pointer_is_left_alone_once_an_operator_repoints_it(self):
        """The condition is ownership, not blind overwrite."""
        source = SEED_HANDLER.read_text(encoding="utf-8")
        start = source.index("def _put_pointer_if_seed_owned(")
        body = source[start : source.index("def ", start + 10)]
        assert "ConditionExpression" in body
        assert 'return "operator_owned"' in body

    def test_both_legacy_profiles_are_retired(self):
        body = SEED_HANDLER.read_text(encoding="utf-8")
        store = body[body.index("def _seed_store(") : body.index("def seed(")]
        assert "LEGACY_ASSET_PROFILE_ID" in store
        assert "LEGACY_SEGMENT_PROFILE_ID" in store
        assert "_delete_if_unedited" in store

    def test_the_legacy_unified_binding_projection_is_retired(self, seed):
        """It must be DELETED, not merely unwritten. `latest_binding_projection` takes
        the highest SK under the projection prefix, so a stale row cannot shadow the new
        ones — but a leftover row for a projection nothing queries is exactly the dead
        state that made the original drift invisible."""
        assert seed["LEGACY_BINDING_SKS"] == ("BINDINGPROJECTION#content-search#000001",)
        store = SEED_HANDLER.read_text(encoding="utf-8")
        assert "_delete_if_seed_owned" in store

    def test_retirement_runs_after_the_replacement_is_written(self):
        """A failure part-way through must leave the old surface working rather than
        an environment with nothing to resolve."""
        store = SEED_HANDLER.read_text(encoding="utf-8")
        body = store[store.index("def _seed_store(") : store.index("def seed(")]
        assert body.index("_put_if_unedited") < body.index("_delete_if_unedited")
        assert body.index("_put_pointer_if_seed_owned") < body.index("_delete_if_unedited")

    def test_an_activated_binding_projection_is_never_deleted(self):
        """Deleting one would destroy Index Management's own record of what is
        queryable — the seed only ever removes its own rows."""
        source = SEED_HANDLER.read_text(encoding="utf-8")
        start = source.index("def _delete_if_seed_owned(")
        body = source[start : source.index("def ", start + 10)]
        assert "begins_with(manifest_hash, :seed_prefix)" in body


class TestSeededFacetsAreLocalizable:
    """Every facet this seed ships must have a heading in every shipped locale.

    A facet heading resolves in the UI as ``t(facetLabelKey(fieldId), {defaultValue:
    backendLabel})`` (``frontend/src/features/search/components/facet-labels.ts``). The
    fallback is the binding's ``logical_name`` — one string, stored in whatever language
    its author typed — so a MISSING translation is invisible: the heading still renders,
    just always in English, above an otherwise fully French page.

    That is exactly how the first fix shipped broken. Translation-by-field-id landed with
    locale keys guessed from short names (``DOCUMENT_KIND``, ``ASSET_TYPE``) while the
    seed sends ``content.documentKind`` and ``asset.assetType``, so 0 of 24 facets
    resolved and nothing failed.

    This test reads the REAL seed and the REAL locale files, so drift on either side
    fails: adding a facet without translating it, or renaming a field id.
    """

    #: Every locale the app ships. A key present in `en` and absent in `fr` is the
    #: failure this whole class exists to catch, so both are checked, not just one.
    LOCALES = ("en", "fr")

    @staticmethod
    def _facet_label_key(field_id: str) -> str:
        """The key `facetLabelKey` builds, restated.

        Restated rather than shared because the original is TypeScript running in the
        browser. `frontend/src/features/search/__tests__/facet-labels.test.ts` pins the
        TS side against these same spellings, so a change to either without the other
        fails there or here.

        `.` is flattened along with `-`: i18next runs with `keySeparator: '.'`, so a
        dotted id left intact addresses a nested path no locale file has.
        """
        segment = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field_id)
        return re.sub(r"[-\s.]+", "_", segment).upper()

    @staticmethod
    def _facet_strings(locale: str) -> dict:
        path = REPO_ROOT / "frontend" / "src" / "i18n" / "locales" / locale / "search.json"
        return json.loads(path.read_text(encoding="utf-8")).get("FACETS", {})

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_seeded_facet_has_a_heading_in_this_locale(self, seed, locale):
        strings = self._facet_strings(locale)
        missing = sorted(
            f"{f['field_id']} -> FACETS.{self._facet_label_key(f['field_id'])}"
            for f in seed["_FACETS"]
            if self._facet_label_key(f["field_id"]) not in strings
        )
        assert not missing, (
            f"{len(missing)} seeded facet(s) have no {locale} heading, so they will "
            f"silently render the backend's label instead:\n  " + "\n  ".join(missing)
        )

    def test_no_seeded_facet_heading_is_blank(self, seed):
        """A blank value resolves as a translation and renders an EMPTY heading — worse
        than the untranslated label, because the control loses its name entirely."""
        blank = [
            (locale, key)
            for locale in self.LOCALES
            for key in (self._facet_label_key(f["field_id"]) for f in seed["_FACETS"])
            if not (self._facet_strings(locale).get(key) or "").strip()
            and key in self._facet_strings(locale)
        ]
        assert not blank, f"blank facet headings: {blank}"

    def test_the_two_codec_facets_do_not_share_one_heading(self, seed):
        """The video and audio namespaces both bind a field called `codec`.

        Keying on the last segment would give them one string, and the rail would show
        two identically-named controls that filter different things. Keying on the whole
        field id is what keeps them distinct, so assert the distinct-ness rather than
        trusting the key function.
        """
        codecs = [f["field_id"] for f in seed["_FACETS"] if f["field_id"].endswith("-codec")]
        assert len(codecs) >= 2, "expected a video and an audio codec facet in the seed"
        for locale in self.LOCALES:
            strings = self._facet_strings(locale)
            # `.get`, not `[...]`: absence is the sibling test's failure to report, and a
            # KeyError here would mask it behind a worse message.
            headings = {strings.get(self._facet_label_key(fid), fid) for fid in codecs}
            assert len(headings) == len(codecs), (
                f"{locale}: the codec facets {codecs} collapse to {headings}"
            )


def test_only_the_entity_channel_overrides_the_grammar(seed):
    """The seeded entity lane parses under implicit OR (an entity matches by
    name, and only some of the reader's words are a name) and reads the last word as a prefix;
    every other lane keeps the profile's grammar, so asset search still means every word."""
    channels = {c["channel_id"]: c for c in seed["_channels"]()}
    overrides = {"implicitOperator", "prefixLastTerm"}
    assert channels["entity"]["syntax"]["implicitOperator"] == "or"
    # Names are found while they are typed (`Kess` → Kessler); the profile's grammar is not.
    assert channels["entity"]["syntax"]["prefixLastTerm"] is True
    assert {k: v for k, v in channels["entity"]["syntax"].items() if k not in overrides} == {
        k: v for k, v in seed["_SYNTAX"].items() if k not in overrides
    }
    assert [cid for cid, c in channels.items() if "syntax" in c] == ["entity"]
    assert seed["_SYNTAX"]["implicitOperator"] == "and"
    assert seed["_SYNTAX"]["prefixLastTerm"] is False


def test_the_seeded_profile_carries_a_scope_policy_not_lens_fields(seed):
    """Scope is its own block; entity availability is derived from the
    entity channel, so the seed carries no `enabled` flag."""
    item = seed["_profile_item"]("t-1")
    assert item["scope"] == {"defaultScope": "all", "userSelectable": True}
    assert set(item["entities"]) == {"scopeTypes", "assetCombination", "linkDepth"}


def test_the_storage_tier_is_a_seeded_asset_facet(seed, projection_properties):
    """The indexer derives `storage_tier` (online / nearline /
    offline) onto every asset document, and the spec promised a search facet on it. The
    field was mapped (projection revision 6) but no profile bound it, so the UI could not
    offer the facet at all."""
    merged = {b["field_id"]: b for b in seed["_CONTENT_BINDINGS"]}
    tier = merged["asset.storageTier"]
    assert tier["operations"] == {"facet": "storage_tier", "filter": "storage_tier"}
    assert _mapping_leaf(projection_properties["asset"], "storage_tier") == {"type": "keyword"}
    assert "asset.storageTier" in {f["field_id"] for f in seed["_FACETS"]}


def test_every_technical_binding_targets_a_field_the_block_names(seed) -> None:
    """The asset document carries the source file's NAMED values, so a technical binding
    reads ``metadata.technical.{kind}.{field}`` with ``field`` a field name of that block.

    The old targets were MediaInfo's own names (``duration_seconds``, ``format``,
    ``bit_rate``); nothing writes those any more, so a binding left on one would render
    a control against nothing.
    """
    catalog = REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog"
    fields = {
        f["field_id"]: f["name"]
        for f in json.loads((catalog / "fields.json").read_text(encoding="utf-8"))["fields"]
    }
    names: dict[str, set[str]] = {}
    for block in json.loads((catalog / "blocks.json").read_text(encoding="utf-8"))["blocks"]:
        if block["namespace"].startswith("technical."):
            names[block["namespace"]] = {fields[r["field_id"]] for r in block["field_refs"]}
    bindings = seed["_TECHNICAL_BINDINGS"]
    assert bindings, "guards the guard: no technical bindings were read"
    for binding in bindings:
        for target in binding["operations"].values():
            _, namespace_kind, leaf = target.rsplit(".", 2)
            namespace = f"technical.{namespace_kind}"
            assert leaf in names[namespace], f"{target} is not a field of {namespace}"
