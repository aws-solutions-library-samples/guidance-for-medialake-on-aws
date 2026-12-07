"""Property tests for :mod:`infra.resource_naming`.

Covers:
    * Uniqueness across pipelines
    * Length compliance with AWS limits
    * Purity / determinism
"""

from __future__ import annotations

import string

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from infra.resource_naming import (
    AWS_MAX_LENGTHS,
    ResourceType,
    generate_resource_name,
)

# IDs may contain arbitrary characters — the production function is
# responsible for hashing them if they contain unsafe characters or would
# overflow the AWS length budget. We therefore draw from a generous alphabet
# (ASCII letters/digits plus hyphen/underscore) with a wide length range so
# the property tests exercise both the raw-copy path and the hash path.
_ID_ALPHABET = string.ascii_letters + string.digits + "-_"
_id_strategy = st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=128)

_prefix_strategy = st.sampled_from(["mlake", "ml", "medialake"])
_env_strategy = st.sampled_from(["dev", "staging", "prod"])
_resource_type_strategy = st.sampled_from(list(ResourceType))


class TestLengthCompliance:
    """generated names fit within AWS resource-type limits."""

    @settings(max_examples=200, deadline=None)
    @given(
        resource_type=_resource_type_strategy,
        pipeline_id=_id_strategy,
        instance_id=_id_strategy,
        prefix=_prefix_strategy,
        env=_env_strategy,
    )
    def test_name_fits_aws_limit(
        self,
        resource_type: ResourceType,
        pipeline_id: str,
        instance_id: str,
        prefix: str,
        env: str,
    ) -> None:
        """"""
        name = generate_resource_name(resource_type, pipeline_id, instance_id, prefix, env)
        assert len(name) <= AWS_MAX_LENGTHS[resource_type]

    @settings(max_examples=200, deadline=None)
    @given(
        resource_type=_resource_type_strategy,
        pipeline_id=_id_strategy,
        instance_id=_id_strategy,
        prefix=_prefix_strategy,
        env=_env_strategy,
    )
    def test_name_has_required_structure(
        self,
        resource_type: ResourceType,
        pipeline_id: str,
        instance_id: str,
        prefix: str,
        env: str,
    ) -> None:
        """Name always starts with ``{prefix}-{env}-{type_abbrev}-``."""
        name = generate_resource_name(resource_type, pipeline_id, instance_id, prefix, env)
        assert name.startswith(f"{prefix}-{env}-{resource_type.value}-")


class TestUniqueness:
    """distinct ``(pipeline_id, instance_id)`` pairs never collide."""

    @settings(max_examples=200, deadline=None)
    @given(
        resource_type=_resource_type_strategy,
        a_pipeline=_id_strategy,
        a_instance=_id_strategy,
        b_pipeline=_id_strategy,
        b_instance=_id_strategy,
        prefix=_prefix_strategy,
        env=_env_strategy,
    )
    def test_distinct_inputs_produce_distinct_names(
        self,
        resource_type: ResourceType,
        a_pipeline: str,
        a_instance: str,
        b_pipeline: str,
        b_instance: str,
        prefix: str,
        env: str,
    ) -> None:
        """

        For any two distinct ``(pipeline_id, instance_id)`` pairs the
        generated resource name differs for every resource type.
        """
        assume((a_pipeline, a_instance) != (b_pipeline, b_instance))
        a_name = generate_resource_name(resource_type, a_pipeline, a_instance, prefix, env)
        b_name = generate_resource_name(resource_type, b_pipeline, b_instance, prefix, env)
        assert a_name != b_name


class TestPurity:
    """the function is a pure function of its inputs."""

    @settings(max_examples=200, deadline=None)
    @given(
        resource_type=_resource_type_strategy,
        pipeline_id=_id_strategy,
        instance_id=_id_strategy,
        prefix=_prefix_strategy,
        env=_env_strategy,
    )
    def test_same_inputs_same_output(
        self,
        resource_type: ResourceType,
        pipeline_id: str,
        instance_id: str,
        prefix: str,
        env: str,
    ) -> None:
        """

        Calling ``generate_resource_name`` twice with the same inputs
        always yields identical outputs and therefore has no observable
        side effect — the standard finitary approximation of purity.
        """
        first = generate_resource_name(resource_type, pipeline_id, instance_id, prefix, env)
        second = generate_resource_name(resource_type, pipeline_id, instance_id, prefix, env)
        assert first == second


class TestExplicitExamples:
    """Concrete examples for regression coverage and readability."""

    def test_short_ids_use_raw_values(self) -> None:
        """Short, safe IDs are embedded verbatim (no hashing)."""
        name = generate_resource_name(ResourceType.LAMBDA, "pipe1", "nodeA", "mlake", "dev")
        assert name == "mlake-dev-fn-pipe1-nodeA"

    def test_pipeline_type_abbreviation_for_each_resource(self) -> None:
        """Every resource type emits its canonical abbreviation."""
        mapping = {
            ResourceType.LAMBDA: "fn",
            ResourceType.ROLE: "role",
            ResourceType.POLICY: "pol",
            ResourceType.STATE_MACHINE: "sfn",
            ResourceType.EVENT_RULE: "rule",
            ResourceType.QUEUE: "q",
            ResourceType.SCHEDULER: "sched",
        }
        for resource_type, abbrev in mapping.items():
            name = generate_resource_name(resource_type, "pipe1", "nodeA", "mlake", "dev")
            assert f"-{abbrev}-" in name

    def test_oversized_ids_are_hashed(self) -> None:
        """IDs that would overflow the AWS limit are hashed deterministically."""
        long_pipeline = "p" * 200
        long_instance = "i" * 200
        name = generate_resource_name(
            ResourceType.LAMBDA, long_pipeline, long_instance, "mlake", "dev"
        )
        assert len(name) <= AWS_MAX_LENGTHS[ResourceType.LAMBDA]
        # The raw IDs must not appear verbatim — they were hashed.
        assert long_pipeline not in name
        assert long_instance not in name

    def test_unsafe_characters_are_hashed(self) -> None:
        """IDs containing non-safe characters are hashed even if short."""
        name = generate_resource_name(
            ResourceType.LAMBDA,
            "pipe.with.dots",
            "node/with/slashes",
            "mlake",
            "dev",
        )
        assert len(name) <= AWS_MAX_LENGTHS[ResourceType.LAMBDA]
        assert "." not in name
        assert "/" not in name

    @pytest.mark.parametrize(
        ("pipeline_id", "instance_id"),
        [("", "x"), ("x", "")],
    )
    def test_empty_ids_raise(self, pipeline_id: str, instance_id: str) -> None:
        """Empty ids are rejected so callers receive a clear error."""
        with pytest.raises(ValueError):
            generate_resource_name(ResourceType.LAMBDA, pipeline_id, instance_id, "mlake", "dev")
