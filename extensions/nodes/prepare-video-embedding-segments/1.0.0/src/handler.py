"""prepare-video-embedding-segments node handler (1.0.0).

Time-range-native model input: the prepare phase splits a long-form source
into logical range descriptors, each bounded by the model's maximum input
duration, carrying GLOBAL source time offsets. It never creates physical
clips — if a provider cannot consume time ranges, that requires the explicit
future ``segment-media-for-model`` capability, not implicit clipping.

The module also owns the **Reduce A coverage validation**: segment
outputs retain global offsets, and the reducer rejects gaps, duplicate
canonical windows, model/version mismatch, and invalid source-time coverage.
The validation is a pure function so the finalize path (and tests) exercise
exactly the deployed logic.

Prepare also registers the pending **EmbeddingSet** so lineage exists
from plan time; the manifest declares ``deterministic: false`` so the
registration side-effect genuinely executes on every run (a reuse-cached
prepare would skip the pending reset a re-run depends on).
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.errors import NodeContractError
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

#: Absolute ceiling on descriptors per plan — a plan larger than the Inline
#: Map chunk cap could never execute anyway.
_MAX_SEGMENTS = 5_000


def plan_segments(duration_seconds: float, max_segment_seconds: int) -> list[dict[str, Any]]:
    """Split ``[0, duration)`` into contiguous ranges of at most the model cap.

    Offsets are GLOBAL source times — ``[0, 3h) [3h, 6h) [6h, 8h)`` for an
    8-hour source with a 3-hour cap. Ranges are half-open, contiguous by
    construction, and the final range carries the remainder.
    """
    if duration_seconds <= 0:
        raise NodeContractError("source duration must be positive")
    if max_segment_seconds <= 0:
        raise NodeContractError("max_segment_seconds must be positive")

    segments: list[dict[str, Any]] = []
    start = 0.0
    index = 0
    while start < duration_seconds:
        end = min(start + max_segment_seconds, duration_seconds)
        segments.append(
            {
                "index": index,
                "start_seconds": start,
                "end_seconds": end,
            }
        )
        start = end
        index += 1
        if index > _MAX_SEGMENTS:
            raise NodeContractError(
                f"segment plan exceeds {_MAX_SEGMENTS} descriptors; raise "
                "max_segment_seconds or reduce the source scope"
            )
    return segments


def validate_coverage(
    segments: list[dict[str, Any]],
    *,
    duration_seconds: float,
    model_id: str,
    model_version: str,
) -> list[str]:
    """Reduce A validation — returns the list of coverage defects.

    Rejects (an empty return means the coverage is valid):

    * **gaps / overlaps** — sorted by start, each range must begin exactly
      where the previous one ended;
    * **duplicate canonical windows** — two ranges with the same
      ``[start, end)`` identity;
    * **model/version mismatch** — a segment produced by a different model
      or version than the set it claims to belong to;
    * **invalid source-time coverage** — negative offsets, inverted ranges,
      coverage not starting at 0, or not ending at the source duration.
    """
    defects: list[str] = []
    if not segments:
        return [f"no segments cover the {duration_seconds}s source"]

    seen: set[tuple[float, float]] = set()
    ordered = sorted(segments, key=lambda s: (float(s["start_seconds"]), float(s["end_seconds"])))

    for seg in ordered:
        start = float(seg["start_seconds"])
        end = float(seg["end_seconds"])
        if start < 0 or end <= start:
            defects.append(f"invalid range [{start}, {end})")
        window = (start, end)
        if window in seen:
            defects.append(f"duplicate canonical window [{start}, {end})")
        seen.add(window)
        seg_model = seg.get("model_id")
        seg_version = seg.get("model_version")
        if seg_model is not None and seg_model != model_id:
            defects.append(f"model mismatch: segment carries {seg_model!r}, set is {model_id!r}")
        if seg_version is not None and seg_version != model_version:
            defects.append(
                f"model version mismatch: segment carries {seg_version!r}, set is {model_version!r}"
            )

    cursor = 0.0
    for seg in ordered:
        start = float(seg["start_seconds"])
        end = float(seg["end_seconds"])
        if start > cursor:
            defects.append(f"coverage gap [{cursor}, {start})")
        elif start < cursor:
            defects.append(f"coverage overlap at {start} (previous range ends at {cursor})")
        cursor = max(cursor, end)
    if cursor < duration_seconds:
        defects.append(f"coverage ends at {cursor}, source duration is {duration_seconds}")
    elif cursor > duration_seconds:
        defects.append(f"coverage extends to {cursor}, past the {duration_seconds}s source")

    return defects


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    model_id = str(config.get("model_id") or "")
    model_version = str(config.get("model_version") or "")
    if not model_id or not model_version:
        raise NodeContractError("model_id and model_version are required")

    duration_path = str(config.get("duration_path") or "duration_seconds")
    raw_duration = _resolve_path(dict(inputs.data), duration_path)
    try:
        duration_seconds = float(raw_duration)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise NodeContractError(
            f"source duration not resolvable at {duration_path!r} — the "
            "upstream payload must carry the media duration in seconds"
        ) from None

    max_segment_seconds = int(config.get("max_segment_seconds", 10_800) or 10_800)
    segments = plan_segments(duration_seconds, max_segment_seconds)

    # Every descriptor carries the model + sampling provenance so a chunk
    # processor can never mix models within one map run (the Reduce A rule).
    sampling = dict(config.get("sampling") or {})
    for seg in segments:
        seg["model_id"] = model_id
        seg["model_version"] = model_version

    # EmbeddingSet registration: prepare registers the pending set so
    # lineage exists from plan time. expected_chunk_count == segment_count —
    # the embedding flow pairs this node with map-items at chunk_size 1 (one range
    # descriptor per chunk), so chunks == segments by construction; the
    # finalize step can then account every chunk against this expectation.
    embedding_set_id = ""
    asset_id = ""
    if bool(config.get("register_embedding_set", True)):
        asset_id_path = str(config.get("asset_id_path") or "asset_id")
        asset_id = str(_resolve_path(dict(inputs.data), asset_id_path) or "")
        if not asset_id:
            raise NodeContractError(
                f"asset identity not resolvable at {asset_id_path!r} — required "
                "to register the EmbeddingSet (set register_embedding_set: false "
                "to plan segments without lineage)"
            )
        representation_id = str(
            _resolve_path(
                dict(inputs.data),
                str(config.get("representation_id_path") or "representation_id"),
            )
            or ""
        )
        registration = ctx.assets.create_embedding_set(
            asset_id,
            model_id=model_id,
            model_version=model_version,
            representation_id=representation_id,
            sampling=sampling,
            expected_chunk_count=len(segments),
            execution_id=ctx.execution_id,
        )
        embedding_set_id = str(registration.get("embedding_set_id") or "")

    ctx.logger.info(
        "Planned time-range-native embedding segments",
        extra={
            "segment_count": len(segments),
            "duration_seconds": duration_seconds,
            "max_segment_seconds": max_segment_seconds,
            "embedding_set_id": embedding_set_id,
        },
    )
    return NodeOutput(
        data={
            "items": segments,
            "segment_count": len(segments),
            "duration_seconds": duration_seconds,
            "model_id": model_id,
            "model_version": model_version,
            "sampling": sampling,
            # Lineage — the downstream finalize step references these via
            # {{nodes.<alias>.output.embedding_set_id}} / .asset_id.
            "embedding_set_id": embedding_set_id,
            "asset_id": asset_id,
        }
    )
