"""Property-based tests for credential masking.

**Credential Masking** — For any string, masked output is
``"********"`` when length < 8, and ``"********"`` + last 3 chars when
length >= 8. Masked output never equals original for non-empty input.

"""

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.validation import (
    SENSITIVE_FIELDS,
    mask_credential_value,
    mask_credentials,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

short_string_strategy = st.text(min_size=0, max_size=7)
long_string_strategy = st.text(min_size=8, max_size=200)
non_empty_string_strategy = st.text(min_size=1, max_size=200)
any_string_strategy = st.text(min_size=0, max_size=200)

# Non-sensitive field names that will never collide with SENSITIVE_FIELDS
non_sensitive_key_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet="abcdefghijklmnopqrstuvwxyz",
).filter(lambda k: k not in SENSITIVE_FIELDS)

sensitive_key_strategy = st.sampled_from(sorted(SENSITIVE_FIELDS))


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestMaskCredentialValue:
    """Credential Masking — mask_credential_value behaviour."""

    @settings(max_examples=100)
    @given(value=short_string_strategy)
    def test_short_values_fully_masked(self, value: str) -> None:
        """For any string with length < 8, mask_credential_value returns
        exactly ``"********"``.

        """
        result = mask_credential_value(value)
        assert result == "********"

    @settings(max_examples=100)
    @given(value=long_string_strategy)
    def test_long_values_show_last_three(self, value: str) -> None:
        """For any string with length >= 8, mask_credential_value returns
        ``"********"`` followed by the last 3 characters.

        """
        result = mask_credential_value(value)
        assert result == f"********{value[-3:]}"

    @settings(max_examples=100)
    @given(value=non_empty_string_strategy)
    def test_masked_never_equals_original(self, value: str) -> None:
        """For any non-empty string, the masked output never equals the
        original value.

        """
        result = mask_credential_value(value)
        assert result != value


class TestMaskCredentials:
    """(continued): mask_credentials dict-level behaviour."""

    @settings(max_examples=100)
    @given(
        sensitive_key=sensitive_key_strategy,
        value=any_string_strategy,
        non_sensitive_key=non_sensitive_key_strategy,
        non_sensitive_value=st.text(min_size=0, max_size=50),
    )
    def test_sensitive_fields_masked_non_sensitive_unchanged(
        self,
        sensitive_key: str,
        value: str,
        non_sensitive_key: str,
        non_sensitive_value: str,
    ) -> None:
        """mask_credentials masks all SENSITIVE_FIELDS and leaves
        non-sensitive fields unchanged.

        """
        creds = {sensitive_key: value, non_sensitive_key: non_sensitive_value}
        masked = mask_credentials(creds)

        # Sensitive field is masked
        assert masked[sensitive_key] == mask_credential_value(value)
        # Non-sensitive field passes through unchanged
        assert masked[non_sensitive_key] == non_sensitive_value

    @settings(max_examples=100)
    @given(
        sensitive_key=sensitive_key_strategy,
        value=any_string_strategy,
    )
    def test_original_dict_not_mutated(
        self,
        sensitive_key: str,
        value: str,
    ) -> None:
        """mask_credentials does not mutate the original dictionary."""
        original = {sensitive_key: value}
        original_copy = dict(original)
        mask_credentials(original)

        assert original == original_copy
