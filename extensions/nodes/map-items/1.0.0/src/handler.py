"""map-items node handler (1.0.1) — chunk-first Map/Reduce.

One Lambda, two phases, dispatched by the compiled Map chain's payload:

* ``phase=prepare`` — resolve ``items_path`` from the upstream output, split
  the items into immutable S3 chunks, write the map-run manifest, and return
  the bounded control block (bare chunk indexes — item payloads never transit
  SFN state). The map identity (``map_run_id``, manifest ref, chunk count)
  rides the NodeRun completion onto the map step row, which is the
  enrichment source for ``map.chunk.*`` events.
* ``phase=finalize`` — always executed on the fail-tolerant path: probes each
  chunk's ``output.json`` / ``failure.json``, applies ``tolerate_percent``,
  streams the configured reduce (``manifest`` always; optional ``concat`` /
  ``merge`` / ``stats``), and raises the contract error class when tolerance
  is exceeded — AFTER the reduce manifest is written.

Idempotency: the map run's S3 layout is keyed by the deterministic
``map_run_id`` — an SFN retry of prepare finds the manifest already present
and reuses it verbatim (never rereads/repartitions upstream content); a
native Redrive arrives with a new epoch and therefore a NEW map run.
"""

from __future__ import annotations

import random
import time
from typing import Any

from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.map_helpers import (
    compute_chunk_id,
    compute_map_run_id,
    input_manifest_hash,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

#: Mirrors domain/map_config.py — the compile already validated; the runtime
#: re-checks the resolved ITEM COUNT (unknowable at compile time).
_ABSOLUTE_MAX_CHUNKS = 5_000


def _resolve_path(data: dict[str, Any], dot_path: str) -> Any:
    current: Any = data
    for part in dot_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _chunk(items: list[Any], config: dict[str, Any]) -> list[list[Any]]:
    chunking = config.get("chunking") or {}
    strategy = chunking.get("strategy")
    if strategy == "size":
        size = int(chunking["chunk_size"])
        return [items[i : i + size] for i in range(0, len(items), size)]
    count = min(int(chunking["chunk_count"]), len(items))
    base, remainder = divmod(len(items), count)
    chunks: list[list[Any]] = []
    start = 0
    for i in range(count):
        length = base + (1 if i < remainder else 0)
        chunks.append(items[start : start + length])
        start += length
    return chunks


def _map_run_prefix(ctx: NodeContext, map_run_id: str) -> str:
    return (
        f"s3://{ctx.data_bucket}/{ctx.execution_prefix}"
        f"nodes/{ctx.instance_id}/map-runs/{map_run_id}/"
    )


def _try_get_json(ctx: NodeContext, uri: str) -> dict[str, Any] | None:
    try:
        return ctx.s3.get_json(uri)
    except Exception:  # noqa: BLE001 — absence probing
        return None


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------


def _prepare(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    items = _resolve_path(inputs.data, str(config.get("items_path", "")))
    if items is None or not isinstance(items, list):
        raise NodeContractError(
            f"items_path {config.get('items_path')!r} did not resolve to a list "
            "in the upstream output"
        )

    min_items = config.get("min_items")
    if min_items is not None and len(items) < int(min_items):
        raise NodeContractError(
            f"Resolved {len(items)} item(s); min_items is {min_items}. "
            "The upstream producer should validate its own emptiness first."
        )

    # Zero items succeed explicitly — downstream routes on empty:true.
    # The control block still carries ALL keys (empty identity): prepare's
    # compiled ResultSelector references every field, and an absent key would
    # fail the state with States.Runtime instead of succeeding empty.
    if not items:
        return NodeOutput(
            data={"empty": True, "item_count": 0, "chunks": []},
            map_control={
                "chunk_indexes": [],
                "chunk_count": 0,
                "map_run_id": "",
                "manifest_uri": "",
            },
        )

    chunks = _chunk(items, config)
    max_iterations = int(config.get("max_iterations", 1000) or 1000)
    if len(chunks) > min(max_iterations, _ABSOLUTE_MAX_CHUNKS):
        raise NodeContractError(
            f"Chunking produced {len(chunks)} chunks; the configured cap is "
            f"{min(max_iterations, _ABSOLUTE_MAX_CHUNKS)}. Increase chunk_size "
            "or reduce the input set."
        )

    manifest_hash = input_manifest_hash(items)
    map_run_id = compute_map_run_id(
        ctx.execution_id, ctx.instance_id, ctx.redrive_epoch, manifest_hash
    )
    prefix = _map_run_prefix(ctx, map_run_id)
    manifest_uri = f"{prefix}manifest.json"

    # Idempotent retry: the manifest is keyed by the deterministic
    # map_run_id — reuse it verbatim; NEVER reread/repartition upstream data.
    existing = _try_get_json(ctx, manifest_uri)
    if existing is not None:
        control = {
            "chunk_indexes": list(range(int(existing["chunk_count"]))),
            "chunk_count": int(existing["chunk_count"]),
            "map_run_id": map_run_id,
            "manifest_uri": manifest_uri,
        }
        return NodeOutput(
            data={
                "empty": False,
                "item_count": int(existing["item_count"]),
                "chunk_count": int(existing["chunk_count"]),
                "map_run_id": map_run_id,
                "manifest_uri": manifest_uri,
                "reused_manifest": True,
            },
            map_control=control,
        )

    chunk_key_path = (config.get("chunking") or {}).get("chunk_key_path")
    manifest_chunks: list[dict[str, Any]] = []
    cursor = 0
    for index, chunk_items in enumerate(chunks):
        start, end = cursor, cursor + len(chunk_items) - 1
        cursor += len(chunk_items)
        if chunk_key_path:
            key_value = _resolve_path(
                chunk_items[0] if isinstance(chunk_items[0], dict) else {},
                chunk_key_path,
            )
            chunk_key = str(key_value) if key_value is not None else f"chunk-{index}[{start}-{end}]"
        else:
            chunk_key = f"chunk-{index}[{start}-{end}]"
        input_uri = f"{prefix}chunks/{index}/input.json"
        ctx.s3.put_json(
            input_uri,
            {
                "map_run_id": map_run_id,
                "chunk_index": index,
                "chunk_id": compute_chunk_id(map_run_id, index),
                "chunk_key": chunk_key,
                "item_range": [start, end],
                "items": chunk_items,
            },
        )
        manifest_chunks.append(
            {
                "index": index,
                "chunk_id": compute_chunk_id(map_run_id, index),
                "chunk_key": chunk_key,
                "item_range": [start, end],
                "item_count": len(chunk_items),
                "input_uri": input_uri,
                "output_uri": f"{prefix}chunks/{index}/output.json",
                "failure_uri": f"{prefix}chunks/{index}/failure.json",
            }
        )

    ctx.s3.put_json(
        manifest_uri,
        {
            "manifest_version": 1,
            "map_run_id": map_run_id,
            "execution_id": ctx.execution_id,
            "node_instance_id": ctx.instance_id,
            "redrive_epoch": ctx.redrive_epoch,
            "input_manifest_hash": manifest_hash,
            "item_count": len(items),
            "chunk_count": len(chunks),
            "chunks": manifest_chunks,
        },
    )

    control = {
        "chunk_indexes": list(range(len(chunks))),
        "chunk_count": len(chunks),
        "map_run_id": map_run_id,
        "manifest_uri": manifest_uri,
    }
    return NodeOutput(
        data={
            "empty": False,
            "item_count": len(items),
            "chunk_count": len(chunks),
            "map_run_id": map_run_id,
            "manifest_uri": manifest_uri,
        },
        map_control=control,
    )


# ---------------------------------------------------------------------------
# finalize
# ---------------------------------------------------------------------------


def _finalize(ctx: NodeContext) -> NodeOutput:
    map_block = ctx.map_block or {}
    manifest_uri = str(map_block.get("manifest_uri") or "")
    if not manifest_uri:
        # Zero-item run: prepare surfaced empty:true and the Map iterated
        # nothing — finalize succeeds with the explicit empty output.
        return NodeOutput(data={"empty": True, "item_count": 0, "outcome": "complete"})

    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks", [])
    reduce_config = ctx.config.get("reduce") or {}
    strategy = str(reduce_config.get("strategy", "manifest") or "manifest")

    # A BLOCKING processor's real output is its task-token callback, which the
    # compiled Map lands on state because the processor Lambda had already
    # written (and returned) its pre-suspend output.json. Fold each callback
    # back into the chunk it answers BEFORE probing and reducing, so every
    # downstream consumer keeps reading exactly one thing: the chunk output in
    # S3.
    callbacks_folded = _fold_callbacks(ctx, chunks, map_block.get("callbacks"))

    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for chunk in chunks:
        output = _try_get_json(ctx, chunk["output_uri"])
        if output is not None:
            succeeded.append(chunk)
            continue
        failure = _try_get_json(ctx, chunk["failure_uri"])
        failed.append(
            {
                "index": chunk["index"],
                "chunk_id": chunk["chunk_id"],
                "chunk_key": chunk["chunk_key"],
                "failure_uri": chunk["failure_uri"] if failure is not None else None,
            }
        )

    prefix = manifest_uri.rsplit("manifest.json", 1)[0]
    reduce_uri = f"{prefix}reduce/{strategy}.json"
    reduce_output = _run_reduce(ctx, strategy, succeeded, reduce_uri, INLINE_MAX_RESULTS)

    failure_policy = ctx.config.get("failure_policy") or {}
    mode = str(failure_policy.get("mode", "fail_fast") or "fail_fast")
    tolerate_percent = int(failure_policy.get("tolerate_percent", 0) or 0)
    failed_percent = (len(failed) / len(chunks) * 100) if chunks else 0.0

    outcome = "complete" if not failed else "partial_success"
    result = NodeOutput(
        data={
            "empty": False,
            "outcome": outcome,
            "item_count": int(manifest.get("item_count", 0)),
            "chunk_count": len(chunks),
            "failed_chunk_count": len(failed),
            "failed_chunks": failed,
            "map_run_id": manifest.get("map_run_id"),
            "manifest_uri": manifest_uri,
            "reduce_strategy": strategy,
            "reduce_uri": reduce_uri,
            "callbacks_folded": callbacks_folded,
            **reduce_output,
        }
    )

    if failed and (mode == "fail_fast" or failed_percent > tolerate_percent):
        # The manifest/reduce output is already durable — raise AFTER.
        raise NodePermanentError(
            f"{len(failed)}/{len(chunks)} chunk(s) failed "
            f"({failed_percent:.1f}% > tolerated {tolerate_percent}%)"
            if mode == "tolerate"
            else f"{len(failed)}/{len(chunks)} chunk(s) failed (fail_fast)"
        )
    return result


def _fold_callbacks(ctx: NodeContext, chunks: list[dict[str, Any]], callbacks: Any) -> int:
    """Merge a blocking processor's task-token callbacks into its chunk outputs.

    A Lambda processor writes ``output.json`` and returns, so the iteration ack
    carries nothing and is discarded. A ``.waitForTaskToken`` processor writes
    ``output.json`` *before it suspends*: that document holds only the handle it
    needed to hand out (a review id), and what the iteration actually produced —
    the reviewer's decision — arrives later as the ``SendTaskSuccess`` payload.
    Step Functions makes that payload the Task result, so the compiled Map lands
    the array on state and this folds each entry back into the chunk it answers.

    Why fold rather than let consumers read state: chunk outputs are the map's
    one output channel, and a consumer folding a manifest — which is the
    established idiom — has no access to the Map's own result. Folding here means
    ``identity-apply`` and every future blocking-fan-out consumer keep reading
    exactly one thing.

    Pairing is positional, which the Map's documented ordering guarantee makes
    exact: the result array is in ``ItemsPath`` order, and ``chunk_indexes`` is
    that array. It is also VERIFIED — when a callback and the chunk output it
    lands on both name a review, a disagreement raises rather than merges,
    because mis-pairing decisions here would attach one reviewer's name to
    somebody else's face.

    Returns:
        The number of chunk outputs rewritten. Zero for a non-blocking map,
        whose ``callbacks`` is absent.
    """
    if not isinstance(callbacks, list) or not callbacks:
        return 0
    if len(callbacks) != len(chunks):
        raise NodeContractError(
            f"the Map returned {len(callbacks)} iteration result(s) for "
            f"{len(chunks)} chunk(s). Callbacks are paired with chunks by "
            "position, so an unequal count means the pairing cannot be trusted "
            "and folding it could apply one iteration's outcome to another's "
            "items."
        )

    by_index = {int(chunk["index"]): chunk for chunk in chunks}
    folded = 0
    for position, callback in enumerate(callbacks):
        if not isinstance(callback, dict):
            continue
        if "chunk_index" in callback and "context" in callback:
            # The tolerate-mode failure Pass passes the ITERATION INPUT through.
            # That chunk's failure.json is what records the outcome; there is no
            # callback to fold.
            continue
        chunk = by_index.get(position)
        if chunk is None:
            continue
        output = _try_get_json(ctx, chunk["output_uri"])
        if output is None:
            # The processor failed before writing an output document; the
            # failure probe below reports it.
            continue
        data = output.get("data")
        if not isinstance(data, dict):
            data = {}
        _assert_same_review(data, callback, int(chunk["index"]))
        # The callback wins on conflict: it is the LATER, authoritative fact
        # about this iteration, and the pre-suspend document is the handle that
        # produced it.
        output["data"] = {**data, **callback}
        output["callback"] = callback
        ctx.s3.put_json(chunk["output_uri"], output)
        folded += 1
    return folded


def _assert_same_review(data: dict[str, Any], callback: dict[str, Any], index: int) -> None:
    """Refuse a callback that answers a different review than the chunk opened."""
    opened = str(data.get("review_id") or data.get("reviewId") or "")
    answered = str(callback.get("reviewId") or callback.get("review_id") or "")
    if opened and answered and opened != answered:
        raise NodeContractError(
            f"chunk {index} opened review {opened!r} but the callback folded onto "
            f"it answers {answered!r}. Applying it would attribute one reviewer's "
            "decision to a different candidate."
        )


def _chunk_payload(output: Any) -> Any:
    """A chunk's own result inside its ``output.json``.

    The middleware writes every output as the node-IO envelope
    ``{data, source_instance_id, source_handle, artifacts}``, so the processor's
    ``results`` sit under ``data``. 1.0.0 read them from the top level and so reduced
    every real chunk to nothing; a top-level document (no ``data``) is still read as-is.
    """
    if isinstance(output, dict) and isinstance(output.get("data"), dict):
        return output["data"]
    return output if isinstance(output, dict) else {}


def _list_results(payload: dict[str, Any]) -> Any:
    return payload.get("results", payload.get("items", []))


def _run_reduce(
    ctx: NodeContext,
    strategy: str,
    succeeded: list[dict[str, Any]],
    reduce_uri: str,
    inline_max: int = 0,
) -> dict[str, Any]:
    """Stream the configured reduce over successful chunk outputs.

    One chunk output in memory at a time — finalizers never load the whole
    map run. Merge order is ascending chunk index; merge conflicts resolve
    last-writer-wins with the conflict count recorded.

    A ``concat`` or ``merge`` result of at most *inline_max* entries is also returned
    on the step output as ``results`` (1.0.1), so the next step can reference it
    (``{{nodes.<alias>.output.results}}``) instead of reading the reduce document from
    S3. A larger one sets ``results_inline: false``. Both strategies always came back
    empty in 1.0.0 (see :func:`_chunk_payload`), so no consumer depends on their old
    output; ``manifest`` and ``stats`` outputs are unchanged.
    """
    ordered = sorted(succeeded, key=lambda c: int(c["index"]))
    if strategy == "manifest":
        # The manifest itself is the reduce output — nothing to materialize.
        ctx.s3.put_json(reduce_uri, {"strategy": "manifest", "chunks": len(ordered)})
        return {}

    if strategy == "concat":
        combined: list[Any] = []
        for chunk in ordered:
            results = _list_results(_chunk_payload(ctx.s3.get_json(chunk["output_uri"])))
            if isinstance(results, list):
                combined.extend(results)
        ctx.s3.put_json(reduce_uri, {"strategy": "concat", "results": combined})
        return {"result_count": len(combined), **_inline(combined, inline_max)}

    if strategy == "merge":
        merged: dict[str, Any] = {}
        conflicts = 0
        for chunk in ordered:
            payload = _chunk_payload(ctx.s3.get_json(chunk["output_uri"]))
            results = payload.get("results", payload)
            if isinstance(results, dict):
                conflicts += len(set(results) & set(merged))
                merged.update(results)  # ascending index — last writer wins
        ctx.s3.put_json(
            reduce_uri,
            {"strategy": "merge", "results": merged, "conflict_count": conflicts},
        )
        return {
            "result_count": len(merged),
            "merge_conflicts": conflicts,
            **_inline(merged, inline_max),
        }

    # stats
    count = 0
    numeric_sum = 0.0
    numeric_count = 0
    for chunk in ordered:
        results = _list_results(_chunk_payload(ctx.s3.get_json(chunk["output_uri"])))
        if isinstance(results, list):
            count += len(results)
            for value in results:
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    numeric_sum += float(value)
                    numeric_count += 1
    stats = {
        "strategy": "stats",
        "result_count": count,
        "numeric_count": numeric_count,
        "numeric_sum": numeric_sum,
        "numeric_mean": (numeric_sum / numeric_count) if numeric_count else None,
    }
    ctx.s3.put_json(reduce_uri, stats)
    return {"result_count": count}


def _inline(results: Any, inline_max: int) -> dict[str, Any]:
    if inline_max <= 0:
        return {}
    if len(results) <= inline_max:
        return {"results": results, "results_inline": True}
    return {"results_inline": False}


#: Most concat/merge entries also returned on the step output. The output is one S3
#: object a downstream step reads whole; a bigger result stays in the reduce document.
INLINE_MAX_RESULTS = 1000


# ---------------------------------------------------------------------------
# entry
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    jitter_ms = int(ctx.config.get("initial_jitter_ms", 0) or 0)
    if jitter_ms and ctx.invocation_phase == "prepare":
        time.sleep(random.uniform(0, jitter_ms) / 1000.0)  # noqa: S311 — decorrelation only

    if ctx.invocation_phase == "prepare":
        return _prepare(ctx, inputs)
    if ctx.invocation_phase == "finalize":
        return _finalize(ctx)
    raise NodeContractError(
        f"map-items requires a phase (prepare|finalize); got {ctx.invocation_phase!r}. "
        "This node only runs inside its compiled Map chain."
    )
