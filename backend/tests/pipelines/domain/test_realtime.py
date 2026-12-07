"""Tests for pipelines.domain.realtime — execution event → lens-shaped channels.

Migrated from the notifications ``test_realtime_message`` suite when the mapper
moved into the pipelines domain (WST-1). Adds assertions that asset-scope
channels are lens-restricted (never carry full-graph data).
"""

from __future__ import annotations

from pipelines.domain.realtime import (
    ChannelMessage,
    channels_for_execution,
    map_execution_event,
    shape_payload_for_channel,
)


class TestChannelsForExecution:
    def test_full_and_asset_channels(self):
        channels = channels_for_execution("e1", "p1", ["a1", "a2"])
        assert "executions:execution:e1" in channels
        assert "executions:pipeline:p1" in channels
        assert "executions:asset:a1" in channels
        assert "executions:asset:a2" in channels

    def test_no_assets_still_has_full_channels(self):
        channels = channels_for_execution("e1", "p1", [])
        assert channels == ["executions:execution:e1", "executions:pipeline:p1"]


class TestMapEvent:
    def _detail(self, **over):
        d = {
            "tenantId": "t1",
            "executionId": "e1",
            "pipelineId": "p1",
            "pipelineName": "P",
            "status": "running",
            "involvedAssets": ["a1"],
        }
        d.update(over)
        return d

    def test_execution_status_event_maps_to_all_channels(self):
        msgs = map_execution_event("ExecutionFailed", self._detail(status="failed"))
        assert len(msgs) == 4
        assert all(isinstance(m, ChannelMessage) for m in msgs)
        assert all(m.tenant == "t1" for m in msgs)
        assert all(m.type == "execution.status" for m in msgs)
        assert {m.channel for m in msgs} == {
            "executions:execution:e1",
            "executions:pipeline:p1",
            "executions:asset:a1",
            "executions:tenant:t1",
        }

    def test_step_event_maps_to_step_type(self):
        msgs = map_execution_event("NodeRunSucceeded", self._detail(stepName="transcode"))
        assert msgs
        assert all(m.type == "execution.step" for m in msgs)
        full = next(m for m in msgs if m.channel == "executions:execution:e1")
        assert full.payload["current_node"] == "transcode"

    def test_node_run_completed_maps_to_step_type(self):
        # WST review #26: NodeRunCompleted is a real emitted detail-type and must
        # reach the realtime step channel like the other NodeRun* events.
        msgs = map_execution_event("NodeRunCompleted", self._detail(stepName="transcode"))
        assert msgs
        assert all(m.type == "execution.step" for m in msgs)

    def test_missing_identity_returns_empty(self):
        assert map_execution_event("ExecutionFailed", {"status": "failed"}) == []

    def test_unknown_event_returns_empty(self):
        assert map_execution_event("SomethingElse", self._detail()) == []

    def test_run_group_event_adds_rungroup_channel(self):
        msgs = map_execution_event("ExecutionStarted", self._detail(run_group_id="rg-1"))
        channels = {m.channel for m in msgs}
        assert "executions:rungroup:rg-1" in channels
        rg_msg = next(m for m in msgs if m.channel == "executions:rungroup:rg-1")
        assert rg_msg.payload["run_group_id"] == "rg-1"

    def test_non_group_event_has_no_rungroup_channel(self):
        msgs = map_execution_event("ExecutionStarted", self._detail())
        assert not any(m.channel.startswith("executions:rungroup:") for m in msgs)

    def test_correlated_event_adds_the_correlation_channel(self):
        """E-5: every run in one story fans in to one channel, so the correlation
        view refreshes without subscribing per execution."""
        msgs = map_execution_event("ExecutionStarted", self._detail(correlation_id="corr-1"))
        channels = {m.channel for m in msgs}
        assert "executions:correlation:corr-1" in channels
        msg = next(m for m in msgs if m.channel == "executions:correlation:corr-1")
        assert msg.payload["correlation_id"] == "corr-1"
        assert msg.payload["execution_id"] == "e1"
        # Full lens — the frame is the same one the pipeline channel carries.
        assert msg.payload == next(m for m in msgs if m.channel == "executions:pipeline:p1").payload

    def test_camel_case_correlation_id_is_read_too(self):
        msgs = map_execution_event("ExecutionCompleted", self._detail(correlationId="corr-2"))
        assert "executions:correlation:corr-2" in {m.channel for m in msgs}

    def test_uncorrelated_event_has_no_correlation_channel(self):
        msgs = map_execution_event("ExecutionStarted", self._detail())
        assert not any(m.channel.startswith("executions:correlation:") for m in msgs)
        assert "correlation_id" not in msgs[0].payload


class TestLensShaping:
    def test_asset_channel_is_lens_restricted(self):
        payload = {
            "type": "execution.status",
            "execution_id": "e1",
            "status": "running",
            "secret_graph": {"nodes": ["everything"]},
        }
        shaped = shape_payload_for_channel("executions:asset:a1", payload)
        assert "secret_graph" not in shaped
        assert shaped["execution_id"] == "e1"
        assert shaped["status"] == "running"

    def test_full_scope_channels_pass_through(self):
        payload = {"type": "execution.status", "secret_graph": {"nodes": ["x"]}}
        for scope in ("execution", "pipeline", "tenant", "rungroup", "correlation"):
            assert shape_payload_for_channel(f"executions:{scope}:x", payload) == payload

    def test_map_lens_shapes_asset_payload(self):
        msgs = map_execution_event(
            "ExecutionStarted",
            {
                "tenantId": "t1",
                "executionId": "e1",
                "pipelineId": "p1",
                "status": "running",
                "involvedAssets": ["a1"],
                # An extra non-lens field a producer might attach:
                "internal_graph": {"nodes": []},
            },
        )
        asset_msg = next(m for m in msgs if m.channel == "executions:asset:a1")
        assert "internal_graph" not in asset_msg.payload
        full_msg = next(m for m in msgs if m.channel == "executions:pipeline:p1")
        # full-lens carries the mapped payload (no internal_graph because the
        # mapper only emits known fields, but it is NOT stripped by scope).
        assert full_msg.payload["execution_id"] == "e1"
