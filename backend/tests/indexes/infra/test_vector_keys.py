"""Unit tests for vector-plane DynamoDB key construction.

Two properties here are the reason this module exists at all rather than the keys
being built inline (which is how they came to be copy-pasted into five places):

* **Zero-padded dimensions sort lexically as they sort numerically.** A bare
  ``DIM#512`` sorts *before* ``DIM#84``, which makes any range query over the sort
  key silently wrong — wrong in the direction of returning real rows, so nothing
  errors.
* **The selector prefix is coarse-to-fine, so a gap is inexpressible.** A composite
  sort key cannot skip a component; asking for one has to raise rather than quietly
  broaden the query, because a broader vector-route query returns a route to a
  *different vector space* whose neighbours look perfectly plausible.
"""

from __future__ import annotations

import pytest
from infra.vector_keys import (
    INDEX_SEQUENCE_SK,
    index_gsi1pk,
    index_gsi1sk,
    index_pk,
    index_sk,
    route_gsi1pk,
    route_gsi1sk,
    route_pk,
    route_selector_prefix,
    route_sk,
)

_TENANT = "default"


class TestIndexKeys:
    def test_partition_and_sort(self) -> None:
        assert index_pk(_TENANT) == "TENANT#default#VECTOR_INDEXES"
        assert index_sk("vidx-a") == "VECTOR_INDEX#vidx-a"

    def test_gsi1_leads_with_status(self) -> None:
        """ "Every active index" must be a key condition, not a filter over the
        whole partition."""
        assert index_gsi1sk("active", 512, "vidx-a").startswith("STATUS#active#")

    def test_gsi1_partition_is_tenant_scoped(self) -> None:
        assert index_gsi1pk(_TENANT) == "TENANT#default#VECTOR_INDEX"
        assert index_gsi1pk("other") != index_gsi1pk(_TENANT)

    def test_the_sequence_key_is_not_an_index_key(self) -> None:
        """THE reason the counter's SK is unprefixed.

        `list_indexes` scans `begins_with(SK, "VECTOR_INDEX#")`. If the counter
        shared that prefix, every list would return a counter row that is not an
        index — and hydrating it as a `VectorIndex` would fail on a record nobody
        created.
        """
        assert not INDEX_SEQUENCE_SK.startswith("VECTOR_INDEX#")
        assert INDEX_SEQUENCE_SK == "VECTOR_INDEX_SEQUENCE"


class TestDimensionPadding:
    def test_dimensions_sort_lexically_as_they_sort_numerically(self) -> None:
        """The bug zero-padding prevents: `DIM#512` < `DIM#84` as strings."""
        keys = [index_gsi1sk("active", dim, "vidx-a") for dim in (84, 384, 512, 1024, 3072)]
        assert keys == sorted(keys)

    def test_route_dimensions_sort_too(self) -> None:
        keys = [
            route_gsi1sk("video", "visual", "segment", dim, "vroute-a")
            for dim in (84, 384, 512, 1024, 3072)
        ]
        assert keys == sorted(keys)

    def test_the_padding_is_wide_enough_for_the_backend_cap(self) -> None:
        """Both backends cap at 4096. Five digits covers to 99999, so the width
        never has to change — widening it would rewrite every sort key in the
        table."""
        assert "DIM#04096" in index_gsi1sk("active", 4096, "vidx-a")
        assert "DIM#00512" in index_gsi1sk("active", 512, "vidx-a")


class TestRouteKeys:
    def test_partition_and_sort(self) -> None:
        assert route_pk(_TENANT) == "TENANT#default#VECTOR_ROUTING"
        assert route_sk("vroute-a") == "VECTOR_ROUTE#vroute-a"

    def test_index_and_route_partitions_are_distinct(self) -> None:
        """They share a table; colliding partitions would interleave two entity
        types under one scan prefix."""
        assert index_pk(_TENANT) != route_pk(_TENANT)
        assert index_gsi1pk(_TENANT) != route_gsi1pk(_TENANT)

    def test_the_selector_is_encoded_coarse_to_fine(self) -> None:
        key = route_gsi1sk("video", "visual", "segment", 512, "vroute-a")
        assert key == "SEL#video#visual#segment#DIM#00512#vroute-a"

    def test_route_id_is_last_so_ambiguous_routes_sort_adjacently(self) -> None:
        """Which is what makes an ambiguous registry visible as two neighbouring
        rows rather than as an arbitrary winner."""
        first = route_gsi1sk("video", "visual", "segment", 512, "vroute-a")
        second = route_gsi1sk("video", "visual", "segment", 512, "vroute-b")
        assert first[: first.rindex("#")] == second[: second.rindex("#")]


class TestSelectorPrefix:
    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            (("video",), "SEL#video#"),
            (("video", "visual"), "SEL#video#visual#"),
            (("video", "visual", "segment"), "SEL#video#visual#segment#"),
            (("video", "visual", "segment", 512), "SEL#video#visual#segment#DIM#00512#"),
        ],
    )
    def test_all_four_specificities(self, args: tuple, expected: str) -> None:
        """One index, four query shapes — the whole reason for the ordering."""
        assert route_selector_prefix(*args) == expected

    def test_every_prefix_matches_the_full_key(self) -> None:
        """The property that makes `begins_with` correct: each prefix must actually
        prefix the key it is meant to find."""
        key = route_gsi1sk("video", "visual", "segment", 512, "vroute-a")
        for args in [
            ("video",),
            ("video", "visual"),
            ("video", "visual", "segment"),
            ("video", "visual", "segment", 512),
        ]:
            assert key.startswith(route_selector_prefix(*args)), args

    def test_a_prefix_does_not_match_a_different_selector(self) -> None:
        key = route_gsi1sk("image", "visual", "asset", 512, "vroute-b")
        assert not key.startswith(route_selector_prefix("video"))

    def test_the_dimension_prefix_cannot_partial_match_a_wider_dimension(self) -> None:
        """Without the trailing `#`, `DIM#00512` would prefix-match `DIM#005120`."""
        prefix = route_selector_prefix("video", "visual", "segment", 512)
        wider = route_gsi1sk("video", "visual", "segment", 5120, "vroute-a")
        assert not wider.startswith(prefix)

    def test_a_granularity_gap_raises(self) -> None:
        """A composite sort key cannot skip a component, and broadening the query
        silently would return routes from a different vector space."""
        with pytest.raises(ValueError, match="left to right"):
            route_selector_prefix("video", None, "segment")

    def test_a_dimension_gap_raises(self) -> None:
        with pytest.raises(ValueError, match="left to right"):
            route_selector_prefix("video", "visual", None, 512)

    def test_a_blank_modality_raises(self) -> None:
        """Modality is the partition-adjacent component; without it the prefix
        would match every route the tenant has."""
        with pytest.raises(ValueError, match="modality is required"):
            route_selector_prefix("  ")
