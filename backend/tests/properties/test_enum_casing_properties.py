"""Property-based tests for Enum Value Casing.

Enum Value Casing — for any enum class inheriting StrEnum in the
backend source and for any member value in that enum, the value SHALL equal its
own lowercase form and SHALL match the regex ``^[a-z][a-z0-9_]*$``.

"""

from __future__ import annotations

import re
import sys
from enum import StrEnum
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# pipelines/domain/models.py uses Lambda-style flat sibling imports
# (``from domain.produced_ref import ...``), so the pipelines domain root must
# lead sys.path before the import — without it this module fails at
# COLLECTION and the whole file reports as an error.
_PIPELINES_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _PIPELINES_ROOT not in sys.path:
    sys.path.insert(0, _PIPELINES_ROOT)

from pipelines.domain.models import (  # noqa: E402
    DeploymentStatus,
    ExecutionPattern,
    ExecutionStatus,
    NodeCategory,
    VariableType,
)
from shared_utilities.enums import (  # noqa: E402
    AssetStatus,
    PipelineDeploymentStatus,
    PipelineExecutionStatus,
)

# ---------------------------------------------------------------------------
# Regex pattern for valid enum values (lowercase snake_case)
# ---------------------------------------------------------------------------

ENUM_VALUE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

# ---------------------------------------------------------------------------
# Collect all StrEnum subclasses from the two canonical source modules
# ---------------------------------------------------------------------------

ALL_ENUM_CLASSES: list[type[StrEnum]] = [
    # shared/enums.py
    AssetStatus,
    PipelineDeploymentStatus,
    PipelineExecutionStatus,
    # pipelines/domain/models.py
    DeploymentStatus,
    ExecutionStatus,
    NodeCategory,
    ExecutionPattern,
    VariableType,
]

ALL_ENUM_MEMBERS: list[tuple[str, str, str]] = [
    (cls.__name__, member.name, member.value) for cls in ALL_ENUM_CLASSES for member in cls
]


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------


def _members_strategy(enum_cls: type[StrEnum]) -> st.SearchStrategy:
    """Strategy that draws a non-empty subset of members from an enum class."""
    members = list(enum_cls)
    return st.lists(st.sampled_from(members), min_size=1, max_size=len(members), unique=True)


# ---------------------------------------------------------------------------
# Deterministic tests — full scan of all known enums
# ---------------------------------------------------------------------------


class TestEnumValueCasingDeterministic:
    """Deterministic scan of all StrEnum subclasses."""

    def test_all_enum_values_are_lowercase(self):
        """Every StrEnum member value equals its own lowercase form."""
        violations = []
        for cls_name, member_name, member_value in ALL_ENUM_MEMBERS:
            if member_value != member_value.lower():
                violations.append(
                    f"{cls_name}.{member_name} = {member_value!r} "
                    f"(expected {member_value.lower()!r})"
                )
        assert not violations, (
            f"Found {len(violations)} enum values that are not lowercase:\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_all_enum_values_match_snake_case_pattern(self):
        """Every StrEnum member value matches ``^[a-z][a-z0-9_]*$``."""
        violations = []
        for cls_name, member_name, member_value in ALL_ENUM_MEMBERS:
            if not ENUM_VALUE_PATTERN.match(member_value):
                violations.append(
                    f"{cls_name}.{member_name} = {member_value!r} "
                    f"does not match {ENUM_VALUE_PATTERN.pattern}"
                )
        assert not violations, (
            f"Found {len(violations)} enum values that don't match snake_case pattern:\n"
            + "\n".join(f"  - {v}" for v in violations)
        )


# ---------------------------------------------------------------------------
# Property-based tests — arbitrary subsets of enum members
# ---------------------------------------------------------------------------


class TestEnumValueCasingProperty:
    """Enum Value Casing."""

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(AssetStatus))
    def test_asset_status_values_are_lowercase_snake_case(self, members: list[AssetStatus]):
        """

        For arbitrary subsets of AssetStatus members, every value is lowercase
        and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"AssetStatus.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"AssetStatus.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(PipelineDeploymentStatus))
    def test_pipeline_deployment_status_values_are_lowercase_snake_case(
        self, members: list[PipelineDeploymentStatus]
    ):
        """

        For arbitrary subsets of PipelineDeploymentStatus members, every value
        is lowercase and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"PipelineDeploymentStatus.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"PipelineDeploymentStatus.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(PipelineExecutionStatus))
    def test_pipeline_execution_status_values_are_lowercase_snake_case(
        self, members: list[PipelineExecutionStatus]
    ):
        """

        For arbitrary subsets of PipelineExecutionStatus members, every value
        is lowercase and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"PipelineExecutionStatus.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"PipelineExecutionStatus.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(NodeCategory))
    def test_node_category_values_are_lowercase_snake_case(self, members: list[NodeCategory]):
        """

        For arbitrary subsets of NodeCategory members, every value is lowercase
        and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"NodeCategory.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"NodeCategory.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(ExecutionPattern))
    def test_execution_pattern_values_are_lowercase_snake_case(
        self, members: list[ExecutionPattern]
    ):
        """

        For arbitrary subsets of ExecutionPattern members, every value is
        lowercase and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"ExecutionPattern.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"ExecutionPattern.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )

    @settings(max_examples=100, deadline=None)
    @given(members=_members_strategy(VariableType))
    def test_variable_type_values_are_lowercase_snake_case(self, members: list[VariableType]):
        """

        For arbitrary subsets of VariableType members, every value is lowercase
        and matches the snake_case pattern.
        """
        for member in members:
            assert member.value == member.value.lower(), (
                f"VariableType.{member.name} value {member.value!r} is not lowercase"
            )
            assert ENUM_VALUE_PATTERN.match(member.value), (
                f"VariableType.{member.name} value {member.value!r} "
                f"does not match {ENUM_VALUE_PATTERN.pattern}"
            )
