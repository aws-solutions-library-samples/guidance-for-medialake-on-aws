"""Unit tests for the SigV4 Nodes catalog client.

Covers: fail-closed behaviour on unreachable catalog / 5xx / malformed
payloads / missing endpoint, 404 → NodeNotFoundError, circuit breaker
integration, snake_case normalization, and the design-time resolution
helper used by save/validate/canvas.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests
from infra.catalog_client import (
    CatalogNodeDefinition,
    CatalogUnavailableError,
    NodeNotFoundError,
    NodesCatalogClient,
    resolve_definitions_for_validation,
)

ENDPOINT = "https://api.example.com/v1"


def _response(status_code: int, body: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = body
    return resp


def _client(**kwargs) -> NodesCatalogClient:
    return NodesCatalogClient(endpoint=ENDPOINT, **kwargs)


class TestFailClosed:
    def test_missing_endpoint_raises(self, monkeypatch):
        monkeypatch.delenv("NODES_SERVICE_URL", raising=False)
        client = NodesCatalogClient(endpoint="")
        with pytest.raises(CatalogUnavailableError):
            client.get_node("s3-copy")

    def test_network_error_raises(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            side_effect=requests.ConnectionError("boom"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.get_node("s3-copy")

    def test_timeout_raises(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            side_effect=requests.Timeout("timed out"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.list_nodes()

    def test_5xx_raises(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(503, "unavailable"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.get_node("s3-copy")

    def test_non_200_non_404_raises(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(403, "forbidden"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.get_node("s3-copy")

    def test_malformed_json_raises(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(200, "<html>not json</html>"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.get_node("s3-copy")

    def test_validate_node_exists_propagates_unavailable(self):
        """Absence of proof is not proof of absence — unreachable raises."""
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            side_effect=requests.ConnectionError("down"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.validate_node_exists("s3-copy")


class TestNotFound:
    def test_404_raises_node_not_found(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(404, '{"error": "not found"}'),
        ):
            with pytest.raises(NodeNotFoundError) as exc_info:
                client.get_node("ghost-node")
        assert exc_info.value.node_id == "ghost-node"

    def test_validate_node_exists_false_on_404(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(404, "{}"),
        ):
            assert client.validate_node_exists("ghost-node") is False

    def test_version_pinned_path(self):
        client = _client()
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(200, '{"data": {"nodeId": "s3-copy"}}'),
        ) as mock_req:
            client.get_node("s3-copy", "1.2.0")
        url = mock_req.call_args[0][1]
        assert url == f"{ENDPOINT}/nodes/s3-copy/versions/1.2.0"


class TestSourceServiceHeader:
    """The catalog client must name itself to the shared custom authorizer.

    A REQUEST authorizer has no ``identity.userArn``, so the authorizer resolves
    the calling service from ``X-Source-Service`` → ``SERVICE#pipelines-api``.
    Without it, the signed request 401s (regression: golden-path seed failed with
    'HTTP 401 from catalog' because the header was absent).
    """

    def test_signed_request_sets_source_service_header(self):
        captured = {}

        def _fake_request(method, url, headers=None, data=None, timeout=None):
            captured.update(headers or {})
            return _response(200, '{"data": {"nodeId": "s3-copy"}}')

        # Patch transport + credentials so signing runs against the real headers.
        with (
            patch("infra.catalog_client.requests.request", side_effect=_fake_request),
            patch("infra.catalog_client.botocore.session.Session") as mock_session,
        ):
            creds = MagicMock()
            creds.access_key = "AKIA_TEST"
            creds.secret_key = "secret"
            creds.token = None
            mock_session.return_value.get_credentials.return_value = creds
            _client().get_node("s3-copy")

        assert captured.get("X-Source-Service") == "pipelines-api"
        # The header must be inside the SigV4 SignedHeaders list, not just sent.
        auth = captured.get("Authorization", "")
        assert "x-source-service" in auth.lower(), (
            f"X-Source-Service must be signed; SignedHeaders was: {auth}"
        )


class TestTenantHeader:
    """The catalog client must scope itself to the caller's tenant.

    The authorizer's IAM strategy requires ``X-Tenant-ID`` and denies a service
    call that omits it — it no longer defaults an absent tenant to the reserved
    ``system`` partition. Regression: every node-catalog read 403'd, which this
    client reports as ``CatalogUnavailableError`` and the route surfaces as a
    503 ``nodes-catalog``, so the symptom looked like catalog downtime rather
    than a missing header. That is what broke deploy-time pipeline hydration.
    """

    @staticmethod
    def _capture(tenant: str) -> dict:
        captured: dict = {}

        def _fake_request(method, url, headers=None, data=None, timeout=None):
            captured.update(headers or {})
            return _response(200, '{"data": {"nodeId": "s3-copy"}}')

        with (
            patch("infra.catalog_client.requests.request", side_effect=_fake_request),
            patch("infra.catalog_client.botocore.session.Session") as mock_session,
            patch("infra.catalog_client._current_tenant_id", return_value=tenant),
        ):
            creds = MagicMock()
            creds.access_key = "AKIA_TEST"
            creds.secret_key = "secret"
            creds.token = None
            mock_session.return_value.get_credentials.return_value = creds
            _client().get_node("s3-copy")
        return captured

    def test_tenant_header_is_sent_and_signed(self):
        captured = self._capture("t-123")
        assert captured.get("X-Tenant-ID") == "t-123"
        auth = captured.get("Authorization", "")
        assert "x-tenant-id" in auth.lower(), (
            f"X-Tenant-ID must be signed or the authorizer ignores it; got: {auth}"
        )

    def test_absent_tenant_omits_the_header_rather_than_forging_one(self):
        """Never substitute a placeholder — a reserved id would be refused anyway."""
        captured = self._capture("")
        assert "X-Tenant-ID" not in captured

    def test_explicit_tenant_overrides_the_request_context(self):
        from infra.catalog_client import _signed_request

        captured: dict = {}

        def _fake_request(method, url, headers=None, data=None, timeout=None):
            captured.update(headers or {})
            return _response(200, "{}")

        with (
            patch("infra.catalog_client.requests.request", side_effect=_fake_request),
            patch("infra.catalog_client.botocore.session.Session") as mock_session,
            patch("infra.catalog_client._current_tenant_id", return_value="from-context"),
        ):
            creds = MagicMock()
            creds.access_key = "AKIA_TEST"
            creds.secret_key = "secret"
            creds.token = None
            mock_session.return_value.get_credentials.return_value = creds
            _signed_request("GET", f"{ENDPOINT}/nodes", tenant_id="explicit-tenant")

        assert captured.get("X-Tenant-ID") == "explicit-tenant"

    def test_missing_request_context_is_not_an_error(self):
        """Worker paths have no request context; resolution must not raise."""
        from infra.catalog_client import _current_tenant_id

        assert _current_tenant_id() == ""


class TestNormalization:
    def test_camel_case_normalized_to_snake(self):
        client = _client()
        body = (
            '{"data": {"nodeId": "s3-copy", "executionPattern": "lambda",'
            ' "lambdaProfile": "HEAVY", "defaultTimeoutSeconds": 120}}'
        )
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(200, body),
        ):
            node = client.get_node("s3-copy")
        assert node["node_id"] == "s3-copy"
        assert node["execution_pattern"] == "lambda"
        assert node["lambda_profile"] == "HEAVY"
        assert node["default_timeout_seconds"] == 120

    def test_the_config_schema_is_kept_as_sent(self):
        """Its keys are setting names and schema keywords, not wire fields (PIPE_035)."""
        client = _client()
        body = (
            '{"data": {"nodeId": "analyze-image", "configSchema": {"type": "object",'
            ' "properties": {"maxTokens": {"type": "number", "exclusiveMinimum": 0}},'
            ' "required": ["maxTokens"]}}}'
        )
        with patch("infra.catalog_client._signed_request", return_value=_response(200, body)):
            node = client.get_node("analyze-image")
        schema = node["config_schema"]
        assert list(schema["properties"]) == ["maxTokens"]
        assert schema["properties"]["maxTokens"] == {"type": "number", "exclusiveMinimum": 0}
        assert "configSchema" not in node

    def test_list_nodes_items_envelope(self):
        client = _client()
        body = '{"data": {"items": [{"nodeId": "a"}, {"nodeId": "b"}]}}'
        with patch(
            "infra.catalog_client._signed_request",
            return_value=_response(200, body),
        ):
            nodes = client.list_nodes()
        assert len(nodes) == 2


class TestCircuitBreaker:
    def test_open_circuit_raises_unavailable(self):
        from shared_utilities.resilience import CircuitBreaker, CircuitBreakerConfig

        breaker = CircuitBreaker(
            "test-catalog", CircuitBreakerConfig(failure_threshold=1, recovery_timeout_seconds=300)
        )
        client = _client(breaker=breaker)
        with patch(
            "infra.catalog_client._signed_request",
            side_effect=requests.ConnectionError("down"),
        ):
            with pytest.raises(CatalogUnavailableError):
                client.get_node("s3-copy")
            # Circuit is now open — the second call fails fast without I/O.
            with pytest.raises(CatalogUnavailableError) as exc_info:
                client.get_node("s3-copy")
        assert "circuit breaker open" in str(exc_info.value)


class TestCatalogNodeDefinition:
    def test_connections_attribute_view(self):
        raw = {
            "node_id": "s3-copy",
            "connections": {
                "inputs": [
                    {"name": "in", "kinds": ["any"], "required": True, "max_connections": 1}
                ],
                "outputs": [{"name": "out", "kinds": ["reference"]}],
            },
        }
        defn = CatalogNodeDefinition(raw)
        assert defn["node_id"] == "s3-copy"
        assert defn.connections is not None
        assert defn.connections.inputs[0].name == "in"
        assert defn.connections.inputs[0].max_connections == 1
        # `types` is derived from kinds (+ shape), never authored: the handle above
        # declares kinds=['reference'], so the mirror reads ['reference'].
        assert defn.connections.outputs[0].types == ["reference"]

    def test_no_connections_yields_none(self):
        assert CatalogNodeDefinition({"node_id": "x"}).connections is None

    def test_dynamic_outputs_view_camel_case_wire(self):
        """The live catalog serializes camelCase (`dynamicOutputs`) — the view
        must surface it as `dynamic_outputs` with the shapes
        `_resolve_dynamic_output_handle` reads, or every conditional-branch
        `branch_*` edge fails save/validate with PIPE_011 (the regression
        this pins)."""
        raw = {
            "node_id": "conditional-branch",
            "connections": {
                "inputs": [{"name": "input", "kinds": ["any"]}],
                "outputs": [{"name": "default", "kinds": ["any"]}],
                "dynamicOutputs": {
                    "enabled": True,
                    "mode": "field_driven",
                    "sourceField": "branches",
                    "staticOutputs": ["default"],
                    "outputTemplate": {"namePrefix": "branch_", "kinds": ["any"]},
                },
            },
        }
        defn = CatalogNodeDefinition(raw)
        dyn = defn.connections.dynamic_outputs
        assert dyn is not None and dyn.enabled
        assert dyn.static_outputs == ["default"]
        assert dyn.output_template.name_prefix == "branch_"
        assert dyn.output_template.types == ["any"]

    def test_dynamic_outputs_view_snake_case(self):
        raw = {
            "node_id": "conditional-branch",
            "connections": {
                "inputs": [],
                "outputs": [],
                "dynamic_outputs": {
                    "enabled": True,
                    "static_outputs": ["default"],
                    "output_template": {"name_prefix": "branch_", "kinds": ["any"]},
                },
            },
        }
        dyn = CatalogNodeDefinition(raw).connections.dynamic_outputs
        assert dyn is not None and dyn.enabled
        assert dyn.output_template.name_prefix == "branch_"

    def test_branch_handle_resolves_through_validation(self):
        """End-to-end through the domain resolver: a `branch_*` source handle
        on a camelCase catalog definition must resolve (no PIPE_011)."""
        from domain.validation import _resolve_dynamic_output_handle

        raw = {
            "connections": {
                "inputs": [],
                "outputs": [{"name": "default", "kinds": ["any"]}],
                "dynamicOutputs": {
                    "enabled": True,
                    "staticOutputs": ["default"],
                    "outputTemplate": {"namePrefix": "branch_", "kinds": ["any"]},
                },
            }
        }
        conn = CatalogNodeDefinition(raw).connections
        resolved = _resolve_dynamic_output_handle(conn, "branch_unmatched")
        assert resolved is not None
        assert resolved.name == "branch_unmatched"


class TestResolveDefinitionsForValidation:
    def test_partitions_known_and_unknown(self):
        client = MagicMock()

        def _get_node(node_id, version=None):
            if node_id == "ghost":
                raise NodeNotFoundError(node_id, version)
            return {"node_id": node_id, "connections": {}}

        client.get_node.side_effect = _get_node
        definitions, known = resolve_definitions_for_validation({"s3-copy", "ghost"}, client=client)
        assert known == {"s3-copy"}
        assert set(definitions) == {"s3-copy"}

    def test_unreachable_catalog_propagates(self):
        client = MagicMock()
        client.get_node.side_effect = CatalogUnavailableError("down")
        with pytest.raises(CatalogUnavailableError):
            resolve_definitions_for_validation({"s3-copy"}, client=client)

    def test_version_pins_forwarded(self):
        client = MagicMock()
        client.get_node.return_value = {"node_id": "s3-copy"}
        resolve_definitions_for_validation({"s3-copy"}, {"s3-copy": "2.0.0"}, client=client)
        client.get_node.assert_called_once_with("s3-copy", "2.0.0")


class TestListVersionsForResolution:
    """Range resolution (R8) never chooses a deprecated version."""

    BODY = (
        '{"data": {"items": ['
        '{"version": "1.2.5", "deprecated": true},'
        '{"version": "1.2.4"},'
        '{"version": "1.1.0", "deprecated": false}'
        "]}}"
    )

    def test_deprecated_versions_are_excluded_by_default(self):
        with patch("infra.catalog_client._signed_request", return_value=_response(200, self.BODY)):
            assert _client().list_versions("s3-copy") == ["1.2.4", "1.1.0"]

    def test_deprecated_versions_can_be_asked_for(self):
        with patch("infra.catalog_client._signed_request", return_value=_response(200, self.BODY)):
            assert _client().list_versions("s3-copy", include_deprecated=True) == [
                "1.2.5",
                "1.2.4",
                "1.1.0",
            ]
