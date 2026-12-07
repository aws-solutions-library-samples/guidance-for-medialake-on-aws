"""Chunk-aware middleware I/O tests.

A Map chunk iteration's canonical I/O lives under the immutable map run —
``chunks/{index}/input.json`` in, ``chunks/{index}/output.json`` /
``failure.json`` out — never the node's shared documents (concurrent chunks
would clobber them, and finalize probes the chunk keys). These tests pin the
whole loop: input override, output redirect, failure redirect, and that
non-chunk invocations are byte-for-byte unaffected.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

from .conftest import DATA_BUCKET, INSTANCE_ID, seed_input

MAP_INSTANCE = "n_map001"


def _map_run_prefix(execution_prefix: str) -> str:
    return f"{execution_prefix}nodes/{MAP_INSTANCE}/map-runs/mr-test/"


def _chunk_event(base_event: dict[str, Any], execution_prefix: str, index: int = 1) -> dict:
    manifest_uri = f"s3://{DATA_BUCKET}/{_map_run_prefix(execution_prefix)}manifest.json"
    return {
        **base_event,
        "chunk_index": index,
        "map": {"map_run_id": "mr-test", "manifest_uri": manifest_uri, "chunk_count": 3},
    }


def _seed_chunk_input(s3_client, execution_prefix: str, index: int = 1) -> dict:
    doc = {
        "map_run_id": "mr-test",
        "chunk_index": index,
        "chunk_id": "c" * 64,
        "chunk_key": f"chunk-{index}[10-19]",
        "item_range": [10, 19],
        "items": [{"n": i} for i in range(10)],
    }
    s3_client.put_object(
        Bucket=DATA_BUCKET,
        Key=f"{_map_run_prefix(execution_prefix)}chunks/{index}/input.json",
        Body=json.dumps(doc).encode(),
    )
    return doc


def _get_json(s3_client, key: str) -> dict:
    body = s3_client.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read()
    return json.loads(body)


class TestChunkInput:
    def test_chunk_iteration_reads_the_immutable_chunk_document(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        _seed_chunk_input(s3_client, execution_prefix)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["data"] = inputs.data
            seen["source"] = inputs.source_instance_id
            seen["phase"] = ctx.invocation_phase
            seen["chunk_index"] = ctx.chunk_index
            seen["map_block"] = ctx.map_block
            return {"processed": len(inputs.data.get("items", []))}

        result = execute(_chunk_event(base_event, execution_prefix), lambda_context)
        assert result["status"] == "completed"
        # The handler saw the CHUNK document, not the node's seeded input.
        assert seen["data"]["chunk_key"] == "chunk-1[10-19]"
        assert len(seen["data"]["items"]) == 10
        assert seen["source"] == MAP_INSTANCE  # parsed from the map-run URI
        assert seen["chunk_index"] == 1
        assert seen["map_block"]["map_run_id"] == "mr-test"
        assert seen["phase"] == ""  # phase belongs to map-items, not chunks

    def test_chunk_iteration_inherits_the_map_nodes_lineage(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        """A chunk carries no `generation` of its own; the MAP node's output
        envelope does (everything that reached the items). The iteration inherits
        it, so a create inside the map still names the prompts — one hop further."""
        from medialake_node_core.provenance import produced_by

        _seed_chunk_input(s3_client, execution_prefix)
        contribution = {
            "role": "analyze-text",
            "invocationId": "inv-dialogue",
            "assurance": "asserted",
            "hops": 1,
            "model": {"kind": "model", "id": "bedrock/claude", "nameAtWrite": "Claude"},
            "prompt": {"kind": "prompt", "id": "01PROMPT", "version": 1, "nameAtWrite": "Dialogue"},
        }
        s3_client.put_object(
            Bucket=DATA_BUCKET,
            Key=f"{execution_prefix}nodes/{MAP_INSTANCE}/output.json",
            Body=json.dumps({"data": {"lookup": {}}, "generation": [contribution]}).encode(),
        )
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["generation"] = list(inputs.generation)
            seen["produced_by"] = produced_by(ctx, inputs, inputs.data)
            return {"ok": True}

        result = execute(_chunk_event(base_event, execution_prefix), lambda_context)
        assert result["status"] == "completed"
        assert [g["invocationId"] for g in seen["generation"]] == ["inv-dialogue"]
        sent = seen["produced_by"]["contributions"]
        assert [c["invocationId"] for c in sent] == ["inv-dialogue"]
        assert sent[0]["hops"] == 2  # one hop further than the map node recorded
        assert sent[0]["prompt"]["nameAtWrite"] == "Dialogue"

    def test_chunk_iteration_without_a_map_envelope_has_no_lineage(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        _seed_chunk_input(s3_client, execution_prefix)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["generation"] = list(inputs.generation)
            return {"ok": True}

        assert (
            execute(_chunk_event(base_event, execution_prefix), lambda_context)["status"]
            == "completed"
        )
        assert seen["generation"] == []

    def test_missing_chunk_input_is_a_contract_failure(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        """Prepare wrote the manifest before any iteration started — a
        missing chunk input is a broken map run, never an empty default."""
        seed_input(s3_client)  # node-level input exists; chunk input does NOT

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"never": "runs"}

        with pytest.raises(Exception, match="chunk input missing"):
            execute(_chunk_event(base_event, execution_prefix), lambda_context)


class TestChunkOutput:
    def test_output_lands_under_the_chunk_never_the_shared_document(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        _seed_chunk_input(s3_client, execution_prefix)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"results": [1, 2, 3]}

        execute(_chunk_event(base_event, execution_prefix), lambda_context)

        chunk_output = _get_json(
            s3_client, f"{_map_run_prefix(execution_prefix)}chunks/1/output.json"
        )
        assert chunk_output["data"]["results"] == [1, 2, 3]
        # The node's SHARED output.json was never written (concurrent chunks
        # would clobber it).
        shared_key = f"{execution_prefix}nodes/{INSTANCE_ID}/output.json"
        listed = s3_client.list_objects_v2(Bucket=DATA_BUCKET, Prefix=shared_key)
        assert listed.get("KeyCount", 0) == 0

    def test_failed_chunk_writes_durable_failure_json(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        _seed_chunk_input(s3_client, execution_prefix)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("chunk boom")

        with pytest.raises(Exception):
            execute(_chunk_event(base_event, execution_prefix), lambda_context)

        failure = _get_json(s3_client, f"{_map_run_prefix(execution_prefix)}chunks/1/failure.json")
        assert "chunk boom" in json.dumps(failure)
        # The node's shared error.json was never written.
        shared_error = f"{execution_prefix}nodes/{INSTANCE_ID}/error.json"
        listed = s3_client.list_objects_v2(Bucket=DATA_BUCKET, Prefix=shared_error)
        assert listed.get("KeyCount", 0) == 0


class TestNonChunkInvocationsUnaffected:
    def test_plain_invocation_keeps_shared_document_io(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            assert ctx.chunk_index is None
            assert ctx.map_block is None
            return {"ok": True}

        result = execute(base_event, lambda_context)
        assert result["status"] == "completed"
        shared = _get_json(s3_client, f"{execution_prefix}nodes/{INSTANCE_ID}/output.json")
        assert shared["data"]["ok"] is True

    def test_finalize_phase_is_not_a_chunk_invocation(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        """map_block WITHOUT chunk_index (the finalize payload shape) keeps
        normal node I/O — only iterations redirect."""
        seed_input(s3_client)
        manifest_uri = f"s3://{DATA_BUCKET}/{_map_run_prefix(execution_prefix)}manifest.json"
        event = {
            **base_event,
            "phase": "finalize",
            "map": {"map_run_id": "mr-test", "manifest_uri": manifest_uri},
        }

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            assert ctx.invocation_phase == "finalize"
            assert ctx.chunk_index is None
            return NodeOutput(data={"finalized": True})

        result = execute(event, lambda_context)
        assert result["status"] == "completed"
        shared = _get_json(s3_client, f"{execution_prefix}nodes/{INSTANCE_ID}/output.json")
        assert shared["data"]["finalized"] is True


class TestFinalizeLineage:
    def test_finalize_unions_the_chunk_outputs_generation(
        self, s3_client, base_event, execution_prefix, lambda_context
    ):
        """The calls a Map's iterations made live in the chunk envelopes. Finalize
        is where the fan-out rejoins, so its envelope carries their union — else a
        prompt answered under a Map vanished from everything downstream."""
        seed_input(s3_client)
        prefix = _map_run_prefix(execution_prefix)
        manifest_uri = f"s3://{DATA_BUCKET}/{prefix}manifest.json"
        chunks = []
        for index in range(3):
            output_uri = f"s3://{DATA_BUCKET}/{prefix}chunks/{index}/output.json"
            chunks.append(
                {"index": index, "output_uri": output_uri, "failure_uri": output_uri + ".f"}
            )
            if index == 2:
                continue  # a failed chunk has no output and contributes nothing
            s3_client.put_object(
                Bucket=DATA_BUCKET,
                Key=f"{prefix}chunks/{index}/output.json",
                Body=json.dumps(
                    {
                        "data": {"n": index},
                        "generation": [
                            {
                                "role": "read-lower-thirds",
                                # The same call recorded twice collapses to one.
                                "invocationId": "inv-lt" if index == 0 else "inv-lt-b",
                                "assurance": "asserted",
                                "hops": 0,
                                "model": {
                                    "kind": "model",
                                    "id": "bedrock/claude",
                                    "nameAtWrite": "Claude",
                                },
                                "prompt": {
                                    "kind": "prompt",
                                    "id": "01LT",
                                    "version": 1,
                                    "nameAtWrite": "Lower Third",
                                },
                            },
                            {
                                "role": "read-lower-thirds",
                                "invocationId": "inv-lt",
                                "assurance": "asserted",
                                "hops": 0,
                                "model": {
                                    "kind": "model",
                                    "id": "bedrock/claude",
                                    "nameAtWrite": "Claude",
                                },
                            },
                        ],
                    }
                ).encode(),
            )
        s3_client.put_object(
            Bucket=DATA_BUCKET,
            Key=f"{prefix}manifest.json",
            Body=json.dumps({"map_run_id": "mr-test", "chunks": chunks}).encode(),
        )
        event = {
            **base_event,
            "phase": "finalize",
            "map": {"map_run_id": "mr-test", "manifest_uri": manifest_uri},
        }

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(data={"finalized": True})

        assert execute(event, lambda_context)["status"] == "completed"
        shared = _get_json(s3_client, f"{execution_prefix}nodes/{INSTANCE_ID}/output.json")
        ids = [g["invocationId"] for g in shared["generation"]]
        assert ids == ["inv-lt", "inv-lt-b"]
        assert shared["generation"][0]["prompt"]["nameAtWrite"] == "Lower Third"
        assert "generation_truncated" not in shared
