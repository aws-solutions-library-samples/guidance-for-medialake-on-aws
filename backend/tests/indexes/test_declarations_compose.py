"""The seam test: do the declarations actually become valid domain records?

``infra.vector_mappings`` holds the declarations as plain dicts and cannot import
``domain.vector_index`` — CDK executes it by file path at synth time, so a sibling
import would break ``cdk synth``. The two halves are composed by their callers.

That means nothing inside either module can prove they fit. **This file is where
that is established**, and the gap it closes is not hypothetical: the first draft of
the declarations carried no placement block at all, so every one of them would have
failed ``VectorIndex`` validation — a failure that would otherwise have surfaced at
``cdk deploy``, reported by CloudFormation as a Custom Resource error.

It also covers the whole-plane invariants that need both halves at once: a route
target resolving to a real index, and route geometry agreeing with index geometry.
"""

from __future__ import annotations

import pytest
from domain.taxonomy import space_type_for
from domain.vector_index import IndexStatus, VectorIndex
from domain.vector_route import VectorRoute, resolve_route, validate_route_against_indexes
from infra.vector_mappings import (
    SYSTEM_VECTOR_INDEXES,
    SYSTEM_VECTOR_ROUTES,
    index_record,
    knn_index_body,
)

_BUCKET = "ml2-dev-vectors"


@pytest.fixture(scope="module")
def indexes() -> list[VectorIndex]:
    """Every declaration hydrated into a domain record."""
    return [
        VectorIndex.model_validate(index_record(d, bucket_name=_BUCKET))
        for d in SYSTEM_VECTOR_INDEXES
    ]


@pytest.fixture(scope="module")
def routes() -> list[VectorRoute]:
    return [VectorRoute.model_validate(r) for r in SYSTEM_VECTOR_ROUTES]


class TestDeclarationsBecomeValidIndexRecords:
    @pytest.mark.parametrize("declaration", SYSTEM_VECTOR_INDEXES, ids=lambda d: d["slug"])
    def test_every_declaration_hydrates(self, declaration: dict) -> None:
        """THE assertion this file exists for.

        A declaration that cannot become a record is a `cdk deploy` failure reported
        by CloudFormation, not a test failure.
        """
        record = VectorIndex.model_validate(index_record(declaration, bucket_name=_BUCKET))
        assert record.index_id == declaration["index_id"]

    def test_a_seeded_record_starts_declared_not_active(self, indexes: list[VectorIndex]) -> None:
        """The physical index does not exist until the provisioner creates it.

        A record claiming `active` first is exactly the `default-sys-vector-text`
        defect this whole rework replaces: a resolvable row pointing at nothing,
        whose first write is refused by the KNN mapping guard.
        """
        assert all(index.status == IndexStatus.DECLARED.value for index in indexes)

    def test_every_record_is_a_system_record(self, indexes: list[VectorIndex]) -> None:
        """`is_system` is what makes them undeletable at every layer."""
        assert all(index.is_system for index in indexes)
        assert all(index.provisioning_mode == "system" for index in indexes)

    def test_placement_matches_backend_for_every_record(self, indexes: list[VectorIndex]) -> None:
        for index in indexes:
            if index.backend == "opensearch":
                assert index.opensearch is not None
                assert index.s3_vector is None
            else:
                assert index.s3_vector is not None
                assert index.opensearch is None

    def test_the_s3_record_carries_the_bucket(self, indexes: list[VectorIndex]) -> None:
        """Derived at deploy time from SSM rather than declared, so the declaration
        stays environment-agnostic."""
        s3 = [i for i in indexes if i.backend == "s3_vector"]
        assert s3
        assert all(i.s3_vector.bucket_name == _BUCKET for i in s3)  # type: ignore[union-attr]

    def test_addresses_are_derivable_for_every_record(self, indexes: list[VectorIndex]) -> None:
        """`write_target`/`read_target` raise when a placement is missing, so this
        exercises the property the route layer depends on."""
        for index in indexes:
            assert index.read_target
            assert index.write_target

    def test_opensearch_writes_never_address_a_concrete_index(
        self, indexes: list[VectorIndex]
    ) -> None:
        """Addressing the concrete index would make a rebuild a caller change."""
        for index in indexes:
            if index.opensearch is None:
                continue
            assert index.write_target == index.opensearch.write_alias
            assert index.write_target != index.opensearch.concrete_index


class TestDeclarationsBecomeValidRoutes:
    @pytest.mark.parametrize("route", SYSTEM_VECTOR_ROUTES, ids=lambda r: r["alias"])
    def test_every_route_hydrates(self, route: dict) -> None:
        assert VectorRoute.model_validate(route).alias == route["alias"]

    def test_every_route_passes_referential_integrity(
        self, indexes: list[VectorIndex], routes: list[VectorRoute]
    ) -> None:
        """Invariants 1 and 5, which need both halves.

        A typo'd `index_id` or a route claiming a dimension its target does not have
        is caught here rather than at the first write.
        """
        by_id = {index.index_id: index for index in indexes}
        for route in routes:
            validate_route_against_indexes(route, by_id)

    def test_route_addresses_match_the_index_records(
        self, indexes: list[VectorIndex], routes: list[VectorRoute]
    ) -> None:
        """The route's target addresses and the index's own placement must agree.

        They are computed by different code paths (`_route` vs `index_placement`), so
        this is the check that the two derivations did not diverge.
        """
        by_id = {index.index_id: index for index in indexes}
        for route in routes:
            for target in route.targets:
                index = by_id[target.index_id]
                if target.is_readable:
                    assert target.read_target == index.read_target
                if target.is_writable:
                    assert target.write_target == index.write_target

    def test_a_routes_write_target_index_is_the_one_it_names(
        self, indexes: list[VectorIndex], routes: list[VectorRoute]
    ) -> None:
        by_id = {index.index_id: index for index in indexes}
        for route in routes:
            assert route.write_index_id in by_id


class TestResolutionOverTheSeededFleet:
    """End-to-end resolution against exactly what a fresh deploy seeds."""

    def test_the_video_clip_default_resolves(self, routes: list[VectorRoute]) -> None:
        route = resolve_route(
            routes, modality="video", representation="visual", granularity="segment"
        )
        assert route.alias == "video-visual-segment"
        assert route.dimension == 512

    def test_the_shot_index_is_reachable_by_dimension(self, routes: list[VectorRoute]) -> None:
        """The payoff of putting dimension in the selector: a non-default route on a
        shared 3-tuple is still addressable, with no `shot` granularity invented."""
        route = resolve_route(
            routes,
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=384,
        )
        assert route.alias == "video-visual-segment-shot"

    def test_the_image_and_text_routes_resolve_from_modality_alone(
        self, routes: list[VectorRoute]
    ) -> None:
        assert resolve_route(routes, modality="image").alias == "image-visual-asset"
        assert resolve_route(routes, modality="text").alias == "text-asset"

    def test_the_three_marengo_families_each_resolve_to_their_own_index(
        self, routes: list[VectorRoute]
    ) -> None:
        """One Marengo 3.0 call, three families, three distinct indexes.

        This replaces an earlier placeholder that asserted ``(video, text, segment)``
        was ABSENT — deliberately, so that declaring it later would show up here
        as a visible change rather than silently starting to pass. It did.

        The three are asserted together rather than one per test because the property
        that matters is that they are DISTINCT. Three families resolving to the same
        index is the exact failure `store-embeddings` 1.0.0 had (one index per
        invocation, every vector written into it), and three separate passing
        assertions would not catch it.
        """
        visual = resolve_route(
            routes, modality="video", representation="visual", granularity="segment", dimension=512
        )
        audio = resolve_route(
            routes, modality="video", representation="audio", granularity="segment"
        )
        text = resolve_route(routes, modality="video", representation="text", granularity="segment")

        assert visual.alias == "video-visual-segment"
        assert audio.alias == "video-audio-segment"
        assert text.alias == "video-text-segment"

        write_targets = {r.targets[0].write_target for r in (visual, audio, text)}
        assert len(write_targets) == 3, (
            f"the three families share a write target: {write_targets}. Each must have "
            "its own index or they overwrite each other on a shared time range."
        )

    def test_a_videos_transcript_is_a_different_corpus_from_a_text_asset(
        self, routes: list[VectorRoute]
    ) -> None:
        """The taxonomy earning its keep, asserted rather than described.

        ``(video, text, segment)`` — a video's transcript — and ``(text, text, asset)``
        — an asset that IS text — are two corpora answering two different questions.
        Both are default on their own 3-tuple, which is only possible because the
        selector's leading component separates them.
        """
        transcript = resolve_route(
            routes, modality="video", representation="text", granularity="segment"
        )
        text_asset = resolve_route(routes, modality="text")

        assert transcript.alias == "video-text-segment"
        assert text_asset.alias == "text-asset"
        assert transcript.is_default and text_asset.is_default
        assert transcript.targets[0].write_target != text_asset.targets[0].write_target


class TestBodiesBuildFromDeclarations:
    """The third composition: taxonomy resolves the metric, mappings builds the body.

    This is the exact call `infra/constants/_services/vectors.py` will make at synth
    time, so exercising it here means a synth-time failure shows up in the test suite
    instead of in `cdk synth`.
    """

    @pytest.mark.parametrize(
        "declaration",
        [d for d in SYSTEM_VECTOR_INDEXES if d["backend"] == "opensearch"],
        ids=lambda d: d["slug"],
    )
    def test_every_opensearch_declaration_builds_a_body(self, declaration: dict) -> None:
        body = knn_index_body(
            declaration,
            space_type=space_type_for(declaration["geometry"]["similarity_metric"]),
        )
        assert body["settings"]["index"]["knn"] is True
        assert body["mappings"]["properties"]["embedding"]["type"] == "knn_vector"

    def test_the_body_dimension_matches_the_record(self, indexes: list[VectorIndex]) -> None:
        for index in indexes:
            if index.backend != "opensearch":
                continue
            declaration = next(d for d in SYSTEM_VECTOR_INDEXES if d["index_id"] == index.index_id)
            body = knn_index_body(
                declaration, space_type=space_type_for(index.geometry.similarity_metric)
            )
            assert (
                body["mappings"]["properties"]["embedding"]["dimension"] == index.geometry.dimension
            )

    def test_the_body_meta_matches_the_record(self, indexes: list[VectorIndex]) -> None:
        """`_meta` is the only in-cluster description of a generically-named index,
        so it must describe the record, not something adjacent to it."""
        for index in indexes:
            if index.backend != "opensearch":
                continue
            declaration = next(d for d in SYSTEM_VECTOR_INDEXES if d["index_id"] == index.index_id)
            meta = knn_index_body(
                declaration, space_type=space_type_for(index.geometry.similarity_metric)
            )["mappings"]["_meta"]
            assert meta["index_id"] == index.index_id
            assert meta["ordinal"] == index.ordinal
            assert meta["dimension"] == index.geometry.dimension
            assert meta["modality"] == index.modality
            assert meta["representation"] == index.representation
            assert meta["granularity"] == index.granularity
