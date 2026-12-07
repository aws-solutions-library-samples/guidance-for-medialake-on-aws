"""Property-based tests for variable type safety.

Incompatible types raise VAR_002; constraint violations rejected.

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

from domain.models import (
    VariableDefinition,
    VariableType,
    VariableValidations,
)
from domain.variable_resolver import (
    ResolutionContext,
    VariableResolutionError,
    VariableResolver,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

var_name_strategy = st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True)

# Finite floats and ints for number values
finite_number_strategy = st.one_of(
    st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
)

# Strings that are NOT valid numbers (for incompatible string→number coercion)
non_numeric_string_strategy = st.from_regex(r"[a-z]{2,10}", fullmatch=True)

# Strings that are NOT valid booleans (for incompatible string→boolean coercion)
non_boolean_string_strategy = st.text(
    min_size=1, max_size=20, alphabet=st.characters(whitelist_categories=("L", "N"))
).filter(lambda s: s.lower() not in ("true", "false"))


def _make_context(
    var_name: str,
    value: object,
    var_def: VariableDefinition,
) -> ResolutionContext:
    """Build a ResolutionContext with a single variable at runtime override layer."""
    return ResolutionContext(
        current_node_id="n_test",
        runtime_overrides={var_name: value},
        variable_definitions=[var_def],
        env_metadata={"slug": "dev"},
    )


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestVariableTypeSafety:
    """Variable Type Safety."""

    # ------------------------------------------------------------------
    # 1. Safe coercions always succeed
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy, value=finite_number_strategy)
    def test_number_to_string_always_succeeds(self, name, value):
        """

        number→string coercion is always safe and produces a string.
        """
        var_def = VariableDefinition(name=name, type=VariableType.STRING)
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        result = resolver.resolve_variable(f"vars.{name}", ctx)

        assert isinstance(result, str), (
            f"number→string coercion should produce str, got {type(result).__name__}"
        )

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy, value=st.booleans())
    def test_boolean_to_string_always_succeeds(self, name, value):
        """

        boolean→string coercion always produces "true" or "false".
        """
        var_def = VariableDefinition(name=name, type=VariableType.STRING)
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        result = resolver.resolve_variable(f"vars.{name}", ctx)

        assert result in (
            "true",
            "false",
        ), f"boolean→string should produce 'true'/'false', got {result!r}"

    # ------------------------------------------------------------------
    # 2. Incompatible coercions raise VAR_002
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy, value=non_numeric_string_strategy)
    def test_non_numeric_string_to_number_raises_var_002(self, name, value):
        """

        string→number coercion with non-numeric strings raises VAR_002.
        """
        var_def = VariableDefinition(name=name, type=VariableType.NUMBER)
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(
                f"Expected VAR_002 for non-numeric string '{value}' → number, "
                f"but no error was raised"
            )
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for string '{value}' → number"
            )

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy, value=non_boolean_string_strategy)
    def test_non_boolean_string_to_boolean_raises_var_002(self, name, value):
        """

        string→boolean coercion with non-boolean strings raises VAR_002.
        """
        var_def = VariableDefinition(name=name, type=VariableType.BOOLEAN)
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(
                f"Expected VAR_002 for non-boolean string '{value}' → boolean, "
                f"but no error was raised"
            )
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for string '{value}' → boolean"
            )

    @settings(max_examples=200, deadline=None)
    @given(name=var_name_strategy, value=st.booleans())
    def test_boolean_to_number_raises_var_002(self, name, value):
        """

        boolean→number coercion is incompatible and raises VAR_002.
        """
        var_def = VariableDefinition(name=name, type=VariableType.NUMBER)
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(
                f"Expected VAR_002 for boolean {value} → number, but no error was raised"
            )
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for boolean {value} → number"
            )

    # ------------------------------------------------------------------
    # 3. Min/max constraints
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        name=var_name_strategy,
        min_val=st.floats(min_value=0, max_value=100, allow_nan=False, allow_infinity=False),
        offset=st.floats(min_value=0.01, max_value=1000, allow_nan=False, allow_infinity=False),
    )
    def test_number_below_min_raises_var_002(self, name, min_val, offset):
        """

        Numbers below the min constraint raise VAR_002.
        """
        value = min_val - offset
        var_def = VariableDefinition(
            name=name,
            type=VariableType.NUMBER,
            validations=VariableValidations(min=min_val),
        )
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(f"Expected VAR_002 for value {value} below min {min_val}")
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for value {value} below min {min_val}"
            )

    @settings(max_examples=200, deadline=None)
    @given(
        name=var_name_strategy,
        max_val=st.floats(min_value=0, max_value=100, allow_nan=False, allow_infinity=False),
        offset=st.floats(min_value=0.01, max_value=1000, allow_nan=False, allow_infinity=False),
    )
    def test_number_above_max_raises_var_002(self, name, max_val, offset):
        """

        Numbers above the max constraint raise VAR_002.
        """
        value = max_val + offset
        var_def = VariableDefinition(
            name=name,
            type=VariableType.NUMBER,
            validations=VariableValidations(max=max_val),
        )
        ctx = _make_context(name, value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(f"Expected VAR_002 for value {value} above max {max_val}")
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for value {value} above max {max_val}"
            )

    # ------------------------------------------------------------------
    # 4. Enum constraints
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        name=var_name_strategy,
        allowed=st.lists(
            st.from_regex(r"[a-z]{2,8}", fullmatch=True),
            min_size=1,
            max_size=5,
            unique=True,
        ),
        bad_value=st.from_regex(r"zzz_[a-z]{2,6}", fullmatch=True),
    )
    def test_string_not_in_enum_raises_var_002(self, name, allowed, bad_value):
        """

        String values not in the enum list raise VAR_002.
        """
        # Ensure bad_value is not accidentally in the allowed list
        if bad_value in allowed:
            return

        var_def = VariableDefinition(
            name=name,
            type=VariableType.STRING,
            validations=VariableValidations(enum=allowed),
        )
        ctx = _make_context(name, bad_value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(f"Expected VAR_002 for value '{bad_value}' not in enum {allowed}")
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for value '{bad_value}' not in enum {allowed}"
            )

    # ------------------------------------------------------------------
    # 5. Pattern constraints
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        name=var_name_strategy,
        bad_value=st.from_regex(r"[0-9]{3,8}", fullmatch=True),
    )
    def test_string_not_matching_pattern_raises_var_002(self, name, bad_value):
        """

        Strings not matching the regex pattern raise VAR_002.
        """
        # Pattern requires only lowercase letters — digits will fail
        pattern = r"^[a-z]+$"
        var_def = VariableDefinition(
            name=name,
            type=VariableType.STRING,
            validations=VariableValidations(pattern=pattern),
        )
        ctx = _make_context(name, bad_value, var_def)
        resolver = VariableResolver()

        try:
            resolver.resolve_variable(f"vars.{name}", ctx)
            raise AssertionError(
                f"Expected VAR_002 for value '{bad_value}' not matching pattern '{pattern}'"
            )
        except VariableResolutionError as e:
            assert e.code == "VAR_002", (
                f"Expected VAR_002, got {e.code} for value '{bad_value}' "
                f"not matching pattern '{pattern}'"
            )
