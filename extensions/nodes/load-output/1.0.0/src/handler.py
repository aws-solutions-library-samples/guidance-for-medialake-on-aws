"""Load Output node handler (1.5.0) — fetch a timed output for prompts AND the
segment plane.

**New in 1.5.0 — cue ids.** ``cueIds: true`` gives every emitted cue an integer ``id``,
its position in the transcript (0-based, in the order sent). The interview prompts tell
the model that cues carry an ``id`` and ask for evidence by it
(``name_evidence_sentence_id``, ``evidence_sentence_id``), but the cues carried none, so
the model guessed positions. Off by default, which is 1.4.0's output exactly.

**New in 1.3.0 — PINNED reads.** ``metaVersion`` names the exact MetaVersion of the
metadata namespace to read the pointer from (normally a compound trigger's
``conditions.<id>.metaVersion``), so a producer re-run landing between the trigger
and this node cannot move the transcript pointer under it. Unset, the current
production value is read as before.

Reads a transcript document (currently JSON) that a prior stage produced, and
normalizes it into a shape an LLM node (``analyze-text`` / ``generate-text``)
can consume: an ordered array of cues ``{start_time, end_time, speaker_id,
text}`` plus the coverage/duration scalars a chunk-aware prompt expects
(``total_duration``, ``transcript_duration``, ``chunk_start_time``,
``chunk_end_time``).

**New in 1.2.0 — GROUPED sources.** Setting ``groupPath`` switches the mapping to
documents that nest the other way round: the label sits on a parent entity and the
times on its children, which is how face recognition reports ``people[]`` each
owning ``appearances[]``. The cross-product is expanded into the same flat records
the transcript path produces, optionally coalescing fragments closer together than
``mergeGapSeconds`` (the producer samples roughly once a second, so one continuous
on-screen run arrives as hundreds of sub-second rows), then re-sorted
chronologically because the segment plane is a timeline. ``confidenceScale``
normalizes a 0..100 provider score onto the 0..1 the segment schemas expect.
Without ``groupPath`` the behaviour is byte-for-byte 1.1.0, so an existing
configuration runs unchanged.

**Added in 1.1.0 — ``output.segments``.** The same fetch + field mapping also emits
a write-ready segment batch for a downstream ``update-asset-metadata`` step's
``itemsSourcePath`` (``grain=segments``):
``[{"timeRange": {"start_time": {value, rate}, "duration": {value, rate}},
"payload": {...}}]``.

This closes a real gap rather than adding a convenience. An out-of-band producer
(``external-sfn-step`` running a foreign state machine) hands downstream only
POINTERS to the files it wrote — never the cue content — and
``update-asset-metadata`` resolves ``itemsSourcePath`` as a dot-path into
``inputs.data``, with no S3 access of its own. So nothing could ever put those
cues on the segment plane: the words sat in an S3 document no node opened. This
node already opens exactly that document, so the batch is a second projection of
work it was already doing.

Two output shapes, one traversal, deliberately independent:

* ``transcript`` / ``text`` — strings for prompt variables, times formatted per
  ``timeFormat``.
* ``segments`` — a real LIST with NUMERIC OTIO times, always, regardless of
  ``timeFormat``. A formatted ``hh:mm:ss`` string is not a ``RationalTime`` and
  the segment write would reject it, so the two shapes must not share a
  formatter. Existing pipelines keep ``timeFormat='hms'`` for their prompts and
  still get a valid batch.

Ids are NOT set on the items: the Asset Service derives content-addressed
deterministic segment ids, so supplying our own would fight it.


Why this node exists: the LLM nodes take their text from the payload via prompt
variables, but nothing puts an *existing* asset's transcript into that payload.
A manual trigger only surfaces ``asset_id`` + source uri, and the ``{{assets.*}}``
resolver namespace is not implemented — so an asset that was transcribed earlier
has no path into ``analyze-text`` without this loader.

Two source modes:

* **asset_metadata** (default) — given the asset id, read a metadata namespace
  the producing pipeline stashed (e.g. ``diarization``) and take the transcript
  bucket + key from two of its fields, then fetch the JSON from S3. This is what
  makes "manual trigger on an already-transcribed asset" work with no hand-pasted
  location.
* **s3_uri** — an explicit ``s3://…`` URI (with ``{{…}}`` upstream references),
  for when a same-run upstream node already emitted the location.

Times are emitted as ``hh:mm:ss.sss`` by default so a prompt that requires
segment boundaries to match cue values exactly can echo them verbatim.

The transcript is emitted as a **JSON string** (``output.transcript``): the LLM
nodes interpolate each prompt variable with ``str()``, so a pre-serialized string
is what keeps valid JSON in the compiled prompt (a raw list would become a Python
repr with single quotes).
"""

from __future__ import annotations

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
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.assets import snake_to_camel_keys  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the asset id from config, then the upstream payload."""
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id:
        return asset_id
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    candidate = (
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _coerce_float(value: Any) -> float | None:
    """Coerce int/float/numeric-string to float, else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _positive_or_none(value: Any) -> float | None:
    """Coerce to a POSITIVE float, else None — the "0 means unset" contract.

    ``durationSeconds`` ships ``"0"`` in the node's own ``default_values``, and
    the field documents 0/empty as "use the asset's probed duration". A plain
    ``is not None`` check therefore reads that default as a real media bound of
    zero, which silently drops EVERY cue (each one starts at or after 0). Same
    rule the middleware's ``get_duration_seconds`` applies to a probe that
    reports 0: a duration that is not > 0 is not a duration.
    """
    coerced = _coerce_float(value)
    if coerced is None or coerced <= 0:
        return None
    return coerced


def _dig(obj: Any, path: str) -> Any:
    """Follow a dot-path into nested dicts. Empty path returns obj unchanged."""
    if not path:
        return obj
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split an ``s3://bucket/key`` URI into (bucket, key)."""
    if not uri.startswith("s3://"):
        msg = f"load-output: source URI must be an s3:// URI, got {uri!r}"
        raise ValueError(msg)
    without = uri[len("s3://") :]
    bucket, _, key = without.partition("/")
    if not bucket or not key:
        msg = f"load-output: source URI {uri!r} is missing a bucket or key"
        raise ValueError(msg)
    return bucket, key


def _load_json_s3(uri: str) -> Any:
    """Fetch and parse a JSON document from S3 using the node's own role."""
    import boto3  # noqa: PLC0415

    bucket, key = _parse_s3_uri(uri)
    s3 = boto3.client("s3")
    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    return json.loads(body)


def _bool_setting(value: Any) -> bool:
    """A boolean setting that may arrive as a string from a template substitution."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes")


def _fmt_hms(seconds: float) -> str:
    """Format seconds as ``hh:mm:ss.sss`` (zero-padded, millisecond precision)."""
    if seconds < 0:
        seconds = 0.0
    whole = int(seconds)
    millis = int(round((seconds - whole) * 1000))
    if millis == 1000:  # rounding carry
        whole += 1
        millis = 0
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _fmt_time(seconds: float, time_format: str) -> str:
    """Format a time value for the emitted cues."""
    if time_format == "seconds":
        return f"{seconds:.3f}"
    return _fmt_hms(seconds)


def _resolve_source_uri(
    ctx: NodeContext,
    config: dict[str, Any],
    asset_id: str,
) -> str:
    """Resolve the s3:// URI of the transcript document per the source mode."""
    source = str(config.get("source") or "asset_metadata").strip()

    if source == "s3_uri":
        source_uri = str(config.get("sourceUri") or "").strip()
        if not source_uri:
            raise ValueError("load-output: 'sourceUri' is required when source is 's3_uri'.")
        if "{{" in source_uri:
            raise ValueError(
                f"load-output: unresolved variable in sourceUri {source_uri!r} — "
                "the referenced upstream output was not present."
            )
        return source_uri

    # asset_metadata mode
    namespace = str(config.get("metadataNamespace") or "").strip()
    bucket_field = str(config.get("bucketField") or "").strip()
    key_field = str(config.get("keyField") or "").strip()
    uri_field = str(config.get("uriField") or "").strip()
    if not namespace:
        raise ValueError(
            "load-output: 'metadataNamespace' is required when source is 'asset_metadata'."
        )
    if not asset_id:
        raise ValueError(
            "load-output: no asset id — set 'assetId' or connect an upstream node "
            "that emits asset_id (asset_metadata mode needs it to read the asset)."
        )
    if ctx.assets is None:
        raise RuntimeError("load-output: ctx.assets is not configured; cannot read asset metadata.")

    ns = _read_namespace(ctx, config, asset_id, namespace)
    if not ns:
        raise ValueError(
            f"load-output: asset {asset_id} has no {namespace!r} metadata namespace — "
            "the producing pipeline may not have run, or the namespace name is wrong."
        )

    # Prefer an explicit full-URI field when configured; else compose bucket + key.
    if uri_field:
        uri = str(ns.get(uri_field) or "").strip()
        if uri:
            return uri
    if bucket_field and key_field:
        bucket = str(ns.get(bucket_field) or "").strip()
        key = str(ns.get(key_field) or "").strip()
        if bucket and key:
            return f"s3://{bucket}/{key}"
    raise ValueError(
        f"load-output: could not resolve the transcript location from the {namespace!r} "
        f"metadata — set 'uriField', or 'bucketField'+'keyField' to fields that exist "
        f"(available: {sorted(ns.keys())})."
    )


def _pinned_meta_version(config: dict[str, Any]) -> int | None:
    """``metaVersion`` as a positive int, or ``None`` when unset.

    An unresolved ``{{...}}`` literal is absent (the trigger did not carry a
    version), not a pin. Anything else that is not a whole number ≥ 1 is a
    misconfiguration and refused — reading "current" instead would silently
    defeat the pin.
    """
    raw = config.get("metaVersion")
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or "{{" in text:
            return None
        raw = text
    try:
        version = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"load-output: 'metaVersion' must be a whole number ≥ 1, got {raw!r}."
        ) from exc
    if version < 1:
        raise ValueError(f"load-output: 'metaVersion' must be ≥ 1, got {version}.")
    return version


def _read_namespace(
    ctx: NodeContext, config: dict[str, Any], asset_id: str, namespace: str
) -> dict[str, Any]:
    """The namespace payload to read the pointer from: current, or a pinned version.

    1.3.0: with ``metaVersion`` set (normally
    ``{{nodes.<trigger>.output.conditions.<id>.metaVersion}}`` from a compound
    trigger), the EXACT version the trigger observed is read via the namespace's
    version history, so a producer re-run that lands between the trigger and this
    node cannot move the pointer under it. The stored value's keys are snake_case
    where the current-mirror read is camelCase; both are normalised to camelCase
    so ``bucketField`` / ``keyField`` / ``uriField`` are spelled once.
    """
    pinned = _pinned_meta_version(config)
    if pinned is None:
        return ctx.assets.get_metadata(asset_id, namespace)
    value = ctx.assets.get_metadata_version(asset_id, namespace, pinned)
    if value is None:
        raise ValueError(
            f"load-output: asset {asset_id} has no version {pinned} of the {namespace!r} "
            "metadata namespace — the pinned version was never written, or was purged."
        )
    # Both spellings, so a pipeline written against either the stored snake_case or
    # the mirror's camelCase resolves its bucketField/keyField/uriField.
    return {**value, **snake_to_camel_keys(value)}


def _scale_confidence(value: float | None, scale: str) -> float | None:
    """Normalize a provider confidence onto the 0..1 the segment schemas expect.

    Face recognition reports 0..100 (``99.11``) while diarization reports 0..1,
    and both land in the same ``confidence`` schema field. Converting here keeps
    a single meaning in the segment plane instead of leaving consumers to guess
    the scale per lane.
    """
    if value is None:
        return None
    if scale == "percent":
        return value / 100.0
    return value


def _merge_intervals(
    intervals: list[tuple[float, float]],
    gap_s: float,
) -> list[tuple[float, float]]:
    """Coalesce intervals separated by at most ``gap_s`` seconds.

    Face recognition emits one appearance per sampled frame window — a single
    person can produce hundreds of ~0.8s fragments for one continuous on-screen
    run. Writing those verbatim would bury the segment plane in noise, so
    adjacent fragments are joined. ``gap_s <= 0`` disables merging and keeps
    every interval as produced.
    """
    if not intervals:
        return []
    ordered = sorted(intervals)
    if gap_s <= 0:
        return ordered
    merged: list[tuple[float, float]] = [ordered[0]]
    for start_s, end_s in ordered[1:]:
        cur_start, cur_end = merged[-1]
        if start_s - cur_end <= gap_s:
            if end_s > cur_end:
                merged[-1] = (cur_start, end_s)
        else:
            merged.append((start_s, end_s))
    return merged


def _build_grouped_records(
    config: dict[str, Any],
    document: Any,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]], list[dict[str, Any]]]:
    """Flatten a grouped document (one entity, many intervals) into flat records.

    Face recognition nests the data the other way round from a transcript:
    ``people[]`` each carry their own ``appearances[]``, so the label lives on
    the PARENT and the times on the children. This expands that cross-product
    into the same ``(cues, bounds, raw)`` triple the flat path returns, which is
    what lets :func:`_build_segments` stay untouched and keeps one segment
    contract for both shapes.

    ``segmentsPath`` is interpreted RELATIVE to each group here, which is the
    natural reading for a nested shape and the one the grouped presets assume.
    """
    group_path = str(config.get("groupPath") or "").strip()
    label_field = str(config.get("groupLabelField") or "").strip()
    conf_field = str(config.get("groupConfidenceField") or "").strip()
    segments_path = str(config.get("segmentsPath") or "").strip()
    start_field = str(config.get("startField") or "").strip()
    end_field = str(config.get("endField") or "").strip()
    unit = 1000.0 if str(config.get("timeUnit") or "seconds").strip() == "milliseconds" else 1.0
    time_format = str(config.get("timeFormat") or "hms").strip()
    scale = str(config.get("confidenceScale") or "unit").strip()
    gap_s = _coerce_float(config.get("mergeGapSeconds")) or 0.0

    groups = _dig(document, group_path) if group_path else document
    if not isinstance(groups, list):
        raise ValueError(
            f"load-output: no group array at groupPath {group_path!r} "
            "(the document shape does not match the configured mapping)."
        )

    cues: list[dict[str, Any]] = []
    bounds: list[tuple[float, float]] = []
    raw: list[dict[str, Any]] = []

    for group in groups:
        if not isinstance(group, dict):
            continue
        label = str(group.get(label_field) or "").strip() if label_field else ""
        confidence = _scale_confidence(
            _coerce_float(group.get(conf_field)) if conf_field else None,
            scale,
        )

        children = _dig(group, segments_path) if segments_path else group.get("segments")
        if not isinstance(children, list):
            continue

        intervals: list[tuple[float, float]] = []
        for child in children:
            if not isinstance(child, dict):
                continue
            start_raw = _coerce_float(child.get(start_field)) if start_field else None
            end_raw = _coerce_float(child.get(end_field)) if end_field else None
            if start_raw is None or end_raw is None:
                continue
            intervals.append((start_raw / unit, end_raw / unit))

        for start_s, end_s in _merge_intervals(intervals, gap_s):
            cue: dict[str, Any] = {
                "start_time": _fmt_time(start_s, time_format),
                "end_time": _fmt_time(end_s, time_format),
                "text": label,
            }
            if label:
                # The group label doubles as the speaker-style tag so the prompt
                # cue reads "Kevin Kilner: ..." exactly like a diarized turn.
                cue["speaker_id"] = label
            cues.append(cue)
            bounds.append((start_s, end_s))
            raw.append(
                {
                    "start_s": start_s,
                    "end_s": end_s,
                    "text": label,
                    "speaker": "",
                    "confidence": confidence,
                }
            )

    # Chronological across groups: the segment plane is a timeline, and emitting
    # person-by-person would make the batch order meaningless.
    order = sorted(range(len(raw)), key=lambda i: (raw[i]["start_s"], raw[i]["end_s"]))
    cues = [cues[i] for i in order]
    bounds = [bounds[i] for i in order]
    raw = [raw[i] for i in order]
    return cues, bounds, raw


def _build_cues(
    config: dict[str, Any],
    document: Any,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]], list[dict[str, Any]]]:
    """Map the source records to normalized cues, bounds, and raw numeric records.

    Returns ``(cues, bounds, raw)``. ``cues`` carry FORMATTED times for prompts;
    ``raw`` keeps the same rows with NUMERIC seconds (plus the optional
    confidence) so :func:`_build_segments` can emit OTIO without re-parsing a
    formatted string back into a number.
    """
    segments_path = str(config.get("segmentsPath") or "").strip()
    start_field = str(config.get("startField") or "").strip()
    end_field = str(config.get("endField") or "").strip()
    speaker_field = str(config.get("speakerField") or "").strip()
    text_field = str(config.get("textField") or "").strip()
    confidence_field = str(config.get("confidenceField") or "").strip()
    unit = 1000.0 if str(config.get("timeUnit") or "seconds").strip() == "milliseconds" else 1.0
    time_format = str(config.get("timeFormat") or "hms").strip()

    records = _dig(document, segments_path) if segments_path else document
    if not isinstance(records, list):
        raise ValueError(
            f"load-output: no record array at segmentsPath {segments_path!r} "
            "(the document shape does not match the configured mapping)."
        )

    cues: list[dict[str, Any]] = []
    bounds: list[tuple[float, float]] = []
    raw: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        start_raw = _coerce_float(record.get(start_field)) if start_field else None
        end_raw = _coerce_float(record.get(end_field)) if end_field else None
        if start_raw is None or end_raw is None:
            continue
        start_s = start_raw / unit
        end_s = end_raw / unit
        text = str(record.get(text_field) or "").strip() if text_field else ""
        speaker = str(record.get(speaker_field) or "").strip() if speaker_field else ""
        confidence = _scale_confidence(
            _coerce_float(record.get(confidence_field)) if confidence_field else None,
            str(config.get("confidenceScale") or "unit").strip(),
        )
        cue: dict[str, Any] = {
            "start_time": _fmt_time(start_s, time_format),
            "end_time": _fmt_time(end_s, time_format),
            "text": text,
        }
        if speaker:
            cue["speaker_id"] = speaker
        cues.append(cue)
        bounds.append((start_s, end_s))
        raw.append(
            {
                "start_s": start_s,
                "end_s": end_s,
                "text": text,
                "speaker": speaker,
                "confidence": confidence,
            }
        )

    return cues, bounds, raw


# 1.4.0 `segment_lane`: the fields each lane row is flattened into before the
# ordinary flat mapping runs over it, so a lane and an S3 document are formatted by
# ONE code path (same timecodes, same speaker handling, same clamping).
_LANE_FIELDS = {
    "segmentsPath": "",
    "startField": "start",
    "endField": "end",
    "speakerField": "speaker",
    "textField": "text",
    "confidenceField": "confidence",
    "timeUnit": "seconds",
}


def _rational_seconds(value: Any) -> float | None:
    """An OTIO RationalTime ``{value, rate}`` (or a bare number) in seconds."""
    if isinstance(value, dict):
        number = _coerce_float(value.get("value"))
        rate = _coerce_float(value.get("rate")) or 1.0
        return None if number is None else number / rate
    return _coerce_float(value)


def _lane_document(
    ctx: NodeContext, config: dict[str, Any], asset_id: str
) -> tuple[list[dict[str, Any]], str]:
    """Read a segment lane the asset carries and flatten it into cue records.

    This is how a transcript-based method consumes a transcript WITHOUT caring who
    produced it: Amazon Transcribe, the native diarization stack and a hand-corrected
    transcript all land in the same lane (``audio.transcript`` by default), so the
    method is wired to the lane, not to the producer's private S3 layout.
    """
    namespace = str(config.get("laneNamespace") or "audio.transcript").strip()
    alias = str(config.get("laneAlias") or "production").strip()
    text_path = str(config.get("laneTextField") or "label").strip()
    speaker_path = str(config.get("laneSpeakerField") or "speaker").strip()
    if not asset_id:
        raise ValueError("load-output: no asset id — 'segment_lane' mode reads the asset's lane.")
    if ctx.assets is None:
        raise RuntimeError("load-output: ctx.assets is not configured; cannot read a lane.")
    rows = ctx.assets.list_segments(asset_id, namespace, alias=alias)
    records: list[dict[str, Any]] = []
    for row in rows:
        time_range = row.get("timeRange") or {}
        payload = row.get("payload") or {}
        start = _rational_seconds(time_range.get("start_time"))
        duration = _rational_seconds(time_range.get("duration"))
        if start is None or duration is None:
            continue
        records.append(
            {
                "start": start,
                "end": start + duration,
                "text": _dig(payload, text_path) if text_path else None,
                "speaker": _dig(payload, speaker_path) if speaker_path else None,
                "confidence": payload.get("confidence"),
            }
        )
    records.sort(key=lambda r: (r["start"], r["end"]))
    return records, f"lane:{namespace}@{alias}"


def _build_segments(
    raw: list[dict[str, Any]],
    media_duration_s: float | None,
) -> tuple[list[dict[str, Any]], int, int]:
    """Project raw records into write-ready segment-plane items.

    Returns ``(items, clamped_count, dropped_count)``, each item shaped
    ``{"timeRange": {"start_time": {value, rate}, "duration": {value, rate}},
    "payload": {...}}`` with ``rate=1`` (values are seconds).

    The payload uses the field names the seeded segment schemas declare —
    ``label`` for the spoken text (the field the Segment Metadata tab renders
    and search indexes), ``speaker`` for the provider's tag verbatim
    (``SPEAKER_07``; display prefixes belong to the UI), and ``confidence``.
    ``notes`` and ``sentiment`` are left unset: both are optional, and inventing
    a value would assert something the producer never measured.

    Clamping, not rejecting: the segment write validates a batch
    all-or-nothing, so one cue ending a few hundredths past the media would
    otherwise throw away the whole transcript. A cue starting at or after the
    end of the media is dropped instead — there is no honest range to trim it
    to. Clamping only happens when a real media duration is known; the caller
    passes ``None`` rather than a last-cue-end fallback, because clamping
    against a bound derived FROM the cues can never trim anything and would
    just report a misleading zero.
    """
    items: list[dict[str, Any]] = []
    clamped = 0
    dropped = 0
    for rec in raw:
        start_s = float(rec["start_s"])
        end_s = float(rec["end_s"])
        if start_s < 0:
            dropped += 1
            continue
        if media_duration_s is not None:
            if start_s >= media_duration_s:
                dropped += 1
                continue
            if end_s > media_duration_s:
                end_s = media_duration_s
                clamped += 1
        duration_s = end_s - start_s
        if duration_s <= 0:
            dropped += 1
            continue

        payload: dict[str, Any] = {}
        if rec.get("text"):
            payload["label"] = rec["text"]
        if rec.get("speaker"):
            payload["speaker"] = str(rec["speaker"])
        if rec.get("confidence") is not None:
            payload["confidence"] = float(rec["confidence"])

        items.append(
            {
                "timeRange": {
                    "start_time": {"value": start_s, "rate": 1},
                    "duration": {"value": duration_s, "rate": 1},
                },
                "payload": payload,
            }
        )
    return items, clamped, dropped


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Load a transcript and emit prompt-ready cues + coverage scalars."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    fail_on_empty = bool(config.get("failOnEmpty", True))
    time_format = str(config.get("timeFormat") or "hms").strip()

    if str(config.get("source") or "").strip() == "segment_lane":
        document, source_uri = _lane_document(ctx, config, asset_id)
        # The lane's own shape, whatever the S3-mode mapping fields say.
        config = {**config, **_LANE_FIELDS, "groupPath": ""}
    else:
        source_uri = _resolve_source_uri(ctx, config, asset_id)
        document = _load_json_s3(source_uri)

    # 1.2.0: `groupPath` selects the grouped shape (label on the parent, times on
    # the children). Absent -> the flat path, byte-for-byte the 1.1.0 behaviour,
    # so a 1.1.0 configuration runs unchanged on this version.
    grouped = bool(str(config.get("groupPath") or "").strip())
    if grouped:
        cues, bounds, raw = _build_grouped_records(config, document)
    else:
        cues, bounds, raw = _build_cues(config, document)

    if not cues:
        if fail_on_empty:
            hint = (
                "check groupPath / segmentsPath (relative to each group) / "
                "groupLabelField / start+end field mapping"
                if grouped
                else "check segmentsPath / start/end/text field mapping"
            )
            raise ValueError(f"load-output: no usable cues were produced from the source ({hint}).")
        return NodeOutput(
            data={
                "transcript": "[]",
                "text": "",
                "cue_count": 0,
                "asset_id": asset_id,
                # A downstream segment write reads this path; an absent key would
                # be substituted as the literal "{{nodes...}}" string, so the
                # empty batch has to be present and typed on the skip path too.
                "segments": [],
                "segment_count": 0,
                "clamped_count": 0,
                "dropped_count": 0,
            },
            status="skipped",
        )

    chunk_start_s = min(b[0] for b in bounds)
    chunk_end_s = max(b[1] for b in bounds)
    transcript_duration_s = max(0.0, chunk_end_s - chunk_start_s)

    # The MEASURED media duration, or None. Kept separate from total_duration_s
    # below: that one falls back to the last cue end so the prompt scalars are
    # always populated, but clamping against a bound derived from the cues
    # themselves can never trim anything, so the segment builder must not see it.
    #
    # _positive_or_none, not _coerce_float: the field's own default is "0",
    # which means "unset" (the manifest says so), not "the media is zero
    # seconds long".
    media_duration_s: float | None = _positive_or_none(config.get("durationSeconds"))
    if media_duration_s is None and asset_id and ctx.assets is not None:
        try:
            media_duration_s = ctx.assets.get_duration_seconds(asset_id)
        except Exception:  # noqa: BLE001 - duration is best-effort context, never fatal here
            media_duration_s = None

    total_duration_s: float = media_duration_s if media_duration_s is not None else chunk_end_s

    segments, clamped_count, dropped_count = _build_segments(raw, media_duration_s)

    def _fmt(seconds: float) -> str:
        return _fmt_time(seconds, time_format)

    if _bool_setting(config.get("cueIds")):
        cues = [{"id": index, **cue} for index, cue in enumerate(cues)]
    transcript_json = json.dumps(cues, ensure_ascii=False)
    text_lines = [
        f"{c['speaker_id']}: {c['text']}" if c.get("speaker_id") else c["text"] for c in cues
    ]

    log.info(
        "load-output: loaded transcript",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "cue_count": len(cues),
            "segment_count": len(segments),
            "clamped_count": clamped_count,
            "dropped_count": dropped_count,
            "media_duration_known": media_duration_s is not None,
            "chunk_start": _fmt(chunk_start_s),
            "chunk_end": _fmt(chunk_end_s),
            "total_duration": _fmt(total_duration_s),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "transcript": transcript_json,
            "text": "\n".join(text_lines),
            "cue_count": len(cues),
            "total_duration": _fmt(total_duration_s),
            "transcript_duration": _fmt(transcript_duration_s),
            "chunk_start_time": _fmt(chunk_start_s),
            "chunk_end_time": _fmt(chunk_end_s),
            "asset_id": asset_id,
            "source_uri": source_uri,
            # 1.1.0: the write-ready batch for a grain=segments step. A real
            # list with numeric OTIO times, independent of timeFormat.
            "segments": segments,
            "segment_count": len(segments),
            "clamped_count": clamped_count,
            "dropped_count": dropped_count,
        }
    )
