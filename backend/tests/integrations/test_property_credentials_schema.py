"""Property-based tests for credentials schema validation.

**Credentials Schema Validation** — For any auth method, missing
required fields or unknown fields cause rejection; valid credentials with all
required fields and only allowed fields pass.

"""

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import AuthMethod
from integrations.domain.validation import (
    AUTH_METHOD_SCHEMAS,
    InvalidCredentialsSchemaError,
    validate_credentials_schema,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

auth_method_strategy = st.sampled_from(list(AuthMethod))

credential_value_strategy = st.text(min_size=1, max_size=100)

# Field names guaranteed to never collide with any schema field
_all_known_fields: set[str] = set()
for _schema in AUTH_METHOD_SCHEMAS.values():
    _all_known_fields |= set(_schema["required"]) | set(_schema["optional"])

unknown_field_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet="abcdefghijklmnopqrstuvwxyz",
).filter(lambda k: k not in _all_known_fields)


def _valid_credentials(auth_method: AuthMethod) -> st.SearchStrategy[dict]:
    """Strategy that builds a valid credentials dict with all required fields."""
    schema = AUTH_METHOD_SCHEMAS[auth_method]
    required = schema["required"]
    return st.fixed_dictionaries(dict.fromkeys(required, credential_value_strategy))


def _valid_credentials_with_optional(auth_method: AuthMethod) -> st.SearchStrategy[dict]:
    """Strategy that builds credentials with required + a subset of optional fields."""
    schema = AUTH_METHOD_SCHEMAS[auth_method]
    required = schema["required"]
    optional = schema["optional"]
    required_dict = dict.fromkeys(required, credential_value_strategy)
    optional_dict = dict.fromkeys(optional, credential_value_strategy)
    return st.fixed_dictionaries(required_dict, optional=optional_dict)


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestValidCredentialsPass:
    """Valid credentials with all required fields and only
    allowed fields pass validation.

    """

    @settings(max_examples=100)
    @given(data=st.data())
    def test_required_fields_only_pass(self, data: st.DataObject) -> None:
        """For any auth method, credentials with all required fields pass."""
        auth_method = data.draw(auth_method_strategy)
        credentials = data.draw(_valid_credentials(auth_method))

        # Should not raise
        validate_credentials_schema(auth_method, credentials)

    @settings(max_examples=100)
    @given(data=st.data())
    def test_required_plus_optional_fields_pass(self, data: st.DataObject) -> None:
        """For any auth method, credentials with required + optional fields pass."""
        auth_method = data.draw(auth_method_strategy)
        credentials = data.draw(_valid_credentials_with_optional(auth_method))

        # Should not raise
        validate_credentials_schema(auth_method, credentials)


class TestMissingRequiredFieldRejected:
    """Removing any single required field causes rejection."""

    @settings(max_examples=100)
    @given(data=st.data())
    def test_missing_any_required_field_rejected(self, data: st.DataObject) -> None:
        """For any auth method, removing any single required field causes
        InvalidCredentialsSchemaError."""
        auth_method = data.draw(auth_method_strategy)
        credentials = data.draw(_valid_credentials(auth_method))

        schema = AUTH_METHOD_SCHEMAS[auth_method]
        required_fields = schema["required"]
        field_to_remove = data.draw(st.sampled_from(required_fields))

        incomplete = {k: v for k, v in credentials.items() if k != field_to_remove}

        try:
            validate_credentials_schema(auth_method, incomplete)
            raise AssertionError(
                f"Expected InvalidCredentialsSchemaError when removing "
                f"'{field_to_remove}' from {auth_method.value}"
            )
        except InvalidCredentialsSchemaError:
            pass  # Expected


class TestUnknownFieldRejected:
    """Adding an unknown field causes rejection."""

    @settings(max_examples=100)
    @given(data=st.data())
    def test_unknown_field_causes_rejection(self, data: st.DataObject) -> None:
        """For any auth method, adding an unknown field causes
        InvalidCredentialsSchemaError."""
        auth_method = data.draw(auth_method_strategy)
        credentials = data.draw(_valid_credentials(auth_method))

        unknown_field = data.draw(unknown_field_strategy)
        unknown_value = data.draw(credential_value_strategy)
        credentials_with_unknown = {**credentials, unknown_field: unknown_value}

        try:
            validate_credentials_schema(auth_method, credentials_with_unknown)
            raise AssertionError(
                f"Expected InvalidCredentialsSchemaError when adding unknown "
                f"field '{unknown_field}' for {auth_method.value}"
            )
        except InvalidCredentialsSchemaError:
            pass  # Expected
