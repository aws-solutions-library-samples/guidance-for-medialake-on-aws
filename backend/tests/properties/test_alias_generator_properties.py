"""Property-based tests for Alias Generator Roundtrip.

Alias Generator Roundtrip — for any model inheriting BaseResponse
and for any field in that model, serializing with ``by_alias=True`` SHALL produce
a key equal to ``to_camel(field_name)``, and constructing the model from a dict
using the camelCase alias SHALL succeed and produce the same field value
(roundtrip via ``populate_by_name``).

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic.alias_generators import to_camel

from shared_utilities.models import BaseRequest, BaseResponse

# ---------------------------------------------------------------------------
# Sample models inheriting BaseRequest / BaseResponse with various field types
# ---------------------------------------------------------------------------


class SampleResponse(BaseResponse):
    """A sample response model with various field types for property testing."""

    first_name: str = ""
    last_name: str = ""
    age_in_years: int = 0
    is_active: bool = True
    score_value: float = 0.0
    display_name: str | None = None


class SampleRequest(BaseRequest):
    """A sample request model with various field types for property testing."""

    user_name: str = ""
    email_address: str = ""
    page_size: int = 20
    include_deleted: bool = False


class NestedItemResponse(BaseResponse):
    """A nested response model to test alias generation on nested structures."""

    item_name: str = ""
    item_count: int = 0


class ParentResponse(BaseResponse):
    """A response model with a nested model field."""

    parent_name: str = ""
    total_items: int = 0


class OptionalFieldsResponse(BaseResponse):
    """A response model with all optional fields."""

    optional_string: str | None = None
    optional_int: int | None = None
    optional_bool: bool | None = None
    optional_float: float | None = None


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

safe_text = st.text(
    min_size=0,
    max_size=50,
    alphabet=st.characters(categories=("L", "N", "Z")),
)

safe_int = st.integers(min_value=-10000, max_value=10000)

safe_float = st.floats(
    allow_nan=False,
    allow_infinity=False,
    min_value=-1e6,
    max_value=1e6,
)

sample_responses = st.builds(
    SampleResponse,
    first_name=safe_text,
    last_name=safe_text,
    age_in_years=safe_int,
    is_active=st.booleans(),
    score_value=safe_float,
    display_name=st.one_of(st.none(), safe_text),
)

sample_requests = st.builds(
    SampleRequest,
    user_name=safe_text,
    email_address=safe_text,
    page_size=st.integers(min_value=1, max_value=100),
    include_deleted=st.booleans(),
)

optional_responses = st.builds(
    OptionalFieldsResponse,
    optional_string=st.one_of(st.none(), safe_text),
    optional_int=st.one_of(st.none(), safe_int),
    optional_bool=st.one_of(st.none(), st.booleans()),
    optional_float=st.one_of(st.none(), safe_float),
)

parent_responses = st.builds(
    ParentResponse,
    parent_name=safe_text,
    total_items=safe_int,
)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestAliasGeneratorRoundtrip:
    """Alias Generator Roundtrip."""

    @settings(max_examples=200, deadline=None)
    @given(model=sample_responses)
    def test_response_by_alias_produces_camel_case_keys(self, model: SampleResponse):
        """

        Serializing a BaseResponse model with ``by_alias=True`` produces keys
        that match ``to_camel(field_name)`` for each field.
        """
        dumped = model.model_dump(by_alias=True, exclude_none=True)

        for field_name in SampleResponse.model_fields:
            expected_key = to_camel(field_name)
            value = getattr(model, field_name)
            if value is not None:
                assert expected_key in dumped, (
                    f"Expected camelCase key '{expected_key}' for field '{field_name}' "
                    f"in serialized output, got keys: {list(dumped.keys())}"
                )

    @settings(max_examples=200, deadline=None)
    @given(model=sample_responses)
    def test_response_roundtrip_via_camel_case_dict(self, model: SampleResponse):
        """

        Constructing a model from a camelCase dict (using aliases) succeeds
        and produces the same field values (roundtrip via ``populate_by_name``).
        """
        # Serialize to camelCase dict
        camel_dict = model.model_dump(by_alias=True)

        # Reconstruct from camelCase dict
        reconstructed = SampleResponse(**camel_dict)

        # Verify all field values match
        for field_name in SampleResponse.model_fields:
            original_value = getattr(model, field_name)
            reconstructed_value = getattr(reconstructed, field_name)
            assert original_value == reconstructed_value, (
                f"Roundtrip mismatch for field '{field_name}': "
                f"original={original_value!r}, reconstructed={reconstructed_value!r}"
            )

    @settings(max_examples=200, deadline=None)
    @given(model=sample_requests)
    def test_request_by_alias_produces_camel_case_keys(self, model: SampleRequest):
        """

        Serializing a BaseRequest model with ``by_alias=True`` produces keys
        that match ``to_camel(field_name)`` for each field.
        """
        dumped = model.model_dump(by_alias=True)

        for field_name in SampleRequest.model_fields:
            expected_key = to_camel(field_name)
            assert expected_key in dumped, (
                f"Expected camelCase key '{expected_key}' for field '{field_name}' "
                f"in serialized output, got keys: {list(dumped.keys())}"
            )

    @settings(max_examples=200, deadline=None)
    @given(model=sample_requests)
    def test_request_roundtrip_via_camel_case_dict(self, model: SampleRequest):
        """

        Constructing a BaseRequest model from a camelCase dict succeeds
        and produces the same field values.
        """
        camel_dict = model.model_dump(by_alias=True)
        reconstructed = SampleRequest(**camel_dict)

        for field_name in SampleRequest.model_fields:
            original_value = getattr(model, field_name)
            reconstructed_value = getattr(reconstructed, field_name)
            assert original_value == reconstructed_value, (
                f"Roundtrip mismatch for field '{field_name}': "
                f"original={original_value!r}, reconstructed={reconstructed_value!r}"
            )

    @settings(max_examples=200, deadline=None)
    @given(model=optional_responses)
    def test_optional_fields_roundtrip(self, model: OptionalFieldsResponse):
        """

        Optional fields serialize to camelCase and roundtrip correctly,
        including None values.
        """
        camel_dict = model.model_dump(by_alias=True)

        # Verify all keys are camelCase
        for field_name in OptionalFieldsResponse.model_fields:
            expected_key = to_camel(field_name)
            assert expected_key in camel_dict, f"Expected camelCase key '{expected_key}' in output"

        # Roundtrip
        reconstructed = OptionalFieldsResponse(**camel_dict)
        for field_name in OptionalFieldsResponse.model_fields:
            assert getattr(model, field_name) == getattr(reconstructed, field_name), (
                f"Roundtrip mismatch for optional field '{field_name}'"
            )

    @settings(max_examples=200, deadline=None)
    @given(model=parent_responses)
    def test_no_snake_case_keys_in_alias_output(self, model: ParentResponse):
        """

        Serialized output with ``by_alias=True`` contains no snake_case keys
        (no underscores in key names).
        """
        dumped = model.model_dump(by_alias=True, exclude_none=True)

        for key in dumped:
            assert "_" not in key, (
                f"Found snake_case key '{key}' in by_alias=True output; expected camelCase"
            )
