"""Unit tests for vector index physical shapes and the system declarations.

Two groups carry real weight here.

**The mapping body.** A KNN index whose ``embedding`` field is not ``knn_vector``
accepts every write and matches nothing — the worst failure available in this
feature, because it reports success at every step and surfaces months later as
"semantic search returns no results", looking like a relevance problem rather than
an ingestion one. Everything the body sets is creation-time-only, so a wrong body
cannot be converged away; it can only be rebuilt.

**The drift class at the bottom.** ``infra.vector_mappings`` cannot import
``domain.taxonomy`` — CDK executes it by file path at synth time and a sibling
import would break ``cdk synth``. So the taxonomy strings in the declarations are
plain literals, and *this test is the check that an import would have been*. It is
not belt-and-braces; it is the only thing standing between a typo'd ``"visaul"``
and an index nothing can resolve.
"""

from __future__ import annotations

import pytest
from domain.taxonomy import (
    Granularity,
    Modality,
    Representation,
    SimilarityMetric,
    slug_is_valid,
    space_type_for,
)
from infra.vector_mappings import (
    DEFAULT_HNSW,
    OPENSEARCH_VECTOR_FIELD,
    SYSTEM_VECTOR_INDEXES,
    SYSTEM_VECTOR_ROUTES,
    concrete_index,
    document_id,
    index_meta,
    knn_index_body,
    read_alias,
    s3_index_name,
    tenant_read_alias,
    write_alias,
)

_OPENSEARCH_DECLARATIONS = [d for d in SYSTEM_VECTOR_INDEXES if d["backend"] == "opensearch"]


def _body(declaration: dict) -> dict:
    """Build a declaration's body the way the caller composes the two modules."""
    return knn_index_body(
        declaration, space_type=space_type_for(declaration["geometry"]["similarity_metric"])
    )


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


class TestPhysicalNames:
    def test_concrete_index_carries_backend_and_revision(self) -> None:
        assert concrete_index(1, 1) == "vec-osm-0001-r001"

    def test_aliases_carry_no_revision(self) -> None:
        """The alias is the stable handle; the revision behind it changes."""
        assert read_alias(1) == "vec-osm-0001-read"
        assert write_alias(1) == "vec-osm-0001-write"

    def test_s3_names_are_distinguishable_from_opensearch_ones(self) -> None:
        """The reason the backend segment is in the name at all.

        Without it, ``vec-0002`` (S3 Vectors) and ``vec-0002-r001`` (OpenSearch)
        are one glance apart.
        """
        assert s3_index_name(2) == "vec-s3-0002"
        assert "osm" not in s3_index_name(2)
        assert "s3" not in concrete_index(2, 1).replace("vec-", "", 1)

    def test_revision_padding_makes_lexical_sort_match_numeric_sort(self) -> None:
        """An operator reads `_cat/indices` during a cutover; ordering must not lie."""
        names = [concrete_index(1, r) for r in (1, 2, 10)]
        assert names == sorted(names)

    def test_ordinal_padding_makes_lexical_sort_match_numeric_sort(self) -> None:
        names = [concrete_index(o, 1) for o in (1, 2, 10, 100)]
        assert names == sorted(names)

    def test_a_concrete_index_can_never_be_read_as_an_alias(self) -> None:
        """The `r` prefix is what keeps `vec-osm-0001-r001` from looking like a
        fourth alias suffix beside `-read` and `-write`."""
        assert concrete_index(1, 1) not in {read_alias(1), write_alias(1)}
        assert concrete_index(1, 1).rsplit("-", 1)[1].startswith("r")

    def test_tenant_read_alias_is_scoped_and_still_matches_the_fgac_pattern(self) -> None:
        alias = tenant_read_alias(1, "acme")
        assert alias == "vec-osm-0001-t-acme-read"
        assert alias.startswith("vec-osm-")

    @pytest.mark.parametrize("bad", [0, -1, True])
    def test_non_positive_or_boolean_components_are_refused(self, bad: object) -> None:
        """`True` is an `int` in Python, and `vec-osm-0001-r001` built from a bool
        would be a silently wrong name."""
        with pytest.raises(ValueError, match="positive integer"):
            concrete_index(bad, 1)  # type: ignore[arg-type]

    def test_a_blank_tenant_is_refused(self) -> None:
        with pytest.raises(ValueError, match="tenant_id is required"):
            tenant_read_alias(1, "  ")

    def test_names_carry_no_taxonomy_and_no_geometry(self) -> None:
        """The whole point of generic names.

        Taxonomy is per-route and geometry is per-revision, so either in a name
        goes stale — and a 512 -> 1024 migration would rename the index and both
        aliases.
        """
        every_name = [
            concrete_index(1, 1),
            read_alias(1),
            write_alias(1),
            s3_index_name(2),
            tenant_read_alias(1, "acme"),
        ]
        forbidden = (
            [m.value for m in Modality]
            + [r.value for r in Representation]
            + [g.value for g in Granularity]
            + ["512", "384", "1024", "cosine", "cosinesimil"]
        )
        for name in every_name:
            for token in forbidden:
                assert token not in name, f"{name} leaks {token}"


# ---------------------------------------------------------------------------
# Document identity
# ---------------------------------------------------------------------------


class TestDocumentId:
    def test_asset_id_is_the_prefix(self) -> None:
        """S3 Vectors has no delete-by-filter: delete-by-asset is a prefix sweep.

        Any axis ahead of the asset would make deletion walk the whole index.
        """
        assert document_id("a-1", representation="visual", granularity="asset").startswith("a-1")

    def test_is_deterministic(self) -> None:
        """The entire re-embed idempotency mechanism — both backends upsert by id."""
        kwargs = {
            "representation": "visual",
            "granularity": "segment",
            "representation_id": "rep-9",
            "start_ms": 12_512,
            "end_ms": 18_766,
            "model_id": "m",
            "model_version": "3.0",
        }
        assert document_id("a-1", **kwargs) == document_id("a-1", **kwargs)

    def test_the_three_marengo_families_of_one_clip_do_not_collide(self) -> None:
        """THE collision the `#kind:` axis exists for.

        Marengo returns visual, audio and transcription for the SAME time range.
        Without this axis all three land on one id and two are silently
        overwritten, leaving the survivor attributed to the wrong representation.
        """
        common = {
            "granularity": "segment",
            "representation_id": "rep-9",
            "start_ms": 0,
            "end_ms": 6000,
            "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
            "model_version": "3.0",
        }
        ids = {
            document_id("a-1", representation=r, **common)
            for r in ("visual", "audio", "text", "multimodal")
        }
        assert len(ids) == 4

    def test_clip_and_asset_scope_do_not_collide(self) -> None:
        """`embeddingScope: ["clip","asset"]` returns both from one invocation."""
        asset = document_id("a-1", representation="visual", granularity="asset")
        clip = document_id(
            "a-1", representation="visual", granularity="segment", start_ms=0, end_ms=6000
        )
        assert asset != clip

    def test_two_models_coexist_rather_than_overwriting(self) -> None:
        """An A/B against a new encoder must not silently replace the incumbent;
        `is_latest_version` is what keeps the query clean."""
        common = {"representation": "visual", "granularity": "asset"}
        first = document_id("a-1", model_id="m", model_version="1.0", **common)
        second = document_id("a-1", model_id="m", model_version="2.0", **common)
        assert first != second

    def test_adjacent_clips_are_distinct(self) -> None:
        common = {"representation": "visual", "granularity": "segment"}
        first = document_id("a-1", start_ms=0, end_ms=6000, **common)
        second = document_id("a-1", start_ms=6000, end_ms=12_000, **common)
        assert first != second

    def test_a_one_sided_range_is_dropped_not_half_written(self) -> None:
        """Inventing the missing bound would fabricate data, and an id that lies
        about its coverage is worse than one that omits it."""
        one_sided = document_id("a-1", representation="visual", granularity="segment", start_ms=0)
        assert "#seg:" not in one_sided

    def test_an_inverted_range_raises(self) -> None:
        with pytest.raises(ValueError, match="inverted"):
            document_id("a-1", representation="visual", granularity="segment", start_ms=9, end_ms=1)

    def test_region_bbox_separates_two_crops_of_one_frame(self) -> None:
        common = {"representation": "visual", "granularity": "region", "start_ms": 0, "end_ms": 0}
        left = document_id("a-1", bbox={"x": 0.0, "y": 0.0, "w": 0.5, "h": 1.0}, **common)
        right = document_id("a-1", bbox={"x": 0.5, "y": 0.0, "w": 0.5, "h": 1.0}, **common)
        assert left != right

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"asset_id": "", "representation": "visual", "granularity": "asset"}, "asset_id"),
            ({"asset_id": "a", "representation": "", "granularity": "asset"}, "representation"),
            ({"asset_id": "a", "representation": "visual", "granularity": ""}, "granularity"),
        ],
    )
    def test_the_identity_components_are_required(self, kwargs: dict, match: str) -> None:
        asset_id = kwargs.pop("asset_id")
        with pytest.raises(ValueError, match=match):
            document_id(asset_id, **kwargs)


# ---------------------------------------------------------------------------
# The mapping body
# ---------------------------------------------------------------------------


class TestKnnIndexBody:
    def test_knn_is_enabled(self) -> None:
        """Creation-time-only: an index created without it can never do KNN."""
        body = _body(_OPENSEARCH_DECLARATIONS[0])
        assert body["settings"]["index"]["knn"] is True

    def test_the_embedding_field_is_a_knn_vector(self) -> None:
        """THE assertion.

        A float array under a plain `float` mapping stores successfully and matches
        nothing — every write reports success and search silently returns zero.
        """
        field = _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"][
            OPENSEARCH_VECTOR_FIELD
        ]
        assert field["type"] == "knn_vector"

    def test_cosine_reaches_the_body_as_cosinesimil(self) -> None:
        method = _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"][
            OPENSEARCH_VECTOR_FIELD
        ]["method"]
        assert method["space_type"] == "cosinesimil"
        assert method["engine"] == "faiss"
        assert method["name"] == "hnsw"

    def test_faiss_and_cosinesimil_are_paired_deliberately(self) -> None:
        """Faiss/HNSW supports `cosinesimil` only from OpenSearch 2.19; the domain
        is 3.3. Pinning both together is what makes that checkable."""
        for declaration in _OPENSEARCH_DECLARATIONS:
            method = _body(declaration)["mappings"]["properties"][OPENSEARCH_VECTOR_FIELD]["method"]
            assert (method["engine"], method["space_type"]) == ("faiss", "cosinesimil")

    def test_hnsw_parameters_land_in_the_right_two_places(self) -> None:
        """`ef_search` is an index setting; `m` and `ef_construction` are field
        method parameters. Swapping them is silently accepted and does nothing."""
        body = _body(_OPENSEARCH_DECLARATIONS[0])
        assert body["settings"]["index"]["knn.algo_param.ef_search"] == DEFAULT_HNSW["ef_search"]
        params = body["mappings"]["properties"][OPENSEARCH_VECTOR_FIELD]["method"]["parameters"]
        assert params == {
            "m": DEFAULT_HNSW["m"],
            "ef_construction": DEFAULT_HNSW["ef_construction"],
        }

    def test_the_mapping_is_strict(self) -> None:
        """The embedding schema is closed, so an undeclared field is a bug.

        Failing the write beats minting a field nobody queries — the alternative is
        a mapping that grows until a `term` filter starts missing documents.
        """
        assert _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["dynamic"] == "strict"

    def test_dimension_comes_from_the_declaration(self) -> None:
        for declaration in _OPENSEARCH_DECLARATIONS:
            body = _body(declaration)
            field = body["mappings"]["properties"][OPENSEARCH_VECTOR_FIELD]
            assert field["dimension"] == declaration["geometry"]["dimension"]

    def test_segment_declarations_get_more_shards_than_asset_ones(self) -> None:
        """A segment corpus is 100-1000x an asset corpus for the same library."""
        by_slug = {
            d["slug"]: _body(d)["settings"]["index"]["number_of_shards"]
            for d in _OPENSEARCH_DECLARATIONS
        }
        assert by_slug["video-visual-segment"] > by_slug["image-visual-asset"]

    @pytest.mark.parametrize(
        "field",
        [
            "tenant_id",
            "asset_id",
            "representation_id",
            "segment_id",
            "embedding_set_id",
            "content_hash",
            "modality",
            "embedding_representation",
            "embedding_granularity",
            "segmentation_method",
            "segmentation_params",
            "start_ms",
            "end_ms",
            "duration_ms",
            "start_seconds",
            "end_seconds",
            "start_timecode",
            "end_timecode",
            "frame_rate",
            "frame_number",
            "model_id",
            "model_version",
            "model_provider",
            "inference_provider",
            "model_input_type",
            "embedding_dimension",
            "status",
            "is_latest_version",
            "superseded_by",
            "embedded_at",
            "indexed_at",
            "confidence",
            "bbox",
            "pipeline_id",
            "execution_id",
            "node_id",
            "node_run_id",
        ],
    )
    def test_every_document_field_is_declared(self, field: str) -> None:
        """`dynamic: strict` means an omitted field REJECTS the document with a 400.

        This is the audit-index failure repeated: a strict mapping that did not
        declare `performed_by`/`severity` rejected every actor-attributed event.
        """
        assert field in _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"]

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            ("tenant_id", "keyword"),
            ("asset_id", "keyword"),
            ("start_ms", "long"),
            ("end_ms", "long"),
            ("duration_ms", "long"),
            ("start_seconds", "float"),
            ("end_seconds", "float"),
            ("start_timecode", "keyword"),
            ("frame_rate", "float"),
            ("frame_number", "long"),
            ("embedding_dimension", "integer"),
            ("is_latest_version", "boolean"),
            ("embedded_at", "date"),
            ("indexed_at", "date"),
            ("confidence", "float"),
        ],
    )
    def test_the_query_critical_field_types(self, field: str, expected: str) -> None:
        """`asset_id` must be `keyword` because delete-by-asset is a `term` query,
        and the temporal fields must be numeric because filters are ranges."""
        properties = _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"]
        assert properties[field]["type"] == expected

    def test_source_uri_is_stored_but_not_indexed(self) -> None:
        """A long high-cardinality URI nothing queries would cost shard space."""
        properties = _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"]
        assert properties["source_uri"] == {"type": "keyword", "index": False}

    def test_segmentation_params_is_permissive_not_strict(self) -> None:
        """A bag of segmenter knobs whose keys vary by method.

        `strict` here would reject a new segmenter's parameter set, so it is
        `dynamic: False` — stored and returnable, not individually queryable.
        """
        params = _body(_OPENSEARCH_DECLARATIONS[0])["mappings"]["properties"]["segmentation_params"]
        assert params["dynamic"] is False
        assert params["enabled"] is True

    def test_a_missing_dimension_raises(self) -> None:
        with pytest.raises(ValueError, match="geometry.dimension"):
            knn_index_body({"slug": "x", "geometry": {}}, space_type="cosinesimil")

    def test_a_blank_space_type_raises_rather_than_defaulting(self) -> None:
        with pytest.raises(ValueError, match="space_type"):
            knn_index_body({"slug": "x", "geometry": {"dimension": 512}}, space_type="")


class TestIndexMeta:
    def test_meta_is_present_on_every_body(self) -> None:
        """Generic names leave `_meta` as the ONLY in-cluster description of what
        an index holds."""
        for declaration in _OPENSEARCH_DECLARATIONS:
            assert _body(declaration)["mappings"]["_meta"]

    def test_meta_describes_the_declaration_completely(self) -> None:
        """`GET <index>/_mapping` must answer "what is this?" with no registry
        lookup — which matters most when the registry is unreachable."""
        declaration = _OPENSEARCH_DECLARATIONS[0]
        meta = index_meta(declaration)
        assert meta["index_id"] == declaration["index_id"]
        assert meta["slug"] == declaration["slug"]
        assert meta["ordinal"] == declaration["ordinal"]
        assert meta["modality"] == declaration["modality"]
        assert meta["representation"] == declaration["representation"]
        assert meta["granularity"] == declaration["granularity"]
        assert meta["dimension"] == declaration["geometry"]["dimension"]
        assert meta["similarity_metric"] == declaration["geometry"]["similarity_metric"]
        assert meta["revision"] == declaration["revision"]
        assert meta["declared_by"] == "media-lake/indexes"

    def test_meta_carries_the_taxonomy_that_the_name_deliberately_omits(self) -> None:
        """The trade being made: names lose legibility, `_meta` buys it back."""
        meta = index_meta(_OPENSEARCH_DECLARATIONS[0])
        assert meta["modality"] not in concrete_index(1, 1)
        assert meta["modality"]


# ---------------------------------------------------------------------------
# The declarations
# ---------------------------------------------------------------------------


class TestSystemDeclarations:
    def test_ordinals_are_unique(self) -> None:
        """An ordinal drives every physical name, so a duplicate is two indexes
        claiming one address."""
        ordinals = [d["ordinal"] for d in SYSTEM_VECTOR_INDEXES]
        assert len(set(ordinals)) == len(ordinals)

    def test_ordinals_are_contiguous_from_one(self) -> None:
        """Not required, but true today — and a gap here would mean a declaration
        was removed rather than retired, which is the thing to notice.

        Derived from the count rather than compared against a literal list, so adding
        a declaration does not fail this test for the wrong reason. The literal
        ``[1, 2, 3, 4]`` it used to carry made adding ordinals 5 and 6 look like a
        regression.
        """
        ordinals = sorted(d["ordinal"] for d in SYSTEM_VECTOR_INDEXES)
        assert ordinals == list(range(1, len(ordinals) + 1)), (
            f"ordinals are not contiguous from 1: {ordinals}. A hole means a "
            "declaration was deleted instead of being retired in place."
        )

    def test_index_ids_are_unique(self) -> None:
        ids = [d["index_id"] for d in SYSTEM_VECTOR_INDEXES]
        assert len(set(ids)) == len(ids)

    def test_slugs_are_unique(self) -> None:
        slugs = [d["slug"] for d in SYSTEM_VECTOR_INDEXES]
        assert len(set(slugs)) == len(slugs)

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_every_declaration_is_for_the_default_tenant(self, declaration: dict) -> None:
        assert declaration["tenant_id"] == "default"

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_every_declaration_starts_at_revision_one(self, declaration: dict) -> None:
        assert declaration["revision"] == 1

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_every_declaration_uses_cosine(self, declaration: dict) -> None:
        assert declaration["geometry"]["similarity_metric"] == "cosine"

    def test_only_deliberately_chosen_widths_deviate_from_512(self) -> None:
        """512 is Marengo 3.0's fixed output width; 384 is DINOv2 ViT-S/14; 256 is
        WeSpeaker ResNet34-LM.

        A divergent width has to be CHOSEN, not drifted into — so each one is
        enumerated here with the model that fixes it. An unexplained fourth entry
        appearing in this list means the exception was widened rather than chosen,
        which is what this row exists to catch.

        Asserted as an exact ``{slug: dimension}`` mapping rather than a bare slug
        list: a slug list would still pass if a listed index silently changed width,
        which is the more likely regression now that there is more than one exception.
        """
        odd = {
            d["slug"]: d["geometry"]["dimension"]
            for d in SYSTEM_VECTOR_INDEXES
            if d["geometry"]["dimension"] != 512
        }
        assert odd == {
            # DINOv2 ViT-S/14 shot centroids.
            "video-visual-segment-shot": 384,
            # WeSpeaker ResNet34-LM voiceprints — fixed by the model. Corroborated by
            # the pinned ONNX graph's `[B, 256]` output and m2cv6's `embedding_dim: 256`.
            "audio-speaker-segment": 256,
        }

    def test_the_shot_index_stays_on_s3_vectors(self) -> None:
        """Unchanged from today, and the one target with no alias concept at all —
        which is precisely the case an OpenSearch-alias-only routing indirection
        could not cover."""
        shot = next(d for d in SYSTEM_VECTOR_INDEXES if d["slug"] == "video-visual-segment-shot")
        assert shot["backend"] == "s3_vector"
        assert shot["geometry"]["dimension"] == 384

    def test_both_backends_are_represented(self) -> None:
        """The route layer's justification is present on day one rather than
        hypothetical."""
        assert {d["backend"] for d in SYSTEM_VECTOR_INDEXES} == {"opensearch", "s3_vector"}

    def test_a_videos_transcript_index_is_not_the_text_asset_index(self) -> None:
        """`text-asset` is for assets that ARE text.

        A video's transcript is modality=video, representation=text — a different
        corpus answering a different question, and the 3-part selector is what
        keeps them apart without either being non-default.
        """
        text_asset = next(d for d in SYSTEM_VECTOR_INDEXES if d["slug"] == "text-asset")
        assert text_asset["modality"] == "text"
        assert text_asset["granularity"] == "asset"


class TestSystemRoutes:
    def test_there_is_exactly_one_route_per_declaration(self) -> None:
        assert len(SYSTEM_VECTOR_ROUTES) == len(SYSTEM_VECTOR_INDEXES)

    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_every_route_target_names_a_declared_index(self, route: dict) -> None:
        """Invariant 1. A route resolving to an index that does not exist is a
        write that fails at the last possible moment."""
        declared = {d["index_id"] for d in SYSTEM_VECTOR_INDEXES}
        for target in route["targets"]:
            assert target["index_id"] in declared

    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_the_write_target_is_explicit_and_writable(self, route: dict) -> None:
        """Invariant 2, and why `write_index_id` is a field rather than derived.

        Deriving "the target whose role permits writes" is correct exactly until
        two targets do, at which point writes split silently across two graphs and
        neither is complete.
        """
        writable = {t["index_id"] for t in route["targets"] if t["role"] != "read_only"}
        assert route["write_index_id"] in writable

    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_a_single_strategy_route_matches_its_targets_geometry(self, route: dict) -> None:
        """Invariant 5. One query vector cannot address targets of differing width."""
        by_id = {d["index_id"]: d for d in SYSTEM_VECTOR_INDEXES}
        assert route["query_strategy"] == "single"
        for target in route["targets"]:
            assert by_id[target["index_id"]]["geometry"]["dimension"] == route["dimension"]

    def test_at_most_one_default_per_three_part_selector(self) -> None:
        """Invariant 3 — what keeps an UNDERSPECIFIED resolve unambiguous."""
        seen: dict[tuple[str, str, str], int] = {}
        for route in SYSTEM_VECTOR_ROUTES:
            if not route["is_default"]:
                continue
            key = (route["modality"], route["representation"], route["granularity"])
            seen[key] = seen.get(key, 0) + 1
        offenders = {k: n for k, n in seen.items() if n > 1}
        assert offenders == {}, (
            f"more than one default route per 3-part selector: {offenders}. An "
            "underspecified resolve would have to pick between them."
        )

    def test_exactly_one_route_per_five_part_selector(self) -> None:
        """Invariant 4 — what makes a FULLY specified resolve always succeed
        without needing a default at all.

        Five parts, not four: width does not identify a vector space. Marengo 3.0
        and Marengo 3.5 are both 512-d cosine and are not comparable, so the model
        space is the component that tells ordinals 1 and 11 apart.
        """
        keys = [
            (
                r["modality"],
                r["representation"],
                r["granularity"],
                r["dimension"],
                r.get("embedding_space"),
            )
            for r in SYSTEM_VECTOR_ROUTES
        ]
        assert len(set(keys)) == len(keys)

    def test_the_marengo_35_routes_share_a_4_part_selector_but_not_a_space(self) -> None:
        by_alias = {r["alias"]: r for r in SYSTEM_VECTOR_ROUTES}
        for m30, m35 in (
            ("video-visual-segment", "video-visual-segment-m35"),
            ("video-audio-segment", "video-audio-segment-m35"),
        ):
            old, new = by_alias[m30], by_alias[m35]
            four = ("modality", "representation", "granularity", "dimension")
            assert [old[k] for k in four] == [new[k] for k in four]
            assert (old["embedding_space"], new["embedding_space"]) == (
                "marengo-3.0",
                "marengo-3.5",
            )
            # 3.0 keeps winning an underspecified resolve; 3.5 is addressed by space or alias.
            assert old["is_default"] is True
            assert new["is_default"] is False

    def test_every_marengo_declaration_names_its_space(self) -> None:
        """An undeclared space on a Marengo index is exactly the ambiguity this field removes."""
        for declaration in SYSTEM_VECTOR_INDEXES:
            models = {m["model_id"] for m in declaration["expected_models"]}
            if any("marengo" in model for model in models):
                assert declaration.get("embedding_space", "").startswith("marengo-"), declaration[
                    "slug"
                ]

    def test_the_shot_route_is_not_default_but_is_uniquely_addressable(self) -> None:
        """It shares `(video, visual, segment)` with the 512-d clip route and
        differs only by dimension.

        Non-default keeps the 512-d index winning a 3-part query unconditionally;
        the 4-part selector still reaches this one exactly.
        """
        shot = next(r for r in SYSTEM_VECTOR_ROUTES if r["alias"] == "video-visual-segment-shot")
        clip = next(r for r in SYSTEM_VECTOR_ROUTES if r["alias"] == "video-visual-segment")
        assert shot["is_default"] is False
        assert clip["is_default"] is True
        assert (shot["modality"], shot["representation"], shot["granularity"]) == (
            clip["modality"],
            clip["representation"],
            clip["granularity"],
        )
        assert shot["dimension"] != clip["dimension"]

    def test_every_modality_selector_has_a_default(self) -> None:
        """A selector whose only route is non-default resolves to nothing."""
        defaults = {
            (r["modality"], r["representation"], r["granularity"])
            for r in SYSTEM_VECTOR_ROUTES
            if r["is_default"]
        }
        for route in SYSTEM_VECTOR_ROUTES:
            key = (route["modality"], route["representation"], route["granularity"])
            assert key in defaults, f"{key} has routes but no default"

    def test_opensearch_routes_address_aliases_never_concrete_indexes(self) -> None:
        """Addressing a concrete index would make a rebuild a caller change —
        exactly what the alias pair exists to prevent."""
        by_id = {d["index_id"]: d for d in SYSTEM_VECTOR_INDEXES}
        for route in SYSTEM_VECTOR_ROUTES:
            for target in route["targets"]:
                if by_id[target["index_id"]]["backend"] != "opensearch":
                    continue
                assert target["target_kind"] == "opensearch_alias"
                assert target["read_target"].endswith("-read")
                assert target["write_target"].endswith("-write")
                assert "-r0" not in target["read_target"]

    def test_the_s3_route_addresses_the_index_directly(self) -> None:
        """S3 Vectors has no alias concept, which is why the route layer sits ABOVE
        OpenSearch rather than being implemented as an OpenSearch alias."""
        shot = next(r for r in SYSTEM_VECTOR_ROUTES if r["alias"] == "video-visual-segment-shot")
        target = shot["targets"][0]
        assert target["target_kind"] == "s3_vector_index"
        assert target["read_target"] == target["write_target"] == "vec-s3-0002"

    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_the_route_alias_is_the_slug(self, route: dict) -> None:
        """The logical alias is what callers type, so it must be the readable
        handle — the only semantic surface now that physical names are generic."""
        by_id = {d["index_id"]: d for d in SYSTEM_VECTOR_INDEXES}
        assert route["alias"] == by_id[route["write_index_id"]]["slug"]


# ---------------------------------------------------------------------------
# The drift check that stands in for an import
# ---------------------------------------------------------------------------


class TestDeclarationsAgreeWithTheTaxonomy:
    """`infra.vector_mappings` CANNOT import `domain.taxonomy`.

    CDK executes it by file path at synth time, so a sibling import would fail
    `cdk synth` with an `ImportError` naming neither the file nor the reason (the
    same discipline as `backend/src/search/infra/search_mappings.py`). The taxonomy
    values in the declarations are therefore plain literals, and this class is the
    validation an import would have performed at load.

    Without it, a typo'd `"visaul"` produces an index that provisions cleanly and
    that no route can ever resolve.
    """

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_modality_is_a_real_modality(self, declaration: dict) -> None:
        assert declaration["modality"] in {m.value for m in Modality}

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_representation_is_a_real_representation(self, declaration: dict) -> None:
        assert declaration["representation"] in {r.value for r in Representation}

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_granularity_is_a_real_granularity(self, declaration: dict) -> None:
        assert declaration["granularity"] in {g.value for g in Granularity}

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_metric_is_a_real_metric(self, declaration: dict) -> None:
        assert declaration["geometry"]["similarity_metric"] in {m.value for m in SimilarityMetric}

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_the_metric_translates_for_its_backend(self, declaration: dict) -> None:
        """A cosine index is fine on either backend, but an `inner_product` one is
        only legal on OpenSearch — and that must fail at declaration, not at the
        first S3 Vectors `create_index`."""
        metric = declaration["geometry"]["similarity_metric"]
        if declaration["backend"] == "opensearch":
            assert space_type_for(metric)
        else:
            from domain.taxonomy import s3_distance_for

            assert s3_distance_for(metric)

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_the_slug_satisfies_the_prefix_rule(self, declaration: dict) -> None:
        """A declared slug must still agree with its selector tuple, or a route
        named `text-asset` could point at a video index."""
        assert slug_is_valid(
            declaration["slug"],
            declaration["modality"],
            declaration["representation"],
            declaration["granularity"],
        )

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_the_index_id_is_derived_from_the_slug(self, declaration: dict) -> None:
        assert declaration["index_id"] == f"vidx-{declaration['slug']}"

    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_the_backend_is_a_known_backend(self, declaration: dict) -> None:
        assert declaration["backend"] in {"opensearch", "s3_vector"}

    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_route_selectors_are_real_taxonomy_values(self, route: dict) -> None:
        assert route["modality"] in {m.value for m in Modality}
        assert route["representation"] in {r.value for r in Representation}
        assert route["granularity"] in {g.value for g in Granularity}


class TestExpectedModelsOnTheWire:
    """The index response hands a search-profile author the query model, in API casing."""

    def test_expected_models_are_camel_cased_with_their_provider(self) -> None:
        from api.vector_models import VectorIndexResponse
        from domain.vector_index import VectorIndex
        from infra.vector_mappings import index_record

        declaration = next(d for d in SYSTEM_VECTOR_INDEXES if d["ordinal"] == 11)
        record = index_record(declaration)
        record["status"] = "active"
        body = VectorIndexResponse.from_domain(VectorIndex.model_validate(record)).model_dump(
            mode="json", by_alias=True
        )
        assert body["embeddingSpace"] == "marengo-3.5"
        assert body["expectedModels"] == [
            {"modelId": "marengo3.5", "modelVersion": "3.5", "providerId": "twelvelabs"}
        ]
