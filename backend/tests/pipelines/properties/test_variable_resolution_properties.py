"""Property-based tests for variable resolution.

Same inputs always produce same value or same error; runtime override always
takes precedence over pipeline-env, workspace-env, and default values.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import VariableDefinition, VariableType
from domain.variable_resolver import (
    ResolutionContext,
    VariableResolutionError,
    VariableResolver,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Variable names: simple identifiers
var_name_strategy = st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True)

# Variable values: strings only (matching VariableType.STRING definitions)
# This ensures type coercion doesn't change values during priority testing
scalar_value_strategy = st.text(
    min_size=1, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N", "P"))
)

variable_type_strategy = st.sampled_from(list(VariableType))

# Environment slugs
env_slug_strategy = st.sampled_from(["dev", "staging", "prod", "test", "qa"])


def _make_context(
    var_name: str,
    runtime_overrides: dict | None = None,
    pipeline_env_overrides: dict | None = None,
    workspace_env_overrides: dict | None = None,
    variable_definitions: list[VariableDefinition] | None = None,
) -> ResolutionContext:
    """Build a ResolutionContext for vars namespace testing."""
    return ResolutionContext(
        current_node_id="n_test",
        runtime_overrides=runtime_overrides or {},
        pipeline_env_overrides=pipeline_env_overrides or {},
        workspace_env_overrides=workspace_env_overrides or {},
        variable_definitions=variable_definitions or [],
        env_metadata={"slug": "dev"},
    )


# ---------------------------------------------------------------------------
# Strategy: full 4-layer context with a variable present in all layers
# ---------------------------------------------------------------------------


@st.composite
def four_layer_context_strategy(draw: st.DrawFn):
    """Generate a variable name with values at all 4 layers."""
    name = draw(var_name_strategy)
    runtime_val = draw(scalar_value_strategy)
    pipeline_val = draw(scalar_value_strategy)
    workspace_val = draw(scalar_value_strategy)
    default_val = draw(
        st.text(min_size=1, max_size=20, alphabet=st.characters(whitelist_categories=("L", "N")))
    )

    var_def = VariableDefinition(name=name, type=VariableType.STRING, default=default_val)

    ctx = _make_context(
        var_name=name,
        runtime_overrides={name: runtime_val},
        pipeline_env_overrides={name: pipeline_val},
        workspace_env_overrides={name: workspace_val},
        variable_definitions=[var_def],
    )
    return name, runtime_val, pipeline_val, workspace_val, default_val, ctx


# ---------------------------------------------------------------------------
# Strategy: context with variable in a random subset of layers
# ---------------------------------------------------------------------------


@st.composite
def partial_layer_context_strategy(draw: st.DrawFn):
    """Generate a variable present in a random subset of layers (at least one)."""
    name = draw(var_name_strategy)

    has_runtime = draw(st.booleans())
    has_pipeline = draw(st.booleans())
    has_workspace = draw(st.booleans())
    has_default = draw(st.booleans())

    # Ensure at least one layer has the variable
    if not any([has_runtime, has_pipeline, has_workspace, has_default]):
        has_default = True

    runtime_overrides = {}
    pipeline_env_overrides = {}
    workspace_env_overrides = {}
    default_val = None

    if has_runtime:
        runtime_overrides[name] = draw(scalar_value_strategy)
    if has_pipeline:
        pipeline_env_overrides[name] = draw(scalar_value_strategy)
    if has_workspace:
        workspace_env_overrides[name] = draw(scalar_value_strategy)
    if has_default:
        default_val = draw(
            st.text(
                min_size=1, max_size=20, alphabet=st.characters(whitelist_categories=("L", "N"))
            )
        )

    var_def = VariableDefinition(name=name, type=VariableType.STRING, default=default_val)

    ctx = _make_context(
        var_name=name,
        runtime_overrides=runtime_overrides,
        pipeline_env_overrides=pipeline_env_overrides,
        workspace_env_overrides=workspace_env_overrides,
        variable_definitions=[var_def],
    )

    # Determine expected winner based on priority
    if has_runtime:
        expected = runtime_overrides[name]
    elif has_pipeline:
        expected = pipeline_env_overrides[name]
    elif has_workspace:
        expected = workspace_env_overrides[name]
    else:
        expected = default_val

    return name, expected, ctx


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestVariableResolutionDeterminism:
    """Variable Resolution Determinism and 4-Layer Priority."""

    @settings(max_examples=200, deadline=None)
    @given(data=four_layer_context_strategy())
    def test_determinism_same_inputs_same_output(self, data):
        """

        For any variable reference and identical ResolutionContext,
        resolve_variable() always returns the same value across
        multiple invocations.
        """
        name, runtime_val, pipeline_val, workspace_val, default_val, ctx = data
        resolver = VariableResolver()
        reference = f"vars.{name}"

        # Resolve twice with the same context
        result1 = resolver.resolve_variable(reference, ctx)
        result2 = resolver.resolve_variable(reference, ctx)

        assert result1 == result2, (
            f"Non-deterministic resolution: "
            f"first={result1!r}, second={result2!r} for ref='{reference}'"
        )

    @settings(max_examples=200, deadline=None)
    @given(data=four_layer_context_strategy())
    def test_runtime_override_always_wins(self, data):
        """

        When a runtime override exists for a variable, the resolved value
        equals the runtime override regardless of pipeline-env, workspace-env,
        or default values.
        """
        name, runtime_val, pipeline_val, workspace_val, default_val, ctx = data
        resolver = VariableResolver()
        reference = f"vars.{name}"

        result = resolver.resolve_variable(reference, ctx)

        assert result == runtime_val, (
            f"Runtime override not respected: "
            f"expected={runtime_val!r}, got={result!r}. "
            f"pipeline_env={pipeline_val!r}, workspace_env={workspace_val!r}, "
            f"default={default_val!r}"
        )

    @settings(max_examples=200, deadline=None)
    @given(data=partial_layer_context_strategy())
    def test_four_layer_priority_order(self, data):
        """

        The 4-layer hierarchy is respected: runtime > pipeline-env >
        workspace-env > default. The resolved value always matches the
        highest-priority layer that has the variable.
        """
        name, expected, ctx = data
        resolver = VariableResolver()
        reference = f"vars.{name}"

        result = resolver.resolve_variable(reference, ctx)

        assert result == expected, (
            f"Priority order violated: expected={expected!r}, got={result!r}. "
            f"runtime={ctx.runtime_overrides}, "
            f"pipeline_env={ctx.pipeline_env_overrides}, "
            f"workspace_env={ctx.workspace_env_overrides}"
        )

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy)
    def test_determinism_undefined_variable_same_error(self, name):
        """

        For any undefined variable, resolve_variable() always raises
        the same error code (VAR_001) across multiple invocations.
        """
        resolver = VariableResolver()
        ctx = _make_context(var_name=name)
        reference = f"vars.{name}"

        # Both calls should raise VAR_001
        errors = []
        for _ in range(2):
            try:
                resolver.resolve_variable(reference, ctx)
                errors.append(None)
            except VariableResolutionError as e:
                errors.append(e.code)

        assert errors[0] == errors[1] == "VAR_001", (
            f"Non-deterministic error for undefined var '{name}': "
            f"first={errors[0]}, second={errors[1]}"
        )

    @settings(max_examples=200, deadline=None)
    @given(
        name=var_name_strategy,
        runtime_val=scalar_value_strategy,
        pipeline_val=scalar_value_strategy,
        workspace_val=scalar_value_strategy,
    )
    def test_runtime_override_precedence_regardless_of_other_layers(
        self, name, runtime_val, pipeline_val, workspace_val
    ):
        """

        For any variable name, if a runtime override exists, the resolved
        value equals the runtime override regardless of what values exist
        in other layers.
        """
        resolver = VariableResolver()
        ctx = _make_context(
            var_name=name,
            runtime_overrides={name: runtime_val},
            pipeline_env_overrides={name: pipeline_val},
            workspace_env_overrides={name: workspace_val},
            variable_definitions=[
                VariableDefinition(name=name, type=VariableType.STRING, default="fallback")
            ],
        )
        reference = f"vars.{name}"

        result = resolver.resolve_variable(reference, ctx)

        assert result == runtime_val, (
            f"Runtime override not respected: expected={runtime_val!r}, got={result!r}"
        )
