"""Unit tests for :mod:`infra.tags`.

Covers:
    * Ephemeral resources carry ``mlake:test=true`` and ``mlake:ttl``
    * Tenant / pipeline / instance tags are consistently applied
    * Every tag key is namespaced under ``mlake:``
"""

from __future__ import annotations

import pytest
from infra.tags import MLAKE_TAG_PREFIX, build_pipeline_tags


class TestMandatoryTags:
    """Tenant and pipeline tags are always present."""

    def test_minimum_required_keys(self) -> None:
        tags = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        assert tags == {
            "mlake:tenant": "t-1",
            "mlake:pipeline": "p-1",
        }

    def test_all_keys_use_mlake_prefix(self) -> None:
        tags = build_pipeline_tags(
            tenant_id="t-1",
            pipeline_id="p-1",
            instance_id="n-1",
            is_test=True,
            ttl_epoch=1_700_000_000,
        )
        for key in tags:
            assert key.startswith(MLAKE_TAG_PREFIX)


class TestOptionalTags:
    """Optional tags appear only when their argument is supplied."""

    def test_instance_tag_included_when_provided(self) -> None:
        tags = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1", instance_id="n-1")
        assert tags["mlake:instance"] == "n-1"

    def test_instance_tag_absent_when_none(self) -> None:
        tags = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        assert "mlake:instance" not in tags

    def test_test_tag_only_when_is_test_true(self) -> None:
        falsy = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1", is_test=False)
        truthy = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1", is_test=True)
        assert "mlake:test" not in falsy
        assert truthy["mlake:test"] == "true"

    def test_ttl_tag_stringifies_epoch(self) -> None:
        tags = build_pipeline_tags(
            tenant_id="t-1",
            pipeline_id="p-1",
            ttl_epoch=1_700_000_000,
        )
        assert tags["mlake:ttl"] == "1700000000"

    def test_ttl_tag_absent_when_none(self) -> None:
        tags = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        assert "mlake:ttl" not in tags


class TestPurity:
    """The function is a pure function of its inputs."""

    def test_returns_fresh_dict_each_call(self) -> None:
        a = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        b = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        assert a == b
        assert a is not b  # distinct instances — safe to mutate

    def test_caller_mutation_does_not_leak(self) -> None:
        """Mutating the returned dict doesn't affect subsequent calls."""
        first = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        first["mlake:tenant"] = "MUTATED"
        second = build_pipeline_tags(tenant_id="t-1", pipeline_id="p-1")
        assert second["mlake:tenant"] == "t-1"


class TestFullCombination:
    """Example of a fully-populated ephemeral-test tag set (**, R14.3**)."""

    @pytest.mark.parametrize("ttl", [0, 1, 1_700_000_000, 9_999_999_999])
    def test_full_tag_set(self, ttl: int) -> None:
        tags = build_pipeline_tags(
            tenant_id="t-1",
            pipeline_id="p-1",
            instance_id="n-1",
            is_test=True,
            ttl_epoch=ttl,
        )
        assert tags == {
            "mlake:tenant": "t-1",
            "mlake:pipeline": "p-1",
            "mlake:instance": "n-1",
            "mlake:test": "true",
            "mlake:ttl": str(ttl),
        }
