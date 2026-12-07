"""Unit tests for the map-items node (1.0.0).

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/map-items/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import _chunk, _finalize, _prepare, _resolve_path  # noqa: E402
from medialake_node_core.errors import (  # noqa: E402
    NodeContractError,
    NodePermanentError,
)
from medialake_node_core.map_helpers import compute_map_run_id  # noqa: E402
from node_middleware import NodeInput  # noqa: E402


class FakeS3:
    """In-memory S3 stand-in with the get_json/put_json surface."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}

    def get_json(self, uri: str) -> dict[str, Any]:
        if uri not in self.objects:
            raise KeyError(uri)
        return self.objects[uri]

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        self.objects[uri] = data


@dataclass
class FakeCtx:
    execution_id: str = "exec-1"
    instance_id: str = "n_map"
    redrive_epoch: int = 0
    data_bucket: str = "bucket"
    execution_prefix: str = "executions/t/p/exec-1/"
    invocation_phase: str = "prepare"
    map_block: dict[str, Any] | None = None
    config: dict[str, Any] = field(default_factory=dict)
    s3: Any = field(default_factory=FakeS3)
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _config(**overrides) -> dict[str, Any]:
    config = {
        "items_path": "items",
        "chunking": {"strategy": "size", "chunk_size": 2},
        "max_iterations": 1000,
        "processor": {"node_instance_id": "n_proc"},
        "failure_policy": {"mode": "fail_fast"},
        "reduce": {"strategy": "manifest"},
    }
    config.update(overrides)
    return config


class TestResolveAndChunk:
    def test_dot_path_resolution(self):
        assert _resolve_path({"a": {"b": [1]}}, "a.b") == [1]
        assert _resolve_path({"a": 1}, "a.b") is None

    def test_size_chunking(self):
        assert _chunk([1, 2, 3, 4, 5], _config()) == [[1, 2], [3, 4], [5]]

    def test_count_chunking_is_near_even(self):
        config = _config(chunking={"strategy": "count", "chunk_count": 3})
        assert _chunk([1, 2, 3, 4, 5, 6, 7], config) == [[1, 2, 3], [4, 5], [6, 7]]

    def test_count_never_exceeds_item_count(self):
        config = _config(chunking={"strategy": "count", "chunk_count": 10})
        assert _chunk([1, 2], config) == [[1], [2]]


class TestPrepare:
    def test_writes_chunks_manifest_and_bounded_control(self):
        ctx = FakeCtx(config=_config())
        output = _prepare(ctx, NodeInput(data={"items": [1, 2, 3, 4, 5]}))

        control = output.map_control
        assert control["chunk_indexes"] == [0, 1, 2]  # bare index array only
        assert control["chunk_count"] == 3
        expected_run = compute_map_run_id(
            "exec-1",
            "n_map",
            0,
            __import__("medialake_node_core.map_helpers", fromlist=["x"]).input_manifest_hash(
                [1, 2, 3, 4, 5]
            ),
        )
        assert control["map_run_id"] == expected_run

        manifest = ctx.s3.get_json(control["manifest_uri"])
        assert manifest["item_count"] == 5
        assert manifest["chunk_count"] == 3
        assert [c["item_range"] for c in manifest["chunks"]] == [[0, 1], [2, 3], [4, 4]]
        # Chunk inputs are immutable S3 objects, never SFN state.
        chunk0 = ctx.s3.get_json(manifest["chunks"][0]["input_uri"])
        assert chunk0["items"] == [1, 2]
        assert chunk0["chunk_id"] == manifest["chunks"][0]["chunk_id"]

    def test_retry_reuses_the_existing_manifest_verbatim(self):
        """An SFN retry never rereads/repartitions upstream content."""
        ctx = FakeCtx(config=_config())
        first = _prepare(ctx, NodeInput(data={"items": [1, 2, 3]}))
        object_count = len(ctx.s3.objects)
        second = _prepare(ctx, NodeInput(data={"items": [1, 2, 3]}))
        assert second.data["reused_manifest"] is True
        assert second.map_control == first.map_control
        assert len(ctx.s3.objects) == object_count  # nothing rewritten

    def test_new_epoch_is_a_new_map_run(self):
        ctx0 = FakeCtx(config=_config())
        ctx1 = FakeCtx(config=_config(), redrive_epoch=1)
        run0 = _prepare(ctx0, NodeInput(data={"items": [1]})).map_control["map_run_id"]
        run1 = _prepare(ctx1, NodeInput(data={"items": [1]})).map_control["map_run_id"]
        assert run0 != run1

    def test_zero_items_succeed_explicitly(self):
        output = _prepare(FakeCtx(config=_config()), NodeInput(data={"items": []}))
        assert output.data == {"empty": True, "item_count": 0, "chunks": []}
        # ALL control keys present (empty identity) — the compiled prepare
        # ResultSelector references every field, and an absent key would fail
        # the state with States.Runtime instead of succeeding empty.
        assert output.map_control == {
            "chunk_indexes": [],
            "chunk_count": 0,
            "map_run_id": "",
            "manifest_uri": "",
        }

    def test_min_items_is_a_contract_backstop(self):
        ctx = FakeCtx(config=_config(min_items=3))
        with pytest.raises(NodeContractError, match="min_items"):
            _prepare(ctx, NodeInput(data={"items": [1]}))

    def test_unresolvable_items_path_is_contract_error(self):
        with pytest.raises(NodeContractError, match="items_path"):
            _prepare(FakeCtx(config=_config()), NodeInput(data={"other": 1}))

    def test_chunk_cap_is_enforced_at_runtime(self):
        ctx = FakeCtx(config=_config(max_iterations=2))
        with pytest.raises(NodeContractError, match="cap"):
            _prepare(ctx, NodeInput(data={"items": [1, 2, 3, 4, 5, 6]}))


class TestFinalize:
    def _prepared_ctx(self, *, failure_policy=None, reduce_strategy="manifest"):
        ctx = FakeCtx(
            config=_config(
                failure_policy=failure_policy or {"mode": "fail_fast"},
                reduce={"strategy": reduce_strategy},
            )
        )
        output = _prepare(ctx, NodeInput(data={"items": [1, 2, 3, 4]}))
        ctx.invocation_phase = "finalize"
        ctx.map_block = {
            "map_run_id": output.map_control["map_run_id"],
            "manifest_uri": output.map_control["manifest_uri"],
            "chunk_count": output.map_control["chunk_count"],
        }
        return ctx

    def _write_outputs(self, ctx, indexes, results=None):
        manifest = ctx.s3.get_json(ctx.map_block["manifest_uri"])
        for chunk in manifest["chunks"]:
            if chunk["index"] in indexes:
                ctx.s3.put_json(
                    chunk["output_uri"],
                    {"results": results or [f"r{chunk['index']}"]},
                )

    def test_complete_run(self):
        ctx = self._prepared_ctx()
        self._write_outputs(ctx, {0, 1})
        output = _finalize(ctx)
        assert output.data["outcome"] == "complete"
        assert output.data["failed_chunk_count"] == 0

    def test_fail_fast_raises_after_writing_the_reduce(self):
        ctx = self._prepared_ctx()
        self._write_outputs(ctx, {0})  # chunk 1 never wrote output
        with pytest.raises(NodePermanentError, match="fail_fast"):
            _finalize(ctx)
        # Finalize ALWAYS produces its manifest before raising.
        reduce_uri = ctx.map_block["manifest_uri"].replace("manifest.json", "reduce/manifest.json")
        assert reduce_uri in ctx.s3.objects

    def test_tolerate_under_threshold_is_partial_success(self):
        ctx = self._prepared_ctx(failure_policy={"mode": "tolerate", "tolerate_percent": 60})
        self._write_outputs(ctx, {0})
        output = _finalize(ctx)
        assert output.data["outcome"] == "partial_success"
        assert output.data["failed_chunk_count"] == 1
        assert output.data["failed_chunks"][0]["index"] == 1

    def test_tolerate_over_threshold_raises_contract_failure(self):
        ctx = self._prepared_ctx(failure_policy={"mode": "tolerate", "tolerate_percent": 10})
        self._write_outputs(ctx, {0})
        with pytest.raises(NodePermanentError, match="tolerated"):
            _finalize(ctx)

    def test_concat_reduce_streams_in_chunk_order(self):
        ctx = self._prepared_ctx(reduce_strategy="concat")
        manifest = ctx.s3.get_json(ctx.map_block["manifest_uri"])
        for chunk in manifest["chunks"]:
            ctx.s3.put_json(chunk["output_uri"], {"results": [chunk["index"] * 10]})
        output = _finalize(ctx)
        reduce_doc = ctx.s3.get_json(output.data["reduce_uri"])
        assert reduce_doc["results"] == [0, 10]

    def test_zero_item_finalize_succeeds(self):
        ctx = FakeCtx(config=_config(), invocation_phase="finalize", map_block={})
        output = _finalize(ctx)
        assert output.data["empty"] is True
        assert output.data["outcome"] == "complete"


class TestBlockingProcessorCallbacksAreFoldedIntoChunkOutputs:
    """A `.waitForTaskToken` processor's decision only exists on its callback.

    The processor Lambda writes `output.json` and returns the handle it handed
    out, THEN suspends; the outcome arrives minutes or days later as the
    SendTaskSuccess payload, which Step Functions makes the iteration's result.
    The compiled Map lands that array on state for this phase to fold back into
    the chunk outputs, so consumers keep reading the one output channel.

    Without the fold, `identity-apply` read only the pre-suspend handle document,
    found no decision, and — correctly, because a deferral looks exactly like
    that — treated every candidate as deferred. On a test deployment that produced a
    SUCCEEDED execution with `skipped_count: 33, overlay_row_count: 0` and no
    error anywhere to explain why nobody had been named.
    """

    def _ctx(self, *, item_count=4, failure_policy=None):
        ctx = FakeCtx(config=_config(failure_policy=failure_policy or {"mode": "fail_fast"}))
        output = _prepare(ctx, NodeInput(data={"items": list(range(item_count))}))
        ctx.invocation_phase = "finalize"
        ctx.map_block = {
            "map_run_id": output.map_control["map_run_id"],
            "manifest_uri": output.map_control["manifest_uri"],
            "chunk_count": output.map_control["chunk_count"],
            "chunk_indexes": output.map_control["chunk_indexes"],
        }
        return ctx

    def _write_handles(self, ctx):
        """What a blocking processor writes on its way INTO the wait."""
        manifest = ctx.s3.get_json(ctx.map_block["manifest_uri"])
        for chunk in manifest["chunks"]:
            ctx.s3.put_json(
                chunk["output_uri"],
                {
                    "data": {
                        "review_id": f"rev_{chunk['index']}",
                        "cluster_id": f"cl-{chunk['index']}",
                        "wait_for_completion": True,
                    },
                    "source_instance_id": "n_proc",
                },
            )
        return manifest

    def test_the_decision_reaches_the_chunk_output(self):
        ctx = self._ctx()
        manifest = self._write_handles(ctx)
        ctx.map_block["callbacks"] = [
            {
                "reviewId": f"rev_{index}",
                "decision": "approve",
                "identityDecision": {"kind": "name", "target": {"name": f"P{index}"}},
            }
            for index in (0, 1)
        ]

        output = _finalize(ctx)

        assert output.data["callbacks_folded"] == 2
        for chunk in manifest["chunks"]:
            data = ctx.s3.get_json(chunk["output_uri"])["data"]
            # The handle survives — `identity-apply` needs review_id and
            # cluster_id to authorize the write and to say what it names.
            assert data["review_id"] == f"rev_{chunk['index']}"
            assert data["cluster_id"] == f"cl-{chunk['index']}"
            # ...and the decision it previously could not see is now there.
            assert data["identityDecision"]["target"]["name"] == f"P{chunk['index']}"

    def test_a_lambda_fan_out_folds_nothing(self):
        """No `callbacks` key at all is the ordinary case, not an error."""
        ctx = self._ctx()
        self._write_handles(ctx)
        assert _finalize(ctx).data["callbacks_folded"] == 0

    def test_folding_twice_converges(self):
        """An SFN retry of finalize re-folds; the merge must be idempotent."""
        ctx = self._ctx()
        manifest = self._write_handles(ctx)
        ctx.map_block["callbacks"] = [
            {"reviewId": f"rev_{i}", "decision": "approve"} for i in (0, 1)
        ]
        _finalize(ctx)
        first = [ctx.s3.get_json(c["output_uri"]) for c in manifest["chunks"]]
        _finalize(ctx)
        assert [ctx.s3.get_json(c["output_uri"]) for c in manifest["chunks"]] == first

    def test_a_short_callback_array_refuses_to_guess(self):
        """Pairing is positional. A count that disagrees with the chunk count
        means the pairing cannot be trusted, and folding it would attribute one
        reviewer's decision to a different candidate."""
        ctx = self._ctx()
        self._write_handles(ctx)
        ctx.map_block["callbacks"] = [{"reviewId": "rev_0", "decision": "approve"}]
        with pytest.raises(NodeContractError, match="iteration result"):
            _finalize(ctx)

    def test_a_callback_answering_another_review_is_refused(self):
        """The positional pairing is verified, not assumed: if the callback names
        a different review than the chunk opened, that is a mis-pairing and
        naming the wrong person is the consequence."""
        ctx = self._ctx()
        self._write_handles(ctx)
        ctx.map_block["callbacks"] = [
            {"reviewId": "rev_1", "decision": "approve"},
            {"reviewId": "rev_0", "decision": "approve"},
        ]
        with pytest.raises(NodeContractError, match="answers"):
            _finalize(ctx)

    def test_a_tolerated_failures_passthrough_slot_is_not_folded(self):
        """A tolerate-mode failure Pass emits the ITERATION INPUT so the array
        keeps one slot per item. That is not a callback and must not be merged
        into a chunk's data."""
        ctx = self._ctx(failure_policy={"mode": "tolerate", "tolerate_percent": 60})
        manifest = self._write_handles(ctx)
        ctx.map_block["callbacks"] = [
            {"reviewId": "rev_0", "decision": "approve"},
            {"chunk_index": 1, "context": {"tenant_id": "default"}, "map": {}},
        ]

        output = _finalize(ctx)

        assert output.data["callbacks_folded"] == 1
        assert "context" not in ctx.s3.get_json(manifest["chunks"][1]["output_uri"])["data"]
        assert "decision" not in ctx.s3.get_json(manifest["chunks"][1]["output_uri"])["data"]


class TestReduceReadsTheEnvelope:
    """1.1.0: chunk outputs are node-IO envelopes; their results are under ``data``."""

    def _ctx(self, strategy):
        reduce = {"strategy": strategy}
        ctx = FakeCtx(config=_config(failure_policy={"mode": "fail_fast"}, reduce=reduce))
        output = _prepare(ctx, NodeInput(data={"items": [1, 2, 3, 4]}))
        ctx.invocation_phase = "finalize"
        ctx.map_block = {
            "map_run_id": output.map_control["map_run_id"],
            "manifest_uri": output.map_control["manifest_uri"],
            "chunk_count": output.map_control["chunk_count"],
        }
        return ctx

    def _write(self, ctx, payload_for):
        manifest = ctx.s3.get_json(ctx.map_block["manifest_uri"])
        for chunk in manifest["chunks"]:
            ctx.s3.put_json(
                chunk["output_uri"],
                {"data": payload_for(chunk["index"]), "source_instance_id": "p", "artifacts": {}},
            )

    def test_concat_of_real_envelopes_is_not_empty(self):
        ctx = self._ctx("concat")
        self._write(ctx, lambda i: {"results": [{"i": i}], "counts": {}})
        out = _finalize(ctx)
        assert out.data["result_count"] == 2
        assert out.data["results"] == [{"i": 0}, {"i": 1}]
        assert out.data["results_inline"] is True

    def test_merge_of_real_envelopes(self):
        ctx = self._ctx("merge")
        self._write(ctx, lambda i: {"results": {f"k{i}": i}})
        assert _finalize(ctx).data["results"] == {"k0": 0, "k1": 1}

    def test_inline_cap(self, monkeypatch):
        import handler as h

        monkeypatch.setattr(h, "INLINE_MAX_RESULTS", 1)
        ctx = self._ctx("concat")
        self._write(ctx, lambda i: {"results": [i]})
        out = _finalize(ctx)
        assert "results" not in out.data and out.data["results_inline"] is False
        assert out.data["result_count"] == 2

    def test_manifest_strategy_output_is_unchanged(self):
        ctx = self._ctx("manifest")
        self._write(ctx, lambda i: {"results": [i]})
        out = _finalize(ctx)
        assert "results" not in out.data and "results_inline" not in out.data
