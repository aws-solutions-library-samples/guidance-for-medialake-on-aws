"""Unit tests for GET /entities/representations/<id>/provenance.

Covers the provenance acceptance criteria:

- Exact bounded shape: representation → producing NodeRun → pipeline run →
  direct CONSUMED inputs; no recursion.
- Asset-read gate on the keyed representation's asset (deny → 403).
- Per-input access honesty: unreadable inputs → opaque {redacted: true}
  stubs; cardinality honest; never omitted; never a whole-query 403.
- Test executions excluded by default; includeTest=true opts in.
- 404 when the representation is unknown to the graph.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers routes with the resolver
import pytest
from domain.provenance import (
    ProvenanceInput,
    ProvenanceNodeRun,
    ProvenancePipelineRun,
    ProvenanceRepresentation,
    RepresentationProvenance,
)

_TENANT_ID = "tenant-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _make_apigw_event(representation_id: str, query_params: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": f"/entities/representations/{representation_id}/provenance",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"representation_id": representation_id},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": _TENANT_ID, "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _provenance(inputs: list[ProvenanceInput] | None = None) -> RepresentationProvenance:
    return RepresentationProvenance(
        representation=ProvenanceRepresentation(
            representation_id="rep-1",
            asset_id="asset-1",
            purposes=["viewing_proxy"],
        ),
        produced_by=ProvenanceNodeRun(
            node_run_id="nr-001",
            node_id="transcode-video",
            node_version="2.1.0",
            node_instance_id="ni-1",
            status="succeeded",
            started_at="2026-07-13T10:15:00Z",
            completed_at="2026-07-13T10:15:48Z",
        ),
        pipeline_run=ProvenancePipelineRun(
            pipeline_run_id="pr-001",
            pipeline_id="pl-1",
            manifest_digest="sha256:" + "ab" * 32,
            pipeline_version="12",
        ),
        inputs=inputs if inputs is not None else [],
    )


def _ctx(permissions: list[str] | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = _TENANT_ID
    ctx.user_id = "user-123"
    perms = permissions if permissions is not None else ["assets:read"]
    ctx.has_permission.side_effect = lambda p: p in perms
    return ctx


def _invoke(event, lambda_context):
    response = api.handler.handler(event, lambda_context)
    return response["statusCode"], json.loads(response["body"])


class TestProvenanceShape:
    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_returns_exact_bounded_shape(self, mock_gateway, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_gateway.get_representation_provenance.return_value = _provenance(
            inputs=[ProvenanceInput(representation_id="rep-in", asset_id="asset-2")]
        )

        status, body = _invoke(_make_apigw_event("rep-1"), lambda_context)

        assert status == 200
        data = body["data"]
        assert data["representation"]["representationId"] == "rep-1"
        assert data["producedBy"]["nodeRunId"] == "nr-001"
        assert data["producedBy"]["nodeId"] == "transcode-video"
        assert data["producedBy"]["nodeVersion"] == "2.1.0"
        assert data["pipelineRun"]["pipelineRunId"] == "pr-001"
        assert data["pipelineRun"]["pipelineId"] == "pl-1"
        assert data["inputs"] == [
            {
                "redacted": False,
                "representationId": "rep-in",
                "assetId": "asset-2",
            }
        ]
        # Test executions excluded by default.
        mock_gateway.get_representation_provenance.assert_called_once_with(
            "rep-1", tenant_id=_TENANT_ID, include_test=False
        )

    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_include_test_opt_in(self, mock_gateway, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_gateway.get_representation_provenance.return_value = _provenance()

        status, _ = _invoke(_make_apigw_event("rep-1", {"includeTest": "true"}), lambda_context)

        assert status == 200
        mock_gateway.get_representation_provenance.assert_called_once_with(
            "rep-1", tenant_id=_TENANT_ID, include_test=True
        )

    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_unknown_representation_returns_404(self, mock_gateway, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_gateway.get_representation_provenance.return_value = None

        status, _ = _invoke(_make_apigw_event("rep-missing"), lambda_context)
        assert status == 404


class TestAccessControl:
    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_denied_keyed_asset_returns_403(self, mock_gateway, mock_ctx, lambda_context):
        mock_ctx.return_value = _ctx(permissions=[])  # no assets:read
        mock_gateway.get_representation_provenance.return_value = _provenance()

        status, body = _invoke(_make_apigw_event("rep-1"), lambda_context)
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_unreadable_inputs_are_redacted_stubs_with_honest_cardinality(
        self, mock_gateway, mock_ctx, lambda_context
    ):
        ctx = _ctx()
        # Keyed asset readable, but asset-3 denied per-input.
        ctx.has_permission.side_effect = lambda p: p == "assets:read"
        mock_ctx.return_value = ctx

        provenance = _provenance(
            inputs=[
                ProvenanceInput(representation_id="rep-in-1", asset_id="asset-2"),
                # Unknown owning asset → fail closed → redacted stub.
                ProvenanceInput(representation_id="rep-in-2", asset_id=""),
                ProvenanceInput(representation_id="rep-in-3", asset_id="asset-4"),
            ]
        )
        mock_gateway.get_representation_provenance.return_value = provenance

        with patch(
            "api.routes.provenance.can_read_asset",
            side_effect=lambda _ctx, asset_id: asset_id in {"asset-1", "asset-2", "asset-4"},
        ):
            status, body = _invoke(_make_apigw_event("rep-1"), lambda_context)

        assert status == 200
        inputs = body["data"]["inputs"]
        # Cardinality honest: 3 in, 3 out — the unreadable one never omitted.
        assert len(inputs) == 3
        assert inputs[0]["redacted"] is False
        assert inputs[1] == {"redacted": True}
        assert inputs[2]["redacted"] is False
        # The redacted stub is opaque — no identity fields leak.
        assert set(inputs[1].keys()) == {"redacted"}

    @patch("api.routes.provenance.get_current_context")
    @patch("api.routes.provenance._gateway")
    def test_all_inputs_unreadable_is_not_a_whole_query_403(
        self, mock_gateway, mock_ctx, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        provenance = _provenance(
            inputs=[ProvenanceInput(representation_id="rep-in", asset_id="asset-secret")]
        )
        mock_gateway.get_representation_provenance.return_value = provenance

        with patch(
            "api.routes.provenance.can_read_asset",
            side_effect=lambda _ctx, asset_id: asset_id == "asset-1",
        ):
            status, body = _invoke(_make_apigw_event("rep-1"), lambda_context)

        assert status == 200
        assert body["data"]["inputs"] == [{"redacted": True}]


class TestDomainRedaction:
    def test_redact_inputs_preserves_order_and_cardinality(self):
        from domain.provenance import redact_inputs

        inputs = [
            ProvenanceInput(representation_id="a", asset_id="asset-a"),
            ProvenanceInput(representation_id="b", asset_id="asset-b"),
            ProvenanceInput(representation_id="c", asset_id=""),
        ]
        honest = redact_inputs(inputs, lambda asset_id: asset_id == "asset-a")
        assert len(honest) == 3
        assert honest[0].redacted is False
        assert honest[1].redacted is True
        assert honest[1].representation_id == ""
        assert honest[2].redacted is True  # unknown asset → fail closed
