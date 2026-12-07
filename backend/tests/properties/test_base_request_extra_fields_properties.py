"""Property-based tests for BaseRequest Rejects Unknown Fields.

BaseRequest Rejects Unknown Fields — for any model inheriting
BaseRequest and for any extra field name not defined in the model schema,
constructing the model with that extra field SHALL raise a Pydantic
``ValidationError``.

"""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from shared_utilities.models import BaseRequest

# ---------------------------------------------------------------------------
# Sample models inheriting BaseRequest with known fields
# ---------------------------------------------------------------------------


class SimpleRequest(BaseRequest):
    """A simple request model with a few known fields."""

    name: str = ""
    age: int = 0


class MultiFieldRequest(BaseRequest):
    """A request model with multiple field types."""

    user_name: str = ""
    email_address: str = ""
    page_size: int = 20
    is_active: bool = True
    score: float = 0.0
    description: str | None = None


class EmptyRequest(BaseRequest):
    """A request model with no fields — any field is extra."""

    pass


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Generate valid Python identifier strings that are NOT in any model's schema.
# We use text strategy filtered to valid identifiers.
extra_field_names = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(categories=("L", "N"), min_codepoint=ord("a"), max_codepoint=ord("z")),
).filter(lambda s: s.isidentifier())

# Arbitrary values to assign to the extra field
extra_field_values = st.one_of(
    st.text(min_size=0, max_size=20),
    st.integers(min_value=-1000, max_value=1000),
    st.booleans(),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-1e6, max_value=1e6),
    st.none(),
    st.lists(st.integers(min_value=0, max_value=100), max_size=5),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_all_known_names(model_cls: type[BaseRequest]) -> set[str]:
    """Return all known field names and their camelCase aliases for a model."""
    from pydantic.alias_generators import to_camel

    names: set[str] = set()
    for field_name in model_cls.model_fields:
        names.add(field_name)
        names.add(to_camel(field_name))
    return names


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestBaseRequestRejectsUnknownFields:
    """BaseRequest Rejects Unknown Fields."""

    @settings(max_examples=200, deadline=None)
    @given(extra_name=extra_field_names, extra_value=extra_field_values)
    def test_simple_request_rejects_extra_field(self, extra_name: str, extra_value: object):
        """

        Constructing a SimpleRequest with an arbitrary extra field name
        (not in the schema) raises ``ValidationError``.
        """
        assume(extra_name not in _get_all_known_names(SimpleRequest))

        with pytest.raises(ValidationError):
            SimpleRequest(**{extra_name: extra_value})

    @settings(max_examples=200, deadline=None)
    @given(extra_name=extra_field_names, extra_value=extra_field_values)
    def test_multi_field_request_rejects_extra_field(self, extra_name: str, extra_value: object):
        """

        Constructing a MultiFieldRequest with an arbitrary extra field name
        (not in the schema) raises ``ValidationError``.
        """
        assume(extra_name not in _get_all_known_names(MultiFieldRequest))

        with pytest.raises(ValidationError):
            MultiFieldRequest(**{extra_name: extra_value})

    @settings(max_examples=200, deadline=None)
    @given(extra_name=extra_field_names, extra_value=extra_field_values)
    def test_empty_request_rejects_any_field(self, extra_name: str, extra_value: object):
        """

        An EmptyRequest (no declared fields) rejects any field at all,
        since ``extra='forbid'`` means zero extra fields are allowed.
        """
        with pytest.raises(ValidationError):
            EmptyRequest(**{extra_name: extra_value})

    @settings(max_examples=200, deadline=None)
    @given(extra_name=extra_field_names, extra_value=extra_field_values)
    def test_extra_field_alongside_valid_fields(self, extra_name: str, extra_value: object):
        """

        Even when valid fields are provided, an extra unknown field
        still causes ``ValidationError``.
        """
        assume(extra_name not in _get_all_known_names(SimpleRequest))

        with pytest.raises(ValidationError):
            SimpleRequest(name="valid", age=25, **{extra_name: extra_value})
