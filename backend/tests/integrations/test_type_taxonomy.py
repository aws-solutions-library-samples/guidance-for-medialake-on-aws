"""Canonical type taxonomy, secure_value support, and the relabeled check.

* ``ai_provider`` is gone (it and ``inference_provider`` were
  value-identical aliases that had already drifted between backend and UI);
  ``secure_value`` + ``opaque`` exist for sensitive values that are not
  external-system credentials.
* The "test connection" result no longer claims a connection was
  made, because the check only reads the secret from Secrets Manager.
"""

from __future__ import annotations

import pytest

from integrations.domain.models import AuthMethod, IntegrationType
from integrations.domain.validation import (
    AUTH_METHOD_SCHEMAS,
    InvalidCredentialsSchemaError,
    mask_credentials,
    validate_credentials_schema,
    validate_type_auth_method,
)


class TestCanonicalTypeTaxonomy:
    def test_ai_provider_is_removed(self):
        """The alias is gone — one spelling only."""
        assert not hasattr(IntegrationType, "AI_PROVIDER")
        assert "ai_provider" not in {t.value for t in IntegrationType}

    def test_inference_provider_is_canonical(self):
        assert IntegrationType.INFERENCE_PROVIDER.value == "inference_provider"

    def test_secure_value_type_exists(self):
        assert IntegrationType.SECURE_VALUE.value == "secure_value"

    def test_expected_type_vocabulary(self):
        assert {t.value for t in IntegrationType} == {
            "inference_provider",
            "search_provider",
            "storage_connector",
            "pipeline_node",
            "secure_value",
            "notification_channel",
            "custom",
        }


class TestOpaqueAuthMethod:
    def test_opaque_method_exists(self):
        assert AuthMethod.OPAQUE.value == "opaque"

    def test_opaque_schema_registered(self):
        assert AUTH_METHOD_SCHEMAS[AuthMethod.OPAQUE]["required"] == ["value"]

    def test_opaque_requires_a_value(self):
        with pytest.raises(InvalidCredentialsSchemaError):
            validate_credentials_schema(AuthMethod.OPAQUE, {})

    def test_opaque_accepts_a_value(self):
        validate_credentials_schema(AuthMethod.OPAQUE, {"value": "s3cr3t-salt"})

    def test_opaque_rejects_unknown_fields(self):
        with pytest.raises(InvalidCredentialsSchemaError):
            validate_credentials_schema(AuthMethod.OPAQUE, {"value": "x", "apiKey": "sneaky"})

    def test_opaque_value_is_masked(self):
        """A secure_value's payload must never be echoed back verbatim."""
        masked = mask_credentials({"value": "long-signing-key-material"})
        assert masked["value"] != "long-signing-key-material"


class TestCheckResultWording:
    """The result must not imply the external system was contacted."""

    def _run_check(self):
        from unittest.mock import MagicMock

        from integrations.domain.services import IntegrationService

        repo = MagicMock()
        repo.get_by_id.return_value = {
            "integration_id": "int-1",
            "secret_arn": "arn:aws:secretsmanager:::secret:x",
            "status": "active",
        }
        secrets = MagicMock()
        secrets.get_secret_value.return_value = {"apiKey": "k"}
        svc = IntegrationService(
            repository=repo, secrets_gateway=secrets, event_publisher=lambda _e: None
        )
        ctx = MagicMock()
        ctx.tenant_id = "t-1"
        ctx.user_id = "u-1"
        return svc.test_connection(ctx, "int-1"), secrets

    def test_success_message_does_not_claim_a_connection(self):
        result, _ = self._run_check()
        assert result.status == "success"
        assert "Connection successful" not in result.message
        assert "readable" in result.message.lower()

    def test_check_does_not_contact_the_external_system(self):
        """Only Secrets Manager is touched — that is the whole point of the relabel."""
        result, secrets = self._run_check()
        secrets.get_secret_value.assert_called_once()
        assert result.status == "success"


class TestTypeAuthMethodCoupling:
    """``secure_value`` and ``opaque`` only mean anything together.

    Previously the two axes were independent, so contradictory records persisted and
    failed later at resolution time instead of at the point of entry.
    """

    def test_secure_value_with_opaque_is_accepted(self):
        validate_type_auth_method(IntegrationType.SECURE_VALUE, AuthMethod.OPAQUE)

    @pytest.mark.parametrize(
        "method",
        [AuthMethod.API_KEY, AuthMethod.BASIC_AUTH, AuthMethod.AWS_IAM_ROLE],
    )
    def test_secure_value_rejects_connection_auth_methods(self, method):
        with pytest.raises(InvalidCredentialsSchemaError, match="secure_value"):
            validate_type_auth_method(IntegrationType.SECURE_VALUE, method)

    @pytest.mark.parametrize(
        "integration_type",
        [
            IntegrationType.INFERENCE_PROVIDER,
            IntegrationType.SEARCH_PROVIDER,
            IntegrationType.PIPELINE_NODE,
            IntegrationType.CUSTOM,
        ],
    )
    def test_opaque_rejected_for_connection_types(self, integration_type):
        with pytest.raises(InvalidCredentialsSchemaError, match="opaque"):
            validate_type_auth_method(integration_type, AuthMethod.OPAQUE)

    def test_ordinary_pairs_still_pass(self):
        validate_type_auth_method(IntegrationType.INFERENCE_PROVIDER, AuthMethod.API_KEY)
        validate_type_auth_method(IntegrationType.PIPELINE_NODE, AuthMethod.BASIC_AUTH)

    def test_accepts_raw_string_values(self):
        """Callers may pass the enum or its value; both must be handled."""
        validate_type_auth_method("secure_value", "opaque")
        with pytest.raises(InvalidCredentialsSchemaError):
            validate_type_auth_method("secure_value", "api_key")
