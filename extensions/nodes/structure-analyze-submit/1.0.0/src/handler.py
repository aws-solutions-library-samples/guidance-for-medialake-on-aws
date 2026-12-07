"""Submit a song-structure analysis job.

The structure counterpart to ``separate-stems-submit``, and deliberately its twin: hands a
request to the Models Service asynchronously, returns a job handle for a downstream
``wait-for-async-job``, never waits. Same self-skip, same region hints, same alias
indirection, same flat ``{event_source, job_id}`` handle shape.

What is different is one field, and it is the point of the story:

**``stemsManifestUri`` — reuse, not re-separation.** All-In-One runs HTDemucs itself before
analysing. Separation has already done that work, and Demucs is the dominant cost in this
pipeline, so the separation result's manifest URI rides the request and the serving
container places those stems into allin1's demix cache. Passing it is a v1 requirement
rather than an optimisation: without it every structure job silently pays for a second
full separation and still returns a correct-looking answer.

The manifest is read from ``separation-collect``'s ``stems_manifest_uri``, so this node
belongs downstream of the separation chain rather than beside it. That is the ONLY reason
structure waits on separation — the analysis itself has no dependency on stems it did not
have to produce.

**Regions must be the separation's regions.** The serving container pairs the request's
regions with the manifest's by index and refuses to reuse a span that does not match, so a
region list invented here rather than carried through from the same detector would degrade
to a full re-separation. They are therefore taken from the upstream output, not re-derived.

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
    "MODELS_EVENT_SOURCE",
    "handler",
    "resolve_audio_uri",
    "resolve_regions",
    "resolve_stems_manifest_uri",
]

logger = logging.getLogger(__name__)

DEFAULT_MODEL_ALIAS = "audio-structure-default"

#: The event source the pipelines async-job router correlates Models Service completions
#: on. Must match the separation submit node's value and the Models Service's own domain
#: events — ``wait-for-async-job`` registers the task token under this key.
MODELS_EVENT_SOURCE = "media-lake.models"


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the analysis master's ``s3://`` URI.

    Priority: explicit config → the ``audio_uri`` the separation chain echoed → the
    ``normalized`` component from ``audio-normalize`` → a bare ``s3_uri``.

    ``audio_uri`` comes first among the derived options on purpose: structure must analyse
    the SAME master separation separated, or the reused stems belong to different audio.
    """
    configured = config.get("audioUri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured audioUri must be an s3:// URI: {configured}")
        return configured

    normalized = _as_record(data.get("normalized"))
    for candidate in (
        data.get("audio_uri"),
        normalized.get("uri"),
        data.get("s3_uri"),
    ):
        if isinstance(candidate, str) and candidate.startswith("s3://"):
            return candidate

    raise ValueError(
        "Could not resolve the audio URI. Provide config.audioUri, or place this node "
        "downstream of audio-normalize / separation-collect so the analysis master's URI "
        "is on the input."
    )


def resolve_stems_manifest_uri(config: dict[str, Any], data: dict[str, Any]) -> str | None:
    """The separation result manifest to reuse stems from, or None.

    None is not an error: structure analysis works without it by separating for itself, and
    an asset that skipped separation legitimately has no manifest. It IS expensive, so the
    caller logs the absence rather than passing it over in silence.

    An unresolved ``{{nodes.*}}`` template is treated as absent for the same reason
    ``separation-collect`` does it: forwarding the literal string would have the serving
    container try to GetObject a key named ``{{nodes...}}``, which fails as an S3 error
    rather than as the configuration mistake it is.
    """
    configured = config.get("stemsManifestUri")
    if isinstance(configured, str) and configured.strip() and "{{" not in configured:
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured stemsManifestUri must be an s3:// URI: {configured}")
        return configured

    candidate = data.get("stems_manifest_uri")
    if isinstance(candidate, str) and candidate.startswith("s3://"):
        return candidate
    return None


def resolve_regions(data: dict[str, Any]) -> list[dict[str, int]]:
    """The regions to analyse, carried through from upstream.

    Read from the separation chain's echoed ``regions`` first, then from the detector's
    ``music_segments``. The order matters: the serving container refuses to reuse stems for
    a span that does not match the manifest's, so regions that agree with the separation are
    worth more than regions freshly derived from the detector — even though both come from
    the same place in a healthy pipeline.

    Malformed entries are dropped rather than failing the job, matching
    ``separate-stems-submit``: a region list is a cost hint, and refusing the whole
    analysis over one bad span trades a cheap job for no job.
    """
    for key in ("regions", "music_segments"):
        raw = data.get(key)
        if not isinstance(raw, list):
            continue
        regions: list[dict[str, int]] = []
        for entry in raw:
            record = _as_record(entry)
            start = record.get("startMs")
            end = record.get("endMs")
            if not isinstance(start, int) or not isinstance(end, int):
                continue
            if start < 0 or end <= start:
                continue
            regions.append({"startMs": start, "endMs": end})
        if regions:
            return regions
    return []


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Submit the structure job and emit its handle."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = (config.get("assetId") or "").strip() or data.get("asset_id")
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this node "
            "after a step that emits asset_id."
        )

    require_music = bool(config.get("requireMusic", True))
    has_music = data.get("has_music")
    if require_music and has_music is False:
        # The same cost gate as separation, and the same reason it is in the node rather
        # than a conditional-branch: a Choice-bearing pipeline is emitted sequentially and
        # loses the parallelism the analysis chains depend on.
        log.info(
            "STRUCTURE_SKIPPED",
            extra={
                "journal_event": "STRUCTURE_SKIPPED",
                "reason": "no_music_detected",
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "event_source": None,
                "job_id": None,
                "regions": [],
                "skipped": {
                    "reason": "no_music_detected",
                    "detail": (
                        "The upstream detector reported no music; structure analysis "
                        "was not submitted and downstream collection is a no-op."
                    ),
                },
            },
            status="skipped",
        )

    # A skipped separation upstream leaves a null job handle and no manifest. Structure can
    # still run — it will separate for itself — so this is not a skip, but it IS the
    # expensive path and the log says so.
    audio_uri = resolve_audio_uri(config, data)
    regions = resolve_regions(data)
    stems_manifest_uri = resolve_stems_manifest_uri(config, data)
    model = (config.get("model") or "").strip() or DEFAULT_MODEL_ALIAS

    model_input: dict[str, Any] = {"audioUri": audio_uri}
    if regions:
        model_input["regions"] = regions
    if stems_manifest_uri:
        model_input["stemsManifestUri"] = stems_manifest_uri
    else:
        log.warning(
            "STRUCTURE_WITHOUT_STEM_REUSE",
            extra={
                "journal_event": "STRUCTURE_WITHOUT_STEM_REUSE",
                "reason": "no_stems_manifest",
                "detail": (
                    "No stems manifest was resolved, so All-In-One will run HTDemucs "
                    "itself — roughly doubling this job's GPU cost. Place this node "
                    "downstream of separation-collect, or set config.stemsManifestUri."
                ),
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    response = ctx.models.invoke(
        model,
        model_input,
        mode="audio-structure",
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    job_id = response.get("jobId")
    if not job_id:
        raise RuntimeError(
            f"The Models Service accepted the structure request without returning a "
            f"jobId (response keys: {sorted(response)}). Nothing can wait on it."
        )

    log.info(
        "STRUCTURE_SUBMITTED",
        extra={
            "journal_event": "STRUCTURE_SUBMITTED",
            "asset_id": asset_id,
            "job_id": job_id,
            "model": model,
            "region_count": len(regions),
            "audio_uri": audio_uri,
            "reuses_stems": bool(stems_manifest_uri),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_uri": audio_uri,
            # Flat `event_source` / `job_id` at the top of `data`, NOT nested under a
            # `job_handle` key: the middleware hands the upstream's whole `data` dict to the
            # wait handler and does not project a sub-object, so nesting them makes
            # wait-for-async-job read None for both and fail while this output looks
            # correct in isolation. Cost a debugging cycle on the separation node; stated
            # here so it does not cost another.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "metadata": {
                "asset_id": asset_id,
                "capability": "audio-structure",
                "model": model,
                "regions": regions,
                "reusesStems": bool(stems_manifest_uri),
            },
            "regions": regions,
            "stems_manifest_uri": stems_manifest_uri,
            "status": response.get("status"),
        }
    )
