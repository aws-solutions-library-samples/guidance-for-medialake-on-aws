"""Unit tests for the update-entity-metadata pipeline node.

Tests:
(a) versioned write via MetadataWriteClient → PATCH
    /v1/entities/{id}/metadata/{ns} carrying createdByRunId = node_run_id
(b) {metaVersion, alias} surfaced on step output; review holds visible
(c) writeModeOverride / confidence / complianceStatus carried in body
(d) no execution-mode claim ever sent
(e) entityId resolution fallbacks (config → detail.entity_id → entity_id)
(f) sourcePath extraction + merge over static
(g) missing namespace / empty payload → ValueError
(h) fail_on_invalid true→raises, false→records rejection in output
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler
from node_middleware.metadata_write import MetadataWriteRejected, MetadataWriteUnavailable

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeHttpResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


def _write_ok_body(meta_version: int = 5, alias: str = "production", **extra) -> dict:
    return {
        "data": {
            "entityId": "ent-001",
            "metaVersion": meta_version,
            "alias": alias,
            "complianceStatus": "compliant",
            "validationErrors": [],
            "effectiveWriteMode": extra.get("effectiveWriteMode", "direct"),
            "gateReason": extra.get("gateReason", "direct"),
            "provenanceVerified": True,
        }
    }


@dataclass
class FakeHttpClient:
    response: FakeHttpResponse = field(
        default_factory=lambda: FakeHttpResponse(200, _write_ok_body())
    )
    patch_calls: list = field(default_factory=list)

    def patch(self, endpoint: str, json: dict | None = None, **kwargs: Any) -> FakeHttpResponse:  # noqa: A002
        self.patch_calls.append({"endpoint": endpoint, "json": json, **kwargs})
        return self.response


@dataclass
class FakeNodeContext:
    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "update-entity-metadata"
    instance_id: str = "n_update_entity_meta"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-77"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


@pytest.fixture(autouse=True)
def _service_urls(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://entity-service.test")


def make_ctx(config: dict, http=None) -> FakeNodeContext:
    return FakeNodeContext(http=http or FakeHttpClient(), config=config, logger=MagicMock())


def make_inputs(data: dict | None = None) -> FakeNodeInput:
    return FakeNodeInput(data=data if data is not None else {"entity_id": "ent-001"})


BASE_CONFIG = {
    "entityId": "ent-001",
    "namespace": "person-core",
    "metadata": {"birthplace": "Oslo"},
}


# ---------------------------------------------------------------------------
# (a) the versioned write
# ---------------------------------------------------------------------------


class TestVersionedWrite:
    def test_calls_entity_endpoint_with_value(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, make_inputs())

        assert len(http.patch_calls) == 1
        call = http.patch_calls[0]
        # E1 route shape: ONE write route, namespace in the body.
        assert call["endpoint"] == "https://entity-service.test/v1/entities/ent-001/metadata"
        assert call["json"]["namespace"] == "person-core"
        assert call["json"]["value"] == {"birthplace": "Oslo"}

    def test_created_by_run_id_is_node_run_id(self):
        """CreatedByRunId == ctx.node_run_id, stamped by the client."""
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert http.patch_calls[0]["json"]["createdByRunId"] == "nr-run-77"

    def test_no_execution_mode_claim_in_body(self):
        """Adversarial F1: the node never sends an execution-mode field."""
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, make_inputs())
        body = json.dumps(http.patch_calls[0]["json"])
        assert "executionMode" not in body
        assert "execution_mode" not in body

    def test_producer_signals_and_override_carried(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                **BASE_CONFIG,
                "confidence": 0.87,
                "complianceStatus": "compliant",
                "writeModeOverride": "gated",
            },
            http=http,
        )
        handler.__wrapped__(ctx, make_inputs())
        body = http.patch_calls[0]["json"]
        assert body["confidence"] == 0.87
        assert body["complianceStatus"] == "compliant"
        assert body["writeModeOverride"] == "gated"


# ---------------------------------------------------------------------------
# (b) step output
# ---------------------------------------------------------------------------


class TestStepOutput:
    def test_output_surfaces_meta_version_and_alias(self):
        http = FakeHttpClient(FakeHttpResponse(200, _write_ok_body(5, "production")))
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        result = handler.__wrapped__(ctx, make_inputs())

        assert result.data["entity_id"] == "ent-001"
        updated = result.data["metadata_updated"]
        assert updated["namespace"] == "person-core"
        assert updated["meta_version"] == 5
        assert updated["alias"] == "production"
        assert updated["held_candidate"] is False

    def test_review_hold_visible_on_step_output(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                200,
                _write_ok_body(
                    2, "candidate", effectiveWriteMode="review", gateReason="review_hold"
                ),
            )
        )
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        result = handler.__wrapped__(ctx, make_inputs())

        updated = result.data["metadata_updated"]
        assert updated["alias"] == "candidate"
        assert updated["held_candidate"] is True
        assert updated["effective_write_mode"] == "review"
        assert updated["gate_reason"] == "review_hold"


# ---------------------------------------------------------------------------
# (e) entityId resolution
# ---------------------------------------------------------------------------


class TestEntityIdResolution:
    def _endpoint_entity(self, http: FakeHttpClient) -> str:
        return http.patch_calls[0]["endpoint"].split("/v1/entities/")[1].split("/")[0]

    def test_config_takes_precedence(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG, entityId="ent-config"), http=http)
        handler.__wrapped__(ctx, make_inputs({"entity_id": "ent-inputs"}))
        assert self._endpoint_entity(http) == "ent-config"

    def test_fallback_to_detail_entity_id(self):
        http = FakeHttpClient()
        cfg = {k: v for k, v in BASE_CONFIG.items() if k != "entityId"}
        ctx = make_ctx(cfg, http=http)
        handler.__wrapped__(ctx, make_inputs({"detail": {"entity_id": "ent-detail"}}))
        assert self._endpoint_entity(http) == "ent-detail"

    def test_fallback_to_data_entity_id(self):
        http = FakeHttpClient()
        cfg = {k: v for k, v in BASE_CONFIG.items() if k != "entityId"}
        ctx = make_ctx(cfg, http=http)
        handler.__wrapped__(ctx, make_inputs({"entity_id": "ent-data"}))
        assert self._endpoint_entity(http) == "ent-data"

    def test_missing_everywhere_raises(self):
        cfg = {k: v for k, v in BASE_CONFIG.items() if k != "entityId"}
        ctx = make_ctx(cfg)
        with pytest.raises(ValueError, match="entity_id|entityId"):
            handler.__wrapped__(ctx, make_inputs({}))


# ---------------------------------------------------------------------------
# (f) sourcePath extraction
# ---------------------------------------------------------------------------


class TestSourcePathExtraction:
    def test_source_path_merged_over_static(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                **BASE_CONFIG,
                "metadata": {"birthplace": "Oslo", "occupation": "director"},
                "sourcePath": "analysis.person",
            },
            http=http,
        )
        inputs = make_inputs(
            {
                "entity_id": "ent-001",
                "analysis": {"person": {"birthplace": "Bergen", "awards": 3}},
            }
        )
        handler.__wrapped__(ctx, inputs)

        value = http.patch_calls[0]["json"]["value"]
        assert value["birthplace"] == "Bergen"  # sourcePath overrides static
        assert value["awards"] == 3
        assert value["occupation"] == "director"  # static kept

    def test_source_path_missing_uses_static_only(self):
        http = FakeHttpClient()
        ctx = make_ctx({**BASE_CONFIG, "sourcePath": "missing.path"}, http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert http.patch_calls[0]["json"]["value"] == {"birthplace": "Oslo"}


# ---------------------------------------------------------------------------
# (g) config validation
# ---------------------------------------------------------------------------


class TestConfigValidation:
    def test_missing_namespace_raises(self):
        cfg = {k: v for k, v in BASE_CONFIG.items() if k != "namespace"}
        ctx = make_ctx(cfg)
        with pytest.raises(ValueError, match="namespace"):
            handler.__wrapped__(ctx, make_inputs())

    def test_empty_payload_raises(self):
        ctx = make_ctx({"entityId": "ent-001", "namespace": "person-core"})
        with pytest.raises(ValueError, match="[Ee]mpty metadata"):
            handler.__wrapped__(ctx, make_inputs())


# ---------------------------------------------------------------------------
# (h) fail_on_invalid
# ---------------------------------------------------------------------------


def _rejection_response() -> FakeHttpResponse:
    return FakeHttpResponse(
        422,
        {
            "data": None,
            "error": {
                "code": "ENTITY_VALIDATION_FAILED",
                "message": "Schema violation",
                "validationErrors": [{"field": "birthplace", "error": "type"}],
            },
        },
    )


class TestFailOnInvalid:
    def test_default_true_raises(self):
        http = FakeHttpClient(_rejection_response())
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        with pytest.raises(MetadataWriteRejected):
            handler.__wrapped__(ctx, make_inputs())

    def test_false_records_rejection_in_output(self):
        http = FakeHttpClient(_rejection_response())
        ctx = make_ctx({**BASE_CONFIG, "fail_on_invalid": False}, http=http)
        result = handler.__wrapped__(ctx, make_inputs())

        updated = result.data["metadata_updated"]
        assert updated["compliance_status"] == "invalid"
        assert updated["meta_version"] is None
        assert updated["alias"] is None
        assert updated["held_candidate"] is False
        assert len(updated["validation_errors"]) > 0


class TestNamespaceRefusals:
    """``fail_on_invalid: false`` absorbs a VALUE rejection only."""

    @pytest.mark.parametrize(
        "code",
        [
            "METADATA_NAMESPACE_NOT_GOVERNED",
            "METADATA_NAMESPACE_NO_USABLE_MAJOR",
            "METADATA_NAMESPACE_WRONG_SCOPE",
        ],
    )
    @pytest.mark.parametrize("fail_on_invalid", [True, False])
    def test_a_namespace_refusal_always_fails_the_step(self, code, fail_on_invalid):
        http = FakeHttpClient(
            FakeHttpResponse(
                422,
                {
                    "error": {
                        "code": code,
                        "message": "the namespace has no usable block",
                        "details": [{"field": "person-core", "message": "no block"}],
                    }
                },
            )
        )
        ctx = make_ctx({**BASE_CONFIG, "fail_on_invalid": fail_on_invalid}, http=http)
        with pytest.raises(MetadataWriteRejected) as raised:
            handler.__wrapped__(ctx, make_inputs())
        assert raised.value.error_code == code

    @pytest.mark.parametrize("fail_on_invalid", [True, False])
    def test_a_503_is_raised_for_retry_whatever_fail_on_invalid_says(self, fail_on_invalid):
        http = FakeHttpClient(
            FakeHttpResponse(503, {"error": {"code": "SCHEMA_UNAVAILABLE", "message": "down"}})
        )
        ctx = make_ctx({**BASE_CONFIG, "fail_on_invalid": fail_on_invalid}, http=http)
        with pytest.raises(MetadataWriteUnavailable):
            handler.__wrapped__(ctx, make_inputs())


class TestContributions:
    """1.1.0: the entity write records every model call that produced the value."""

    def test_upstream_contributions_ride_the_write(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        inputs = make_inputs()
        inputs.data.update(
            {
                "provider": {"id": "bedrock", "modelId": "anthropic.claude"},
                "diagnostics": {"promptVersion": 2, "invocationId": "inv-9"},
                "generation": {
                    "invocationId": "inv-9",
                    "model": {
                        "kind": "model",
                        "id": "mdl",
                        "coordinate": "bedrock/anthropic.claude",
                        "nameAtWrite": "Claude",
                    },
                    "prompt": {
                        "kind": "prompt",
                        "id": "01M3SUMMARY",
                        "version": 2,
                        "nameAtWrite": "Entity Summary",
                    },
                },
            }
        )
        handler.__wrapped__(ctx, inputs)
        body = http.patch_calls[0]["json"]
        assert "generatedBy" not in body
        [c] = body["contributions"]
        assert c["invocationId"] == "inv-9" and c["hops"] == 1
        assert c["prompt"]["nameAtWrite"] == "Entity Summary"

    def test_no_attribution_sends_no_block(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, make_inputs())
        assert "generatedBy" not in http.patch_calls[0]["json"]
        assert "contributions" not in http.patch_calls[0]["json"]
