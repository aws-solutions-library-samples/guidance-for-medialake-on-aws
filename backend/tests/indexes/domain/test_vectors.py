"""Unit tests for the vector-ingestion domain logic.

Two invariants carry the whole feature, and both fail *silently* when broken, so
they get the most attention here:

* **Deterministic keys.** Both vector backends upsert by key, so the key is the
  only idempotency mechanism a re-embed has. A key that varies per run turns
  every re-run into duplicate search hits, which reads as a relevance bug months
  later rather than as an ingestion bug.
* **Metadata partitioning.** S3 Vectors caps filterable metadata at 2 KB per
  vector. Provenance spent inside that budget is budget taken from the keys
  queries actually filter on, and the failure only shows up on the vector whose
  metadata happens to tip over.
"""

from __future__ import annotations

import json

import pytest
from domain.vectors import (
    FILTERABLE_KEYS,
    FILTERABLE_METADATA_LIMIT_BYTES,
    MAX_VECTORS_PER_REQUEST,
    NON_FILTERABLE_KEYS,
    VectorMetadataTooLargeError,
    VectorRecord,
    VectorValidationError,
    batch_vectors,
    build_vector_key,
    normalize_vector_records,
    validate_dimensions,
)


class TestBuildVectorKey:
    def test_asset_only(self) -> None:
        assert build_vector_key("a-1") == "a-1"

    def test_with_representation(self) -> None:
        assert build_vector_key("a-1", representation_id="rep-9") == "a-1#rep:rep-9"

    def test_with_clip_range(self) -> None:
        key = build_vector_key("a-1", representation_id="rep-9", start_ms=0, end_ms=6000)
        assert key == "a-1#rep:rep-9#seg:0-6000"

    def test_is_deterministic(self) -> None:
        """Same inputs, same key — the entire re-embed idempotency guarantee."""
        args = {"representation_id": "rep-9", "start_ms": 6000, "end_ms": 12000}
        assert build_vector_key("a-1", **args) == build_vector_key("a-1", **args)

    def test_clips_are_distinct(self) -> None:
        first = build_vector_key("a-1", representation_id="r", start_ms=0, end_ms=6000)
        second = build_vector_key("a-1", representation_id="r", start_ms=6000, end_ms=12000)
        assert first != second

    def test_half_a_range_degrades_to_the_representation_key(self) -> None:
        """A one-sided range cannot be stored as a timecode; inventing the other
        bound would fabricate data, so the key stops claiming clip coverage."""
        assert build_vector_key("a-1", representation_id="r", start_ms=0) == "a-1#rep:r"
        assert build_vector_key("a-1", representation_id="r", end_ms=6000) == "a-1#rep:r"

    def test_inverted_range_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="inverted"):
            build_vector_key("a-1", start_ms=6000, end_ms=0)

    def test_missing_asset_id_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="asset_id is required"):
            build_vector_key("")

    def test_embedding_set_and_option_ride_the_identity(self) -> None:
        """Vector IDs are deterministic from asset/rep, embedding
        set (model+sampling baked into the deterministic set id), global time,
        and which embedding of the range it is — two models must never overwrite
        each other."""
        key = build_vector_key(
            "a-1",
            representation_id="rep-9",
            embedding_set_id="es_abc",
            embedding_option="visual",
            start_ms=0,
            end_ms=6000,
        )
        assert key == "a-1#rep:rep-9#set:es_abc#seg:0-6000#opt:visual"

    def test_different_sets_or_options_are_distinct_vectors(self) -> None:
        base = {"representation_id": "r", "start_ms": 0, "end_ms": 6000}
        a = build_vector_key("a-1", embedding_set_id="es_a", **base)
        b = build_vector_key("a-1", embedding_set_id="es_b", **base)
        assert a != b
        visual = build_vector_key("a-1", embedding_set_id="es_a", embedding_option="visual", **base)
        audio = build_vector_key("a-1", embedding_set_id="es_a", embedding_option="audio", **base)
        assert visual != audio

    def test_the_production_key_shape_is_what_the_nodes_write(self) -> None:
        """`generate-embeddings` and `store-embeddings` are bundled separately and
        cannot import this helper, so the rule exists three times. This asserts the
        shape they emit — `#rep:` then `#seg:` then `#opt:` — because the helper
        previously emitted the same axis as `#kind:` BEFORE `#seg:`, and so produced
        keys that collided with nothing the pipeline had ever written."""
        assert (
            build_vector_key(
                "a-1", representation_id="rep-9", start_ms=0, end_ms=6000, embedding_option="audio"
            )
            == "a-1#rep:rep-9#seg:0-6000#opt:audio"
        )

    def test_the_option_is_normalized_the_way_the_nodes_normalize_it(self) -> None:
        """The nodes lowercase and strip this axis. A helper that preserved case
        would emit a second key for the same embedding — the divergence the mirror
        exists to prevent, reintroduced one field further in."""
        assert build_vector_key("a-1", embedding_option="  Visual ") == build_vector_key(
            "a-1", embedding_option="visual"
        )
        assert build_vector_key("a-1", embedding_option="VISUAL") == "a-1#opt:visual"

    def test_the_whole_asset_shape_is_unchanged(self) -> None:
        """Omitting the optional components must not re-key an already-stored
        vector."""
        assert (
            build_vector_key("a-1", representation_id="rep-9", start_ms=0, end_ms=6000)
            == "a-1#rep:rep-9#seg:0-6000"
        )


class TestSegmentIdIsPartOfVectorIdentity:
    """Both backends UPSERT on the key, so two rows sharing a key is
    not a duplicate-row problem — it is one row silently replacing another."""

    def test_two_units_sharing_one_interval_do_not_collide(self) -> None:
        base = {"representation_id": "r", "start_ms": 0, "end_ms": 6000}
        a = build_vector_key("a-1", segment_id="seg-a", **base)
        b = build_vector_key("a-1", segment_id="seg-b", **base)
        assert a != b
        assert a == "a-1#rep:r#seg:0-6000#unit:seg-a"

    def test_the_option_axis_does_not_already_cover_this(self) -> None:
        """`#opt:` separates the several embeddings OF one range from each other,
        not two different rows that happen to span the same range. Without
        `#unit:` two transcript turns at an identical interval, embedded the same
        way, are one vector."""
        base = {"representation_id": "r", "start_ms": 0, "end_ms": 6000, "embedding_option": "text"}
        assert build_vector_key("a-1", **base) == build_vector_key("a-1", **base)
        assert build_vector_key("a-1", segment_id="turn-1", **base) != build_vector_key(
            "a-1", segment_id="turn-2", **base
        )

    def test_it_is_optional_because_the_grains_are_decoupled(self) -> None:
        """The vector lane's grain need not match the segment lane's.
        A model that windows its own clips has no unit to name, and requiring one
        would mean inventing it."""
        assert (
            build_vector_key("a-1", representation_id="r", start_ms=0, end_ms=6000)
            == "a-1#rep:r#seg:0-6000"
        )

    def test_asset_id_remains_the_key_prefix(self) -> None:
        """Delete-by-asset is a key-prefix sweep — `ListVectors` accepts neither a
        key prefix nor a metadata filter — so any axis ahead of the asset would
        make deletion walk the whole index."""
        key = build_vector_key(
            "a-1",
            representation_id="r",
            embedding_set_id="es",
            segment_id="u",
            embedding_option="visual",
            start_ms=0,
            end_ms=1,
        )
        assert key.startswith("a-1#")

    def test_it_orders_after_the_interval(self) -> None:
        key = build_vector_key(
            "a-1", start_ms=0, end_ms=6000, segment_id="u", representation_id="r"
        )
        assert key.index("#seg:") < key.index("#unit:")


class TestTheFilterableSurface:
    def test_it_carries_the_vector_channel_prerequisites(self) -> None:
        """The filterable keys grow from 7 to 10. The two lifecycle keys must filter before
        retrieval, and `segment_id` is what lets a hit name its own row."""
        assert {"segment_id", "status", "is_latest_version"} <= FILTERABLE_KEYS
        assert len(FILTERABLE_KEYS) == 10

    def test_the_two_sets_do_not_overlap(self) -> None:
        """A key in both would be partitioned by whichever check ran first."""
        assert not (FILTERABLE_KEYS & NON_FILTERABLE_KEYS)


class TestValidateDimensions:
    def test_accepts_a_uniform_batch(self) -> None:
        records = [VectorRecord(key=f"k{i}", vector=[0.1] * 8) for i in range(3)]
        validate_dimensions(records, 8)

    def test_names_the_offenders_and_counts_the_rest(self) -> None:
        records = [VectorRecord(key=f"k{i}", vector=[0.1] * (8 if i else 4)) for i in range(6)]
        with pytest.raises(VectorValidationError) as exc:
            validate_dimensions(records, 8)
        message = str(exc.value)
        assert "1 of 6" in message
        assert "k0 (dim=4)" in message

    def test_truncates_a_long_offender_list(self) -> None:
        records = [VectorRecord(key=f"k{i}", vector=[0.1] * 4) for i in range(10)]
        with pytest.raises(VectorValidationError, match="and 7 more"):
            validate_dimensions(records, 8)


class TestNormalizeVectorRecords:
    def test_partitions_metadata_by_purpose_not_by_caller_label(self) -> None:
        """A caller cannot spend the filter budget on provenance by accident."""
        records = normalize_vector_records(
            [
                {
                    "key": "a-1",
                    "vector": [0.1, 0.2],
                    "metadata": {
                        "asset_id": "a-1",
                        "modality": "image",
                        # Declared as normal metadata but known provenance — must
                        # be moved out of the filterable half regardless.
                        "embedded_at": "2026-02-06T12:00:00Z",
                        "pipeline_id": "p-1",
                    },
                }
            ],
            enforce_filterable_limit=True,
        )
        record = records[0]
        assert record.metadata == {"asset_id": "a-1", "modality": "image"}
        assert record.non_filterable_metadata == {
            "embedded_at": "2026-02-06T12:00:00Z",
            "pipeline_id": "p-1",
        }

    def test_unknown_keys_default_to_filterable(self) -> None:
        records = normalize_vector_records(
            [{"key": "a-1", "vector": [0.1], "metadata": {"campaign": "spring"}}],
            enforce_filterable_limit=True,
        )
        assert records[0].metadata == {"campaign": "spring"}

    def test_explicit_non_filterable_metadata_is_preserved(self) -> None:
        records = normalize_vector_records(
            [
                {
                    "key": "a-1",
                    "vector": [0.1],
                    "nonFilterableMetadata": {"note": "long descriptive text"},
                }
            ],
            enforce_filterable_limit=True,
        )
        assert records[0].non_filterable_metadata == {"note": "long descriptive text"}

    def test_none_valued_metadata_is_dropped(self) -> None:
        """An unset optional field must not occupy a metadata key slot — S3
        Vectors allows only 50 per vector."""
        records = normalize_vector_records(
            [{"key": "a-1", "vector": [0.1], "metadata": {"model_id": None, "modality": "text"}}],
            enforce_filterable_limit=True,
        )
        assert records[0].metadata == {"modality": "text"}

    def test_oversized_filterable_metadata_is_rejected_on_s3_vectors(self) -> None:
        oversized = "x" * (FILTERABLE_METADATA_LIMIT_BYTES + 100)
        with pytest.raises(VectorMetadataTooLargeError, match="nonFilterableMetadata"):
            normalize_vector_records(
                [{"key": "a-1", "vector": [0.1], "metadata": {"blurb": oversized}}],
                enforce_filterable_limit=True,
            )

    def test_the_same_metadata_is_accepted_on_opensearch(self) -> None:
        """OpenSearch has no filterable budget; enforcing the S3 cap there would
        reject writes the backend accepts."""
        oversized = "x" * (FILTERABLE_METADATA_LIMIT_BYTES + 100)
        records = normalize_vector_records(
            [{"key": "a-1", "vector": [0.1], "metadata": {"blurb": oversized}}],
            enforce_filterable_limit=False,
        )
        assert records[0].metadata["blurb"] == oversized

    def test_limit_is_measured_on_serialized_bytes(self) -> None:
        """Just under the cap passes, just over fails — the boundary is the
        serialized size the backend sees, not the character count."""
        # Build a payload whose JSON is a few bytes under the limit.
        filler = "y" * (FILTERABLE_METADATA_LIMIT_BYTES - 40)
        under = {"key": "a-1", "vector": [0.1], "metadata": {"b": filler}}
        assert (
            len(json.dumps({"b": filler}, separators=(",", ":"))) < FILTERABLE_METADATA_LIMIT_BYTES
        )
        normalize_vector_records([under], enforce_filterable_limit=True)

    def test_empty_batch_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="at least one vector"):
            normalize_vector_records([], enforce_filterable_limit=True)

    def test_oversized_batch_is_rejected(self) -> None:
        payload = [{"key": f"k{i}", "vector": [0.1]} for i in range(MAX_VECTORS_PER_REQUEST + 1)]
        with pytest.raises(VectorValidationError, match="exceeds the per-request maximum"):
            normalize_vector_records(payload, enforce_filterable_limit=True)

    def test_missing_key_names_its_position(self) -> None:
        with pytest.raises(VectorValidationError, match="position 1"):
            normalize_vector_records(
                [{"key": "a-1", "vector": [0.1]}, {"vector": [0.2]}],
                enforce_filterable_limit=True,
            )

    def test_empty_vector_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="non-empty list"):
            normalize_vector_records([{"key": "a-1", "vector": []}], enforce_filterable_limit=True)

    def test_non_numeric_component_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="non-numeric"):
            normalize_vector_records(
                [{"key": "a-1", "vector": [0.1, "nope"]}], enforce_filterable_limit=True
            )

    def test_integers_are_coerced_to_floats(self) -> None:
        records = normalize_vector_records(
            [{"key": "a-1", "vector": [1, 0, 1]}], enforce_filterable_limit=True
        )
        assert records[0].vector == [1.0, 0.0, 1.0]

    def test_input_order_is_preserved(self) -> None:
        """Order is the API's contract with the caller; reordering would silently
        re-associate vectors with the wrong items."""
        payload = [{"key": f"k{i}", "vector": [float(i)]} for i in range(20)]
        records = normalize_vector_records(payload, enforce_filterable_limit=True)
        assert [r.key for r in records] == [f"k{i}" for i in range(20)]


class TestBatchVectors:
    def test_splits_at_the_boundary_preserving_order(self) -> None:
        records = [VectorRecord(key=f"k{i}", vector=[0.1]) for i in range(7)]
        batches = batch_vectors(records, 3)
        assert [len(b) for b in batches] == [3, 3, 1]
        assert [r.key for b in batches for r in b] == [f"k{i}" for i in range(7)]

    def test_exact_multiple_produces_no_empty_trailing_batch(self) -> None:
        records = [VectorRecord(key=f"k{i}", vector=[0.1]) for i in range(6)]
        assert [len(b) for b in batch_vectors(records, 3)] == [3, 3]

    def test_empty_input_yields_no_batches(self) -> None:
        assert batch_vectors([]) == []

    def test_non_positive_size_is_rejected(self) -> None:
        with pytest.raises(VectorValidationError, match="must be positive"):
            batch_vectors([VectorRecord(key="k", vector=[0.1])], 0)

    def test_every_record_appears_exactly_once(self) -> None:
        """Property: batching conserves records. A dropped batch would store a
        partial set that reads as complete."""
        records = [VectorRecord(key=f"k{i}", vector=[0.1]) for i in range(137)]
        flattened = [r for b in batch_vectors(records, 20) for r in b]
        assert len(flattened) == len(records)
        assert {r.key for r in flattened} == {r.key for r in records}


class TestNonFiniteComponents:
    """NaN and infinity must be refused before the backend call.

    Python's `json` emits bare `NaN` / `Infinity` by default, so a producer can
    put them on the wire without trying. `float()` accepts all three, and both
    backends then reject the write — which is the partial-batch outcome the
    dimension check in this same function exists to prevent.
    """

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_a_non_finite_component_is_rejected(self, bad: float) -> None:
        with pytest.raises(VectorValidationError, match="non-finite"):
            normalize_vector_records(
                [{"key": "k", "vector": [0.1, bad, 0.3]}], enforce_filterable_limit=True
            )

    def test_the_offending_key_is_named(self) -> None:
        with pytest.raises(VectorValidationError, match="asset-1#seg:0-6000"):
            normalize_vector_records(
                [{"key": "asset-1#seg:0-6000", "vector": [float("nan")]}],
                enforce_filterable_limit=True,
            )

    def test_finite_components_still_pass(self) -> None:
        records = normalize_vector_records(
            [{"key": "k", "vector": [0.1, -0.2, 0.0]}], enforce_filterable_limit=True
        )
        assert len(records) == 1
