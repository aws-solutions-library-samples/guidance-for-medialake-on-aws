"""subtitle-parse pipeline node — validate and normalize a subtitle file into cues.

Reads a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc,
sami/smi, ass/ssa, microdvd sub) and emits:

* ``segments`` — normalized cues in the segment-write shape ``update-asset-metadata``
  consumes (``timeRange`` + ``payload``), ready for the ``text.subtitles`` lane. Each
  payload carries ``label`` (cue text), and ``speaker`` / ``language`` when the source
  attributes them.
* ``validation`` — a report a viewer can show honestly: overlapping cues, zero or
  negative durations, out-of-order cues, empty cues, a suspicious frame-rate/timebase,
  duplicate consecutive text. ``status`` is ``ok`` | ``warnings`` | ``errors``.
  Findings NEVER fail the node — a subtitle with an overlap is still a subtitle the
  reader wants to see; the report is what tells them what is wrong with it.
* ``webvtt`` — a normalized WebVTT rendering (with ``<v Speaker>`` spans) as an
  execution-scoped intermediate, so a downstream ``s3-copy``/register step can publish
  it as a ``text/caption`` representation a video player consumes.
* ``summary`` — cue_count, duration_ms, speakers, language, format, status counts.

Parsing: ``pysubs2`` for srt/vtt/ass/ssa/sami/microdvd (mature, MIT). TTML-family
(ttml/itt/dfxp) is parsed HERE with the stdlib XML parser rather than pysubs2's TTML
reader, because that reader drops ``ttm:agent`` — the only place TTML names a speaker
— and iTunes Timed Text leans on agents. SBV, LRC and basic SCC (pop-on captions) are
small hand-rolled parsers; pysubs2 has none. WebVTT voice spans (``<v Alice>``) are
recovered from the raw text before pysubs2 strips them.

Source resolution follows the sibling-proxy convention: config ``source_uri`` -> the
run's resolved SUBJECT -> a direct resolve for an explicit ``asset_id``. Never a
location off the upstream payload.
"""

from __future__ import annotations

import hashlib
import json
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

from medialake_node_core import rep_identity  # noqa: E402
from medialake_node_core.locations import derived_location  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import write_artifact  # noqa: E402
from subtitle_formats import (  # noqa: E402
    BINARY_FORMATS,
    Cue,
    UnsupportedSubtitleFormatError,
    detect_format,
    parse_subtitle,
    render_webvtt,
    speaker_parts,
)

__all__ = [
    "handler",
    "MissingSourceError",
    "validate_cues",
    "cues_to_segments",
    "resolve_source_uri",
    "normalized_format",
    "summary_metadata",
]

logger = logging.getLogger(__name__)

#: Refuse sources above this size. A subtitle file is small by nature; anything
#: past this is not a subtitle (or is one nobody can review), and reading it into a
#: Lambda to find out is the expensive way.
DEFAULT_MAX_SOURCE_BYTES = 16 * 1024 * 1024

#: Reading-speed ceiling for the "too fast to read" warning, characters per second.
#: 20 cps is the common broadcast guideline (Netflix 17–20 adult; BBC ~20).
DEFAULT_MAX_CPS = 20.0
#: Cues shorter than this are flagged: below ~0.8 s a viewer cannot register a line.
DEFAULT_MIN_CUE_MS = 800
#: Tolerated overlap between consecutive cues before it is a finding — a few ms of
#: overlap is authoring noise, not an error.
_OVERLAP_TOLERANCE_MS = 40

#: The caption track's role (``rep_identity``): one caption representation per asset.
CAPTION_ROLE = "text:caption"

_FORMAT_ALIASES = {"webvtt": "vtt", "subrip": "srt", "x-subrip": "srt", "ttml+xml": "ttml"}

SOURCE_ACCEPTS = ("source/original",)


class MissingSourceError(ValueError):
    """Raised when no source subtitle URI can be resolved."""


class SourceTooLargeError(ValueError):
    """Raised when the source exceeds the size ceiling."""


# ---------------------------------------------------------------------------
# Source resolution (shared sibling-proxy convention)
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    rest = s3_uri[len("s3://") :]
    if "/" not in rest:
        raise ValueError(f"Invalid S3 URI (no key): {s3_uri!r}")
    idx = rest.index("/")
    bucket, key = rest[:idx], rest[idx + 1 :]
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _subject_asset_id(ctx: NodeContext) -> str | None:
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
    detail = _as_record(data.get("detail"))
    asset_id = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or _subject_asset_id(ctx)
        or None
    )
    tenant_id = detail.get("tenant_id") or data.get("tenant_id") or ctx.tenant_id or ""
    return asset_id, tenant_id


def resolve_source_uri(
    config: dict[str, Any], asset_id: str | None, tenant_id: str, *, ctx: Any = None
) -> str:
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured
    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        uri = subject.primary().uri
        if uri:
            return uri
    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        uri = resolved.primary().uri
        if uri:
            return uri
    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"No representation matches {list(SOURCE_ACCEPTS)} and no 'source_uri' was configured."
    )


def normalized_format(config: dict[str, Any], source_uri: str) -> str:
    """Canonical subtitle format: explicit config, else the source key's extension."""
    configured = str(config.get("format") or "").strip().lower()
    if configured and "{{" not in configured:
        return _FORMAT_ALIASES.get(configured, configured)
    filename = source_uri.rsplit("/", 1)[-1]
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _FORMAT_ALIASES.get(ext, ext)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_cues(
    cues: list[Cue], *, max_cps: float = DEFAULT_MAX_CPS, min_cue_ms: int = DEFAULT_MIN_CUE_MS
) -> dict[str, Any]:
    """Structural + readability findings over the cue list, in source order.

    Every finding names the 0-based ``cue`` index (and ``at_ms``) so a viewer can jump
    to it. Severity: ``error`` for things that make a cue unplayable (negative or zero
    duration, empty text), ``warning`` for things an editor should look at (overlaps,
    out-of-order, too fast, too short, duplicate text).
    """
    findings: list[dict[str, Any]] = []

    def add(severity: str, code: str, index: int, at_ms: int, message: str) -> None:
        findings.append(
            {"severity": severity, "code": code, "cue": index, "at_ms": at_ms, "message": message}
        )

    prev: Cue | None = None
    for i, cue in enumerate(cues):
        duration = cue.end_ms - cue.start_ms
        text = cue.text.strip()
        if not text:
            add("error", "empty_cue", i, cue.start_ms, "Cue has no text.")
        if duration <= 0:
            add(
                "error",
                "non_positive_duration",
                i,
                cue.start_ms,
                f"Cue ends {'before' if duration < 0 else 'when'} it starts ({duration} ms).",
            )
        elif duration < min_cue_ms:
            add(
                "warning",
                "too_short",
                i,
                cue.start_ms,
                f"Cue is on screen for {duration} ms (under {min_cue_ms} ms).",
            )
        if duration > 0 and text:
            cps = len(text.replace("\n", "")) / (duration / 1000.0)
            if cps > max_cps:
                add(
                    "warning",
                    "reading_speed",
                    i,
                    cue.start_ms,
                    f"{cps:.1f} characters/second exceeds {max_cps:.0f} cps.",
                )
        if prev is not None:
            if cue.start_ms < prev.start_ms:
                add(
                    "warning",
                    "out_of_order",
                    i,
                    cue.start_ms,
                    "Cue starts before the previous cue starts.",
                )
            elif cue.start_ms < prev.end_ms - _OVERLAP_TOLERANCE_MS:
                add(
                    "warning",
                    "overlap",
                    i,
                    cue.start_ms,
                    f"Overlaps the previous cue by {prev.end_ms - cue.start_ms} ms.",
                )
            if text and text == prev.text.strip():
                add("warning", "duplicate_text", i, cue.start_ms, "Same text as the previous cue.")
        prev = cue

    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = len(findings) - errors
    status = "errors" if errors else ("warnings" if warnings else "ok")
    return {
        "status": status,
        "error_count": errors,
        "warning_count": warnings,
        "findings": findings[:500],  # bounded: a pathological file must not bloat the record
        "truncated": len(findings) > 500,
    }


# ---------------------------------------------------------------------------
# Segment projection
# ---------------------------------------------------------------------------


def cues_to_segments(cues: list[Cue], *, language: str | None) -> list[dict[str, Any]]:
    """Project cues onto the segment-write item shape update-asset-metadata consumes.

    Unplayable cues (empty text, non-positive duration) are skipped here — they are
    reported by :func:`validate_cues`, but a segment row with no time range or no
    label is rejected by the Asset Service and would fail the whole write.

    A cue that carries two labelled speakers (``Well...\n-MAVIS: Jesus.``) becomes two rows
    over the same time range, one per speaker — the lane is speech, and that cue is two
    people speaking. See :func:`speaker_parts`.
    """
    items: list[dict[str, Any]] = []
    # Segment ids are content-addressed, so two identical rows ARE one segment — and a batch
    # holding both is refused ("list of item keys contains duplicates"), failing the whole
    # write. A real EBU file carried the same subtitle twice at the same time (found on
    # a test deployment). The repeat is reported by validate_cues as duplicate_text; the lane gets it once.
    seen: set[str] = set()
    for cue in cues:
        text = cue.text.strip()
        duration = cue.end_ms - cue.start_ms
        if not text or duration <= 0 or cue.start_ms < 0:
            continue
        for order, (speaker, part_text) in enumerate(speaker_parts(text, cue.speaker)):
            # Later parts start 1 ms apart. Line order within a cue IS temporal order
            # (Mavis answers Theo), and the store sorts equal starts by content hash, so
            # without this the two rows could come back Mavis-then-Theo.
            start_ms = min(cue.start_ms + order, cue.end_ms - 1)
            payload: dict[str, Any] = {"label": part_text}
            if speaker:
                payload["speaker"] = speaker
            if language:
                payload["language"] = language
            identity = json.dumps([start_ms, cue.end_ms, payload], sort_keys=True)
            if identity in seen:
                continue
            seen.add(identity)
            items.append(
                {
                    "timeRange": {
                        "start_time": {"value": start_ms, "rate": 1000},
                        "duration": {"value": cue.end_ms - start_ms, "rate": 1000},
                    },
                    "payload": payload,
                }
            )
    return items


def summary_metadata(
    *,
    fmt: str,
    language: str | None,
    validation: dict[str, Any],
    cue_count: int,
    duration_ms: int,
    speakers: list[str],
) -> dict[str, Any]:
    """The `subtitle.summary` namespace value.

    Field names are the catalog block's own (schema/domain/catalog.py) — the metadata
    write validates against them, so this is the ONE place the node's snake_case report
    meets the schema's camelCase vocabulary. Findings are re-keyed the same way so the
    viewer reads one shape from the asset and never touches step evidence.
    """
    value: dict[str, Any] = {
        # `sourceFormat` since subtitle.summary major 2; major 1's `format` was the shared
        # interview-format enum, which rejects every subtitle format.
        "sourceFormat": fmt,
        "validationStatus": validation["status"],
        "errorCount": validation["error_count"],
        "warningCount": validation["warning_count"],
        "cueCount": cue_count,
        "durationMs": duration_ms,
        "speakerCount": len(speakers),
        "speakers": speakers,
        "findings": [
            {
                "severity": f["severity"],
                "code": f["code"],
                "cue": f["cue"],
                "atMs": f["at_ms"],
                "message": f["message"],
            }
            for f in validation["findings"]
        ],
    }
    if language:
        value["language"] = language
    return value


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id_cfg = config.get("asset_id")
    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (asset_id_cfg or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an ingest payload "
            "carrying detail.asset_id."
        )

    source_uri = resolve_source_uri(config, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)
    max_bytes = int(config.get("max_source_bytes") or DEFAULT_MAX_SOURCE_BYTES)
    max_cps = float(config.get("max_chars_per_second") or DEFAULT_MAX_CPS)
    min_cue_ms = int(config.get("min_cue_duration_ms") or DEFAULT_MIN_CUE_MS)

    head = ctx.s3.client.head_object(Bucket=src_bucket, Key=src_key)
    size_bytes = int(head.get("ContentLength") or 0)
    if size_bytes > max_bytes:
        raise SourceTooLargeError(
            f"Source is {size_bytes} bytes; the ceiling for a subtitle file is {max_bytes}."
        )
    raw = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)["Body"].read()

    declared = normalized_format(config, source_uri)
    fmt = detect_format(raw, declared)
    try:
        parsed = parse_subtitle(raw, fmt)
    except UnsupportedSubtitleFormatError as exc:
        raise ValueError(str(exc)) from exc

    cues = parsed.cues
    language = str(config.get("language") or parsed.language or "").strip() or None
    validation = validate_cues(cues, max_cps=max_cps, min_cue_ms=min_cue_ms)
    segments = cues_to_segments(cues, language=language)
    # From the lane rows, not the cues: a second speaker labelled on line 2 of a cue only
    # exists after speaker_parts has split it.
    speakers = sorted({s for s in (i["payload"].get("speaker") for i in segments) if s})
    duration_ms = max((c.end_ms for c in cues), default=0)

    # Normalized WebVTT, published as a MANAGED component (stage-then-copy, the one
    # sanctioned essence path) and emitted ready-to-register as a text/caption
    # representation — the track a video player consumes when this subtitle is a
    # sidecar of a video. Published here rather than through s3-copy because that
    # node's component kinds are video|audio|image by contract and a caption is
    # none of them; text-proxy publishes its text components the same way.
    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")
    webvtt_text = render_webvtt(cues, language=language)
    webvtt_bytes = webvtt_text.encode("utf-8")
    # 2.1.0: the caption representation is identity-addressed (rep_identity) — one per
    # asset for its whole life — and its bytes live under their content hash. 2.0.x minted
    # rep-<uuid4> on every run, so a re-run added another caption representation instead
    # of reaffirming (same bytes) or versioning (new bytes) the one there, and a reused
    # step output handed another pipeline a representation id it had not derived.
    caption_rep = rep_identity.role_representation_id(tenant_id, asset_id, CAPTION_ROLE)
    content_hash = hashlib.sha256(webvtt_bytes).hexdigest()
    caption_key = (
        f"tenant/{tenant_id}/assets/{asset_id}/representations/{caption_rep}/"
        f"{rep_identity.content_segment(content_hash)}/captions.vtt"
    )
    webvtt_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="captions.vtt",
        body=webvtt_bytes,
        content_type="text/vtt; charset=utf-8",
        destination_uri=f"s3://{derived_bucket}/{caption_key}",
    )
    caption_component = {
        "uri": webvtt_uri,
        "bucket": derived_bucket,
        "key": caption_key,
        "origin": "managed",
        # The id that names the key; pass it to representation-register's
        # outputRepresentationId so the record and the key agree.
        "representation_id": caption_rep,
        "components": [
            {
                "kind": "text",
                "format": "vtt",
                # What the catalog compares across runs to tell a reaffirm from a version.
                "contentHash": content_hash,
                "checksumAlgorithm": "SHA256",
                "locations": [derived_location(webvtt_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "timed_text",
            "format": "vtt",
            "sha256": content_hash,
            "size_bytes": len(webvtt_bytes),
            "cue_count": len(cues),
            "duration_ms": duration_ms,
            "language": language,
        },
    }

    log.info(
        "SUBTITLE_PARSE_COMPLETED",
        extra={
            "journal_event": "SUBTITLE_PARSE_COMPLETED",
            "asset_id": asset_id,
            "format": fmt,
            "cue_count": len(cues),
            "segment_count": len(segments),
            "validation_status": validation["status"],
            "error_count": validation["error_count"],
            "warning_count": validation["warning_count"],
            "speakers": len(speakers),
            "correlation_id": ctx.correlation_id,
        },
    )

    segments_artifact = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="segments",
        items=segments,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "namespace": "text.subtitles",
            "format": fmt,
            "cue_count": len(segments),
        },
    )
    # What the viewing proxy should be made FROM. A text format is proxied verbatim (the
    # reader sees the file as delivered). A binary one — EBU STL — cannot be: text-proxy's
    # binary guard refuses it, correctly, so the proxy is the normalized WebVTT this node
    # just produced, which is the same cues in a form a person can read.
    binary = fmt in BINARY_FORMATS
    proxy_source_uri = webvtt_uri if binary else source_uri
    proxy_format = "vtt" if binary else fmt
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "format": fmt,
            "proxy_source_uri": proxy_source_uri,
            "proxy_format": proxy_format,
            "language": language,
            # A staged artifact reference, not the rows themselves. A 70-minute
            # broadcast episode is ~1,700 cues: inline, that is a quarter of a megabyte
            # of Step Functions state on every subsequent transition, and it broke the
            # 1,000-item cap on the segments route in one call. update-asset-metadata
            # 2.0.0 reads `itemsSourceUri` and chunks the write itself — the same
            # hand-off shot-detect uses for the video.shots lane.
            "segments": segments_artifact.to_payload()["artifact"],
            "validation": validation,
            "webvtt": caption_component,
            # The subtitle.summary namespace value, shaped exactly as the schema block
            # declares its fields (camelCase names), for update-asset-metadata at
            # grain=asset with sourcePath=summary_metadata.
            "summary_metadata": summary_metadata(
                fmt=fmt,
                language=language,
                validation=validation,
                cue_count=len(cues),
                duration_ms=duration_ms,
                speakers=speakers,
            ),
            "summary": {
                "format": fmt,
                "language": language,
                "cue_count": len(cues),
                "segment_count": len(segments),
                "duration_ms": duration_ms,
                "speakers": speakers,
                "speaker_count": len(speakers),
                "validation_status": validation["status"],
                "error_count": validation["error_count"],
                "warning_count": validation["warning_count"],
            },
        }
    )
