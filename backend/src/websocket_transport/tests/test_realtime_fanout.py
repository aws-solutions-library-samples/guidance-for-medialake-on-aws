"""Tests for least-privilege channel fan-out."""

from __future__ import annotations

from transport.fanout import fan_out, shape_payload_for_channel

_FULL = {
    "type": "execution.step",
    "execution_id": "e1",
    "pipeline_id": "p1",
    "pipeline_name": "P",
    "status": "running",
    "current_node": "transcode",
    "progress": 0.6,
    "start_time": "2026-07-05T00:00:00Z",
    "node_graph": [{"node": "a"}, {"node": "b"}],  # full-lens only
    "step_io": {"input": "s3://x"},  # full-lens only
    "other_assets": ["a2", "a3"],  # must never reach an asset-lens subscriber
}


class TestShapePayload:
    def test_asset_channel_strips_full_graph(self):
        shaped = shape_payload_for_channel("executions:asset:a1", _FULL)
        # asset-lens-safe fields kept
        assert shaped["status"] == "running"
        assert shaped["current_node"] == "transcode"
        # full-graph / cross-asset fields stripped
        assert "node_graph" not in shaped
        assert "step_io" not in shaped
        assert "other_assets" not in shaped

    def test_execution_channel_passes_full(self):
        shaped = shape_payload_for_channel("executions:execution:e1", _FULL)
        assert shaped == _FULL

    def test_pipeline_channel_passes_full(self):
        shaped = shape_payload_for_channel("executions:pipeline:p1", _FULL)
        assert shaped == _FULL

    def test_unknown_channel_fails_safe_to_asset_lens(self):
        shaped = shape_payload_for_channel("garbage", _FULL)
        assert "node_graph" not in shaped


class TestFanOut:
    def test_delivers_shaped_payload_to_all(self):
        sent: list[tuple[str, dict]] = []
        n = fan_out(
            "executions:asset:a1",
            _FULL,
            ["c1", "c2"],
            send=lambda cid, p: sent.append((cid, p)),
        )
        assert n == 2
        # Every delivery was the asset-lens-shaped payload (no full graph).
        assert all("node_graph" not in p for _, p in sent)

    def test_every_frame_carries_its_channel(self):
        """Client hooks filter inbound frames by ``type`` only; the channel
        on the wire is what lets them drop another subject's frame. It must
        survive both the lens shaper and an identity shape."""
        sent: list[tuple[str, dict]] = []
        fan_out("executions:asset:a1", _FULL, ["c1"], send=lambda cid, p: sent.append((cid, p)))
        assert sent[0][1]["channel"] == "executions:asset:a1"

        sent.clear()
        fan_out(
            "comments:asset:a2",
            {"type": "comment.created", "commentId": "k1"},
            ["c1"],
            send=lambda cid, p: sent.append((cid, p)),
            shape=lambda _channel, payload: payload,
        )
        assert sent[0][1] == {
            "type": "comment.created",
            "commentId": "k1",
            "channel": "comments:asset:a2",
        }

    def test_stale_connection_does_not_block_others(self):
        delivered: list[str] = []
        stale: list[str] = []

        def _send(cid, _p):
            if cid == "dead":
                raise RuntimeError("GoneException")
            delivered.append(cid)

        n = fan_out(
            "executions:execution:e1",
            _FULL,
            ["c1", "dead", "c2"],
            send=_send,
            on_stale=stale.append,
        )
        assert n == 2
        assert delivered == ["c1", "c2"]
        assert stale == ["dead"]

    def test_transient_error_does_not_unsubscribe(self):
        """A non-Gone failure (throttle/timeout/5xx) must NOT be treated as stale:
        unsubscribing a LIVE connection on a transient error would permanently
        drop a healthy client from the channel."""
        delivered: list[str] = []
        stale: list[str] = []

        def _send(cid, _p):
            if cid == "throttled":
                raise RuntimeError("ThrottlingException: rate exceeded")
            delivered.append(cid)

        n = fan_out(
            "executions:execution:e1",
            _FULL,
            ["c1", "throttled", "c2"],
            send=_send,
            on_stale=stale.append,
        )
        # The transient connection is skipped for this batch but NOT unsubscribed.
        assert n == 2
        assert delivered == ["c1", "c2"]
        assert stale == []  # not treated as stale

    def test_gone_detected_from_clienterror_code(self):
        """GoneException is detected from a boto3 ClientError-style response code,
        not only from the stringified message."""
        stale: list[str] = []

        class _FakeClientError(Exception):
            def __init__(self):
                super().__init__("An error occurred (GoneException)")
                self.response = {"Error": {"Code": "GoneException"}}

        def _send(cid, _p):
            raise _FakeClientError()

        fan_out(
            "executions:execution:e1",
            _FULL,
            ["dead"],
            send=_send,
            on_stale=stale.append,
        )
        assert stale == ["dead"]
