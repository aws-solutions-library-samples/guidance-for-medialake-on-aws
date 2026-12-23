"""Tests — contributions recorded on the context, the legacy single-block adapter, and
``MetadataWriteClient`` carrying both on the asset, segment (write + commit) and
entity paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from medialake_node_core.context import NodeContext
from medialake_node_core.generation_attribution import (
    attribution_from_payload,
    contribution_to_generated_by,
    resolve_generated_by,
    to_wire_generated_by,
)
from medialake_node_core.metadata_write import MetadataWriteClient
from medialake_node_core.provenance import contribution_from_result, normalize_contribution

MODELS_RESULT = {
    "provider": {"id": "twelvelabs", "modelId": "pegasus1.5", "region": "us-east-1"},
    "diagnostics": {"invocationId": "inv-1", "promptVersion": "4.0.0", "enforcementMode": "tool"},
    "generation": {
        "invocationId": "inv-1",
        "invokedAt": "2026-10-02T21:20:10.000Z",
        "enforcementMode": "tool",
        "model": {
            "kind": "model",
            "id": "mdl_pegasus",
            "coordinate": "twelvelabs/pegasus1.5",
            "nameAtWrite": "Pegasus 1.5",
        },
        "prompt": {
            "kind": "prompt",
            "id": "01M3DPF5QVE85DQ512P6KMSZPW",
            "version": "4.0.0",
            "coordinate": "news-segment-metadata",
            "nameAtWrite": "News Segment Metadata",
        },
    },
}
CONTRIBUTION = {
    "role": "segmentation",
    "invocationId": "inv-1",
    "assurance": "asserted",
    "hops": 1,
    "model": {
        "kind": "model",
        "id": "mdl_pegasus",
        "coordinate": "twelvelabs/pegasus1.5",
        "nameAtWrite": "Pegasus 1.5",
    },
    "prompt": {
        "kind": "prompt",
        "id": "01M3DPF5QVE85DQ512P6KMSZPW",
        "version": "4.0.0",
        "coordinate": "news-segment-metadata",
        "nameAtWrite": "News Segment Metadata",
    },
}
LEGACY_BLOCK = {
    "promptId": "01M3DPF5QVE85DQ512P6KMSZPW",
    "promptVersion": "4.0.0",
    "providerId": "twelvelabs",
    "modelId": "pegasus1.5",
    "invocationId": "inv-1",
    "hops": 1,
}


@dataclass
class Inputs:
    data: Any = None
    inputs: dict = field(default_factory=dict)


class TestNormalizeContribution:
    def test_keeps_exactly_the_contract_fields(self):
        out = normalize_contribution({**CONTRIBUTION, "x_unknown": 1, "invocationId": " inv-1 "})
        assert out == CONTRIBUTION

    def test_requires_an_invocation_and_a_model(self):
        assert normalize_contribution({"role": "r", "model": CONTRIBUTION["model"]}) is None
        assert normalize_contribution({"role": "r", "invocationId": "i"}) is None
        assert normalize_contribution("nope") is None

    def test_defaults_role_and_assurance(self):
        out = normalize_contribution({"invocationId": "i", "model": {"id": "m"}})
        assert out == {
            "role": "generation",
            "invocationId": "i",
            "model": {"kind": "model", "id": "m", "nameAtWrite": ""},
            "assurance": "asserted",
        }

    def test_an_unverifiable_attestation_reads_as_asserted(self):
        out = normalize_contribution(
            {**CONTRIBUTION, "assurance": "attested", "attestation": {"scheme": "x"}}
        )
        assert out["assurance"] == "asserted" and "attestation" not in out


class TestContributionFromResult:
    def test_reads_the_models_snapshot(self):
        out = contribution_from_result(MODELS_RESULT, role="segmentation", prompt_alias="latest")
        assert out["prompt"]["nameAtWrite"] == "News Segment Metadata"
        assert out["model"]["coordinate"] == "twelvelabs/pegasus1.5"
        assert out["enforcementMode"] == "tool" and out["hops"] == 0
        assert out["promptAlias"] == "latest" and out["role"] == "segmentation"

    def test_falls_back_to_provider_and_diagnostics_without_names(self):
        legacy = {k: v for k, v in MODELS_RESULT.items() if k != "generation"}
        out = contribution_from_result(legacy, role="r", prompt_id="p")
        assert out["model"] == {
            "kind": "model",
            "id": "pegasus1.5",
            "coordinate": "twelvelabs/pegasus1.5",
            "nameAtWrite": "",
        }
        assert out["prompt"] == {"kind": "prompt", "id": "p", "version": "4.0.0", "nameAtWrite": ""}

    def test_nothing_to_attribute_is_none(self):
        assert contribution_from_result({"provider": {}}, role="r") is None
        assert contribution_from_result("x", role="r") is None


class TestLegacyAdapter:
    def test_contribution_projects_to_the_single_block(self):
        assert contribution_to_generated_by(CONTRIBUTION) == LEGACY_BLOCK

    def test_snake_and_camel_legacy_blocks_normalise(self):
        # A version is carried as the string it is (semver since prompts v3); a legacy
        # integer is stringified, never parsed.
        assert to_wire_generated_by({"prompt_id": "p", "promptVersion": "3.1.0", "hops": 2}) == {
            "promptId": "p",
            "promptVersion": "3.1.0",
            "hops": 2,
        }
        assert to_wire_generated_by({"prompt_id": "p", "promptVersion": 3})["promptVersion"] == "3"
        assert to_wire_generated_by({"hops": 2}) is None

    def test_a_forwarded_models_response_is_one_hop_away(self):
        block = attribution_from_payload(MODELS_RESULT, hops=1)
        assert block["promptId"] == "01M3DPF5QVE85DQ512P6KMSZPW" and block["hops"] == 1

    def test_explicit_legacy_block_is_carried_one_hop_further(self):
        assert attribution_from_payload({"generatedBy": {**LEGACY_BLOCK, "hops": 2}})["hops"] == 3

    def test_pre_contribution_ai_output_is_still_recognized(self):
        legacy_output = {
            "prompt_id": "p-summary",
            "prompt_diagnostics": {"promptVersion": "3.0.0", "enforcementMode": "tool"},
            "provider": {"id": "bedrock", "modelId": "model-1"},
        }
        assert attribution_from_payload(legacy_output) == {
            "promptId": "p-summary",
            "promptVersion": "3.0.0",
            "enforcementMode": "tool",
            "providerId": "bedrock",
            "modelId": "model-1",
            "hops": 1,
        }

    def test_source_path_write_falls_back_to_the_primary_legacy_payload(self):
        primary = {
            "analysis": {"summary": "text"},
            "prompt_id": "p-summary",
            "provider": {"id": "bedrock", "modelId": "model-1"},
        }
        block = resolve_generated_by(primary["analysis"], inputs=Inputs(data=primary))
        assert block == {
            "promptId": "p-summary",
            "providerId": "bedrock",
            "modelId": "model-1",
            "hops": 1,
        }

    def test_agreeing_legacy_fan_in_is_attributed_without_guessing(self):
        legacy = {
            "prompt_id": "p-summary",
            "provider": {"id": "bedrock", "modelId": "model-1"},
        }
        block = resolve_generated_by(
            {}, inputs=Inputs(inputs={"first": Inputs(data=legacy), "second": Inputs(data=legacy)})
        )
        assert block["promptId"] == "p-summary"
        assert block["sourceStep"] == "first"

    def test_disagreeing_legacy_fan_in_remains_unattributed(self):
        first = {"prompt_id": "p-one", "provider": {"id": "bedrock", "modelId": "model-1"}}
        second = {"prompt_id": "p-two", "provider": {"id": "bedrock", "modelId": "model-1"}}
        assert (
            resolve_generated_by(
                {},
                inputs=Inputs(inputs={"first": Inputs(data=first), "second": Inputs(data=second)}),
            )
            is None
        )

    def test_two_contributions_resolve_to_nothing(self):
        a = Inputs(data={"generation": {**MODELS_RESULT["generation"]}})
        b = Inputs(data={"generation": {**MODELS_RESULT["generation"], "invocationId": "inv-2"}})
        assert resolve_generated_by({}, inputs=Inputs(inputs={"a": a, "b": b})) is None

    def test_nothing_to_see_is_none(self):
        assert resolve_generated_by({"a": 1}, inputs=Inputs(data={"a": 1})) is None


# ---------------------------------------------------------------------------
# Transport on every write path
# ---------------------------------------------------------------------------


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict = field(default_factory=lambda: {"data": {}})

    def json(self) -> Any:
        return self.body


@dataclass
class FakeHttp:
    calls: list = field(default_factory=list)

    def patch(self, endpoint: str, json: dict | None = None) -> FakeResponse:
        self.calls.append({"endpoint": endpoint, "json": json})
        return FakeResponse()

    def post(self, endpoint: str, json: dict | None = None) -> FakeResponse:
        self.calls.append({"endpoint": endpoint, "json": json})
        return FakeResponse(201)


def _client(http: FakeHttp) -> MetadataWriteClient:
    return MetadataWriteClient(
        http_client=http,
        node_run_id="nr-9",
        asset_service_url="https://svc.test",
        entity_service_url="https://svc.test",
    )


class TestTransport:
    def test_asset_write_carries_contributions_and_the_legacy_block(self):
        http = FakeHttp()
        _client(http).write_asset_metadata(
            "a1",
            namespace="descriptive",
            value={"x": 1},
            generated_by={"prompt_id": "p"},
            contributions=[CONTRIBUTION, {"junk": True}],
        )
        body = http.calls[0]["json"]
        assert body["generatedBy"] == {"promptId": "p"}
        assert body["contributions"] == [CONTRIBUTION]

    def test_segment_write_carries_contributions_block_and_model(self):
        http = FakeHttp()
        _client(http).write_segments(
            "a1", namespace="n", items=[{}], generated_by=LEGACY_BLOCK, contributions=[CONTRIBUTION]
        )
        # The model is attributed INSIDE generatedBy (which declares it) and not as a
        # top-level key: ProducedByRequest forbids extras, so a top-level modelId was a
        # 400 on the whole batch.
        assert http.calls[0]["json"]["producedBy"] == {
            "runId": "nr-9",
            "generatedBy": LEGACY_BLOCK,
            "contributions": [CONTRIBUTION],
        }
        assert LEGACY_BLOCK["modelId"] == "pegasus1.5"

    def test_segment_write_without_attribution_is_the_bare_run(self):
        http = FakeHttp()
        _client(http).write_segments("a1", namespace="n", items=[{}])
        assert http.calls[0]["json"]["producedBy"] == {"runId": "nr-9"}

    def test_explicit_model_id_wins_over_the_block(self):
        """Precedence is unchanged; only the key's PLACE moved into generatedBy."""
        http = FakeHttp()
        _client(http).write_segments(
            "a1", namespace="n", items=[{}], model_id="override", generated_by=LEGACY_BLOCK
        )
        produced_by = http.calls[0]["json"]["producedBy"]
        assert produced_by["generatedBy"]["modelId"] == "override"
        assert "modelId" not in produced_by

    def test_commit_carries_contributions(self):
        http = FakeHttp()
        _client(http).commit_segments("a1", namespace="n", version=3, contributions=[CONTRIBUTION])
        call = http.calls[0]
        assert call["endpoint"].endswith("/segments/commit")
        assert call["json"]["producedBy"]["contributions"] == [CONTRIBUTION]

    def test_entity_write_carries_contributions(self):
        http = FakeHttp()
        _client(http).write_entity_metadata(
            "e1", namespace="n", value={"x": 1}, contributions=[CONTRIBUTION]
        )
        body = http.calls[0]["json"]
        assert body["createdByRunId"] == "nr-9"
        assert body["contributions"] == [CONTRIBUTION]


class TestRecordModelInvocation:
    def _ctx(self) -> NodeContext:
        ctx = NodeContext.__new__(NodeContext)
        ctx.model_invocations = []
        ctx.node_id = "analyze-video"
        return ctx

    def test_prompt_less_model_call_is_recorded_as_a_contribution(self):
        ctx = self._ctx()
        NodeContext.record_model_invocation(
            ctx, invocation_id="i", model_id="transcribe", provider_id="aws"
        )
        assert ctx.model_invocations == [
            {
                "role": "analyze-video",
                "invocationId": "i",
                "model": {
                    "kind": "model",
                    "id": "transcribe",
                    "coordinate": "aws/transcribe",
                    "nameAtWrite": "",
                },
                "assurance": "asserted",
                "hops": 0,
            }
        ]

    def test_record_naming_no_invocation_is_dropped(self):
        ctx = self._ctx()
        assert NodeContext.record_model_invocation(ctx, provider_id="aws", model_id="m") is None
        assert ctx.model_invocations == []

    def test_from_result_returns_none_when_nothing_recorded(self):
        ctx = self._ctx()
        ctx.model_invocations.append({"invocationId": "earlier", "model": {"id": "m"}})
        assert NodeContext.record_model_invocation_from_result(ctx, {"provider": {}}) is None
        assert len(ctx.model_invocations) == 1

    def test_from_result_reads_the_snapshot_and_defaults_the_role(self):
        ctx = self._ctx()
        record = NodeContext.record_model_invocation_from_result(ctx, MODELS_RESULT)
        assert record["role"] == "analyze-video"
        assert record["prompt"]["nameAtWrite"] == "News Segment Metadata"
        assert ctx.model_invocations == [record]
