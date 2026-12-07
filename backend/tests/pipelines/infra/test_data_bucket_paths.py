"""Property tests for pipeline data bucket S3 key construction.

Execution-scoped prefix: every key produced by the data-bucket path
helpers starts with ``executions/{tenant_id}/{pipeline_id}/{execution_id}/``.

The tests also assert determinism (same inputs ⇒ same output) and
injectivity at the prefix level (distinct execution triples produce
distinct prefixes).
"""

from __future__ import annotations

import string

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from infra.data_bucket_paths import (
    execution_prefix,
    node_input_key,
    node_output_key,
    trigger_payload_key,
)

# IDs are restricted to URL-safe characters that can never contain a slash,
# so the "prefix-starts-with" invariant is straightforward to express.
_ID_ALPHABET = string.ascii_letters + string.digits + "-"
_id_strategy = st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=32)


def _expected_prefix(tenant_id: str, pipeline_id: str, execution_id: str) -> str:
    return f"executions/{tenant_id}/{pipeline_id}/{execution_id}/"


class TestExecutionPrefix:
    """execution_prefix() builds the canonical execution-scoped prefix."""

    @settings(max_examples=200, deadline=None)
    @given(tenant=_id_strategy, pipeline=_id_strategy, execution=_id_strategy)
    def test_prefix_matches_expected_shape(
        self, tenant: str, pipeline: str, execution: str
    ) -> None:
        """The prefix has the expected shape."""
        assert execution_prefix(tenant, pipeline, execution) == _expected_prefix(
            tenant, pipeline, execution
        )

    @settings(max_examples=200, deadline=None)
    @given(tenant=_id_strategy, pipeline=_id_strategy, execution=_id_strategy)
    def test_prefix_starts_with_executions_root(
        self, tenant: str, pipeline: str, execution: str
    ) -> None:
        """The prefix starts at the executions root."""
        assert execution_prefix(tenant, pipeline, execution).startswith("executions/")

    @settings(max_examples=100, deadline=None)
    @given(tenant=_id_strategy, pipeline=_id_strategy, execution=_id_strategy)
    def test_prefix_is_deterministic(self, tenant: str, pipeline: str, execution: str) -> None:
        """Same inputs always produce the same prefix."""
        assert execution_prefix(tenant, pipeline, execution) == execution_prefix(
            tenant, pipeline, execution
        )


class TestExecutionScopedKeys:
    """Every data-bucket key starts with the execution-scoped prefix."""

    @settings(max_examples=200, deadline=None)
    @given(
        tenant=_id_strategy,
        pipeline=_id_strategy,
        execution=_id_strategy,
        instance=_id_strategy,
    )
    def test_node_input_key_has_execution_prefix(
        self, tenant: str, pipeline: str, execution: str, instance: str
    ) -> None:
        expected_prefix = _expected_prefix(tenant, pipeline, execution)
        key = node_input_key(tenant, pipeline, execution, instance)
        assert key.startswith(expected_prefix)
        assert key == f"{expected_prefix}nodes/{instance}/input.json"

    @settings(max_examples=200, deadline=None)
    @given(
        tenant=_id_strategy,
        pipeline=_id_strategy,
        execution=_id_strategy,
        instance=_id_strategy,
    )
    def test_node_output_key_has_execution_prefix(
        self, tenant: str, pipeline: str, execution: str, instance: str
    ) -> None:
        expected_prefix = _expected_prefix(tenant, pipeline, execution)
        key = node_output_key(tenant, pipeline, execution, instance)
        assert key.startswith(expected_prefix)
        assert key == f"{expected_prefix}nodes/{instance}/output.json"

    @settings(max_examples=200, deadline=None)
    @given(tenant=_id_strategy, pipeline=_id_strategy, execution=_id_strategy)
    def test_trigger_payload_key_has_execution_prefix(
        self, tenant: str, pipeline: str, execution: str
    ) -> None:
        expected_prefix = _expected_prefix(tenant, pipeline, execution)
        key = trigger_payload_key(tenant, pipeline, execution)
        assert key.startswith(expected_prefix)
        assert key == f"{expected_prefix}trigger/payload.json"


class TestKeyDeterminism:
    """Same inputs to any helper always produce identical keys."""

    @settings(max_examples=100, deadline=None)
    @given(
        tenant=_id_strategy,
        pipeline=_id_strategy,
        execution=_id_strategy,
        instance=_id_strategy,
    )
    def test_node_input_key_is_deterministic(
        self, tenant: str, pipeline: str, execution: str, instance: str
    ) -> None:
        assert node_input_key(tenant, pipeline, execution, instance) == node_input_key(
            tenant, pipeline, execution, instance
        )

    @settings(max_examples=100, deadline=None)
    @given(
        tenant=_id_strategy,
        pipeline=_id_strategy,
        execution=_id_strategy,
        instance=_id_strategy,
    )
    def test_node_output_key_is_deterministic(
        self, tenant: str, pipeline: str, execution: str, instance: str
    ) -> None:
        assert node_output_key(tenant, pipeline, execution, instance) == node_output_key(
            tenant, pipeline, execution, instance
        )


class TestPrefixInjectivity:
    """Distinct execution triples produce distinct execution prefixes."""

    @settings(max_examples=100, deadline=None)
    @given(
        a_tenant=_id_strategy,
        a_pipeline=_id_strategy,
        a_execution=_id_strategy,
        b_tenant=_id_strategy,
        b_pipeline=_id_strategy,
        b_execution=_id_strategy,
    )
    def test_different_triples_different_prefix(
        self,
        a_tenant: str,
        a_pipeline: str,
        a_execution: str,
        b_tenant: str,
        b_pipeline: str,
        b_execution: str,
    ) -> None:
        if (a_tenant, a_pipeline, a_execution) == (b_tenant, b_pipeline, b_execution):
            # Degenerate case — handled by the determinism tests above.
            return
        assert execution_prefix(a_tenant, a_pipeline, a_execution) != execution_prefix(
            b_tenant, b_pipeline, b_execution
        )


class TestSpecificExamples:
    """Concrete examples for regression coverage."""

    @pytest.mark.parametrize(
        ("tenant", "pipeline", "execution", "expected"),
        [
            ("t-1", "p-1", "e-1", "executions/t-1/p-1/e-1/"),
            ("TENANT", "PIPELINE", "EXEC", "executions/TENANT/PIPELINE/EXEC/"),
        ],
    )
    def test_execution_prefix_examples(
        self, tenant: str, pipeline: str, execution: str, expected: str
    ) -> None:
        assert execution_prefix(tenant, pipeline, execution) == expected

    def test_node_input_key_example(self) -> None:
        assert (
            node_input_key("t-1", "p-1", "e-1", "n-a")
            == "executions/t-1/p-1/e-1/nodes/n-a/input.json"
        )

    def test_node_output_key_example(self) -> None:
        assert (
            node_output_key("t-1", "p-1", "e-1", "n-a")
            == "executions/t-1/p-1/e-1/nodes/n-a/output.json"
        )

    def test_trigger_payload_key_example(self) -> None:
        assert (
            trigger_payload_key("t-1", "p-1", "e-1")
            == "executions/t-1/p-1/e-1/trigger/payload.json"
        )
