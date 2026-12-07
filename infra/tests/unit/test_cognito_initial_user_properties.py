"""Property-based tests for Cognito initial user configuration validation.


Tests the correctness properties of the Cognito initial user configuration,
including configuration round-trip consistency, invalid configuration rejection,
email format validation, and email template validation.
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from config.models.merged_models import CognitoEmailTemplate
from config.models.yaml_models import CognitoInitialUser

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid first/last names: 1-100 chars, printable characters
valid_name_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
    min_size=1,
    max_size=100,
).filter(lambda x: x.strip())

# Valid email addresses
valid_email_strategy = st.builds(
    lambda local, domain, tld: f"{local}@{domain}.{tld}",
    local=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789._+-"),
        min_size=1,
        max_size=20,
    ).filter(lambda x: x and not x.startswith(".") and not x.endswith(".")),
    domain=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
        min_size=1,
        max_size=20,
    ).filter(lambda x: x and not x.startswith("-") and not x.endswith("-")),
    tld=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
        min_size=2,
        max_size=6,
    ),
)

# Invalid emails: missing @
email_missing_at_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789."),
    min_size=5,
    max_size=30,
).filter(lambda x: "@" not in x and "." in x)

# Invalid emails: missing domain dot
email_missing_dot_strategy = st.builds(
    lambda local, domain: f"{local}@{domain}",
    local=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
        min_size=1,
        max_size=10,
    ),
    domain=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
        min_size=1,
        max_size=10,
    ).filter(lambda x: "." not in x),
)


# =============================================================================
# Configuration Round-Trip Consistency
# =============================================================================


class TestConfigurationRoundTrip:
    """Configuration Round-Trip Consistency.

    For any valid InitialUserConfig with first_name, last_name, and email,
    the loaded configuration SHALL match the input values exactly.

    **Configuration Round-Trip Consistency**
    """

    @settings(max_examples=100)
    @given(
        first_name=valid_name_strategy,
        last_name=valid_name_strategy,
        email=valid_email_strategy,
    )
    def test_valid_config_round_trips(self, first_name: str, last_name: str, email: str) -> None:
        """Valid configurations round-trip through Pydantic model correctly."""
        config_data = {
            "first_name": first_name,
            "last_name": last_name,
            "email": email,
        }

        user = CognitoInitialUser.model_validate(config_data)

        assert user.first_name == first_name
        assert user.last_name == last_name
        assert user.email == email

    @settings(max_examples=50)
    @given(
        first_name=valid_name_strategy,
        last_name=valid_name_strategy,
        email=valid_email_strategy,
    )
    def test_config_serialization_round_trip(
        self, first_name: str, last_name: str, email: str
    ) -> None:
        """Configuration can be serialized and deserialized without data loss."""
        original = CognitoInitialUser(
            first_name=first_name,
            last_name=last_name,
            email=email,
        )

        # Serialize to dict and back
        serialized = original.model_dump()
        restored = CognitoInitialUser.model_validate(serialized)

        assert restored.first_name == original.first_name
        assert restored.last_name == original.last_name
        assert restored.email == original.email


# =============================================================================
# Invalid Configuration Rejection
# =============================================================================


class TestInvalidConfigurationRejection:
    """Invalid Configuration Rejection.

    For any configuration with missing or empty required fields,
    the Config_Manager SHALL raise a ValidationError.

    **Invalid Configuration Rejection**
    """

    def test_missing_first_name_rejected(self) -> None:
        """Configuration missing first_name is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "last_name": "User",
                    "email": "test@example.com",
                }
            )
        assert "first_name" in str(exc_info.value).lower()

    def test_missing_last_name_rejected(self) -> None:
        """Configuration missing last_name is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "email": "test@example.com",
                }
            )
        assert "last_name" in str(exc_info.value).lower()

    def test_missing_email_rejected(self) -> None:
        """Configuration missing email is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                }
            )
        assert "email" in str(exc_info.value).lower()

    def test_empty_first_name_rejected(self) -> None:
        """Configuration with empty first_name is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "",
                    "last_name": "User",
                    "email": "test@example.com",
                }
            )
        assert "first_name" in str(exc_info.value).lower()

    def test_empty_last_name_rejected(self) -> None:
        """Configuration with empty last_name is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "",
                    "email": "test@example.com",
                }
            )
        assert "last_name" in str(exc_info.value).lower()

    def test_empty_email_rejected(self) -> None:
        """Configuration with empty email is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "",
                }
            )
        # Empty email should fail validation
        error_str = str(exc_info.value).lower()
        assert "email" in error_str or "@" in error_str

    @settings(max_examples=50)
    @given(
        first_name=st.just(""),
        last_name=valid_name_strategy,
        email=valid_email_strategy,
    )
    def test_empty_first_name_always_rejected(
        self, first_name: str, last_name: str, email: str
    ) -> None:
        """Empty first_name is always rejected regardless of other fields."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": first_name,
                    "last_name": last_name,
                    "email": email,
                }
            )


# =============================================================================
# Invalid Email Format Rejection
# =============================================================================


class TestInvalidEmailRejection:
    """Invalid Email Format Rejection.

    For any string that does not match valid email format (missing @,
    missing domain, missing TLD), the Config_Manager SHALL reject it.

    **Invalid Email Format Rejection**
    """

    @settings(max_examples=100)
    @given(email=email_missing_at_strategy)
    def test_emails_missing_at_rejected(self, email: str) -> None:
        """Emails missing @ symbol are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
        error_str = str(exc_info.value).lower()
        assert "@" in error_str or "email" in error_str

    @settings(max_examples=100)
    @given(email=email_missing_dot_strategy)
    def test_emails_missing_domain_dot_rejected(self, email: str) -> None:
        """Emails with domain missing dot are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
        error_str = str(exc_info.value)
        assert "." in error_str or "domain" in error_str.lower()

    def test_email_with_multiple_at_rejected(self) -> None:
        """Emails with multiple @ symbols are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@@example.com",
                }
            )

    def test_email_with_empty_local_part_rejected(self) -> None:
        """Emails with empty local part are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "@example.com",
                }
            )

    def test_email_with_empty_domain_rejected(self) -> None:
        """Emails with empty domain are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@",
                }
            )

    def test_email_with_empty_tld_rejected(self) -> None:
        """Emails with empty TLD segment are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@example.",
                }
            )

    def test_valid_email_examples_accepted(self) -> None:
        """Common valid email formats are accepted."""
        valid_emails = [
            "user@example.com",
            "user.name@example.com",
            "user+tag@example.com",
            "user@subdomain.example.com",
            "user@example.co.uk",
            "admin@company.org",
        ]
        for email in valid_emails:
            user = CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
            assert user.email == email


# =============================================================================
# Strategies for email template test data
# =============================================================================

# Valid email subjects: 1-140 chars
valid_subject_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
    min_size=1,
    max_size=140,
).filter(lambda x: x.strip())

# Valid email bodies with required placeholder
valid_body_with_placeholder_strategy = st.builds(
    lambda prefix, suffix: f"{prefix}{{####}}{suffix}",
    prefix=st.text(
        alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
        min_size=0,
        max_size=100,
    ),
    suffix=st.text(
        alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
        min_size=0,
        max_size=100,
    ),
)

# Invalid email bodies without placeholder
invalid_body_without_placeholder_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
    min_size=1,
    max_size=200,
).filter(lambda x: "{####}" not in x and x.strip())


# =============================================================================
# Email Template Configuration
# =============================================================================


class TestEmailTemplateConfiguration:
    """Email Template Configuration.

    For any valid email template with subject and body containing {####},
    the configuration SHALL be accepted and values preserved.

    **Email Template Configuration**
    """

    @settings(max_examples=100)
    @given(
        subject=valid_subject_strategy,
        body=valid_body_with_placeholder_strategy,
    )
    def test_valid_template_round_trips(self, subject: str, body: str) -> None:
        """Valid email templates round-trip through Pydantic model correctly."""
        template = CognitoEmailTemplate.model_validate(
            {
                "invitation_subject": subject,
                "invitation_body": body,
            }
        )

        assert template.invitation_subject == subject
        assert template.invitation_body == body

    @settings(max_examples=50)
    @given(
        subject=valid_subject_strategy,
        body=valid_body_with_placeholder_strategy,
    )
    def test_template_serialization_round_trip(self, subject: str, body: str) -> None:
        """Email template can be serialized and deserialized without data loss."""
        original = CognitoEmailTemplate(
            invitation_subject=subject,
            invitation_body=body,
        )

        # Serialize to dict and back
        serialized = original.model_dump()
        restored = CognitoEmailTemplate.model_validate(serialized)

        assert restored.invitation_subject == original.invitation_subject
        assert restored.invitation_body == original.invitation_body


# =============================================================================
# Email Template Defaults
# =============================================================================


class TestEmailTemplateDefaults:
    """Email Template Defaults.

    When no custom email template is provided, default values SHALL be used.

    **Email Template Defaults**
    """

    def test_default_subject_used_when_not_provided(self) -> None:
        """Default invitation subject is used when not provided."""
        from config.models.merged_models import DEFAULT_INVITATION_SUBJECT

        template = CognitoEmailTemplate()

        assert template.invitation_subject == DEFAULT_INVITATION_SUBJECT
        assert "Media Lake" in template.invitation_subject

    def test_default_body_used_when_not_provided(self) -> None:
        """Default invitation body is used when not provided."""
        from config.models.merged_models import DEFAULT_INVITATION_BODY

        template = CognitoEmailTemplate()

        assert template.invitation_body == DEFAULT_INVITATION_BODY
        assert "{####}" in template.invitation_body
        assert "{username}" in template.invitation_body

    def test_default_body_contains_required_placeholder(self) -> None:
        """Default body contains the required {####} placeholder."""
        template = CognitoEmailTemplate()

        assert "{####}" in template.invitation_body

    def test_partial_override_preserves_defaults(self) -> None:
        """Providing only subject preserves default body."""
        template = CognitoEmailTemplate(invitation_subject="Custom Subject")

        assert template.invitation_subject == "Custom Subject"
        assert "{####}" in template.invitation_body  # Default body preserved


# =============================================================================
# Email Template Placeholder Validation
# =============================================================================


class TestEmailTemplatePlaceholderValidation:
    """Email Template Placeholder Validation.

    For any email body that does NOT contain {####} placeholder,
    the Config_Manager SHALL raise a ValidationError.

    **Email Template Placeholder Validation**
    """

    @settings(max_examples=100)
    @given(body=invalid_body_without_placeholder_strategy)
    def test_body_without_placeholder_rejected(self, body: str) -> None:
        """Email bodies without {####} placeholder are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoEmailTemplate.model_validate(
                {
                    "invitation_subject": "Welcome",
                    "invitation_body": body,
                }
            )
        error_str = str(exc_info.value).lower()
        assert "{####}" in error_str or "placeholder" in error_str

    def test_body_with_similar_but_wrong_placeholder_rejected(self) -> None:
        """Bodies with similar but incorrect placeholders are rejected."""
        invalid_bodies = [
            "Your password is {###}",  # Missing one #
            "Your password is {#####}",  # Extra #
            "Your password is ####",  # Missing braces
            "Your password is {password}",  # Wrong placeholder name
            "Your password is {temp_password}",  # Wrong placeholder name
        ]
        for body in invalid_bodies:
            with pytest.raises(ValidationError):
                CognitoEmailTemplate.model_validate(
                    {
                        "invitation_subject": "Welcome",
                        "invitation_body": body,
                    }
                )

    def test_body_with_placeholder_at_different_positions_accepted(self) -> None:
        """Bodies with {####} at different positions are accepted."""
        valid_bodies = [
            "{####}",  # Only placeholder
            "{####} is your password",  # At start
            "Your password is {####}",  # At end
            "Password: {####} - please change",  # In middle
            "Hello {username}, password: {####}",  # With other placeholder
        ]
        for body in valid_bodies:
            template = CognitoEmailTemplate.model_validate(
                {
                    "invitation_subject": "Welcome",
                    "invitation_body": body,
                }
            )
            assert template.invitation_body == body

    def test_empty_body_rejected(self) -> None:
        """Empty email body is rejected."""
        with pytest.raises(ValidationError):
            CognitoEmailTemplate.model_validate(
                {
                    "invitation_subject": "Welcome",
                    "invitation_body": "",
                }
            )

    def test_subject_max_length_enforced(self) -> None:
        """Subject line max length (140 chars) is enforced per Cognito limits."""
        long_subject = "A" * 141  # Exceeds 140 char limit
        with pytest.raises(ValidationError) as exc_info:
            CognitoEmailTemplate.model_validate(
                {
                    "invitation_subject": long_subject,
                    "invitation_body": "Password: {####}",
                }
            )
        error_str = str(exc_info.value).lower()
        assert "140" in error_str or "length" in error_str or "max" in error_str


# =============================================================================
# Configuration Separation
# =============================================================================


class TestConfigurationSeparation:
    """Configuration Separation.

    Email template configuration comes from base-config.json (shared),
    while initial user configuration comes from deploy-config.yaml (environment-specific).

    **Configuration Separation**
    """

    def test_cognito_email_template_is_optional_in_merged_config(self) -> None:
        """CognitoEmailTemplate is optional in MergedConfig."""
        from config.models.merged_models import MergedConfig

        # Check that cognito_email_template field allows None
        field_info = MergedConfig.model_fields.get("cognito_email_template")
        assert field_info is not None
        # The field should have a default of None (optional)
        assert field_info.default is None

    def test_initial_user_in_cognito_config_from_yaml(self) -> None:
        """Initial user configuration is part of CognitoConfig (from YAML)."""
        from config.models.yaml_models import CognitoConfig

        # Check that initial_user field exists in CognitoConfig
        field_info = CognitoConfig.model_fields.get("initial_user")
        assert field_info is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
