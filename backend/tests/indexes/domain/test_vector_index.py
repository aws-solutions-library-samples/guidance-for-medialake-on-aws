"""Unit tests for the vector index registry entity (L2).

Two things earn most of the attention:

* **The write/read status split.** ``draining`` is readable but NOT writable, and
  that asymmetry is the entire mechanism of a zero-downtime rebuild. Writing into a
  draining index at the end of a cutover is silent data loss, because the index is
  about to be retired — so ``accepts_writes`` and ``is_readable`` are separate
  properties rather than one ``is_usable``.

* **Placement must match backend.** A record whose backend and placement disagree
  looks perfectly valid and fails at the first vector rather than at declaration.
"""

from __future__ import annotations

import pytest
from domain.vector_index import (
    VALID_INDEX_STATUS_TRANSITIONS,
    Geometry,
    IndexStatus,
    OpenSearchPlacement,
    S3VectorPlacement,
    StorageBackend,
    VectorIndex,
    VectorIndexError,
    validate_index_status_transition,
)
from pydantic import ValidationError


def _opensearch_index(**overrides: object) -> VectorIndex:
    payload: dict = {
        "index_id": "vidx-video-visual-segment",
        "ordinal": 1,
        "slug": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": {"dimension": 512, "similarity_metric": "cosine"},
        "backend": "opensearch",
        "opensearch": {
            "concrete_index": "vec-osm-0001-r001",
            "read_alias": "vec-osm-0001-read",
            "write_alias": "vec-osm-0001-write",
            "shards": 2,
        },
        "status": "active",
    }
    payload.update(overrides)
    return VectorIndex.model_validate(payload)


def _s3_index(**overrides: object) -> VectorIndex:
    payload: dict = {
        "index_id": "vidx-video-visual-segment-shot",
        "ordinal": 2,
        "slug": "video-visual-segment-shot",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": {"dimension": 384, "similarity_metric": "cosine"},
        "backend": "s3_vector",
        "s3_vector": {"index_name": "vec-s3-0002", "bucket_name": "ml-vectors"},
        "status": "active",
    }
    payload.update(overrides)
    return VectorIndex.model_validate(payload)


class TestHydration:
    def test_hydrates_from_a_dynamo_shaped_item(self) -> None:
        index = _opensearch_index()
        assert index.index_id == "vidx-video-visual-segment"
        assert index.geometry.dimension == 512

    def test_structural_dynamo_keys_are_dropped(self) -> None:
        """`InternalModel.extra="ignore"` is what makes hydration a one-liner —
        no `from_dynamo_item()` shim."""
        index = VectorIndex.model_validate(
            {
                **_opensearch_index().model_dump(),
                "PK": "TENANT#default#VECTOR_INDEXES",
                "SK": "VECTOR_INDEX#vidx-video-visual-segment",
                "GSI1PK": "TENANT#default#VECTOR_INDEX",
                "GSI1SK": "STATUS#active#DIM#00512#vidx-video-visual-segment",
                "tenant_id": "default",
                "entity_type": "VECTOR_INDEX",
                "ttl": 123,
            }
        )
        assert not hasattr(index, "PK")
        assert index.index_id == "vidx-video-visual-segment"

    @pytest.mark.parametrize(
        "field", ["index_id", "slug", "modality", "representation", "granularity"]
    )
    def test_the_identifying_fields_cannot_be_blank(self, field: str) -> None:
        """A blank one makes the index unroutable, and the failure would otherwise
        surface as a resolve that matches nothing."""
        with pytest.raises(ValidationError):
            _opensearch_index(**{field: "   "})

    def test_ordinal_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            _opensearch_index(ordinal=0)


class TestGeometry:
    def test_dimension_is_bounded_by_the_backend_limits(self) -> None:
        """S3 Vectors caps at 4096; OpenSearch faiss much higher. The tighter bound
        is the safe one to enforce in a shared model."""
        assert Geometry(dimension=4096)
        with pytest.raises(ValidationError):
            Geometry(dimension=4097)
        with pytest.raises(ValidationError):
            Geometry(dimension=0)

    def test_defaults_are_the_platform_choice(self) -> None:
        geometry = Geometry(dimension=512)
        assert (geometry.similarity_metric, geometry.engine, geometry.method) == (
            "cosine",
            "faiss",
            "hnsw",
        )

    def test_the_metric_is_registry_vocabulary_not_storage_vocabulary(self) -> None:
        """`cosinesimil` must never reach a record; `taxonomy.space_type_for` is the
        only thing allowed to produce it."""
        assert Geometry(dimension=512).similarity_metric == "cosine"


class TestPlacementMatchesBackend:
    def test_an_opensearch_index_needs_an_opensearch_placement(self) -> None:
        with pytest.raises(ValidationError, match="no opensearch placement"):
            VectorIndex.model_validate({**_opensearch_index().model_dump(), "opensearch": None})

    def test_an_s3_index_needs_an_s3_placement(self) -> None:
        with pytest.raises(ValidationError, match="no s3_vector placement"):
            VectorIndex.model_validate({**_s3_index().model_dump(), "s3_vector": None})

    def test_an_unknown_backend_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="unknown backend"):
            _opensearch_index(backend="pinecone")

    def test_both_backends_are_representable(self) -> None:
        assert _opensearch_index().backend == StorageBackend.OPENSEARCH.value
        assert _s3_index().backend == StorageBackend.S3_VECTOR.value


class TestAddresses:
    def test_an_opensearch_write_goes_to_the_alias_not_the_concrete_index(self) -> None:
        """Addressing the concrete index would make a rebuild a caller change —
        exactly what the alias pair exists to prevent."""
        index = _opensearch_index()
        assert index.write_target == "vec-osm-0001-write"
        assert index.write_target != index.opensearch.concrete_index  # type: ignore[union-attr]

    def test_an_opensearch_read_goes_to_the_read_alias(self) -> None:
        assert _opensearch_index().read_target == "vec-osm-0001-read"

    def test_an_s3_index_is_addressed_directly(self) -> None:
        """S3 Vectors has no alias concept — the reason the route layer sits ABOVE
        OpenSearch rather than being an OpenSearch alias."""
        index = _s3_index()
        assert index.read_target == index.write_target == "vec-s3-0002"

    def test_the_selector_includes_dimension(self) -> None:
        """A 384-d query vector cannot address a 512-d index, so width is part of
        "which vector space am I asking about"."""
        assert _opensearch_index().selector == ("video", "visual", "segment", 512)
        assert _s3_index().selector == ("video", "visual", "segment", 384)

    def test_the_two_video_segment_indexes_differ_only_by_dimension(self) -> None:
        """Which is exactly why dimension had to join the selector rather than a
        `shot` granularity being invented."""
        assert _opensearch_index().selector[:3] == _s3_index().selector[:3]
        assert _opensearch_index().selector[3] != _s3_index().selector[3]


class TestWriteAndReadEligibility:
    def test_active_accepts_writes_and_reads(self) -> None:
        index = _opensearch_index(status="active")
        assert index.accepts_writes
        assert index.is_readable

    def test_draining_is_readable_but_not_writable(self) -> None:
        """THE asymmetry that makes a zero-downtime rebuild possible.

        Writing into a draining index at the end of a cutover is silent data loss:
        the index is about to be retired.
        """
        index = _opensearch_index(status="draining")
        assert index.is_readable
        assert not index.accepts_writes

    @pytest.mark.parametrize("status", ["declared", "provisioning", "retired", "failed"])
    def test_every_other_status_is_neither(self, status: str) -> None:
        index = _opensearch_index(status=status)
        assert not index.accepts_writes
        assert not index.is_readable


class TestStatusTransitions:
    def test_the_happy_path(self) -> None:
        validate_index_status_transition("declared", "provisioning")
        validate_index_status_transition("provisioning", "active")

    def test_the_cutover_path(self) -> None:
        """active -> draining -> retired is the rebuild."""
        validate_index_status_transition("active", "draining")
        validate_index_status_transition("draining", "retired")

    def test_a_drain_can_be_reversed(self) -> None:
        """An aborted cutover must be able to put the old revision back in service
        rather than stranding it read-only."""
        validate_index_status_transition("draining", "active")

    def test_a_failed_index_returns_to_declared_not_provisioning(self) -> None:
        """A retry starts over. Pretending it is already provisioning would skip
        whatever the provisioner does first."""
        validate_index_status_transition("failed", "declared")
        with pytest.raises(VectorIndexError):
            validate_index_status_transition("failed", "active")

    def test_retired_is_terminal(self) -> None:
        """An ordinal is never reused, so an index never comes back — a "revived"
        index would be a new ordinal."""
        assert VALID_INDEX_STATUS_TRANSITIONS[IndexStatus.RETIRED] == frozenset()
        with pytest.raises(VectorIndexError, match="terminal"):
            validate_index_status_transition("retired", "active")

    def test_an_index_cannot_skip_provisioning(self) -> None:
        """Declared -> active would mark a record usable before the physical index
        exists, and every write would then fail on a missing index."""
        with pytest.raises(VectorIndexError, match="cannot move"):
            validate_index_status_transition("declared", "active")

    def test_an_unknown_status_raises(self) -> None:
        with pytest.raises(VectorIndexError, match="unknown index status"):
            validate_index_status_transition("active", "deleted")

    def test_the_error_names_the_legal_targets(self) -> None:
        with pytest.raises(VectorIndexError, match="draining"):
            validate_index_status_transition("active", "provisioning")

    def test_every_status_has_an_entry(self) -> None:
        """A status missing from the table would raise a KeyError instead of a
        domain error the first time anything transitioned from it."""
        assert set(VALID_INDEX_STATUS_TRANSITIONS) == set(IndexStatus)

    def test_no_transition_targets_an_unknown_status(self) -> None:
        for targets in VALID_INDEX_STATUS_TRANSITIONS.values():
            assert targets <= set(IndexStatus)


class TestPlacementDetails:
    def test_opensearch_records_both_aliases_rather_than_deriving_them(self) -> None:
        """The aliases are the addresses callers were handed; a later naming
        refactor must not retroactively rewrite history."""
        placement = OpenSearchPlacement(
            concrete_index="vec-osm-0001-r001",
            read_alias="vec-osm-0001-read",
            write_alias="vec-osm-0001-write",
        )
        assert placement.read_alias != placement.write_alias
        assert placement.concrete_index not in (placement.read_alias, placement.write_alias)

    def test_replicas_may_be_zero_but_shards_may_not(self) -> None:
        """A single-node dev domain legitimately runs zero replicas; zero shards is
        not an index."""
        assert OpenSearchPlacement(concrete_index="i", read_alias="r", write_alias="w", replicas=0)
        with pytest.raises(ValidationError):
            OpenSearchPlacement(concrete_index="i", read_alias="r", write_alias="w", shards=0)

    def test_an_s3_placement_needs_an_index_name(self) -> None:
        with pytest.raises(ValidationError):
            S3VectorPlacement()  # type: ignore[call-arg]
