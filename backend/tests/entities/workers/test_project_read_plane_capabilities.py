"""Unit tests for the read-plane worker's capabilities cold-path read.

The gateway degrades to ``None`` on EVERY failure shape (no endpoint config,
transport error, non-2xx, malformed body) so the caller keeps the existing
ASSETPRED# row — unavailability never erases an authoritative set. The happy
path returns the ``data`` body and sends the entity-service SigV4 identity
headers with an explicit tenant.

"""

from unittest.mock import MagicMock, patch

import pytest
from workers.project_read_plane import capabilities_gateway

_TENANT_ID = "tenant-abc"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")


def _response(status_code: int = 200, data: object = None) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = {"data": data}
    return response


class TestFetchCapabilitiesDocument:
    @patch("infra.sigv4.signed_request")
    def test_happy_path_returns_data_with_service_identity(self, mock_request):
        document = {"resolvableTypes": {"asset": {"keys": {}}}}
        mock_request.return_value = _response(200, document)

        result = capabilities_gateway.fetch_capabilities_document(_TENANT_ID)

        assert result == document
        args, kwargs = mock_request.call_args
        assert args == ("GET", "https://api.example.com/v1/schemas/capabilities")
        assert kwargs["headers"] == {
            "X-Tenant-ID": _TENANT_ID,
            "X-Source-Service": "entity-service",
        }

    def test_missing_endpoint_config_returns_none(self, monkeypatch):
        monkeypatch.delenv("PLATFORM_API_BASE_URL")

        assert capabilities_gateway.fetch_capabilities_document(_TENANT_ID) is None

    @patch("infra.sigv4.signed_request")
    def test_transport_error_returns_none(self, mock_request):
        mock_request.side_effect = ConnectionError("boom")

        assert capabilities_gateway.fetch_capabilities_document(_TENANT_ID) is None

    @patch("infra.sigv4.signed_request")
    def test_non_2xx_returns_none(self, mock_request):
        mock_request.return_value = _response(403)

        assert capabilities_gateway.fetch_capabilities_document(_TENANT_ID) is None

    @patch("infra.sigv4.signed_request")
    def test_malformed_body_returns_none(self, mock_request):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"data": "not-a-dict"}
        mock_request.return_value = response

        assert capabilities_gateway.fetch_capabilities_document(_TENANT_ID) is None
