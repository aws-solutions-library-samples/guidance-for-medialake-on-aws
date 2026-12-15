"""Security-foundation tests: SSRF hardening, secret tagging/CMK, masking.

Covers:

* **SSRF** — ``validate_ssrf_url`` is IPv6-aware, checks EVERY resolved record,
  and is wired at create/update/rotate (not only at token refresh).
* **Secret tagging** — runtime-created secrets carry the deployment tag set plus tenant /
  integration identity tags, and honour an operator-supplied CMK.
* **Masking** — the opaque ``value`` field of a ``secure_value`` integration is masked.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from integrations.domain.validation import (
    InvalidTokenUrlError,
    mask_credentials,
    validate_credential_urls,
    validate_ssrf_url,
)
from integrations.infra.secrets_gateway import SecretsGateway

# ---------------------------------------------------------------------------
# SSRF
# ---------------------------------------------------------------------------


def _addrinfo(*addresses: str) -> list[tuple]:
    """Build a getaddrinfo-shaped result for the given literal addresses."""
    out = []
    for addr in addresses:
        family = 10 if ":" in addr else 2  # AF_INET6 / AF_INET
        out.append((family, 1, 6, "", (addr, 0)))
    return out


class TestSsrfScheme:
    def test_non_https_rejected(self):
        with pytest.raises(InvalidTokenUrlError, match="HTTPS"):
            validate_ssrf_url("http://example.com/token")

    def test_empty_rejected(self):
        with pytest.raises(InvalidTokenUrlError):
            validate_ssrf_url("")

    def test_missing_hostname_rejected(self):
        with pytest.raises(InvalidTokenUrlError):
            validate_ssrf_url("https:///token")

    def test_unparseable_url_is_a_validation_error_not_a_crash(self):
        """``urlparse`` raises ValueError here; it must surface as a validation error.

        Uncaught this became a 500 rather than the 400 the caller should receive.
        Only genuinely unparseable inputs are asserted: a non-numeric port parses
        fine (``.port`` is never read), and its hostname is still SSRF-checked.
        """
        with pytest.raises(InvalidTokenUrlError, match="could not be parsed"):
            validate_ssrf_url("https://[unclosed")

    def test_ipv6_literal_with_a_port_is_still_range_checked(self):
        """Parsing succeeds, so the loopback host must still be refused."""
        with pytest.raises(InvalidTokenUrlError, match="non-public"):
            validate_ssrf_url("https://[::1]:8443/token")


class TestSsrfIpv4Literals:
    @pytest.mark.parametrize(
        "host",
        [
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",  # IMDS
            "100.64.0.1",  # CGNAT
            "0.0.0.0",
        ],
    )
    def test_private_literal_rejected(self, host):
        with pytest.raises(InvalidTokenUrlError):
            validate_ssrf_url(f"https://{host}/token")

    def test_public_literal_allowed(self):
        assert validate_ssrf_url("https://93.184.216.34/token") == ["93.184.216.34"]


class TestSsrfIpv6:
    """The old ``gethostbyname`` path was IPv4-only — these all bypassed it."""

    @pytest.mark.parametrize(
        "host",
        [
            "[::1]",  # loopback
            "[fc00::1]",  # unique-local
            "[fe80::1]",  # link-local
            "[::ffff:169.254.169.254]",  # IPv4-mapped IMDS
        ],
    )
    def test_private_ipv6_literal_rejected(self, host):
        with pytest.raises(InvalidTokenUrlError):
            validate_ssrf_url(f"https://{host}/token")

    def test_aaaa_only_private_host_rejected(self):
        with patch(
            "integrations.domain.validation.socket.getaddrinfo", return_value=_addrinfo("fc00::5")
        ):
            with pytest.raises(InvalidTokenUrlError):
                validate_ssrf_url("https://internal.example.com/token")


class TestSsrfAllRecordsChecked:
    """A mixed public/private resolution must be refused, not raced."""

    def test_any_private_record_rejects(self):
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=_addrinfo("93.184.216.34", "10.0.0.5"),
        ):
            with pytest.raises(InvalidTokenUrlError):
                validate_ssrf_url("https://split.example.com/token")

    def test_all_public_records_returned_for_pinning(self):
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=_addrinfo("93.184.216.34", "2606:2800::1"),
        ):
            ips = validate_ssrf_url("https://example.com/token")
        assert ips == ["93.184.216.34", "2606:2800::1"]

    def test_dns_failure_rejected(self):
        import socket as _socket

        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            side_effect=_socket.gaierror("nope"),
        ):
            with pytest.raises(InvalidTokenUrlError, match="DNS resolution failed"):
                validate_ssrf_url("https://nx.example.com/token")

    def test_empty_resolution_rejected(self):
        with patch("integrations.domain.validation.socket.getaddrinfo", return_value=[]):
            with pytest.raises(InvalidTokenUrlError):
                validate_ssrf_url("https://void.example.com/token")


class TestCredentialUrlValidation:
    """URL fields are validated wherever credentials enter, not just at refresh."""

    def test_token_url_validated(self):
        with pytest.raises(InvalidTokenUrlError):
            validate_credential_urls({"tokenUrl": "https://169.254.169.254/token"})

    def test_authorization_url_validated(self):
        with pytest.raises(InvalidTokenUrlError):
            validate_credential_urls({"authorizationUrl": "https://127.0.0.1/auth"})

    def test_no_url_fields_is_a_noop(self):
        validate_credential_urls({"apiKey": "sk-123"})

    @pytest.mark.parametrize("bad", [123, ["https://example.com"], {"u": "x"}, True])
    def test_non_string_url_is_rejected_not_skipped(self, bad):
        """A non-string previously fell through the isinstance guard unvalidated."""
        with pytest.raises(InvalidTokenUrlError):
            validate_credential_urls({"tokenUrl": bad})

    def test_empty_url_defers_to_the_schema_check(self):
        """Empty/None is the schema's business (is the field required?), not SSRF's."""
        validate_credential_urls({"tokenUrl": ""})
        validate_credential_urls({"tokenUrl": None})

    def test_public_urls_pass(self):
        with patch(
            "integrations.domain.validation.socket.getaddrinfo",
            return_value=_addrinfo("93.184.216.34"),
        ):
            validate_credential_urls(
                {
                    "tokenUrl": "https://example.com/token",
                    "authorizationUrl": "https://example.com/auth",
                }
            )


# ---------------------------------------------------------------------------
# Secret tagging + CMK
# ---------------------------------------------------------------------------


def _gateway(client: MagicMock, monkeypatch, **env: str) -> SecretsGateway:
    monkeypatch.setenv("STACK_PREFIX", "ml2-dev")
    # Clear the optional settings first: inheriting a CMK or tag set from the ambient
    # environment would make the "no CMK configured" and default-tag assertions pass
    # or fail for reasons unrelated to the test.
    for optional in ("INTEGRATIONS_CMK_ARN", "INTEGRATION_RESOURCE_TAGS"):
        monkeypatch.delenv(optional, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return SecretsGateway(client=client)


class TestSecretTagging:
    def test_tenant_and_integration_tags_applied(self, monkeypatch):
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:aws:secretsmanager:::secret:x"}
        gw = _gateway(client, monkeypatch)

        gw.create_secret(
            tenant_id="t-1",
            integration_id="int-1",
            credentials={"apiKey": "k"},
            integration_type="inference_provider",
        )

        tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert tags["tenant_id"] == "t-1"
        assert tags["integration_id"] == "int-1"
        assert tags["integration_type"] == "inference_provider"

    def test_the_provider_tag_is_applied_when_known(self, monkeypatch):
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        gw = _gateway(client, monkeypatch)

        gw.create_secret(
            tenant_id="t-1",
            integration_id="int-1",
            credentials={},
            integration_type="storage_connector",
            integration_provider="tams",
        )
        tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert tags["integration_type"] == "storage_connector"
        assert tags["integration_provider"] == "tams"

        gw.create_secret(tenant_id="t-1", integration_id="int-2", credentials={})
        tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert "integration_provider" not in tags

    def test_deployment_tags_from_env_are_applied(self, monkeypatch):
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        gw = _gateway(
            client,
            monkeypatch,
            INTEGRATION_RESOURCE_TAGS=json.dumps(
                {"media_lake_env": "dev", "media_lake_resource_prefix": "ml2", "cost_center": "42"}
            ),
        )

        gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})

        tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert tags["media_lake_env"] == "dev"
        assert tags["media_lake_resource_prefix"] == "ml2"
        assert tags["cost_center"] == "42"
        # Identity tags are still present alongside the deployment set.
        assert tags["tenant_id"] == "t-1"

    def test_malformed_tag_env_does_not_block_secret_creation(self, monkeypatch):
        """A tagging problem must never stop a credential being stored."""
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        gw = _gateway(client, monkeypatch, INTEGRATION_RESOURCE_TAGS="{not json")

        arn = gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})

        assert arn == "arn:x"
        tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert tags["tenant_id"] == "t-1"

    def test_tenant_scoped_path_preserved(self, monkeypatch):
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        gw = _gateway(client, monkeypatch)

        gw.create_secret(tenant_id="t-9", integration_id="int-9", credentials={})

        assert client.create_secret.call_args.kwargs["Name"] == "ml2-dev/t-9/integration/int-9"


class TestTagRejectionResilience:
    """A tag Secrets Manager refuses must not cost us the credential."""

    def test_retry_drops_optional_tags_but_keeps_identity_tags(self, monkeypatch):
        """A bad operator tag must not cost the credential OR its identity tags.

        ``tenant_id`` is what a tenant-scoped IAM condition keys on, so
        retrying with no tags at all would store the secret outside that policy —
        trading a lost credential for an unprotected one.
        """
        from botocore.exceptions import ClientError

        client = MagicMock()
        client.create_secret.side_effect = [
            ClientError(
                {"Error": {"Code": "ValidationException", "Message": "invalid tag"}},
                "CreateSecret",
            ),
            {"ARN": "arn:identity-tagged"},
        ]
        gw = _gateway(
            client,
            monkeypatch,
            INTEGRATION_RESOURCE_TAGS=json.dumps({"media_lake_env": "dev", "bad tag!": "x"}),
        )

        arn = gw.create_secret(
            tenant_id="t-1",
            integration_id="int-1",
            credentials={},
            integration_type="pipeline_node",
        )

        assert arn == "arn:identity-tagged"
        assert client.create_secret.call_count == 2
        retry_tags = {t["Key"]: t["Value"] for t in client.create_secret.call_args.kwargs["Tags"]}
        assert retry_tags == {"tenant_id": "t-1", "integration_id": "int-1"}
        # Optional deployment tags are what got dropped.
        assert "media_lake_env" not in retry_tags
        assert client.create_secret.call_args.kwargs["Name"] == "ml2-dev/t-1/integration/int-1"

    def test_second_failure_is_not_degraded_further(self, monkeypatch):
        """If an identity tag is the problem, fail rather than storing untagged."""
        from botocore.exceptions import ClientError

        client = MagicMock()
        client.create_secret.side_effect = ClientError(
            {"Error": {"Code": "ValidationException", "Message": "invalid tag"}}, "CreateSecret"
        )
        gw = _gateway(client, monkeypatch)

        with pytest.raises(ClientError):
            gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})
        assert client.create_secret.call_count == 2

    def test_unrelated_client_error_still_propagates(self, monkeypatch):
        from botocore.exceptions import ClientError

        client = MagicMock()
        client.create_secret.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "nope"}}, "CreateSecret"
        )
        gw = _gateway(client, monkeypatch)

        with pytest.raises(ClientError):
            gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})
        assert client.create_secret.call_count == 1


class TestSecretCmk:
    def test_no_cmk_configured_uses_aws_managed_key(self, monkeypatch):
        """Default deployment supplies no key — KmsKeyId must be omitted entirely."""
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        gw = _gateway(client, monkeypatch)

        gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})

        assert "KmsKeyId" not in client.create_secret.call_args.kwargs

    def test_configured_cmk_is_used(self, monkeypatch):
        client = MagicMock()
        client.create_secret.return_value = {"ARN": "arn:x"}
        key = "arn:aws:kms:us-east-1:123456789012:key/abc-123"
        gw = _gateway(client, monkeypatch, INTEGRATIONS_CMK_ARN=key)

        gw.create_secret(tenant_id="t-1", integration_id="int-1", credentials={})

        assert client.create_secret.call_args.kwargs["KmsKeyId"] == key


# ---------------------------------------------------------------------------
# Masking the opaque secure_value field
# ---------------------------------------------------------------------------


class TestSecureValueMasking:
    def test_value_field_is_masked(self):
        masked = mask_credentials({"value": "super-secret-signing-key"})
        assert masked["value"] != "super-secret-signing-key"
        assert masked["value"].startswith("********")

    def test_short_value_fully_masked(self):
        assert mask_credentials({"value": "abc"})["value"] == "********"
