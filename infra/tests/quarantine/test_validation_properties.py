"""Property-based tests for validation limit enforcement.

**Validation Limit Enforcement**

For any input that exceeds defined limits (group name > 100 chars, permission sets > 20, etc.),
the system SHALL return a 400 error with VALIDATION_ERROR code and the specific field that failed.
"""

import string

from hypothesis import assume, given, settings
from hypothesis import strategies as st
from shared.validation import (
    ValidationLimits,
    Validator,
)

# Strategies for generating test data
valid_group_id_chars = string.ascii_letters + string.digits + "_"
valid_tenant_id_chars = string.ascii_letters + string.digits + "_-"


class TestGroupIdValidation:
    """Property tests for group ID validation."""

    @settings(max_examples=100)
    @given(
        group_id=st.text(
            alphabet=valid_group_id_chars,
            min_size=1,
            max_size=ValidationLimits.GROUP_ID_MAX,
        )
    )
    def test_valid_group_ids_pass(self, group_id: str) -> None:
        """Property: Group IDs within limits and matching pattern pass validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_group_id(group_id)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        group_id=st.text(
            alphabet=valid_group_id_chars,
            min_size=ValidationLimits.GROUP_ID_MAX + 1,
            max_size=ValidationLimits.GROUP_ID_MAX + 50,
        )
    )
    def test_group_id_exceeding_max_length_fails(self, group_id: str) -> None:
        """Property: Group IDs exceeding max length fail with INVALID_LENGTH.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_group_id(group_id)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "id"
        assert validator.errors[0].code == "INVALID_LENGTH"

    @settings(max_examples=100)
    @given(
        group_id=st.text(
            alphabet=string.punctuation.replace("_", ""),  # Invalid chars
            min_size=1,
            max_size=10,
        )
    )
    def test_group_id_with_invalid_chars_fails(self, group_id: str) -> None:
        """Property: Group IDs with invalid characters fail with INVALID_FORMAT.

        **Validation Limit Enforcement**
        """
        # Ensure we have at least one invalid character
        assume(any(c not in valid_group_id_chars for c in group_id))

        validator = Validator()
        result = validator.validate_group_id(group_id)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "id"
        assert validator.errors[0].code == "INVALID_FORMAT"


class TestGroupNameValidation:
    """Property tests for group name validation."""

    @settings(max_examples=100)
    @given(name=st.text(min_size=1, max_size=ValidationLimits.GROUP_NAME_MAX))
    def test_valid_group_names_pass(self, name: str) -> None:
        """Property: Group names within limits pass validation.

        **Validation Limit Enforcement**
        """
        assume(name.strip())  # Non-empty after stripping

        validator = Validator()
        result = validator.validate_group_name(name)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        name=st.text(
            min_size=ValidationLimits.GROUP_NAME_MAX + 1,
            max_size=ValidationLimits.GROUP_NAME_MAX + 100,
        )
    )
    def test_group_name_exceeding_max_length_fails(self, name: str) -> None:
        """Property: Group names exceeding max length fail with INVALID_LENGTH.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_group_name(name)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "name"
        assert validator.errors[0].code == "INVALID_LENGTH"


class TestPermissionSetsCountValidation:
    """Property tests for permission sets count validation."""

    @settings(max_examples=100)
    @given(count=st.integers(min_value=0, max_value=ValidationLimits.PERMISSION_SETS_PER_GROUP_MAX))
    def test_valid_permission_sets_count_passes(self, count: int) -> None:
        """Property: Permission sets count within limit passes validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_permission_sets_count(count)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        count=st.integers(
            min_value=ValidationLimits.PERMISSION_SETS_PER_GROUP_MAX + 1,
            max_value=ValidationLimits.PERMISSION_SETS_PER_GROUP_MAX + 100,
        )
    )
    def test_permission_sets_count_exceeding_limit_fails(self, count: int) -> None:
        """Property: Permission sets count exceeding limit fails with LIMIT_EXCEEDED.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_permission_sets_count(count)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "assignedPermissionSets"
        assert validator.errors[0].code == "LIMIT_EXCEEDED"


class TestMembersCountValidation:
    """Property tests for members count validation."""

    @settings(max_examples=100)
    @given(count=st.integers(min_value=0, max_value=ValidationLimits.MEMBERS_PER_GROUP_MAX))
    def test_valid_members_count_passes(self, count: int) -> None:
        """Property: Members count within limit passes validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_members_count(count)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        count=st.integers(
            min_value=ValidationLimits.MEMBERS_PER_GROUP_MAX + 1,
            max_value=ValidationLimits.MEMBERS_PER_GROUP_MAX + 1000,
        )
    )
    def test_members_count_exceeding_limit_fails(self, count: int) -> None:
        """Property: Members count exceeding limit fails with LIMIT_EXCEEDED.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_members_count(count)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "members"
        assert validator.errors[0].code == "LIMIT_EXCEEDED"


class TestApiKeyValidation:
    """Property tests for API key validation."""

    @settings(max_examples=100)
    @given(
        name=st.text(
            min_size=ValidationLimits.API_KEY_NAME_MIN,
            max_size=ValidationLimits.API_KEY_NAME_MAX,
        )
    )
    def test_valid_api_key_names_pass(self, name: str) -> None:
        """Property: API key names within limits pass validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_name(name)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(name=st.text(min_size=0, max_size=ValidationLimits.API_KEY_NAME_MIN - 1))
    def test_api_key_name_too_short_fails(self, name: str) -> None:
        """Property: API key names below minimum length fail.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_name(name)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "name"

    @settings(max_examples=100)
    @given(
        name=st.text(
            min_size=ValidationLimits.API_KEY_NAME_MAX + 1,
            max_size=ValidationLimits.API_KEY_NAME_MAX + 50,
        )
    )
    def test_api_key_name_too_long_fails(self, name: str) -> None:
        """Property: API key names exceeding max length fail.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_name(name)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "name"
        assert validator.errors[0].code == "INVALID_LENGTH"

    @settings(max_examples=100)
    @given(days=st.integers(min_value=1, max_value=ValidationLimits.API_KEY_EXPIRATION_MAX_DAYS))
    def test_valid_expiration_days_pass(self, days: int) -> None:
        """Property: Expiration days within limits pass validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_expiration_days(days)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        days=st.integers(
            min_value=ValidationLimits.API_KEY_EXPIRATION_MAX_DAYS + 1,
            max_value=ValidationLimits.API_KEY_EXPIRATION_MAX_DAYS + 365,
        )
    )
    def test_expiration_days_exceeding_max_fails(self, days: int) -> None:
        """Property: Expiration days exceeding max fail.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_expiration_days(days)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "expirationDays"

    @settings(max_examples=100)
    @given(
        rate=st.integers(
            min_value=ValidationLimits.API_KEY_RATE_LIMIT_MIN,
            max_value=ValidationLimits.API_KEY_RATE_LIMIT_MAX,
        )
    )
    def test_valid_rate_limits_pass(self, rate: int) -> None:
        """Property: Rate limits within bounds pass validation.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_rate_limit(rate)

        assert result is True
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        rate=st.integers(
            min_value=ValidationLimits.API_KEY_RATE_LIMIT_MAX + 1,
            max_value=ValidationLimits.API_KEY_RATE_LIMIT_MAX + 10000,
        )
    )
    def test_rate_limit_exceeding_max_fails(self, rate: int) -> None:
        """Property: Rate limits exceeding max fail.

        **Validation Limit Enforcement**
        """
        validator = Validator()
        result = validator.validate_api_key_rate_limit(rate)

        assert result is False
        assert not validator.is_valid()
        assert validator.errors[0].field == "rateLimit"


class TestValidatorAccumulation:
    """Property tests for error accumulation behavior."""

    @settings(max_examples=50)
    @given(
        group_id=st.text(
            alphabet=valid_group_id_chars,
            min_size=ValidationLimits.GROUP_ID_MAX + 1,
            max_size=ValidationLimits.GROUP_ID_MAX + 10,
        ),
        name=st.text(
            min_size=ValidationLimits.GROUP_NAME_MAX + 1,
            max_size=ValidationLimits.GROUP_NAME_MAX + 10,
        ),
    )
    def test_accumulates_multiple_errors(self, group_id: str, name: str) -> None:
        """Property: Validator accumulates all errors, not just the first."""
        validator = Validator()

        validator.validate_group_id(group_id)
        validator.validate_group_name(name)

        assert not validator.is_valid()
        assert len(validator.errors) == 2

    @settings(max_examples=50)
    @given(st.integers(min_value=1, max_value=5))
    def test_clear_removes_all_errors(self, num_validations: int) -> None:
        """Property: Clear removes all accumulated errors."""
        validator = Validator()

        # Cause some errors
        for _ in range(num_validations):
            validator.validate_group_id("")

        assert len(validator.errors) == num_validations

        validator.clear()

        assert validator.is_valid()
        assert len(validator.errors) == 0


class TestPaginationValidation:
    """Property tests for pagination limit validation."""

    @settings(max_examples=100)
    @given(limit=st.integers(min_value=1, max_value=ValidationLimits.PAGINATION_LIMIT_MAX))
    def test_valid_limits_returned_unchanged(self, limit: int) -> None:
        """Property: Valid limits are returned unchanged."""
        validator = Validator()
        result = validator.validate_pagination_limit(limit)

        assert result == limit
        assert validator.is_valid()

    @settings(max_examples=100)
    @given(
        limit=st.integers(
            min_value=ValidationLimits.PAGINATION_LIMIT_MAX + 1,
            max_value=ValidationLimits.PAGINATION_LIMIT_MAX + 1000,
        )
    )
    def test_limits_exceeding_max_are_capped(self, limit: int) -> None:
        """Property: Limits exceeding max are capped to max."""
        validator = Validator()
        result = validator.validate_pagination_limit(limit)

        assert result == ValidationLimits.PAGINATION_LIMIT_MAX

    def test_none_limit_returns_default(self) -> None:
        """Property: None limit returns default value."""
        validator = Validator()
        result = validator.validate_pagination_limit(None)

        assert result == ValidationLimits.PAGINATION_LIMIT_DEFAULT
