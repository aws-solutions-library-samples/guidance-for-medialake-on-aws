"""Node version ranges resolve at pipeline create, one version per node type (R8)."""

from __future__ import annotations

import pytest
from domain.node_ranges import (
    MixedRangeError,
    UnresolvableNodeRangeError,
    default_range_for,
    is_patch_within,
    resolve_node_ranges,
    satisfies,
)


class TestSatisfies:
    @pytest.mark.parametrize(
        ("rng", "version", "expected"),
        [
            ("~1.2.0", "1.2.0", True),
            ("~1.2.0", "1.2.9", True),
            ("~1.2.0", "1.3.0", False),
            ("^1.2.0", "1.9.9", True),
            ("^1.2.0", "2.0.0", False),
            ("^0.2.0", "0.2.5", True),
            ("^0.2.0", "0.3.0", False),
            ("1.2.3", "1.2.3", True),
            ("1.2.3", "1.2.4", False),
            (">=1.2.0 <1.4.0", "1.3.7", True),
            (">=1.2.0 <1.4.0", "1.4.0", False),
            ("1.x", "1.99.0", True),
            ("1.2.x", "1.2.7", True),
        ],
    )
    def test_grammar(self, rng: str, version: str, expected: bool) -> None:
        assert satisfies(rng, version) is expected

    def test_default_range_is_patch_only(self) -> None:
        assert default_range_for("1.2.3") == "~1.2.3"
        assert satisfies(default_range_for("1.2.3"), "1.2.9")
        assert not satisfies(default_range_for("1.2.3"), "1.3.0")


class TestResolution:
    def test_highest_in_range_wins(self) -> None:
        resolved = resolve_node_ranges(
            {"s3-copy": ["~1.2.0"]},
            {"s3-copy": ["1.1.0", "1.2.0", "1.2.3", "1.2.10", "1.3.0"]},
        )
        assert resolved == {"s3-copy": "1.2.10"}  # numeric, not lexicographic

    def test_all_instances_of_a_type_resolve_together(self) -> None:
        resolved = resolve_node_ranges(
            {"s3-copy": ["~1.2.0", "~1.2.0", "~1.2.0"]}, {"s3-copy": ["1.2.4"]}
        )
        assert resolved == {"s3-copy": "1.2.4"}

    def test_mixed_ranges_for_one_type_are_refused(self) -> None:
        with pytest.raises(MixedRangeError) as excinfo:
            resolve_node_ranges({"s3-copy": ["~1.1.0", "~1.2.0"]}, {"s3-copy": ["1.2.0"]})
        assert excinfo.value.node_type == "s3-copy"
        assert excinfo.value.ranges == ["~1.1.0", "~1.2.0"]

    def test_unsatisfiable_range_names_type_range_and_available(self) -> None:
        with pytest.raises(UnresolvableNodeRangeError) as excinfo:
            resolve_node_ranges({"s3-copy": ["~1.5.0"]}, {"s3-copy": ["1.2.0", "1.4.9"]})
        msg = str(excinfo.value)
        assert "s3-copy" in msg and "~1.5.0" in msg and "1.4.9" in msg

    def test_unknown_node_type_is_unresolvable_with_empty_available(self) -> None:
        with pytest.raises(UnresolvableNodeRangeError, match="available: none"):
            resolve_node_ranges({"ghost": ["~1.0.0"]}, {})


class TestPatchAdoptionPredicate:
    def test_only_a_newer_patch_in_range_qualifies(self) -> None:
        assert is_patch_within("~1.2.0", "1.2.3", "1.2.4")
        assert not is_patch_within("~1.2.0", "1.2.3", "1.2.3")  # same
        assert not is_patch_within("~1.2.0", "1.2.3", "1.2.2")  # older
        assert not is_patch_within("~1.2.0", "1.2.3", "1.3.0")  # minor, and out of range
        assert not is_patch_within("^1.2.0", "1.2.3", "1.3.0")  # minor: in range but not a patch


def test_validate_range_accepts_the_grammar_and_refuses_the_rest():
    from domain.node_ranges import validate_range

    for ok in ("1.2.3", "~1.2.3", "^1.2.3", ">=1.2.3 <1.4", "1.x", "1.2.*"):
        validate_range(ok)
    for bad in ("latest", "", "1.2.3.4", "~a.b.c", ">>1.0.0"):
        with pytest.raises(ValueError):
            validate_range(bad)


def test_catalog_rows_the_grammar_cannot_read_are_not_candidates():
    from domain.node_ranges import UnresolvableNodeRangeError, resolve_node_ranges

    resolved = resolve_node_ranges({"x": ["~1.2.0"]}, {"x": ["latest", "1.2.3", "v1.2.9", ""]})
    assert resolved == {"x": "1.2.3"}
    with pytest.raises(UnresolvableNodeRangeError):
        resolve_node_ranges({"x": ["~1.2.0"]}, {"x": ["latest", ""]})
