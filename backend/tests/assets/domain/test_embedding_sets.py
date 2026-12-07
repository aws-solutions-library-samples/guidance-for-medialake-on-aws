"""EmbeddingSet domain tests — identity + lifecycle."""

import pytest
from domain.embedding_sets import (
    EmbeddingSet,
    EmbeddingSetStateError,
    compute_embedding_set_id,
    validate_finalize,
)


class TestDeterministicIdentity:
    def test_same_inputs_same_id(self):
        args = ("t1", "a1", "rep1", 3, "titan-embed", "2.0", {"window_ms": 6000})
        assert compute_embedding_set_id(*args) == compute_embedding_set_id(*args)
        assert compute_embedding_set_id(*args).startswith("es_")

    def test_sampling_key_order_is_canonicalized(self):
        a = compute_embedding_set_id(
            "t1", "a1", "rep1", 1, "m", "1", {"window_ms": 6000, "stride_ms": 3000}
        )
        b = compute_embedding_set_id(
            "t1", "a1", "rep1", 1, "m", "1", {"stride_ms": 3000, "window_ms": 6000}
        )
        assert a == b

    @pytest.mark.parametrize(
        "mutation",
        [
            {"asset_id": "a2"},
            {"representation_id": "rep2"},
            {"version": 2},
            {"model_id": "other-model"},
            {"model_version": "2.1"},
            {"sampling": {"window_ms": 3000}},
            {"tenant_id": "t2"},
        ],
    )
    def test_any_component_change_is_a_new_set(self, mutation):
        base = {
            "tenant_id": "t1",
            "asset_id": "a1",
            "representation_id": "rep1",
            "version": 1,
            "model_id": "m",
            "model_version": "1",
            "sampling": {"window_ms": 6000},
        }
        assert compute_embedding_set_id(**base) != compute_embedding_set_id(**{**base, **mutation})

    def test_required_components_fail_closed(self):
        with pytest.raises(ValueError):
            compute_embedding_set_id("t1", "a1", "rep1", 1, "", "1")

    def test_runtime_mirror_conformance_vector(self):
        """Pinned digest — MUST byte-match
        medialake_node_core/embedding_set_helpers.py (the node-side mirror).
        If this changes, every pre-computed set id in flight is orphaned."""
        assert (
            compute_embedding_set_id(
                "tenant-a",
                "asset-1",
                "rep-1",
                3,
                "titan-embed",
                "2.0",
                {"window_ms": 6000, "stride_ms": 3000},
            )
            == "es_a77495a91f8cee108c65fc9d0f9afbba"
        )


class TestFinalizeGate:
    def test_ready_requires_all_chunks_accounted(self):
        validate_finalize(
            "pending", accounted_chunk_count=3, expected_chunk_count=3, outcome="ready"
        )
        with pytest.raises(EmbeddingSetStateError, match="accounted"):
            validate_finalize(
                "pending", accounted_chunk_count=2, expected_chunk_count=3, outcome="ready"
            )

    def test_failed_never_requires_full_accounting(self):
        validate_finalize(
            "pending", accounted_chunk_count=1, expected_chunk_count=3, outcome="failed"
        )

    @pytest.mark.parametrize("status", ["ready", "failed"])
    def test_readiness_is_written_exactly_once(self, status):
        with pytest.raises(EmbeddingSetStateError, match="exactly once"):
            validate_finalize(
                status, accounted_chunk_count=3, expected_chunk_count=3, outcome="ready"
            )

    def test_outcome_vocabulary_is_closed(self):
        with pytest.raises(EmbeddingSetStateError, match="outcome"):
            validate_finalize(
                "pending",
                accounted_chunk_count=3,
                expected_chunk_count=3,
                outcome="pending",  # type: ignore[arg-type]
            )


class TestModel:
    def test_defaults_are_a_pending_set(self):
        record = EmbeddingSet(
            embedding_set_id="es_x",
            tenant_id="t1",
            asset_id="a1",
            model_id="m",
            model_version="1",
        )
        assert record.status == "pending"
        assert record.vector_count == 0
        assert record.sampling == {}
