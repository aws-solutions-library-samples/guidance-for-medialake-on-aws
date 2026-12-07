"""Vector index plane topology — the composition no unit test can reach alone.

``backend/src/indexes/domain/taxonomy.py`` and
``backend/src/indexes/infra/vector_mappings.py`` deliberately do not import each
other: both are loaded by ``spec_from_file_location`` at synth time, which gives
them no package context, so a sibling import would raise ``ModuleNotFoundError``
and take ``cdk synth`` down. ``constants/_services/vectors.py`` is therefore the
one place the two halves meet — it resolves a metric to a ``space_type`` through
the taxonomy and feeds it into the index body.

That seam is exactly what each module's own tests cannot cover, so it is covered
here, along with the invariants a vector index cannot recover from:

* every taxonomy string in the declarations is a live enum value (drift check),
* every OpenSearch declaration is registered WITH a k-NN body and BOTH aliases,
* geometry is present, positive, and recorded in ``mappings._meta``,
* the routing layer's two uniqueness invariants hold over the seed set,
* ordinals are unique and below the system ceiling,
* the CDK-visible declarations are the SAME objects the backend runtime loads.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from constants import Vectors as VectorsConst

_INDEXES_SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "indexes"


def _load(relative: Path, name: str):
    """Load a vector-plane module the same way synth does, for identity comparison."""
    spec = importlib.util.spec_from_file_location(name, _INDEXES_SRC / relative)
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec_module: `StrEnum` resolves its defining module through
    # `sys.modules[cls.__module__]` while the class body runs, and an unregistered
    # module fails with `AttributeError: 'NoneType' object has no attribute
    # '__dict__'` — naming neither the module nor the enum.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


@pytest.fixture(scope="module")
def taxonomy():
    return _load(Path("domain") / "taxonomy.py", "_vp_taxonomy_under_test")


@pytest.fixture(scope="module")
def mappings():
    return _load(Path("infra") / "vector_mappings.py", "_vp_mappings_under_test")


class TestDeclarationsReachCdkUnchanged:
    def test_cdk_sees_the_same_declaration_set_the_runtime_loads(self, mappings) -> None:
        """The synth-time constants are the backend's declarations, not a copy.

        A hand-maintained second list is how a deploy-time index and a runtime
        document shape drift — the failure mode behind three prior incidents in
        this repo. Compared by value because the two loads produce distinct module
        objects by construction.
        """
        assert VectorsConst.DECLARATIONS == mappings.SYSTEM_VECTOR_INDEXES

    def test_cdk_sees_the_same_route_set(self, mappings) -> None:
        assert VectorsConst.ROUTES == mappings.SYSTEM_VECTOR_ROUTES

    def test_every_declaration_is_registered_under_exactly_one_backend(self) -> None:
        """The two registration paths partition the declarations; neither drops one.

        A declaration matching no backend is silently never provisioned — the
        physical index simply never exists, and the failure surfaces as a route
        resolving to nothing on first write.
        """
        total = len(VectorsConst.OPENSEARCH_INDICES) + len(VectorsConst.S3_VECTOR_INDICES)
        assert total == len(VectorsConst.DECLARATIONS), (
            "declaration count does not match OpenSearch + S3 registrations; a "
            "declaration names a backend neither path handles"
        )


class TestTaxonomyDrift:
    """Every taxonomy string in the declarations must be a live enum value.

    The declarations use plain strings because ``vector_mappings.py`` cannot import
    the enums. Nothing at runtime would catch a typo (``"vidoe"``) or a value
    dropped from an enum — the declaration would provision an index and then never
    match any resolve request. This is the compensating check.
    """

    def test_modalities_are_valid(self, taxonomy) -> None:
        valid = {m.value for m in taxonomy.Modality}
        offenders = [d["slug"] for d in VectorsConst.DECLARATIONS if d["modality"] not in valid]
        assert not offenders, f"declarations with unknown modality: {offenders}"

    def test_representations_are_valid(self, taxonomy) -> None:
        valid = {r.value for r in taxonomy.Representation}
        offenders = [
            d["slug"] for d in VectorsConst.DECLARATIONS if d["representation"] not in valid
        ]
        assert not offenders, f"declarations with unknown representation: {offenders}"

    def test_granularities_are_valid(self, taxonomy) -> None:
        valid = {g.value for g in taxonomy.Granularity}
        offenders = [d["slug"] for d in VectorsConst.DECLARATIONS if d["granularity"] not in valid]
        assert not offenders, f"declarations with unknown granularity: {offenders}"

    def test_metrics_are_valid_and_resolvable(self, taxonomy) -> None:
        """Every metric resolves to a space type without raising.

        ``space_type_for`` raises on an unknown metric, so this asserts the
        composition succeeds for the whole set rather than only the one
        declaration an ad-hoc test happens to pick.
        """
        for declaration in VectorsConst.DECLARATIONS:
            metric = declaration["geometry"]["similarity_metric"]
            assert taxonomy.space_type_for(metric)

    def test_s3_declarations_use_a_metric_s3_vectors_supports(self, taxonomy) -> None:
        """S3 Vectors has no inner-product distance; a declaration asking for it must fail.

        Asserted here because the failure is otherwise a deploy-time
        CloudFormation error rather than a synth-time one, and ``s3_distance_for``
        raising at synth is the intended behaviour.
        """
        for spec in VectorsConst.S3_VECTOR_INDICES:
            assert spec["distance_metric"] in {"cosine", "euclidean"}, (
                f"{spec['slug']}: {spec['distance_metric']!r} is not an S3 Vectors distance metric"
            )


class TestOpenSearchRegistration:
    def test_every_opensearch_index_has_a_knn_body(self) -> None:
        """No bare ``{"name": ...}`` entries.

        A bodyless registration dynamic-maps the index, and for a vector index that
        means no ``knn_vector`` field at all — every write is rejected or, worse,
        the embedding array is mapped as ``float`` and k-NN search silently
        returns nothing.
        """
        for entry in VectorsConst.OPENSEARCH_INDICES:
            body = entry.get("body")
            assert body, f"{entry['name']}: registered with no body"
            assert body["settings"]["index"]["knn"] is True, f"{entry['name']}: index.knn not set"
            embedding = body["mappings"]["properties"]["embedding"]
            assert embedding["type"] == "knn_vector", (
                f"{entry['name']}: embedding is not knn_vector"
            )

    def test_space_type_is_the_taxonomy_translation_not_the_metric_name(self, taxonomy) -> None:
        """The composition this module exists for, asserted end to end.

        OpenSearch names cosine ``cosinesimil``; passing the declaration's own
        ``"cosine"`` through unchanged is accepted by neither the k-NN plugin nor a
        reviewer skimming the body. This is the one assertion that would catch the
        two halves being wired together wrongly.
        """
        by_name = {
            f"vec-osm-{d['ordinal']:04d}-r{d.get('revision', 1):03d}": d
            for d in VectorsConst.DECLARATIONS
            if d["backend"] == "opensearch"
        }
        for entry in VectorsConst.OPENSEARCH_INDICES:
            declaration = by_name[entry["name"]]
            expected = taxonomy.space_type_for(declaration["geometry"]["similarity_metric"])
            actual = entry["body"]["mappings"]["properties"]["embedding"]["method"]["space_type"]
            assert actual == expected, f"{entry['name']}: space_type {actual!r} != {expected!r}"
            assert actual != declaration["geometry"]["similarity_metric"], (
                f"{entry['name']}: the raw metric name leaked into space_type"
            )

    def test_dimension_matches_the_declaration(self) -> None:
        by_ordinal = {d["ordinal"]: d for d in VectorsConst.DECLARATIONS}
        for entry in VectorsConst.OPENSEARCH_INDICES:
            ordinal = int(entry["name"].split("-")[2])
            expected = by_ordinal[ordinal]["geometry"]["dimension"]
            actual = entry["body"]["mappings"]["properties"]["embedding"]["dimension"]
            assert actual == expected, f"{entry['name']}: dimension {actual} != {expected}"

    def test_every_index_carries_both_aliases(self) -> None:
        """Read AND write alias attached at creation.

        An index that exists for even one deploy without them is an index nothing
        can address: queries resolve the read alias, indexers write the write
        alias. Attaching them later is a second deploy during which the plane is
        unusable.
        """
        for entry in VectorsConst.OPENSEARCH_INDICES:
            aliases = entry.get("aliases") or []
            assert any(a.endswith("-read") for a in aliases), f"{entry['name']}: no read alias"
            assert any(a.endswith("-write") for a in aliases), f"{entry['name']}: no write alias"

    def test_aliases_match_the_read_pattern_granted_to_search(self) -> None:
        """Every read alias is matched by ``READ_ALIAS_PATTERN``, and no write alias is.

        ``search`` is granted read-only on ``vec-osm-*-read``. If a read alias fell
        outside that pattern the query path would get ``security_exception`` on
        every vector search; if a write alias fell inside it, the query path could
        write to the plane. Both directions are pinned.
        """
        prefix, suffix = VectorsConst.READ_ALIAS_PATTERN.split("*")
        for entry in VectorsConst.OPENSEARCH_INDICES:
            for alias in entry["aliases"]:
                matches = alias.startswith(prefix) and alias.endswith(suffix)
                if alias.endswith("-read"):
                    assert matches, f"{alias} is not matched by {VectorsConst.READ_ALIAS_PATTERN}"
                else:
                    assert not matches, (
                        f"{alias} IS matched by the read-only pattern granted to search"
                    )

    def test_names_are_matched_by_the_plane_index_pattern(self) -> None:
        """Index and alias names all sit under ``vec-osm-*``.

        The FGAC grant, the sweeper IAM and the cleanup backstop all key off this
        prefix, so a name outside it is invisible to all three: the index survives
        ``cdk destroy`` and keeps costing money.
        """
        prefix = VectorsConst.OPENSEARCH_INDEX_PATTERN.rstrip("*")
        for entry in VectorsConst.OPENSEARCH_INDICES:
            assert entry["name"].startswith(prefix), f"{entry['name']} outside {prefix}*"
            for alias in entry["aliases"]:
                assert alias.startswith(prefix), f"{alias} outside {prefix}*"

    def test_mappings_are_strict(self) -> None:
        """``dynamic: strict``, never ``true``.

        The embedding schema is closed. A dynamically-mapped vector index grows
        fields nobody queries until a ``term`` filter starts missing documents —
        and unlike the other indexes here, this one cannot be reindexed cheaply.
        """
        for entry in VectorsConst.OPENSEARCH_INDICES:
            assert entry["body"]["mappings"]["dynamic"] == "strict", (
                f"{entry['name']}: mappings.dynamic is not 'strict'"
            )

    def test_total_fields_limit_is_explicit(self) -> None:
        for entry in VectorsConst.OPENSEARCH_INDICES:
            settings = entry["body"]["settings"]["index"]
            assert "mapping.total_fields.limit" in settings, (
                f"{entry['name']}: no explicit total_fields limit"
            )


class TestMetaEnablesTheGeometryCheck:
    """``mappings._meta`` is the provisioner's only geometry drift detector.

    Vector geometry is creation-time-only in OpenSearch, so ``put_mapping``
    convergence cannot heal a wrong index and the mismatch is otherwise silent —
    a wrong metric still returns ranked numbers. ``_meta`` is the one place the
    intended geometry is recorded on the index itself.
    """

    _REQUIRED = ("dimension", "similarity_metric", "modality", "representation", "granularity")

    def test_every_index_body_carries_meta(self) -> None:
        for entry in VectorsConst.OPENSEARCH_INDICES:
            meta = entry["body"]["mappings"].get("_meta")
            assert meta, f"{entry['name']}: no mappings._meta — geometry is unverifiable"

    def test_meta_carries_every_field_the_provisioner_compares(self) -> None:
        """Pinned against ``indices.verify_index_meta``'s comparison set.

        A field the check compares but ``_meta`` omits is silently skipped: the
        check compares only keys present in the expected meta, so an omission
        degrades the detector to a no-op without failing anything.
        """
        for entry in VectorsConst.OPENSEARCH_INDICES:
            meta = entry["body"]["mappings"]["_meta"]
            missing = [key for key in self._REQUIRED if key not in meta]
            assert not missing, f"{entry['name']}: _meta missing {missing}"

    def test_meta_agrees_with_the_declaration_it_came_from(self) -> None:
        by_ordinal = {d["ordinal"]: d for d in VectorsConst.DECLARATIONS}
        for entry in VectorsConst.OPENSEARCH_INDICES:
            meta = entry["body"]["mappings"]["_meta"]
            declaration = by_ordinal[meta["ordinal"]]
            assert meta["dimension"] == declaration["geometry"]["dimension"]
            assert meta["similarity_metric"] == declaration["geometry"]["similarity_metric"]
            assert meta["modality"] == declaration["modality"]
            assert meta["representation"] == declaration["representation"]
            assert meta["granularity"] == declaration["granularity"]


class TestOrdinalsAndNaming:
    def test_ordinals_are_unique(self) -> None:
        """An ordinal collision silently merges two indexes into one physical name."""
        counts = Counter(d["ordinal"] for d in VectorsConst.DECLARATIONS)
        assert not [o for o, n in counts.items() if n > 1], f"duplicate ordinals: {counts}"

    def test_system_ordinals_stay_below_the_ceiling(self) -> None:
        """``allocate_ordinal`` adds the ceiling to the counter.

        A declared ordinal at or above it could be handed out again to a
        tenant-created index, which would then collide with a system index's
        physical name.
        """
        offenders = [
            d["slug"]
            for d in VectorsConst.DECLARATIONS
            if d["ordinal"] >= VectorsConst.SYSTEM_ORDINAL_CEILING
        ]
        assert not offenders, (
            f"declarations at or above the system ceiling "
            f"{VectorsConst.SYSTEM_ORDINAL_CEILING}: {offenders}"
        )

    def test_slugs_are_unique(self) -> None:
        counts = Counter(d["slug"] for d in VectorsConst.DECLARATIONS)
        assert not [s for s, n in counts.items() if n > 1], f"duplicate slugs: {counts}"

    def test_s3_construct_ids_are_unique(self) -> None:
        """Two declarations sharing a CDK logical id would silently replace each other."""
        counts = Counter(s["construct_id"] for s in VectorsConst.S3_VECTOR_INDICES)
        assert not [c for c, n in counts.items() if n > 1], f"duplicate construct ids: {counts}"


class TestRoutingInvariants:
    """The two uniqueness invariants the resolve endpoint depends on.

    ``resolve`` raises 409 on ambiguity rather than picking a winner, so a seed set
    that violates either invariant does not fail at deploy — it fails the first
    time somebody resolves an underspecified selector, which is the common path.
    """

    def test_at_most_one_default_route_per_three_tuple(self) -> None:
        defaults = Counter(
            (r["modality"], r["representation"], r["granularity"])
            for r in VectorsConst.ROUTES
            if r["is_default"]
        )
        offenders = {tuple_: n for tuple_, n in defaults.items() if n > 1}
        assert not offenders, f"more than one default route per (modality, rep, gran): {offenders}"

    def test_at_most_one_route_per_five_tuple(self) -> None:
        # Five parts: width does not identify a vector space (Marengo 3.0 and 3.5 are
        # both 512-d and incompatible), so the model space is part of the identity.
        counts = Counter(
            (
                r["modality"],
                r["representation"],
                r["granularity"],
                r["dimension"],
                r.get("embedding_space"),
            )
            for r in VectorsConst.ROUTES
        )
        offenders = {tuple_: n for tuple_, n in counts.items() if n > 1}
        assert not offenders, f"more than one route per fully-specified selector: {offenders}"

    def test_every_route_points_at_a_declared_index(self) -> None:
        """No route resolves to an index that is never provisioned.

        The ``default-sys-vector-text`` defect in the retired plane: a resolvable
        registry row pointing at nothing.
        """
        declared = {d["index_id"] for d in VectorsConst.DECLARATIONS}
        for route in VectorsConst.ROUTES:
            assert route["write_index_id"] in declared, (
                f"{route['route_id']}: write_index_id {route['write_index_id']!r} is not declared"
            )
            for target in route["targets"]:
                assert target["index_id"] in declared, (
                    f"{route['route_id']}: target {target['index_id']!r} is not declared"
                )

    def test_route_targets_address_the_physical_names_that_get_provisioned(self) -> None:
        """A route's read/write targets are names the provisioner actually creates.

        This is the join the plane's whole indirection rests on. A target naming an
        alias nobody attaches, or an S3 index nobody creates, is a route that
        resolves cleanly and then fails at the store step — exactly the class of
        defect that only shows up on first write.
        """
        provisioned_aliases: set[str] = set()
        for entry in VectorsConst.OPENSEARCH_INDICES:
            provisioned_aliases.update(entry["aliases"])
        provisioned_s3 = {s["index_name"] for s in VectorsConst.S3_VECTOR_INDICES}

        for route in VectorsConst.ROUTES:
            for target in route["targets"]:
                if target["target_kind"] == "opensearch_alias":
                    pool: set[str] = provisioned_aliases
                elif target["target_kind"] == "s3_vector_index":
                    pool = provisioned_s3
                else:  # pragma: no cover - guards a new target kind
                    pytest.fail(f"{route['route_id']}: unknown target_kind {target['target_kind']}")
                assert target["read_target"] in pool, (
                    f"{route['route_id']}: read_target {target['read_target']!r} is never "
                    "provisioned"
                )
                assert target["write_target"] in pool, (
                    f"{route['route_id']}: write_target {target['write_target']!r} is never "
                    "provisioned"
                )


class TestFgacCategory:
    def test_allowed_actions_cover_creation_and_mapping_reads(self) -> None:
        """``create_index`` for deploy-time creation, ``manage`` for the geometry check.

        The check calls ``get_mapping``, which lives in the ``manage`` group
        (``indices:admin/*``). Without it the check cannot read ``_meta`` and
        degrades to ``"unknown"`` on every index — logging a warning while
        detecting nothing.
        """
        actions: Any = VectorsConst.ALLOWED_ACTIONS
        assert "create_index" in actions
        assert "manage" in actions
        assert "write" in actions
        assert "read" in actions

    def test_the_category_is_not_the_search_category(self) -> None:
        """A distinct FGAC identity, so the query path cannot alter a vector index."""
        from constants import OpenSearch as OsConst

        assert VectorsConst.CATEGORY_VECTORS != OsConst.CATEGORY_SEARCH

    def test_the_read_pattern_is_narrower_than_the_plane_pattern(self) -> None:
        """``search`` gets read aliases only, never the revision indexes.

        The narrower pattern is what stops the query path being pointed at a
        concrete revision, which would bypass a cutover mid-flight.
        """
        assert VectorsConst.READ_ALIAS_PATTERN != VectorsConst.OPENSEARCH_INDEX_PATTERN
        assert VectorsConst.READ_ALIAS_PATTERN.endswith("-read")
        for entry in VectorsConst.OPENSEARCH_INDICES:
            # The concrete revision index must NOT be matched by the read pattern.
            prefix, suffix = VectorsConst.READ_ALIAS_PATTERN.split("*")
            assert not (entry["name"].startswith(prefix) and entry["name"].endswith(suffix)), (
                f"{entry['name']}: the concrete revision index is matched by the "
                "read-only pattern granted to search"
            )


class TestSeederPayload:
    """The ``Declarations`` payload the bootstrap custom resource carries.

    The seeder writes whatever synth hands it, with no schema of its own — it has no
    layers and cannot import the domain models. So the guarantee that the seeded rows
    are *valid* has to be made outside the seeder.

    It is split across two suites because of what each can import. Validation against
    ``VectorIndex`` / ``VectorRoute`` lives in
    ``backend/tests/indexes/workers/test_bootstrap_indexes.py``, where the bare-name
    sys.path those models expect is already set up. What stays here is everything that
    is a property of the *payload* rather than of the models: serializability, a size
    bound, placement completeness, and the construct actually passing it.
    """

    @pytest.fixture(scope="class")
    def payload(self) -> dict:
        from constants import ResourceNames

        return {
            "indexes": [
                VectorsConst.index_record(
                    d, bucket_name=ResourceNames.vector_bucket_name("dev", "ml2")
                )
                for d in VectorsConst.DECLARATIONS
            ],
            "routes": list(VectorsConst.ROUTES),
        }

    def test_it_is_json_serializable(self, payload) -> None:
        """A non-serializable value would fail at synth, which is the good case.

        Asserted anyway because the failure would name the whole template rather
        than the offending field.
        """
        assert json.loads(json.dumps(payload, sort_keys=True)) == payload

    def test_it_fits_well_inside_the_custom_resource_limits(self, payload) -> None:
        """Bounded so a future declaration cannot silently approach a hard limit.

        The Provider framework invokes the seeder with the properties inline, so the
        ceiling is the Lambda synchronous payload limit (256 KB). 64 KB leaves an
        order of magnitude of headroom while still failing long before a deploy
        would.
        """
        size = len(json.dumps(payload, sort_keys=True).encode("utf-8"))
        assert size < 64 * 1024, f"declarations payload is {size} bytes"

    def test_every_index_carries_the_placement_its_backend_needs(self, payload) -> None:
        """A placement block is what makes a record addressable.

        The model permits both to be absent (a declared-but-unplaced index is a real
        intermediate state), so validation alone does not catch an omission — and an
        unplaced record resolves to no physical target at all.
        """
        for record in payload["indexes"]:
            if record["backend"] == "opensearch":
                placement = record.get("opensearch")
                assert placement, f"{record['index_id']}: no opensearch placement"
                assert placement["read_alias"] and placement["write_alias"]
                assert placement["concrete_index"]
            else:
                placement = record.get("s3_vector")
                assert placement, f"{record['index_id']}: no s3_vector placement"
                assert placement["index_name"]
                assert placement["bucket_name"], (
                    f"{record['index_id']}: s3_vector placement has no bucket, so the "
                    "store step cannot address it"
                )

    def test_the_bucket_name_matches_what_s3vectorstore_creates(self, payload) -> None:
        """The join between the seeded record and the CDK resource.

        Derived from ``ResourceNames.vector_bucket_name`` on both sides rather than
        read from SSM, so this asserts the two derivations agree — a divergence
        yields a record pointing at a bucket that does not exist.
        """
        from constants import ResourceNames

        expected = ResourceNames.vector_bucket_name("dev", "ml2")
        for record in payload["indexes"]:
            if record["backend"] == "s3_vector":
                assert record["s3_vector"]["bucket_name"] == expected

    def test_the_custom_resource_passes_the_declarations(self) -> None:
        """Pinned against the construct so the property cannot quietly disappear.

        If it did, the seeder would raise on a missing payload — which is the safe
        failure, but it would fail every deploy rather than being caught here.
        """
        import constructs.domain.index_service as index_service

        source = Path(index_service.__file__).read_text(encoding="utf-8")
        assert '"Declarations"' in source
        assert "VectorsConst.DECLARATIONS" in source
        assert "VectorsConst.ROUTES" in source


class TestRegisteredCategory:
    """The category as ``DataPlaneStack`` actually registers it.

    Read from the factory rather than a synthesized stack: ``DataPlaneStack`` needs
    assets the unit suite does not resolve (its own test module is quarantined for
    that reason), so this is the only level at which the registration is observable.
    """

    @pytest.fixture(scope="class")
    def category(self):
        from stacks.data_plane_stack import vector_fgac_category

        return vector_fgac_category()

    def test_it_carries_the_indices(self, category) -> None:
        """The indexes must reach the provisioner payload through the category.

        A category registered without them creates the FGAC role and no indexes at
        all — the plane deploys, every route resolves, and the first write 404s on
        a missing index.
        """
        assert len(category.indices) == len(VectorsConst.OPENSEARCH_INDICES)
        assert [i["name"] for i in category.indices] == [
            i["name"] for i in VectorsConst.OPENSEARCH_INDICES
        ]

    def test_every_registered_index_has_a_body_and_aliases(self, category) -> None:
        for entry in category.indices:
            assert entry.get("body"), f"{entry['name']}: registered with no body"
            assert entry.get("aliases"), f"{entry['name']}: registered with no aliases"

    def test_its_patterns_cover_every_name_it_provisions(self, category) -> None:
        """The FGAC grant must reach the indexes the same category creates.

        A pattern that misses one yields ``security_exception`` at deploy on the
        create call — for that index only, so the deploy half-succeeds.
        """
        prefixes = [p.rstrip("*") for p in category.index_patterns]
        for entry in category.indices:
            names = [entry["name"], *entry["aliases"]]
            for name in names:
                assert any(name.startswith(p) for p in prefixes), (
                    f"{name} is not covered by the category's patterns {category.index_patterns}"
                )

    def test_it_grants_no_wildcard_access(self, category) -> None:
        """Least privilege has to be checkable, not aspirational."""
        assert "*" not in category.index_patterns
        assert "*" not in category.allowed_actions

    def test_search_is_granted_the_read_aliases_read_only(self) -> None:
        """The one cross-category grant, pinned in both directions.

        Without it every vector search 400s with ``security_exception``; granted too
        broadly (``vec-osm-*``) the query path could write to the plane and could be
        pointed at a concrete revision, bypassing a cutover.
        """
        import stacks.data_plane_stack as dps

        source = Path(dps.__file__).read_text(encoding="utf-8")
        assert (
            "read_only_index_patterns=[\n                    VectorsConst.READ_ALIAS_PATTERN,"
            in source
        ), (
            "the search category no longer takes its vector grant from "
            "READ_ALIAS_PATTERN; a literal or a wider pattern would silently widen it"
        )
