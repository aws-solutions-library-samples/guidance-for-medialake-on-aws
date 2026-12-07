"""Unit tests for usage worker logic (pure functions)."""

from __future__ import annotations

from prompts.workers.usage_aggregate.logic import execution_to_delta
from prompts.workers.usage_ingest.logic import normalize_event


class TestNormalizeIngest:
    def test_prompt_executed_pipeline(self):
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "PromptExecuted",
            "detail": {
                "tenant_id": "t1",
                "execution_id": "exec-1",
                "prompt_id": "p-1",
                "prompt_version": 4,
                "alias": "production",
                "source": "pipeline",
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                "latency_ms": 1200,
                "status": "success",
                "executed_at": "2026-01-15T10:30:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["tenant_id"] == "t1"
        assert rec["execution_id"] == "exec-1"
        assert rec["prompt_id"] == "p-1"
        assert rec["source"] == "pipeline"
        assert rec["usage"]["total_tokens"] == 150

    def test_model_invoked_with_camelcase_and_invocation_id(self):
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {
                "tenantId": "t2",
                "invocationId": "inv-9",
                "prompt_id": "p-2",
                "promptVersion": 2,
                "promptAlias": "latest",
                "usage": {"promptTokens": 10, "completionTokens": 5, "totalTokens": 15},
                "latencyMs": 300,
                "status": "success",
                "timestamp": "2026-01-15T11:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["tenant_id"] == "t2"
        assert rec["execution_id"] == "inv-9"
        assert rec["source"] == "ai_model_service"
        assert rec["prompt_version"] == 2
        assert rec["usage"]["total_tokens"] == 15

    def test_caller_context_supplies_the_pipeline_join(self):
        """The Models Service reports its caller's ids nested under
        ``callerContext``, not as flat fields. Reading only the flat spellings
        stored pipeline_execution_id/node_id as None on every models-originated
        record, so an execution could not be joined back to the run that made it."""
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {
                "tenantId": "t2",
                "invocationId": "inv-11",
                "promptId": "p-4",
                "callerContext": {
                    "pipelineId": "pipe-1",
                    "nodeId": "analyze-image",
                    "executionId": "pipe-1-abc123",
                },
                "usage": {"inputTokens": 10, "outputTokens": 2},
                "timestamp": "2026-01-15T11:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["pipeline_execution_id"] == "pipe-1-abc123"
        assert rec["node_id"] == "analyze-image"
        assert rec["pipeline_id"] == "pipe-1"

    def test_flat_fields_win_over_caller_context(self):
        """A pipeline-sourced event states these directly; the nested context is
        only a fallback for the models path."""
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "PromptExecuted",
            "detail": {
                "tenant_id": "t2",
                "execution_id": "e-1",
                "prompt_id": "p-4",
                "pipeline_execution_id": "flat-exec",
                "node_id": "flat-node",
                "callerContext": {"executionId": "nested-exec", "nodeId": "nested-node"},
                "timestamp": "2026-01-15T11:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["pipeline_execution_id"] == "flat-exec"
        assert rec["node_id"] == "flat-node"

    def test_compiled_prompt_snapshot_is_carried_through(self):
        """The snapshot is what lets a reader see the prompt TEXT behind a value.
        The worker only forwards it — the Models Service already redacted it and
        stripped presigned query strings."""
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {
                "tenantId": "t2",
                "invocationId": "inv-12",
                "promptId": "p-5",
                "compiledPrompt": {
                    "messages": [{"role": "system", "parts": [{"type": "text", "text": "Go."}]}],
                    "estimatedTokens": 12,
                    "truncated": False,
                    "hash": "abc123",
                },
                "promptSlotNames": ["extra_instructions", "image_url"],
                "redactedSlots": ["viewer_name"],
                "enforcementMode": "native_structured_output",
                "timestamp": "2026-01-15T11:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["compiled_prompt"]["hash"] == "abc123"
        assert rec["compiled_prompt"]["messages"][0]["parts"][0]["text"] == "Go."
        assert rec["prompt_slot_names"] == ["extra_instructions", "image_url"]
        assert rec["redacted_slots"] == ["viewer_name"]
        assert rec["enforcement_mode"] == "native_structured_output"

    def test_a_prompt_less_of_snapshot_event_still_records(self):
        """No snapshot (a non-prompt-service invocation path) is not an error."""
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {
                "tenantId": "t2",
                "invocationId": "inv-13",
                "promptId": "p-6",
                "timestamp": "2026-01-15T11:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["compiled_prompt"] is None
        assert rec["pipeline_execution_id"] is None

    def test_model_invoked_without_prompt_id_is_skipped(self):
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {"tenantId": "t2", "invocationId": "inv-9"},
        }
        assert normalize_event(event) is None

    def test_model_invoked_real_wire_shape(self):
        """The ACTUAL ModelInvoked shape (domain/events.ts): camelCase promptId,
        usage.inputTokens/outputTokens (no totals), provider/providerModelId.
        Reading only the snake_case names would store provider/model as None and
        zero tokens for every models-originated execution."""
        event = {
            "source": "media-lake.models",
            "detail-type": "ModelInvoked",
            "detail": {
                "tenantId": "t2",
                "invocationId": "inv-10",
                "promptId": "p-3",
                "promptVersion": 1,
                "promptAlias": "production",
                "provider": "bedrock",
                "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
                "logicalModelId": "vision-default",
                "usage": {"inputTokens": 500, "outputTokens": 60},
                "latencyMs": 2100,
                "timestamp": "2026-07-31T19:00:00Z",
            },
        }
        rec = normalize_event(event)
        assert rec["prompt_id"] == "p-3"
        assert rec["model_provider"] == "bedrock"
        assert rec["model_id"] == "anthropic.claude-3-5-sonnet-20240620-v1:0"
        assert rec["usage"] == {
            "prompt_tokens": 500,
            "completion_tokens": 60,
            "total_tokens": 560,
        }

    def test_unknown_source_skipped(self):
        event = {"source": "media-lake.other", "detail": {"prompt_id": "p", "tenant_id": "t"}}
        assert normalize_event(event) is None


class TestAggregateDelta:
    def _exec(self, **kw):
        base = {
            "SK": "EXEC#2026-01-15T10:30:00Z#exec-1",
            "tenant_id": "t1",
            "prompt_id": "p-1",
            "executed_at": "2026-01-15T10:30:00Z",
            "prompt_version": 4,
            "source": "pipeline",
            "status": "success",
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            "latency_ms": 1200,
        }
        base.update(kw)
        return base

    def test_success_delta(self):
        result = execution_to_delta(self._exec())
        assert result is not None
        tenant_id, prompt_id, day, deltas = result
        assert tenant_id == "t1"
        assert prompt_id == "p-1"
        assert day == "2026-01-15"
        assert deltas["success"] == 1
        assert deltas["failure"] == 0
        assert deltas["total_tokens"] == 150

    def test_failure_delta(self):
        _, _, _, deltas = execution_to_delta(self._exec(status="error"))
        assert deltas["success"] == 0
        assert deltas["failure"] == 1

    def test_non_exec_record_skipped(self):
        assert execution_to_delta(self._exec(SK="USAGE#DAY#2026-01-15")) is None

    def test_test_source_skipped(self):
        assert execution_to_delta(self._exec(source="test")) is None
