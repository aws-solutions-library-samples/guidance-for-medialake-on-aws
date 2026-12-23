"""Analyze Video node handler (1.2.0) — TwelveLabs Pegasus through the Models Service.

Runs a video-understanding prompt against an asset's video and returns the
answer as **time-coded segments**: each one a ``start``/``end`` span on the asset's
own timeline plus the fields the prompt asked for. The node never touches a
provider SDK or an API key; it asks the Models Service (``ctx.models``) for an
``invoke`` with ``mode: video-analyze``, and the Models Service compiles the
prompt through the Prompt Service, applies tenant policy and cost tracking, and
calls Pegasus — on Amazon Bedrock (the default, IAM-authenticated) or on the
TwelveLabs platform (the tenant's TwelveLabs provider and key).

WHY IT IS ASYNCHRONOUS BY DEFAULT
---------------------------------

Pegasus **segmentation** — the prompt's ``segment_definition_array`` contract — runs
for minutes on both destinations (about six minutes for a two-hour programme with
three definitions on Bedrock; a provider-side task on TwelveLabs), and even general
analysis of a news programme outlives API Gateway's 29-second ceiling. So the
default is the same three-step shape ``analyze-text`` uses:

    analyze-video[submit] → wait-for-async-job → analyze-video[collect] → …

One node covers both ends. A ``job_handle`` for ``media-lake.models`` arriving from
the resumed wait makes this instance read the finished job; anything else makes it
submit. Nothing polls — the Models Service publishes ``ModelJobCompleted`` when the
analysis finishes and the pipeline's async-job router resumes the execution.

THE MEDIA REACHES THE MODEL AS AN s3:// URI
-------------------------------------------

The video is resolved to the underlying S3 object of the requested representation
(the viewing proxy by default) and sent as ``input.videoS3Uri``. Amazon Bedrock
reads that object directly (it must be in the deployment's Region and under
2 GiB); for TwelveLabs the Models Service presigns it with a TTL long enough to
survive the provider's own task queue. A URL minted here would expire while a task
waited, and TwelveLabs reports an expired URL as ``video_file_broken`` — a message
that blames the file.

THE DURATION PRICES THE CALL
----------------------------

Pegasus bills per second of input video, and neither destination reports the
seconds it processed. So the node sends the asset's probed duration as
``input.mediaDurationSec``; without it the Models Service records the call with no
video seconds and reports its cost as unknown rather than understating it.

LONG VIDEOS: PARTS AND WINDOWS (1.2.0)
-------------------------------------

Amazon Bedrock refuses Pegasus on a FILE longer than two hours, whatever window the
request names, and on a dense hour of music it can answer "Unprocessable video" to the
full set of segment definitions while both halves of the same file succeed. So the
analysis can be split into passes:

* ``parts`` — Split Video's ``output.parts``: separate files, each with its offset on
  the source and the span it keeps.
* ``windowSeconds`` — windows on one file (or on each part) via Pegasus's own start and
  end times, ``windowOverlapSeconds`` apart.

Every pass is submitted at once as its own Models Service job. The wait follows the
longest one; the collect step reads them all, polling any still running (and, past its
own budget, raising a throttled error so Step Functions calls it again). A pass that
fails with "Unprocessable video" is re-run as two halves. Segments are moved onto the
source timeline (``offsetSec`` + the time Pegasus reports) and each is kept once: by
the pass whose kept span holds its start. The lane writers downstream see one result,
exactly as from a single pass. Without ``parts`` or ``windowSeconds`` the node behaves
as 1.1.1.

THE OUTPUT FEEDS A TIMELINE LANE
--------------------------------

Besides the normalized ``segments``, the node emits ``segment_items`` —
``[{timeRange, payload}]`` in the OTIO shape ``update-asset-metadata``
(``grain: segments``) writes. ``payloadMapping`` projects each segment's fields onto
the lane's schema fields, so a prompt can ask for more than a lane stores without
the write failing strict validation.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodeThrottledError,
        SubjectUnavailableError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodeThrottledError,
        SubjectUnavailableError,
        node_handler,
    )


from medialake_node_core.models_jobs import (  # noqa: E402
    MODELS_EVENT_SOURCE,
    ModelsJobError,
    incoming_models_job,
    models_job_handle,
    read_finished_job,
    read_job_result,
)

logger = logging.getLogger(__name__)

#: The event source the pipeline's async-job router recognises for Models Service
#: jobs. Must match ``CORRELATION_PATHS`` in the router exactly, or the wait node
#: parks the execution against a key nothing resumes.
EVENT_SOURCE = MODELS_EVENT_SOURCE

_DEFAULT_PURPOSE = "proxy/viewing"


_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

#: A segment-field placeholder in ``payloadMapping``: SINGLE braces, ``{people}``.
#:
#: Not ``{{people}}``: double braces are the node middleware's reference syntax, and
#: a name that is not one of its namespaces is passed through verbatim — which works
#: by accident and is refused in shipped templates for exactly that reason. Single
#: braces are this node's own, resolved only against the segment's fields.
_FIELD_PATTERN = re.compile(r"(?<!\{)\{\s*([a-zA-Z0-9_]+)\s*\}(?!\})")

#: Every key the node promises on every non-submit outcome. A key present on success
#: and absent on skip becomes the literal ``"{{nodes...}}"`` string in a downstream
#: template, so the surface is total.
OUTPUT_KEYS = (
    "asset_id",
    "representation_id",
    "text",
    "segments",
    "segment_items",
    "segment_items_by_definition",
    "segment_count",
    "provider",
    "usage",
    "prompt_id",
    "prompt_diagnostics",
    "job_id",
    "async",
    "skipped_reason",
    "status",
)


class AnalyzeVideoConfigError(ValueError):
    """A configuration or wiring problem the author must fix; never retried."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _resolve_path(data: Any, path: str) -> Any:
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
            current = current[int(segment)]
        else:
            return None
    return current


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    """Substitute ``{{path}}`` references in a string against ``data``."""
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        resolved = _resolve_path(data, match.group(1))
        if resolved is None:
            return ""
        if isinstance(resolved, list):
            return ", ".join(str(item) for item in resolved)
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _optional_number(config: dict[str, Any], key: str) -> float | None:
    raw = config.get(key)
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise AnalyzeVideoConfigError(
            f"analyze-video: '{key}' must be a number, got {raw!r}"
        ) from exc


#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"


def _resolve_prompt_ref(config: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """``(prompt_id, promptRef, binding label)``: the id plus ONE of version, label, range."""
    prompt_cfg = config.get("prompt")
    if not isinstance(prompt_cfg, dict) or not prompt_cfg.get("promptId"):
        raise AnalyzeVideoConfigError("analyze-video: 'prompt' must reference a prompt by promptId")
    ref: dict[str, Any] = {"promptId": str(prompt_cfg["promptId"])}
    for key in ("version", "label", "range"):
        value = prompt_cfg.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            break
    else:
        ref["range"] = _DEFAULT_RANGE
    binding = str(ref.get("version") or ref.get("label") or ref.get("range"))
    return ref["promptId"], ref, binding


def _build_variables(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    raw = config.get("variables")
    if isinstance(raw, dict) and raw:
        return {key: _interpolate(value, data) for key, value in raw.items()}
    return {}


def _safety_metadata(config: dict[str, Any]) -> dict[str, Any]:
    """The safety-checker setting rides with the call; the default sends nothing."""
    return {"safetyChecker": False} if config.get("safetyChecker") is False else {}


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Config first (with ``{{…}}`` expressions), then the upstream payload."""
    configured = str(config.get("assetId") or "").strip()
    if configured:
        resolved = str(_interpolate(configured, data) or "").strip()
        if resolved and "{{" not in resolved:
            return resolved
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    candidate = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or ""
    )
    return str(candidate).strip()


def _resolve_video(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], asset_id: str
) -> tuple[str | None, str | None, str]:
    """The ``s3://`` URI of the video to analyze.

    Returns ``(s3_uri, representation_id, reason)``; ``s3_uri`` is ``None`` with a
    reason an author can act on when nothing resolved.
    """
    override = str(_interpolate(config.get("mediaUri") or "", data) or "").strip()
    if override:
        if not override.startswith("s3://"):
            raise AnalyzeVideoConfigError(
                f"analyze-video: mediaUri must be an s3:// URI; received '{override[:40]}'. "
                "Amazon Bedrock reads the object from S3 itself, and for TwelveLabs the Models "
                "Service presigns it with a TTL that survives the provider's task queue, which a "
                "URL minted upstream would not."
            )
        return override, None, ""

    if not asset_id:
        return None, None, "no assetId was configured and none was found in the upstream payload"

    purpose = str(config.get("purpose") or _DEFAULT_PURPOSE).strip()
    if getattr(ctx, "assets", None) is None:
        raise AnalyzeVideoConfigError(
            "analyze-video: this node needs the middleware's asset accessor to resolve "
            f"'{purpose}', and none was injected. Set 'mediaUri' to analyze a specific object."
        )
    try:
        subject = ctx.assets.resolve_subject(asset_id, accepts=[purpose])
    except SubjectUnavailableError as exc:
        return None, None, f"{type(exc).__name__}: {exc}"

    component = subject.primary()
    if not component.uri:
        return (
            None,
            subject.representation_id,
            f"resolved {subject.purpose} on asset '{asset_id}' but it has no S3 URI",
        )
    return component.uri, subject.representation_id, ""


def _incoming_job_handle(data: dict[str, Any]) -> dict[str, Any]:
    """The Models Service job handle a resumed wait forwarded, if this is a collect run.

    Only handles carrying OUR event source count: another producer's handle reaching
    this node means the graph is miswired, and is treated as ordinary upstream data.
    """
    return incoming_models_job(data) or {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _fill_fields(template: str, fields: dict[str, Any]) -> str:
    """Substitute ``{field}`` placeholders from one segment's fields."""

    def _replace(match: re.Match[str]) -> str:
        value = fields.get(match.group(1))
        if value is None:
            return ""
        if isinstance(value, list):
            return ", ".join(str(item) for item in value)
        return str(value)

    return _FIELD_PATTERN.sub(_replace, template)


def _project_payload(fields: dict[str, Any], mapping: dict[str, Any]) -> dict[str, Any]:
    """Project one segment's fields onto the lane's schema fields.

    A mapping value that NAMES a segment field copies it raw, so arrays and numbers
    keep their types (``keywords`` stays a list). A value containing ``{field}``
    placeholders is a string template over the fields. Empty results are dropped rather than written
    as ``""`` — an empty headline is not a headline.

    No mapping copies every field under its own name — the schema-bound case, where the
    segment's field names ARE the lane's — and drops empties the same way: a closed
    vocabulary refuses ``""``, so writing it would fail the whole lane.
    """
    if not mapping:
        return {k: v for k, v in fields.items() if v is not None and v != "" and v != []}
    payload: dict[str, Any] = {}
    for lane_field, source in mapping.items():
        if isinstance(source, str) and _FIELD_PATTERN.search(source):
            value: Any = _fill_fields(source, fields).strip()
        elif isinstance(source, str):
            value = fields.get(source)
        else:
            value = source
        if value is None or value == "" or value == []:
            continue
        payload[lane_field] = value
    return payload


def _segment_items(
    segments: list[dict[str, Any]], mapping: dict[str, Any], label_field: str
) -> list[dict[str, Any]]:
    """``[{timeRange, payload}]`` rows for ``update-asset-metadata`` (grain: segments).

    A segment without both bounds is dropped: half a range cannot be positioned on a
    timeline, and inventing the missing end would put a marker where the model never
    said anything happened.
    """
    items: list[dict[str, Any]] = []
    for segment in segments:
        start = _number(segment.get("startSeconds"))
        end = _number(segment.get("endSeconds"))
        if start is None or end is None or end < start:
            continue
        fields = segment.get("fields") if isinstance(segment.get("fields"), dict) else {}
        payload = _project_payload(fields, mapping)
        if "label" not in payload:
            label = fields.get(label_field)
            if isinstance(label, str) and label.strip():
                payload["label"] = label.strip()
        items.append(
            {
                "timeRange": {
                    "start_time": {"value": start, "rate": 1},
                    "duration": {"value": max(0.0, end - start), "rate": 1},
                },
                "payload": payload,
            }
        )
    return items


def _configured_definitions(config: dict[str, Any]) -> list[str]:
    """The segment definitions this node's config names, in first-seen order."""
    names: list[str] = []
    for key in ("payloadMappingByDefinition", "labelFieldByDefinition"):
        raw = config.get(key)
        if isinstance(raw, dict):
            names.extend(str(name) for name in raw if name and str(name) not in names)
    return names


def _segment_items_by_definition(
    segments: list[dict[str, Any]],
    config: dict[str, Any],
    default_mapping: dict[str, Any],
    default_label_field: str,
) -> dict[str, list[dict[str, Any]]]:
    """``{definition: [{timeRange, payload}]}`` — one lane's rows per segment definition.

    A multi-definition prompt describes several INDEPENDENT timelines (stories, the
    interviews inside them, the speaker turns inside those), and each belongs on its own
    lane. ``segment_items`` mixes them, so a lane writer pointed at it would publish
    every definition's rows into one lane. Here each definition is projected through its
    own ``payloadMappingByDefinition[name]`` (falling back to ``payloadMapping``) and
    labelled by its own ``labelFieldByDefinition[name]``, so a writer addresses
    ``segment_items_by_definition.<name>``.
    """
    raw_mappings = config.get("payloadMappingByDefinition")
    mappings = raw_mappings if isinstance(raw_mappings, dict) else {}
    raw_labels = config.get("labelFieldByDefinition")
    label_fields = raw_labels if isinstance(raw_labels, dict) else {}
    # Every definition the node is CONFIGURED for starts as an empty list, so a lane
    # writer addressing ``segment_items_by_definition.<name>`` always resolves. Pegasus
    # returns nothing for a definition with no spans (a programme with no interviews),
    # and a missing key is a hard "path does not resolve" error in the writer - it
    # failed the whole run - where an empty list is what its ``skipIfEmpty`` handles.
    grouped: dict[str, list[dict[str, Any]]] = {
        name: [] for name in _configured_definitions(config)
    }
    for segment in segments:
        name = str(segment.get("definition") or "")
        if name:
            grouped.setdefault(name, []).append(segment)
    out: dict[str, list[dict[str, Any]]] = {}
    for name, rows in grouped.items():
        mapping = mappings.get(name)
        out[name] = _segment_items(
            rows,
            mapping if isinstance(mapping, dict) else default_mapping,
            str(label_fields.get(name) or default_label_field),
        )
    return out


def _prompt_diagnostics(result: dict[str, Any]) -> dict[str, Any]:
    diagnostics = result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else {}
    keep = (
        "promptVersion",
        "enforcementMode",
        "enforcementRequested",
        "enforcementDegraded",
        "passCount",
        "mode",
        "finishReason",
        "providerTaskId",
    )
    return {key: diagnostics[key] for key in keep if key in diagnostics}


def _empty_output(
    asset_id: str,
    representation_id: str | None,
    reason: str,
    definitions: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "asset_id": asset_id,
        "representation_id": representation_id,
        "text": "",
        "segments": [],
        "segment_items": [],
        # Keyed like a finished run so downstream lane writers resolve and skip.
        "segment_items_by_definition": {name: [] for name in definitions or []},
        "segment_count": 0,
        "provider": None,
        "usage": None,
        "prompt_id": None,
        "prompt_diagnostics": {},
        "job_id": None,
        "async": False,
        "skipped_reason": reason,
        "status": "skipped",
    }


def _shape(
    result: dict[str, Any],
    config: dict[str, Any],
    *,
    prompt_id: str,
    asset_id: str,
    representation_id: str | None,
    job_id: str | None,
    is_async: bool,
) -> dict[str, Any]:
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    raw_segments = output.get("segments") if isinstance(output.get("segments"), list) else []
    segments: list[dict[str, Any]] = []
    for raw in raw_segments:
        if not isinstance(raw, dict):
            continue
        start = _number(raw.get("startSeconds"))
        end = _number(raw.get("endSeconds"))
        segments.append(
            {
                "definition": raw.get("definitionName"),
                "startSeconds": start,
                "endSeconds": end,
                # Integer ms alongside seconds: the vector plane and the timeline both
                # key on ms, and float seconds drift at frame boundaries.
                "start_ms": round(start * 1000) if start is not None else None,
                "end_ms": round(end * 1000) if end is not None else None,
                "fields": raw.get("fields") if isinstance(raw.get("fields"), dict) else {},
            }
        )

    diagnostics = _prompt_diagnostics(result)
    if (
        not segments
        and diagnostics.get("mode") == "time_based_metadata"
        and diagnostics.get("finishReason") == "length"
    ):
        # Pegasus stopped at max_tokens part-way through the segment JSON. The truncated
        # answer does not parse, so it arrives as prose with no segments - and every lane
        # writer downstream would skip as if the programme had nothing in it. A cut-off
        # answer is a failed run, not an empty one.
        raise RuntimeError(
            "analyze-video: Pegasus stopped at its output-token limit before finishing the "
            "segment list, so no segments could be read. Raise maxTokens, or split the "
            "prompt's segment definitions across runs."
        )

    mapping = config.get("payloadMapping") if isinstance(config.get("payloadMapping"), dict) else {}
    label_field = str(config.get("labelField") or "headline")
    items = _segment_items(segments, mapping, label_field)
    items_by_definition = _segment_items_by_definition(segments, config, mapping, label_field)

    return {
        "asset_id": asset_id,
        "representation_id": representation_id,
        "text": str(output.get("text") or ""),
        "segments": segments,
        "segment_items": items,
        "segment_items_by_definition": items_by_definition,
        "segment_count": len(segments),
        "provider": result.get("provider"),
        "usage": result.get("usage"),
        "prompt_id": prompt_id,
        "prompt_diagnostics": diagnostics,
        "job_id": job_id,
        "async": is_async,
        "skipped_reason": None,
        # The skip path says "skipped"; a finished run says so too, so a downstream
        # condition on `status` never reads a missing key.
        "status": "completed",
    }


# ---------------------------------------------------------------------------
# Long videos: parts, windows and merging (1.2.0)
# ---------------------------------------------------------------------------

#: A pass Pegasus answers "Unprocessable video" for is re-run as two halves, down to
#: this length; below it the failure is reported as it is.
MIN_HALVING_SECONDS = 600.0
#: How many times one span may be halved (a 2 h part becomes at most four passes).
MAX_HALVINGS = 2
#: How long one collect run polls passes still running before handing back to Step
#: Functions with a throttled error (which calls it again after a backoff).
DEFAULT_COLLECT_POLL_SECONDS = 420.0
_POLL_INTERVAL_SECONDS = 20.0
_UNPROCESSABLE = re.compile(r"unprocessable", re.I)


def _parts_input(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``parts`` list (Split Video's ``output.parts``), or ``[]`` when not configured."""
    raw = config.get("parts")
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise AnalyzeVideoConfigError(
                "analyze-video: 'parts' must be a list (Split Video's output.parts); "
                f"received text that is not JSON: {raw[:60]!r}"
            ) from exc
    if not isinstance(raw, list) or not raw:
        raise AnalyzeVideoConfigError("analyze-video: 'parts' must be a non-empty list")
    parts = []
    for index, item in enumerate(raw):
        uri = str((item or {}).get("uri") or "") if isinstance(item, dict) else ""
        duration = _number((item or {}).get("durationSec")) if isinstance(item, dict) else None
        if not uri.startswith("s3://") or not duration or duration <= 0:
            raise AnalyzeVideoConfigError(
                f"analyze-video: parts[{index}] needs an s3:// 'uri' and a positive 'durationSec'"
            )
        offset = _number(item.get("offsetSec")) or 0.0
        keep_from = _number(item.get("keepFromSec"))
        keep_to = _number(item.get("keepToSec"))
        parts.append(
            {
                "uri": uri,
                "offsetSec": offset,
                "durationSec": duration,
                "keepFromSec": offset if keep_from is None else keep_from,
                "keepToSec": offset + duration if keep_to is None else keep_to,
            }
        )
    return parts


def plan_passes(
    parts: list[dict[str, Any]], *, window: float | None, overlap: float
) -> list[dict[str, Any]]:
    """One Pegasus pass per part, or per window of a part when ``window`` is set.

    A pass is ``{uri, offsetSec, startSec, endSec, durationSec, keepFromSec, keepToSec,
    halvings}``. ``startSec``/``endSec`` are times IN THE PART's file (``None``: from the
    start / to the end), so Bedrock is never asked for an end past the file. Windows of
    one part are equal; each but the first starts ``overlap`` early, and each keeps only
    its own span (intersected with the part's).
    """
    passes: list[dict[str, Any]] = []
    for part in parts:
        duration = float(part["durationSec"])
        count = math.ceil(duration / window) if window and duration > window else 1
        length = duration / count
        for j in range(count):
            first, last = j == 0, j == count - 1
            start = None if first else max(0.0, j * length - overlap)
            end = None if last else (j + 1) * length
            keep_from = (
                part["keepFromSec"]
                if first
                else max(part["keepFromSec"], part["offsetSec"] + j * length)
            )
            keep_to = (
                part["keepToSec"]
                if last
                else min(part["keepToSec"], part["offsetSec"] + (j + 1) * length)
            )
            passes.append(
                {
                    "uri": part["uri"],
                    "offsetSec": part["offsetSec"],
                    "startSec": None if start is None else round(start, 3),
                    "endSec": None if end is None else round(end, 3),
                    "durationSec": duration,
                    "keepFromSec": round(keep_from, 3),
                    "keepToSec": round(keep_to, 3),
                    "halvings": 0,
                }
            )
    return passes


def halve_pass(p: dict[str, Any], overlap: float) -> list[dict[str, Any]]:
    """Split one pass into two over the same file, the second starting ``overlap`` early."""
    start = p["startSec"] or 0.0
    end = p["endSec"] if p["endSec"] is not None else p["durationSec"]
    mid = start + (end - start) / 2
    shared = {k: p[k] for k in ("uri", "offsetSec", "durationSec")}
    return [
        {
            **shared,
            "startSec": p["startSec"],
            "endSec": round(mid, 3),
            "keepFromSec": p["keepFromSec"],
            "keepToSec": round(min(p["keepToSec"], p["offsetSec"] + mid), 3),
            "halvings": p["halvings"] + 1,
        },
        {
            **shared,
            "startSec": round(max(start, mid - overlap), 3),
            "endSec": p["endSec"],
            "keepFromSec": round(max(p["keepFromSec"], p["offsetSec"] + mid), 3),
            "keepToSec": p["keepToSec"],
            "halvings": p["halvings"] + 1,
        },
    ]


def _pass_seconds(p: dict[str, Any]) -> float:
    end = p["endSec"] if p["endSec"] is not None else p["durationSec"]
    return end - (p["startSec"] or 0.0)


def _pass_key(p: dict[str, Any]) -> str:
    """A pass's stable identity, for idempotent re-submission of halves."""
    return f"{p['uri']}|{p['startSec']}|{p['endSec']}"


def merge_pass_results(results: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """One Models Service response from many passes' ``(pass, body)`` pairs.

    Each segment is moved onto the source timeline (``offsetSec`` + Pegasus's time, which
    is already relative to the start of the pass's FILE, not of its window) and kept only
    by the pass whose kept span holds its start, which drops the copies an overlap makes.
    Usage numbers are summed; text answers are joined in order.
    """
    segments: list[dict[str, Any]] = []
    texts: list[str] = []
    usage: dict[str, Any] = {}
    first: dict[str, Any] = {}
    for p, body in results:
        first = first or body
        output = body.get("output") if isinstance(body.get("output"), dict) else {}
        if output.get("text"):
            texts.append(str(output["text"]))
        for raw in output.get("segments") or []:
            if not isinstance(raw, dict):
                continue
            start = _number(raw.get("startSeconds"))
            end = _number(raw.get("endSeconds"))
            if start is None or end is None:
                continue
            start += p["offsetSec"]
            end += p["offsetSec"]
            if not (p["keepFromSec"] <= start < p["keepToSec"]):
                continue
            segments.append({**raw, "startSeconds": round(start, 3), "endSeconds": round(end, 3)})
        for key, value in (body.get("usage") or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                usage[key] = usage.get(key, 0) + value
    segments.sort(key=lambda r: (str(r.get("definitionName") or ""), r["startSeconds"]))
    diagnostics = (
        dict(first.get("diagnostics") or {}) if isinstance(first.get("diagnostics"), dict) else {}
    )
    diagnostics["analysisPasses"] = len(results)
    return {
        "output": {"text": "\n\n".join(texts), "segments": segments},
        "usage": usage or first.get("usage"),
        "provider": first.get("provider"),
        "diagnostics": diagnostics,
    }


def _pass_input(config: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """The Models Service input for one pass: its file, its window, and its file's length."""
    invoke_input = _invoke_input(
        {**config, "analysisStartSec": None, "analysisEndSec": None}, p["uri"]
    )
    if p["startSec"]:
        invoke_input["analysisStartSec"] = p["startSec"]
    if p["endSec"] is not None:
        invoke_input["analysisEndSec"] = p["endSec"]
    # Prices the pass: the service bills (end or this) minus start.
    invoke_input["mediaDurationSec"] = p["durationSec"]
    return invoke_input


def _submit_pass(
    ctx: NodeContext,
    config: dict[str, Any],
    prompt: dict[str, Any],
    p: dict[str, Any],
    *,
    key: str | None = None,
) -> str:
    """Queue one pass as a Models Service job and return its job id.

    ``key`` makes the submission idempotent across retries of the collect step (a halved
    pass is submitted from there): the middleware keys a call on its index within the
    run, which a retried collect does not reproduce, so the pass's own identity is used.
    """
    models = ctx.models
    saved = (dict(getattr(models, "caller_context", {}) or {}), getattr(models, "_call_index", 0))
    if key is not None and hasattr(models, "caller_context"):
        models.caller_context = {**saved[0], "chunk_index": key}
        models._call_index = 0
    try:
        result = models.invoke(
            model=config["model"],
            input=_pass_input(config, p),
            mode="video-analyze",
            prompt=prompt,
            metadata={
                "nodeId": ctx.node_id,
                "instanceId": ctx.instance_id,
                "pipelineId": ctx.pipeline_id,
                "executionId": ctx.execution_id,
                **_safety_metadata(config),
            },
            async_=True,
        )
    finally:
        if key is not None and hasattr(models, "caller_context"):
            models.caller_context, models._call_index = saved
    job_id = str(result.get("jobId") or "").strip()
    if not job_id:
        raise RuntimeError(
            f"analyze-video: the Models Service queued no job for a pass of {p['uri']} "
            f"(keys: {sorted(result)})"
        )
    return job_id


def _job_failure(job: dict[str, Any]) -> tuple[str, str]:
    error = job.get("error")
    if not isinstance(error, dict):
        result = job.get("result")
        error = result.get("error") if isinstance(result, dict) else None
    error = error if isinstance(error, dict) else {}
    return str(error.get("code") or ""), str(error.get("message") or "")


def _collect_passes(ctx: NodeContext, config: dict[str, Any], handle: dict[str, Any]) -> NodeOutput:
    """Read every pass, halving any Bedrock could not process, and merge them."""
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    cfg_prompt_id, cfg_ref, _cfg_binding = _resolve_prompt_ref(config)
    prompt_id = str(metadata.get("prompt_id") or "") or cfg_prompt_id
    prompt_ref = metadata.get("prompt_ref") if isinstance(metadata.get("prompt_ref"), dict) else cfg_ref
    asset_id = str(metadata.get("asset_id") or "")
    representation_id = metadata.get("representation_id") or None
    prompt = {
        "type": "prompt_service",
        "promptRef": prompt_ref,
        "variables": metadata.get("variables") or {},
    }
    overlap = _number(config.get("windowOverlapSeconds"))
    overlap = 30.0 if overlap is None else overlap
    budget = _number(config.get("collectPollSeconds")) or DEFAULT_COLLECT_POLL_SECONDS
    deadline = time.monotonic() + budget

    pending: list[tuple[dict[str, Any], str]] = [
        (p, p["job_id"]) for p in metadata.get("passes") or []
    ]
    done: list[tuple[dict[str, Any], dict[str, Any]]] = []
    while True:
        still: list[tuple[dict[str, Any], str]] = []
        for p, job_id in pending:
            job = ctx.models.get_job(job_id)
            status = str(job.get("status") or "").strip().lower()
            if status in ("succeeded", "completed"):
                body = _read_result_body(ctx, job)
                ctx.record_model_invocation_from_result(body, prompt_id=prompt_id)
                done.append((p, body))
            elif status in ("failed", "cancelled", "canceled", "timed_out", "error"):
                code, message = _job_failure(job)
                halvable = (
                    _UNPROCESSABLE.search(message) is not None
                    and p.get("halvings", 0) < MAX_HALVINGS
                    and _pass_seconds(p) / 2 >= MIN_HALVING_SECONDS
                )
                if not halvable:
                    raise RuntimeError(
                        f"analyze-video: Pegasus pass {(p['startSec'] or 0):.0f}-"
                        f"{(p['endSec'] or p['durationSec']):.0f} s of {p['uri']} failed "
                        f"({code or 'no code'}: {message or 'no message'})"
                    )
                (ctx.logger or logger).info(
                    "analyze-video: pass unprocessable; re-running as two halves",
                    extra={"job_id": job_id, "uri": p["uri"], "seconds": _pass_seconds(p)},
                )
                for half in halve_pass(p, overlap):
                    still.append(
                        (half, _submit_pass(ctx, config, prompt, half, key=_pass_key(half)))
                    )
            else:
                still.append((p, job_id))
        pending = still
        if not pending:
            break
        if time.monotonic() + _POLL_INTERVAL_SECONDS > deadline:
            # Not a failure: Step Functions calls this step again after its throttle
            # backoff, and every finished pass is read again from its job.
            raise NodeThrottledError(
                f"analyze-video: {len(pending)} of {len(pending) + len(done)} Pegasus passes still running"
            )
        time.sleep(_POLL_INTERVAL_SECONDS)

    done.sort(key=lambda item: (item[0]["offsetSec"], item[0]["startSec"] or 0.0))
    body = merge_pass_results(done)
    return NodeOutput(
        data=_shape(
            body,
            config,
            prompt_id=prompt_id,
            asset_id=asset_id,
            representation_id=representation_id,
            job_id=str(handle.get("job_id") or ""),
            is_async=True,
        )
    )


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


def _invoke_input(
    config: dict[str, Any], video_s3_uri: str, duration_seconds: float | None = None
) -> dict[str, Any]:
    invoke_input: dict[str, Any] = {"videoS3Uri": video_s3_uri}
    for key, wire in (
        ("analysisStartSec", "analysisStartSec"),
        ("analysisEndSec", "analysisEndSec"),
        # minSegmentDurationSec / maxSegmentDurationSec are gone: a segmentation
        # prompt carries its own segmentDuration.
        ("temperature", "temperature"),
    ):
        value = _optional_number(config, key)
        if value is not None:
            invoke_input[wire] = value
    max_tokens = _optional_number(config, "maxTokens")
    if max_tokens is not None and max_tokens > 0:
        invoke_input["maxTokens"] = int(max_tokens)
    if duration_seconds is not None and duration_seconds > 0:
        invoke_input["mediaDurationSec"] = duration_seconds
    return invoke_input


def _time_source(config: dict[str, Any]) -> str:
    """``video_model`` (default: Pegasus reads the video) or ``transcript_cues``."""
    value = str(config.get("timeSource") or "video_model").strip()
    if value not in ("video_model", "transcript_cues"):
        raise AnalyzeVideoConfigError(
            f"analyze-video: 'timeSource' must be video_model or transcript_cues, not '{value}'"
        )
    return value


def _submit_transcript(
    ctx: NodeContext,
    config: dict[str, Any],
    data: dict[str, Any],
    prompt_id: str,
    prompt_ref: dict[str, Any],
    binding: str,
    asset_id: str,
) -> NodeOutput:
    """The transcript method: the same definitions, read by a text model.

    No video is sent. The prompt's instructions body carries the transcript cues and
    chunk times as ordinary variables (``variables`` maps them from the upstream
    transcript, see ``transcript-news-segment-metadata``), the Models Service runs the
    configured TEXT model, and normalizes the answer to the same ``output.segments``
    Pegasus produces, so ``_shape`` and every lane writer downstream are unchanged.
    """
    is_async = bool(config.get("async", True))
    invoke_input: dict[str, Any] = {}
    temperature = _optional_number(config, "temperature")
    if temperature is not None:
        invoke_input["temperature"] = temperature
    max_tokens = _optional_number(config, "maxTokens")
    if max_tokens is not None and max_tokens > 0:
        invoke_input["maxTokens"] = int(max_tokens)
    prompt = {
        "type": "prompt_service",
        "promptRef": prompt_ref,
        "variables": _build_variables(config, data),
    }
    result = ctx.models.invoke(
        model=config["model"],
        input=invoke_input,
        prompt=prompt,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            **_safety_metadata(config),
        },
        async_=is_async,
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)

    job_id = str(result.get("jobId") or "").strip()
    if is_async and job_id:
        (ctx.logger or logger).info(
            "analyze-video: transcript job queued",
            extra={"job_id": job_id, "asset_id": asset_id, "prompt_id": prompt_id},
        )
        return NodeOutput(
            data=models_job_handle(
                result,
                metadata={
                    "prompt_id": prompt_id,
                    "prompt_ref": prompt_ref,
                    "binding": binding,
                    "asset_id": asset_id,
                    "representation_id": None,
                },
                asset_id=asset_id,
                prompt_id=prompt_id,
            )
        )
    if not result.get("output"):
        raise RuntimeError(
            "analyze-video: the Models Service returned neither a jobId nor an inline answer "
            f"(keys: {sorted(result)})."
        )
    return NodeOutput(
        data=_shape(
            result,
            config,
            prompt_id=prompt_id,
            asset_id=asset_id,
            representation_id=None,
            job_id=None,
            is_async=False,
        )
    )


def _media_duration(ctx: NodeContext, asset_id: str) -> float | None:
    """The asset's probed duration in seconds, for the Models Service to price the call.

    Pegasus bills per second of video and reports none, so this is the only source of
    the quantity. Not knowing it costs an unknown price, never an analysis: a failed
    lookup is logged with its reason and the call goes ahead without it — the Models
    Service then records the cost as unknown instead of inventing a number.
    """
    if not asset_id or getattr(ctx, "assets", None) is None:
        return None
    try:
        duration = ctx.assets.get_duration_seconds(asset_id)
    except Exception as exc:  # noqa: BLE001 - the read is optional; its failure is reported
        (ctx.logger or logger).warning(
            "analyze-video: could not read the asset duration; the call will be priced as unknown",
            extra={"asset_id": asset_id, "error": f"{type(exc).__name__}: {exc}"},
        )
        return None
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
        return None
    return float(duration)


def _read_result_body(ctx: NodeContext, job: dict[str, Any]) -> dict[str, Any]:
    """The finished job's response body, inline or via its presigned reference."""
    try:
        return read_job_result(ctx.http, job)
    except ModelsJobError as exc:
        raise RuntimeError(f"analyze-video: {exc}") from exc


def _collect(ctx: NodeContext, config: dict[str, Any], handle: dict[str, Any]) -> NodeOutput:
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    if metadata.get("passes"):
        return _collect_passes(ctx, config, handle)
    job_id = str(handle.get("job_id") or metadata.get("job_id") or "").strip()
    if not job_id:
        raise AnalyzeVideoConfigError(
            "analyze-video: the incoming job_handle carries no job_id, so there is nothing to read."
        )
    prompt_id = str(metadata.get("prompt_id") or "").strip() or _resolve_prompt_ref(config)[0]
    asset_id = str(metadata.get("asset_id") or "")
    representation_id = metadata.get("representation_id") or None

    try:
        job = read_finished_job(ctx.models, handle)
    except ModelsJobError as exc:
        raise RuntimeError(f"analyze-video: {exc}") from exc

    body = _read_result_body(ctx, job)
    ctx.record_model_invocation_from_result(body, prompt_id=prompt_id)
    return NodeOutput(
        data=_shape(
            body,
            config,
            prompt_id=prompt_id,
            asset_id=asset_id,
            representation_id=representation_id,
            job_id=job_id,
            is_async=True,
        )
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Analyze an asset's video with a Pegasus prompt, inline or as a queued job.

    Role, decided in this order:

    1. A ``job_handle`` for ``media-lake.models`` upstream — read the finished job.
    2. ``async`` (default on) — resolve the video, submit, emit the handle.
    3. Otherwise invoke inline (general analysis of a short clip only; segmentation
       is refused inline by the Models Service with ``PEGASUS_ASYNC_REQUIRED``).
    """
    config = dict(ctx.config)
    data = inputs.data or {}

    if ctx.models is None:
        raise AnalyzeVideoConfigError(
            "analyze-video: ctx.models is not configured; cannot reach the Models Service."
        )

    handle = _incoming_job_handle(data)
    if handle:
        return _collect(ctx, config, handle)

    if not config.get("model"):
        raise AnalyzeVideoConfigError("analyze-video: 'model' config field is required")

    prompt_id, prompt_ref, binding = _resolve_prompt_ref(config)
    asset_id = _resolve_asset_id(config, data)
    is_async = bool(config.get("async", True))

    if _time_source(config) == "transcript_cues":
        return _submit_transcript(ctx, config, data, prompt_id, prompt_ref, binding, asset_id)

    parts = _parts_input(config)
    window = (
        _number(_interpolate(config.get("windowSeconds"), data))
        if config.get("windowSeconds") not in (None, "")
        else None
    )
    if window is not None and window < MIN_HALVING_SECONDS:
        raise AnalyzeVideoConfigError(
            f"analyze-video: 'windowSeconds' must be at least {MIN_HALVING_SECONDS:.0f}"
        )
    if (parts or window) and is_async:
        if not parts:
            video_uri, representation_id, reason = _resolve_video(ctx, config, data, asset_id)
            duration = _media_duration(ctx, asset_id) if representation_id else None
            if not video_uri or not duration:
                if not video_uri and not bool(config.get("failOnMissing", True)):
                    return NodeOutput(
                        data=_empty_output(
                            asset_id, representation_id, reason, _configured_definitions(config)
                        )
                    )
                raise AnalyzeVideoConfigError(
                    f"analyze-video: windowed analysis needs the video and its duration: "
                    f"{reason or 'the asset has no recorded duration; pass parts instead'}"
                )
            parts = [
                {
                    "uri": video_uri,
                    "offsetSec": 0.0,
                    "durationSec": duration,
                    "keepFromSec": 0.0,
                    "keepToSec": duration,
                }
            ]
        else:
            representation_id = None
        overlap = _number(config.get("windowOverlapSeconds"))
        passes = plan_passes(parts, window=window, overlap=30.0 if overlap is None else overlap)
        if (
            len(passes) > 1
            or passes[0]["offsetSec"]
            or passes[0]["startSec"]
            or passes[0]["endSec"] is not None
        ):
            variables = _build_variables(config, data)
            prompt = {
                "type": "prompt_service",
                "promptRef": prompt_ref,
                "variables": variables,
            }
            for p in passes:
                p["job_id"] = _submit_pass(ctx, config, prompt, p)
            longest = max(passes, key=_pass_seconds)
            (ctx.logger or logger).info(
                "analyze-video: passes queued",
                extra={"passes": len(passes), "asset_id": asset_id, "prompt_id": prompt_id},
            )
            return NodeOutput(
                data=models_job_handle(
                    {"jobId": longest["job_id"]},
                    metadata={
                        "prompt_id": prompt_id,
                        "prompt_ref": prompt_ref,
                        "binding": binding,
                        "asset_id": asset_id,
                        "representation_id": representation_id,
                        "variables": variables,
                        "passes": passes,
                    },
                    asset_id=asset_id,
                    prompt_id=prompt_id,
                )
            )
        # One part, no window: the single-pass path below, on that part's file.
        config = {**config, "mediaUri": passes[0]["uri"]}

    video_uri, representation_id, reason = _resolve_video(ctx, config, data, asset_id)
    if not video_uri:
        if bool(config.get("failOnMissing", True)):
            raise AnalyzeVideoConfigError(
                f"analyze-video: cannot analyze asset '{asset_id}': {reason}"
            )
        (ctx.logger or logger).info("analyze-video: skipping", extra={"reason": reason})
        return NodeOutput(
            data=_empty_output(asset_id, representation_id, reason, _configured_definitions(config))
        )

    invoke_input = _invoke_input(
        config,
        video_uri,
        # Only for a resolved asset: an explicit mediaUri may be any object, and the
        # asset's duration would misprice it.
        _media_duration(ctx, asset_id) if representation_id else None,
    )
    prompt = {
        "type": "prompt_service",
        "promptRef": prompt_ref,
        "variables": _build_variables(config, data),
    }

    result = ctx.models.invoke(
        model=config["model"],
        input=invoke_input,
        mode="video-analyze",
        prompt=prompt,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            **_safety_metadata(config),
        },
        async_=is_async,
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)

    job_id = str(result.get("jobId") or "").strip()
    if is_async and job_id:
        (ctx.logger or logger).info(
            "analyze-video: job queued",
            extra={"job_id": job_id, "asset_id": asset_id, "prompt_id": prompt_id},
        )
        return NodeOutput(
            data=models_job_handle(
                result,
                # Only `metadata` survives the pause; the collect phase needs these.
                metadata={
                    "prompt_id": prompt_id,
                    "prompt_ref": prompt_ref,
                    "binding": binding,
                    "asset_id": asset_id,
                    "representation_id": representation_id,
                },
                asset_id=asset_id,
                prompt_id=prompt_id,
            )
        )

    if not result.get("output"):
        raise RuntimeError(
            "analyze-video: the Models Service returned neither a jobId nor an inline answer "
            f"(keys: {sorted(result)})."
        )
    return NodeOutput(
        data=_shape(
            result,
            config,
            prompt_id=prompt_id,
            asset_id=asset_id,
            representation_id=representation_id,
            job_id=None,
            is_async=False,
        )
    )
