"""Unit tests for Integration Service domain models and validation.

Tests cover:
- Pydantic model validations (field constraints, enum values)
- Credential masking edge cases
- SSRF URL validation
- Schema validation per auth method

"""

from datetime import datetime
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from integrations.domain.models import (
    AuthMethod,
    CreateIntegrationRequest,
    HealthStatusLevel,
    Integration,
    IntegrationStatus,
    IntegrationType,
    RotationConfig,
    UpdateIntegrationRequest,
)
from integrations.domain.validation import (
    InvalidCredentialsSchemaError,
    InvalidTokenUrlError,
    mask_credential_value,
    mask_credentials,
    validate_credentials_schema,
    validate_ssrf_url,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

NOW = datetime(2025, 1, 15, 12, 0, 0)


def _valid_integration_kwargs() -> dict:
    """Return minimal valid kwargs for an Integration."""
    return {
        "tenant_id": "t-001",
        "integration_id": "int-001",
        "name": "My Integration",
        "type": IntegrationType.INFERENCE_PROVIDER,
        "auth_method": AuthMethod.API_KEY,
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:test",
        "owner": "user-001",
        "created_by": "user-001",
        "created_at": NOW,
        "updated_at": NOW,
    }


# ===========================================================================
# 1. Model Validation
# ===========================================================================


class TestIntegrationModel:
    def test_valid_integration(self) -> None:
        """Integration with all valid fields passes validation."""
        integration = Integration(**_valid_integration_kwargs())
        assert integration.name == "My Integration"
        assert integration.version == 1
        assert integration.status == IntegrationStatus.ACTIVE

    def test_invalid_type_enum(self) -> None:
        """Integration with invalid type enum value fails."""
        kwargs = _valid_integration_kwargs()
        kwargs["type"] = "not_a_type"
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_invalid_auth_method_enum(self) -> None:
        """Integration with invalid auth_method enum value fails."""
        kwargs = _valid_integration_kwargs()
        kwargs["auth_method"] = "not_a_method"
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_name_empty_rejected(self) -> None:
        """Name with empty string is rejected (min_length=1)."""
        kwargs = _valid_integration_kwargs()
        kwargs["name"] = ""
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_name_too_long_rejected(self) -> None:
        """Name exceeding 100 chars is rejected."""
        kwargs = _valid_integration_kwargs()
        kwargs["name"] = "x" * 101
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_name_max_length_accepted(self) -> None:
        """Name at exactly 100 chars is accepted."""
        kwargs = _valid_integration_kwargs()
        kwargs["name"] = "x" * 100
        integration = Integration(**kwargs)
        assert len(integration.name) == 100

    def test_display_name_max_length_rejected(self) -> None:
        """Display name exceeding 255 chars is rejected."""
        kwargs = _valid_integration_kwargs()
        kwargs["display_name"] = "d" * 256
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_description_max_length_rejected(self) -> None:
        """Description exceeding 500 chars is rejected."""
        kwargs = _valid_integration_kwargs()
        kwargs["description"] = "d" * 501
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_tags_max_20_rejected(self) -> None:
        """Tags list exceeding 20 items is rejected."""
        kwargs = _valid_integration_kwargs()
        kwargs["tags"] = [f"tag-{i}" for i in range(21)]
        with pytest.raises(ValidationError):
            Integration(**kwargs)

    def test_tags_exactly_20_accepted(self) -> None:
        """Tags list with exactly 20 items is accepted."""
        kwargs = _valid_integration_kwargs()
        kwargs["tags"] = [f"tag-{i}" for i in range(20)]
        integration = Integration(**kwargs)
        assert len(integration.tags) == 20

    def test_defaults(self) -> None:
        """Default values are set correctly."""
        integration = Integration(**_valid_integration_kwargs())
        assert integration.display_name == ""
        assert integration.description == ""
        assert integration.tags == []
        assert integration.status == IntegrationStatus.ACTIVE
        assert integration.version == 1
        assert integration.secret_version == "v1"
        assert integration.health.status == HealthStatusLevel.UNKNOWN


class TestCreateIntegrationRequest:
    def test_valid_request(self) -> None:
        """CreateIntegrationRequest with all valid fields passes."""
        req = CreateIntegrationRequest(
            name="test-integration",
            type=IntegrationType.SEARCH_PROVIDER,
            auth_method=AuthMethod.BASIC_AUTH,
            credentials={"username": "user", "password": "pass"},
        )
        assert req.name == "test-integration"
        assert req.display_name == ""
        assert req.tags == []

    def test_name_required(self) -> None:
        """Name field is required."""
        with pytest.raises(ValidationError):
            CreateIntegrationRequest(
                type=IntegrationType.INFERENCE_PROVIDER,
                auth_method=AuthMethod.API_KEY,
                credentials={"apiKey": "key123"},
            )

    def test_name_empty_rejected(self) -> None:
        """Empty name is rejected."""
        with pytest.raises(ValidationError):
            CreateIntegrationRequest(
                name="",
                type=IntegrationType.INFERENCE_PROVIDER,
                auth_method=AuthMethod.API_KEY,
                credentials={"apiKey": "key123"},
            )


class TestUpdateIntegrationRequest:
    def test_version_required(self) -> None:
        """UpdateIntegrationRequest requires version field."""
        with pytest.raises(ValidationError):
            UpdateIntegrationRequest(display_name="Updated Name")

    def test_valid_with_version(self) -> None:
        """UpdateIntegrationRequest with version passes."""
        req = UpdateIntegrationRequest(version=2, display_name="Updated")
        assert req.version == 2
        assert req.display_name == "Updated"


class TestRotationConfig:
    def test_defaults(self) -> None:
        """RotationConfig defaults are correct."""
        config = RotationConfig()
        assert config.enabled is False
        assert config.rotation_type == "manual"
        assert config.interval_days == 90
        assert config.reminder_days_before == [14, 7, 3, 1]
        assert config.auto_rotate is False
        assert config.last_rotated_at is None
        assert config.next_rotation_at is None

    def test_interval_days_min_rejected(self) -> None:
        """interval_days below 1 is rejected."""
        with pytest.raises(ValidationError):
            RotationConfig(interval_days=0)

    def test_interval_days_max_rejected(self) -> None:
        """interval_days above 365 is rejected."""
        with pytest.raises(ValidationError):
            RotationConfig(interval_days=366)

    def test_reminder_days_before_max_10(self) -> None:
        """reminder_days_before exceeding 10 items is rejected."""
        with pytest.raises(ValidationError):
            RotationConfig(reminder_days_before=list(range(11)))


# ===========================================================================
# 2. Credential Masking Edge Cases
# ===========================================================================


class TestMaskCredentialValueEdgeCases:
    def test_empty_string(self) -> None:
        """Empty string returns '********'."""
        assert mask_credential_value("") == "********"

    def test_exactly_7_chars(self) -> None:
        """Exactly 7 chars returns '********' (fully masked)."""
        assert mask_credential_value("1234567") == "********"

    def test_exactly_8_chars(self) -> None:
        """Exactly 8 chars returns '********' + last 3."""
        assert mask_credential_value("12345678") == "********678"

    def test_long_value(self) -> None:
        """Long value returns '********' + last 3."""
        value = "a" * 50
        assert mask_credential_value(value) == "********aaa"

    def test_single_char(self) -> None:
        """Single character returns '********'."""
        assert mask_credential_value("x") == "********"


class TestMaskCredentialsMixed:
    def test_mixed_sensitive_non_sensitive(self) -> None:
        """mask_credentials masks sensitive fields, passes through non-sensitive."""
        creds = {
            "username": "admin",
            "password": "supersecretpassword",
            "apiKey": "short",
            "headerName": "X-Api-Key",
        }
        masked = mask_credentials(creds)

        # Non-sensitive fields unchanged
        assert masked["username"] == "admin"
        assert masked["headerName"] == "X-Api-Key"
        # Sensitive fields masked
        assert masked["password"] == "********ord"  # 19 chars >= 8
        assert masked["apiKey"] == "********"  # 5 chars < 8

    def test_original_not_mutated(self) -> None:
        """Original dict is not mutated."""
        creds = {"password": "secret123"}
        original = dict(creds)
        mask_credentials(creds)
        assert creds == original


# ===========================================================================
# 3. SSRF URL Validation
# ===========================================================================


class TestValidateSsrfUrl:
    """(security)"""

    def test_private_ip_10(self) -> None:
        """10.x.x.x private IP is rejected."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("10.0.0.1", 0))],
        ):
            with pytest.raises(InvalidTokenUrlError, match="non-public address"):
                validate_ssrf_url("https://internal.example.com/token")

    def test_private_ip_172_16(self) -> None:
        """172.16.x.x private IP is rejected."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("172.16.0.1", 0))],
        ):
            with pytest.raises(InvalidTokenUrlError, match="non-public address"):
                validate_ssrf_url("https://internal.example.com/token")

    def test_private_ip_192_168(self) -> None:
        """192.168.x.x private IP is rejected."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("192.168.1.1", 0))],
        ):
            with pytest.raises(InvalidTokenUrlError, match="non-public address"):
                validate_ssrf_url("https://internal.example.com/token")

    def test_link_local_169_254(self) -> None:
        """169.254.x.x link-local is rejected."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("169.254.169.254", 0))],
        ):
            with pytest.raises(InvalidTokenUrlError, match="non-public address"):
                validate_ssrf_url("https://metadata.example.com/token")

    def test_localhost_127(self) -> None:
        """127.0.0.1 localhost is rejected."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("127.0.0.1", 0))],
        ):
            with pytest.raises(InvalidTokenUrlError, match="non-public address"):
                validate_ssrf_url("https://localhost/token")

    def test_http_scheme_rejected(self) -> None:
        """HTTP scheme is rejected (must be HTTPS)."""
        with pytest.raises(InvalidTokenUrlError, match="HTTPS"):
            validate_ssrf_url("http://example.com/token")

    def test_empty_url_rejected(self) -> None:
        """Empty URL is rejected."""
        with pytest.raises(InvalidTokenUrlError, match="empty"):
            validate_ssrf_url("")

    def test_valid_https_url(self) -> None:
        """Valid HTTPS URL with public IP is accepted."""
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 0))],
        ):
            validate_ssrf_url("https://api.example.com/oauth/token")


# ===========================================================================
# 4. Schema Validation Per Auth Method
# ===========================================================================


class TestValidateCredentialsSchemaBasicAuth:
    def test_valid(self) -> None:
        """Valid basic_auth credentials pass."""
        validate_credentials_schema(
            AuthMethod.BASIC_AUTH,
            {"username": "admin", "password": "secret123"},
        )

    def test_missing_username(self) -> None:
        """Missing username is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="username"):
            validate_credentials_schema(
                AuthMethod.BASIC_AUTH,
                {"password": "secret123"},
            )

    def test_missing_password(self) -> None:
        """Missing password is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="password"):
            validate_credentials_schema(
                AuthMethod.BASIC_AUTH,
                {"username": "admin"},
            )

    def test_extra_field_rejected(self) -> None:
        """Extra field is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="Unknown"):
            validate_credentials_schema(
                AuthMethod.BASIC_AUTH,
                {"username": "admin", "password": "secret", "extra": "nope"},
            )


class TestValidateCredentialsSchemaApiKey:
    def test_valid_minimal(self) -> None:
        """Valid api_key with only required field passes."""
        validate_credentials_schema(
            AuthMethod.API_KEY,
            {"apiKey": "my-api-key-12345678"},
        )

    def test_valid_with_optional_header_name(self) -> None:
        """Valid api_key with optional headerName passes."""
        validate_credentials_schema(
            AuthMethod.API_KEY,
            {"apiKey": "my-api-key", "headerName": "X-Custom-Key"},
        )

    def test_missing_api_key(self) -> None:
        """Missing apiKey is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="apiKey"):
            validate_credentials_schema(
                AuthMethod.API_KEY,
                {"headerName": "X-Custom-Key"},
            )

    def test_extra_field_rejected(self) -> None:
        """Extra field is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="Unknown"):
            validate_credentials_schema(
                AuthMethod.API_KEY,
                {"apiKey": "key", "unknown": "field"},
            )


class TestValidateCredentialsSchemaAwsIamRole:
    def test_valid_minimal(self) -> None:
        """Valid aws_iam_role with only roleArn passes."""
        validate_credentials_schema(
            AuthMethod.AWS_IAM_ROLE,
            {"roleArn": "arn:aws:iam::123456789012:role/MyRole"},
        )

    def test_valid_with_optional_external_id(self) -> None:
        """Valid aws_iam_role with optional externalId passes."""
        validate_credentials_schema(
            AuthMethod.AWS_IAM_ROLE,
            {"roleArn": "arn:aws:iam::123456789012:role/MyRole", "externalId": "ext-123"},
        )

    def test_missing_role_arn(self) -> None:
        """Missing roleArn is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="roleArn"):
            validate_credentials_schema(
                AuthMethod.AWS_IAM_ROLE,
                {"externalId": "ext-123"},
            )

    def test_extra_field_rejected(self) -> None:
        """Extra field is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="Unknown"):
            validate_credentials_schema(
                AuthMethod.AWS_IAM_ROLE,
                {"roleArn": "arn:aws:iam::123456789012:role/R", "badField": "x"},
            )


class TestValidateCredentialsSchemaOAuth2ClientCredentials:
    def test_valid(self) -> None:
        """Valid oauth2_client_credentials passes."""
        validate_credentials_schema(
            AuthMethod.OAUTH2_CLIENT_CREDENTIALS,
            {
                "clientId": "client-123",
                "clientSecret": "secret-456",
                "tokenUrl": "https://auth.example.com/token",
            },
        )

    def test_missing_client_id(self) -> None:
        """Missing clientId is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="clientId"):
            validate_credentials_schema(
                AuthMethod.OAUTH2_CLIENT_CREDENTIALS,
                {"clientSecret": "secret", "tokenUrl": "https://auth.example.com/token"},
            )

    def test_extra_field_rejected(self) -> None:
        """Extra field is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="Unknown"):
            validate_credentials_schema(
                AuthMethod.OAUTH2_CLIENT_CREDENTIALS,
                {
                    "clientId": "c",
                    "clientSecret": "s",
                    "tokenUrl": "https://x.com/t",
                    "badField": "x",
                },
            )


class TestValidateCredentialsSchemaOAuth2AuthorizationCode:
    def test_valid(self) -> None:
        """Valid oauth2_authorization_code passes."""
        validate_credentials_schema(
            AuthMethod.OAUTH2_AUTHORIZATION_CODE,
            {
                "clientId": "client-123",
                "clientSecret": "secret-456",
                "authorizationUrl": "https://auth.example.com/authorize",
                "tokenUrl": "https://auth.example.com/token",
            },
        )

    def test_missing_token_url(self) -> None:
        """Missing tokenUrl is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="tokenUrl"):
            validate_credentials_schema(
                AuthMethod.OAUTH2_AUTHORIZATION_CODE,
                {
                    "clientId": "c",
                    "clientSecret": "s",
                    "authorizationUrl": "https://auth.example.com/authorize",
                },
            )

    def test_extra_field_rejected(self) -> None:
        """Extra field is rejected."""
        with pytest.raises(InvalidCredentialsSchemaError, match="Unknown"):
            validate_credentials_schema(
                AuthMethod.OAUTH2_AUTHORIZATION_CODE,
                {
                    "clientId": "c",
                    "clientSecret": "s",
                    "authorizationUrl": "https://a.com/a",
                    "tokenUrl": "https://a.com/t",
                    "notAllowed": "x",
                },
            )


# --- Hugging Face inference token (runtime-models-huggingface) ---------------------

_HF_TOKEN = "hf_" + "A1b2C3d4E5" * 3 + "Zz"


class TestHuggingFaceCredentials:
    def test_a_well_formed_token_passes(self):
        from integrations.domain.validation import validate_provider_credentials

        validate_provider_credentials("huggingface", AuthMethod.API_KEY, {"apiKey": _HF_TOKEN})

    @pytest.mark.parametrize(
        "token",
        ["", "hf_short", "hf_" + "a" * 29, "sk-" + "a" * 40, "hf_" + "a" * 30 + "!", " "],
    )
    def test_a_malformed_token_is_refused_without_echoing_it(self, token):
        from integrations.domain.validation import (
            InvalidCredentialsSchemaError,
            validate_provider_credentials,
        )

        with pytest.raises(InvalidCredentialsSchemaError) as exc:
            validate_provider_credentials("huggingface", AuthMethod.API_KEY, {"apiKey": token})
        if token.strip():
            assert token not in str(exc.value)

    @pytest.mark.parametrize("field", ["headerName", "headerPrefix", "endpoint", "baseUrl"])
    def test_no_override_field_is_accepted(self, field):
        from integrations.domain.validation import (
            InvalidCredentialsSchemaError,
            validate_provider_credentials,
        )

        with pytest.raises(InvalidCredentialsSchemaError, match="takes only 'apiKey'"):
            validate_provider_credentials(
                "huggingface", AuthMethod.API_KEY, {"apiKey": _HF_TOKEN, field: "x"}
            )

    def test_only_api_key_auth(self):
        from integrations.domain.validation import (
            InvalidCredentialsSchemaError,
            validate_provider_credentials,
        )

        with pytest.raises(InvalidCredentialsSchemaError, match="requires auth_method 'api_key'"):
            validate_provider_credentials(
                "HuggingFace", AuthMethod.BASIC_AUTH, {"username": "u", "password": "p"}
            )
