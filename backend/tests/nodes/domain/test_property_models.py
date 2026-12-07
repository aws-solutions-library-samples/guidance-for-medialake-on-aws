"""Property-based tests for domain model validation.

Domain model enum and pattern validation — For any string input,
Pydantic validators accept iff it matches constraints (node_id pattern, semver,
category, execution_pattern, lambda_profile).

"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.models import (
    NODE_ID_PATTERN,
    SEMVER_PATTERN,
    CreateNodeRequest,
    ExecutionPattern,
    LambdaProfile,
    NodeCategory,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Valid node_id: starts with [a-z], middle [a-z0-9-]*, ends with [a-z0-9], min 2 chars
_valid_node_id = st.from_regex(r"[a-z][a-z0-9-]{0,18}[a-z0-9]", fullmatch=True)

# Invalid node_id: arbitrary text that does NOT match the pattern
_arbitrary_text = st.text(min_size=0, max_size=30)

# Valid semver: digits.digits.digits
_valid_semver = st.from_regex(r"\d{1,3}\.\d{1,3}\.\d{1,3}", fullmatch=True)

# Minimal valid kwargs for CreateNodeRequest (excluding the field under test)
_BASE_KWARGS = {
    "version": "1.0.0",
    "category": NodeCategory.MEDIA_PROCESSING,
    "title": "Test Node",
    "execution_pattern": ExecutionPattern.LAMBDA,
}


def _make_request_kwargs(**overrides: object) -> dict:
    """Return a valid CreateNodeRequest kwargs dict with overrides applied."""
    base = {**_BASE_KWARGS, "node_id": "test-node", **overrides}
    return base


# ---------------------------------------------------------------------------
# node_id pattern — valid strings accepted
# ---------------------------------------------------------------------------


class TestNodeIdValidation:
    """node_id must match ^[a-z][a-z0-9-]*[a-z0-9]$."""

    @settings(max_examples=100, deadline=None)
    @given(node_id=_valid_node_id)
    def test_valid_node_id_accepted(self, node_id: str):
        """

        For any string matching the node_id pattern, CreateNodeRequest accepts it.
        """
        req = CreateNodeRequest(**_make_request_kwargs(node_id=node_id))
        assert req.node_id == node_id

    @settings(max_examples=100, deadline=None)
    @given(text=_arbitrary_text)
    def test_invalid_node_id_rejected(self, text: str):
        """

        For any string NOT matching the node_id pattern, CreateNodeRequest rejects it.
        """
        if re.match(NODE_ID_PATTERN, text):
            return  # skip — this is actually valid

        try:
            CreateNodeRequest(**_make_request_kwargs(node_id=text))
            raise AssertionError(
                f"Expected ValidationError for node_id={text!r}, but it was accepted"
            )
        except ValidationError:
            pass  # expected


# ---------------------------------------------------------------------------
# semver pattern — valid strings accepted
# ---------------------------------------------------------------------------


class TestSemverValidation:
    """version must match ^\\d+\\.\\d+\\.\\d+$."""

    @settings(max_examples=100, deadline=None)
    @given(version=_valid_semver)
    def test_valid_semver_accepted(self, version: str):
        """

        For any string matching semver pattern, CreateNodeRequest accepts it.
        """
        req = CreateNodeRequest(**_make_request_kwargs(version=version))
        assert req.version == version

    @settings(max_examples=100, deadline=None)
    @given(text=_arbitrary_text)
    def test_invalid_semver_rejected(self, text: str):
        """

        For any string NOT matching semver pattern, CreateNodeRequest rejects it.
        """
        if re.match(SEMVER_PATTERN, text):
            return  # skip — this is actually valid

        try:
            CreateNodeRequest(**_make_request_kwargs(version=text))
            raise AssertionError(
                f"Expected ValidationError for version={text!r}, but it was accepted"
            )
        except ValidationError:
            pass  # expected


# ---------------------------------------------------------------------------
# category enum — valid values accepted
# ---------------------------------------------------------------------------


class TestCategoryValidation:
    """category must be one of the 9 NodeCategory values."""

    @settings(max_examples=50, deadline=None)
    @given(category=st.sampled_from(list(NodeCategory)))
    def test_valid_category_accepted(self, category: NodeCategory):
        """

        For any valid NodeCategory value, CreateNodeRequest accepts it.
        """
        req = CreateNodeRequest(**_make_request_kwargs(category=category))
        assert req.category == category

    @settings(max_examples=100, deadline=None)
    @given(text=_arbitrary_text)
    def test_invalid_category_rejected(self, text: str):
        """

        For any string NOT in NodeCategory, CreateNodeRequest rejects it.
        """
        valid_values = {e.value for e in NodeCategory}
        if text in valid_values:
            return  # skip — this is actually valid

        try:
            CreateNodeRequest(**_make_request_kwargs(category=text))
            raise AssertionError(
                f"Expected ValidationError for category={text!r}, but it was accepted"
            )
        except ValidationError:
            pass  # expected


# ---------------------------------------------------------------------------
# execution_pattern enum — valid values accepted
# ---------------------------------------------------------------------------


class TestExecutionPatternValidation:
    """execution_pattern must be one of the ExecutionPattern values."""

    @settings(max_examples=50, deadline=None)
    @given(pattern=st.sampled_from(list(ExecutionPattern)))
    def test_valid_execution_pattern_accepted(self, pattern: ExecutionPattern):
        """

        For any valid ExecutionPattern value, CreateNodeRequest accepts it.
        """
        req = CreateNodeRequest(**_make_request_kwargs(execution_pattern=pattern))
        assert req.execution_pattern == pattern

    @settings(max_examples=100, deadline=None)
    @given(text=_arbitrary_text)
    def test_invalid_execution_pattern_rejected(self, text: str):
        """

        For any string NOT in ExecutionPattern, CreateNodeRequest rejects it.
        """
        valid_values = {e.value for e in ExecutionPattern}
        if text in valid_values:
            return  # skip — this is actually valid

        try:
            CreateNodeRequest(**_make_request_kwargs(execution_pattern=text))
            raise AssertionError(
                f"Expected ValidationError for execution_pattern={text!r}, but it was accepted"
            )
        except ValidationError:
            pass  # expected


# ---------------------------------------------------------------------------
# lambda_profile enum — valid values accepted
# ---------------------------------------------------------------------------


class TestLambdaProfileValidation:
    """lambda_profile must be one of the LambdaProfile values (or None)."""

    @settings(max_examples=50, deadline=None)
    @given(profile=st.sampled_from(list(LambdaProfile)))
    def test_valid_lambda_profile_accepted(self, profile: LambdaProfile):
        """

        For any valid LambdaProfile value, CreateNodeRequest accepts it.
        """
        req = CreateNodeRequest(
            **_make_request_kwargs(compute={"type": "lambda", "profile": profile.value})
        )
        assert req.compute.profile == profile

    @settings(max_examples=100, deadline=None)
    @given(text=_arbitrary_text)
    def test_invalid_lambda_profile_rejected(self, text: str):
        """

        For any string NOT in LambdaProfile, CreateNodeRequest rejects it.
        """
        valid_values = {e.value for e in LambdaProfile}
        if text in valid_values:
            return  # skip — this is actually valid

        try:
            CreateNodeRequest(**_make_request_kwargs(compute={"type": "lambda", "profile": text}))
            raise AssertionError(
                f"Expected ValidationError for lambda_profile={text!r}, but it was accepted"
            )
        except ValidationError:
            pass  # expected


# ---------------------------------------------------------------------------
# config_schema is derived from parameters (R4)
# ---------------------------------------------------------------------------

_param_names = st.from_regex(r"^[a-z][a-z0-9_]{0,15}$", fullmatch=True)

_scalar_parameters = st.builds(
    lambda name, ptype, required, default: {
        "name": name,
        "type": ptype,
        "label": name,
        "required": required,
        **({"default": default} if default is not None else {}),
    },
    name=_param_names,
    ptype=st.sampled_from(["text", "textarea", "boolean", "number", "json"]),
    required=st.booleans(),
    default=st.one_of(st.none(), st.text(max_size=8)),
)


def _unique_by_name(params: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for p in params:
        if p["name"] not in seen:
            seen.add(p["name"])
            out.append(p)
    return out


class TestConfigSchemaDerivation:
    """The generated schema is always a well-formed object schema that mirrors the parameters."""

    @given(params=st.lists(_scalar_parameters, max_size=8).map(_unique_by_name))
    def test_schema_mirrors_parameters(self, params: list[dict]):
        req = CreateNodeRequest(**_make_request_kwargs(parameters=params))
        schema = req.config_schema
        assert schema["type"] == "object"
        assert set(schema["properties"]) == {p["name"] for p in params}
        assert set(schema.get("required", [])) == {p["name"] for p in params if p["required"]}
        for p in params:
            prop = schema["properties"][p["name"]]
            assert "type" in prop
            if p.get("default") is not None:
                assert prop["default"] == p["default"]

    @given(params=st.lists(_scalar_parameters, min_size=2, max_size=6))
    def test_duplicate_names_are_rejected(self, params: list[dict]):
        params = [{**p, "name": "same"} for p in params]
        with pytest.raises(ValidationError, match="duplicate parameter name"):
            CreateNodeRequest(**_make_request_kwargs(parameters=params))

    @given(schema=st.dictionaries(st.text(max_size=5), st.integers(), max_size=3))
    def test_hand_written_config_schema_is_refused(self, schema: dict):
        with pytest.raises(ValidationError):
            CreateNodeRequest(**_make_request_kwargs(config_schema=schema))


# ---------------------------------------------------------------------------
# Numeric range validation
# ---------------------------------------------------------------------------


class TestNumericRangeValidation:
    """default_timeout_seconds must be >= 1; max_retries must be 0-5."""

    # --- default_timeout_seconds ---

    @settings(max_examples=100, deadline=None)
    @given(timeout=st.integers(min_value=1, max_value=10_000))
    def test_valid_default_timeout_seconds_accepted(self, timeout: int):
        """

        For any integer >= 1, default_timeout_seconds is accepted.
        """
        req = CreateNodeRequest(
            **_make_request_kwargs(compute={"type": "lambda", "timeout_seconds": timeout})
        )
        assert req.compute.timeout_seconds == timeout

    @settings(max_examples=100, deadline=None)
    @given(timeout=st.integers(max_value=0))
    def test_invalid_default_timeout_seconds_rejected(self, timeout: int):
        """

        For any integer < 1, default_timeout_seconds is rejected.
        """
        try:
            CreateNodeRequest(
                **_make_request_kwargs(compute={"type": "lambda", "timeout_seconds": timeout})
            )
            raise AssertionError(
                f"Expected ValidationError for default_timeout_seconds={timeout}, but it was accepted"
            )
        except ValidationError:
            pass  # expected

    # --- max_retries ---

    @settings(max_examples=100, deadline=None)
    @given(retries=st.integers(min_value=0, max_value=5))
    def test_valid_max_retries_accepted(self, retries: int):
        """

        For any integer 0-5, max_retries is accepted.
        """
        req = CreateNodeRequest(**_make_request_kwargs(max_retries=retries))
        assert req.max_retries == retries

    @settings(max_examples=100, deadline=None)
    @given(retries=st.integers(max_value=-1))
    def test_invalid_max_retries_below_range_rejected(self, retries: int):
        """

        For any integer < 0, max_retries is rejected.
        """
        try:
            CreateNodeRequest(**_make_request_kwargs(max_retries=retries))
            raise AssertionError(
                f"Expected ValidationError for max_retries={retries}, but it was accepted"
            )
        except ValidationError:
            pass  # expected

    @settings(max_examples=100, deadline=None)
    @given(retries=st.integers(min_value=6, max_value=10_000))
    def test_invalid_max_retries_above_range_rejected(self, retries: int):
        """

        For any integer > 5, max_retries is rejected.
        """
        try:
            CreateNodeRequest(**_make_request_kwargs(max_retries=retries))
            raise AssertionError(
                f"Expected ValidationError for max_retries={retries}, but it was accepted"
            )
        except ValidationError:
            pass  # expected
