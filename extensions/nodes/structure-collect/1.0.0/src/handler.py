"""Collect a completed song-structure job.

Runs after ``wait-for-async-job`` resumes the execution. Reads the structure result and
turns it into the three things the rest of the pipeline consumes:

* ``section_items`` — OTIO timeline segments, one per labelled section, ready for
  ``update-asset-metadata`` at ``grain=segments`` (the ``audio.song-structure`` lane).
* ``structure`` — the asset-grain summary (per-region BPM, section counts, the model pin,
  and whether separation was reused) for the ``audio.structure`` asset-whole namespace —
  a DIFFERENT name from the lane, because one namespace id carries one grain.
* ``beats_artifact_uri`` — a POINTER to the beat grid, not the grid itself.

**Beats are referenced, never inlined.** A three-minute track at 120 BPM is ~360 beats,
and a two-hour asset with an hour of music is tens of thousands. Step Functions state is
capped at 256 KB and the segments route at 1,000 items per call, so carrying beats through
the payload would work on a single clip and fail on the content this feature exists for.
The result manifest already lives in S3 with the full grid inside it, so the URI is the
honest thing to pass along.

**Section times are already asset-relative.** The serving container rebases every section,
beat and downbeat by its region's offset before writing the manifest, so this node converts
milliseconds to OTIO seconds and does no arithmetic on the timeline. That split matters: the
container is the only place that knows how each region was cropped.

A skipped upstream (no music, or no job submitted) yields empty lists and
``status="skipped"``, so the metadata writers downstream no-op rather than publishing an
empty lane over a good one.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "SECTION_LABELS",
    "handler",
    "resolve_job_id",
    "section_items_from_manifest",
    "structure_summary",
]

logger = logging.getLogger(__name__)

#: All-In-One's label vocabulary. Named so a model variant emitting something else is a
#: visible mismatch rather than a silently-unrecognised section on the timeline — the
#: labels are what a search facet and a UI lane colour key on.
SECTION_LABELS: frozenset[str] = frozenset(
    {
        "start",
        "end",
        "intro",
        "outro",
        "break",
        "bridge",
        "inst",
        "solo",
        "verse",
        "chorus",
    }
)


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job id from a resumed ``wait-for-async-job`` payload.

    ``None`` means nothing ran — a skipped upstream — which the caller distinguishes from
    "something ran and we cannot find it", because the first is a normal outcome and the
    second is a bug.
    """
    handle = _as_record(data.get("job_handle"))
    for candidate in (
        data.get("job_id"),
        handle.get("job_id"),
        _as_record(data.get("completion_result")).get("job_id"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return None


def _otio_range(start_ms: int, end_ms: int) -> dict[str, Any]:
    """An OTIO time range in seconds, as the segments route expects.

    Duration is clamped at zero: a manifest whose end precedes its start would otherwise
    become a negative duration, which the schema rejects for the whole batch — losing every
    other section over one bad entry.
    """
    return {
        "start_time": {"value": start_ms / 1000.0, "rate": 1.0},
        "duration": {"value": max(0.0, (end_ms - start_ms) / 1000.0), "rate": 1.0},
    }


def section_items_from_manifest(
    manifest: dict[str, Any],
    *,
    model: str | None = None,
    model_version: str | None = None,
) -> list[dict[str, Any]]:
    """Flatten a structure manifest into OTIO segment items for the lane.

    One item per region×section. Times are taken as-is: the serving container has already
    rebased them to asset time, and re-adding the region offset here would double it.

    An unrecognised label is KEPT, with a flag, rather than dropped: a model variant that
    adds a label should surface it for review, and discarding sections would leave gaps in a
    lane that reads as "nothing happens here".
    """
    items: list[dict[str, Any]] = []
    regions = manifest.get("regions")
    if not isinstance(regions, list):
        return items

    for region_index, region_entry in enumerate(regions):
        region = _as_record(region_entry)
        bpm = region.get("bpm")
        sections = region.get("sections")
        if not isinstance(sections, list):
            continue
        for section in sections:
            record = _as_record(section)
            start_ms = record.get("startMs")
            end_ms = record.get("endMs")
            label = record.get("label")
            if not isinstance(start_ms, int) or not isinstance(end_ms, int):
                continue
            if not isinstance(label, str) or not label.strip():
                continue
            payload: dict[str, Any] = {
                "label": label,
                "regionIndex": region_index,
            }
            if isinstance(bpm, int):
                # Carried on every section so a lane query can facet by tempo without
                # joining back to the asset-grain summary.
                payload["bpm"] = bpm
            if label not in SECTION_LABELS:
                payload["unknownLabel"] = True
            if model:
                payload["model"] = model
            if model_version:
                payload["modelVersion"] = model_version
            items.append({"timeRange": _otio_range(start_ms, end_ms), "payload": payload})
    return items


def structure_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """The asset-grain summary written to the ``audio.structure`` whole namespace.

    A DIFFERENT namespace from the ``audio.song-structure`` segment lane, and it has to
    be: one namespace id carries exactly one grain. The lane is registered
    ``grain="segment"``, and the asset-whole plane does NOT enforce grain (only
    ``manage_segments`` does, via ``SEGMENT_GRAIN_MISMATCH``), so writing this summary to
    the lane's own name would silently succeed and leave an asset-whole value sitting on
    a namespace the timeline tree reads as a lane.

    Deliberately small: BPM per region, section counts, the model pin, and the reuse fact.
    Beats and downbeats are NOT here — see the module docstring.
    """
    regions = manifest.get("regions")
    regions = regions if isinstance(regions, list) else []
    provenance = _as_record(manifest.get("provenance"))

    per_region: list[dict[str, Any]] = []
    for index, region_entry in enumerate(regions):
        region = _as_record(region_entry)
        sections = region.get("sections")
        entry: dict[str, Any] = {
            "regionIndex": index,
            "startMs": region.get("startMs"),
            "endMs": region.get("endMs"),
            "sectionCount": len(sections) if isinstance(sections, list) else 0,
            "beatCount": len(region["beats"]) if isinstance(region.get("beats"), list) else 0,
        }
        if isinstance(region.get("bpm"), int):
            entry["bpm"] = region["bpm"]
        per_region.append(entry)

    summary: dict[str, Any] = {
        "model": manifest.get("model"),
        "modelVersion": provenance.get("modelVersion"),
        "ensemble": provenance.get("ensemble"),
        "regionCount": len(per_region),
        "regions": per_region,
    }
    # The cost fact, surfaced from the result rather than inferred: whether All-In-One
    # reused separation's stems or paid for its own HTDemucs run.
    if "stemsReused" in provenance:
        summary["stemsReused"] = provenance.get("stemsReused")
    return summary


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read the finished structure job and emit lane items plus a summary."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    handle_meta = _as_record(_as_record(data.get("job_handle")).get("metadata"))

    asset_id = (
        (config.get("assetId") or "").strip() or data.get("asset_id") or handle_meta.get("asset_id")
    )
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this node "
            "after structure-analyze-submit."
        )

    job_id = resolve_job_id(data)
    if job_id is None:
        log.info(
            "STRUCTURE_COLLECT_SKIPPED",
            extra={
                "journal_event": "STRUCTURE_COLLECT_SKIPPED",
                "reason": "no_upstream_job",
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "section_items": [],
                "structure": None,
                "beats_artifact_uri": None,
                "skipped": {
                    "reason": "no_upstream_job",
                    "detail": (
                        "Structure analysis was skipped upstream (no music detected), so "
                        "there is no result to collect."
                    ),
                },
            },
            status="skipped",
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        # The router only resumes on a terminal event, so a non-succeeded status here means
        # the job failed. Surfaced rather than returning empty lists, which would publish an
        # empty lane over a good one and read as "this track has no structure".
        raise RuntimeError(
            f"Structure job {job_id} is '{status}', not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _as_record(job.get("result"))
    result_uri = result.get("resultUri")
    if not isinstance(result_uri, str) or not result_uri.startswith("s3://"):
        raise RuntimeError(
            f"Structure job {job_id} succeeded without an S3 resultUri "
            f"(result keys: {sorted(result)}). There is nothing to read."
        )

    manifest = _as_record(ctx.s3.get_json(result_uri))
    provenance = _as_record(manifest.get("provenance"))
    items = section_items_from_manifest(
        manifest,
        model=manifest.get("model"),
        model_version=provenance.get("modelVersion"),
    )
    summary = structure_summary(manifest)

    unknown = sum(1 for item in items if item["payload"].get("unknownLabel"))
    if unknown:
        log.warning(
            "STRUCTURE_UNKNOWN_LABELS",
            extra={
                "journal_event": "STRUCTURE_UNKNOWN_LABELS",
                "count": unknown,
                "detail": (
                    "Sections carried labels outside All-In-One's known vocabulary. They "
                    "are published with unknownLabel=true rather than dropped; a UI lane "
                    "or search facet keyed on the label set will not recognise them."
                ),
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    log.info(
        "STRUCTURE_COLLECTED",
        extra={
            "journal_event": "STRUCTURE_COLLECTED",
            "asset_id": asset_id,
            "job_id": job_id,
            "section_item_count": len(items),
            "region_count": summary.get("regionCount"),
            "stems_reused": summary.get("stemsReused"),
            "result_uri": result_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "section_items": items,
            "structure": summary,
            # A POINTER to the beat grid. The manifest holds every beat and downbeat; a
            # two-hour asset's grid does not fit in Step Functions state, and the segments
            # route caps a call at 1,000 items.
            "beats_artifact_uri": result_uri,
        }
    )
