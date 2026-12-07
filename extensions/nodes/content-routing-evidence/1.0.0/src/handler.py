"""``content-routing-evidence`` — choose the frames a video is routed on.

Ingest gives every video a 1 fps, 320 px filmstrip (``still/filmstrip``), so coverage is dense
and the job is to PICK: one frame near each of 16 normalised positions (2 % … 97 %), the best
within ±``windowSeconds`` by simple quality gates (black, flat, blur, near-duplicate), with every
rejected candidate and its reason recorded. The selection logic is shared with the evaluation
harness (``selection.py`` here is the evaluated code), so what was measured is what runs.

Also emitted, for the rest of the routing pipeline:

* ``technical_facts`` — a compact line from the source's MediaInfo block (duration, frame size,
  frame rate, audio tracks), part of every classifier prompt;
* ``audio_regions`` — three 30 s windows (15 / 50 / 85 % of the duration) in seconds, the regions
  the second tier transcribes;
* ``sheet_frames`` — the second tier's denser set: 32 positions, ±2 s, the same gates (so the
  classify node needs no selection code of its own);
* ``filmstrip`` — prefix, frame count and interval, for traceability;
* ``evidence_uri`` — the manifest (``ctx.save_artifact``), the audit trail from a routing label
  back to the pixels it saw.

Read-only on the asset; the frames are read under the pipeline role.

A static or near-static video (a slate, a held graphic, a locked-off shot) yields only the few
frames that look different, and it is routed on those (1.2.2; 1.2.1 refused fewer than four). A
video shorter than 16 s is routed on the frames its filmstrip has (earlier releases refused a
filmstrip under 16 frames). The
node fails only when no frame is usable, permanently (``EvidenceError``), unless a frame could not
be read, in which case the read is retried (``FramesUnreadableError``).
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

import selection as ev  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

_FRAME_KEY = re.compile(r"^(.*?)(\d{4,})\.(jpe?g)$", re.IGNORECASE)

#: Fewer usable frames than this is reduced evidence: still routed, but logged as such.
FULL_EVIDENCE_FRAMES = 4


class EvidenceError(NodePermanentError):
    """No usable filmstrip — the asset cannot be routed from frames.

    Permanent: each cause is a fact about the asset (no filmstrip, no frames, no frame that
    passes the quality gates), so a retry reads the same frames and fails the same way.
    """


class FramesUnreadableError(NodeTransientError):
    """No frame was usable and at least one could not be read: worth another attempt."""


def audio_windows(
    duration_seconds: float,
    *,
    fractions: tuple[float, ...] = (0.15, 0.50, 0.85),
    window_seconds: float = 30.0,
) -> list[dict[str, float]]:
    """Three transcription regions ``[{start, end}]`` in seconds, clamped to the asset."""
    out = []
    for frac in fractions:
        start = max(
            0.0,
            min(
                max(0.0, duration_seconds - window_seconds),
                frac * duration_seconds - window_seconds / 2,
            ),
        )
        out.append(
            {
                "start": round(start, 2),
                "end": round(min(duration_seconds, start + window_seconds), 2),
            }
        )
    return out


def technical_facts(source_technical: dict[str, Any]) -> str:
    """Compact facts from a ``source/original`` representation's technical block (MediaInfo).

    ``video`` is one object (the shared technical shape, source-media-info 2.0.0); a block
    written before it holds a list, whose first entry is read the same way (feat 1.2.4)."""
    t = source_technical or {}
    video = t.get("video")
    v = (video[0] if video else {}) if isinstance(video, list) else (video or {})
    a = t.get("audio") or []
    g = t.get("general") or {}
    try:
        dur = float(
            g.get("durationSeconds") or v.get("durationSeconds") or t.get("durationSeconds") or 0
        )
    except (TypeError, ValueError):
        dur = 0.0
    w, hgt = v.get("width"), v.get("height")
    size = f"{int(float(w))}x{int(float(hgt))}" if w and hgt else "unknown frame size"
    channels = a[0].get("channels") if a else "0"
    return (
        f"duration {int(dur // 60)}m{int(dur % 60):02d}s; {size}; {v.get('frameRate', '?')} fps; "
        f"{len(a)} audio track(s), {channels} channel(s); text tracks {g.get('textTrackCount', '0')}"
    )


def _asset_id(ctx: NodeContext, data: dict[str, Any]) -> str:
    cfg = ctx.config or {}
    for value in (
        cfg.get("assetId"),
        data.get("asset_id"),
        data.get("assetId"),
        (data.get("detail") or {}).get("asset_id"),
        (data.get("trigger") or {}).get("asset_id"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise EvidenceError(
        "content-routing-evidence: no asset id (set 'assetId' or wire a trigger that carries one)"
    )


def _rep(reps: list[dict[str, Any]], purpose: str) -> dict[str, Any] | None:
    return next((r for r in reps if purpose in (r.get("purposes") or [])), None)


def _first_uri(rep: dict[str, Any], kind: str | None = None) -> str | None:
    for comp in rep.get("components") or []:
        if kind and comp.get("kind") != kind:
            continue
        for loc in comp.get("locations") or []:
            uri = loc.get("uri") or ""
            if uri.startswith("s3://"):
                return uri
    return None


def _split(uri: str) -> tuple[str, str]:
    bucket, _, key = uri[len("s3://") :].partition("/")
    return bucket, key


def filmstrip_info(rep: dict[str, Any], s3_client: Any) -> dict[str, Any]:
    tech = rep.get("technical") or {}
    prefix = _first_uri(rep, "frame_sequence")
    if not prefix:
        raise EvidenceError("still/filmstrip has no frame_sequence component")
    bucket, key_prefix = _split(prefix)
    # One or more listings: the FIRST matching key gives the filename pattern; the LAST gives the
    # frame count (the sequence is zero-padded and lexically sorted == numerically sorted). Paginate
    # so a long filmstrip is counted correctly rather than truncated at a page boundary.
    first_key: str | None = None
    last_key: str | None = None
    matched = 0
    token: str | None = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": key_prefix}
        if token:
            kwargs["ContinuationToken"] = token
        listing = s3_client.list_objects_v2(**kwargs)
        for o in listing.get("Contents", []):
            if _FRAME_KEY.match(o["Key"]):
                first_key = first_key or o["Key"]
                last_key = o["Key"]
                matched += 1
        token = listing.get("NextContinuationToken")
        if not token:
            break
    if not first_key:
        raise EvidenceError(f"no frame images under {prefix}")
    m = _FRAME_KEY.match(first_key)
    stem, digits, ext = m.group(1), len(m.group(2)), m.group(3)
    # intervalSeconds is persisted on the representation at registration; frameCount and
    # durationSeconds are not, so they come from the sequence itself (the one listing above gave
    # the pattern; the last index gives the count). Registered values win when present.
    try:
        interval = float(tech.get("intervalSeconds") or 1)
        last = _FRAME_KEY.match(last_key)
        counted = int(last.group(2)) + 1 if last else matched
        frame_count = int(float(tech.get("frameCount") or counted))
        duration = float(tech.get("durationSeconds") or frame_count * interval)
    except (TypeError, ValueError) as exc:
        raise EvidenceError(f"filmstrip technical block is malformed: {exc}") from exc
    # No floor beyond one frame (earlier releases refused fewer than 16, so every video shorter
    # than ~16 s failed). Candidate windows overlap on a short filmstrip and the duplicate gate
    # keeps one frame of each look, so selection routes on the frames that exist.
    if frame_count < 1:
        raise EvidenceError("filmstrip has no frames")
    return {
        "representationId": rep.get("representationId"),
        "version_id": rep.get("currentVersionId") or rep.get("versionId"),
        "prefix": prefix,
        "bucket": bucket,
        "stem": stem,
        "digits": digits,
        "ext": ext,
        "frameCount": frame_count,
        "intervalSeconds": interval,
        "durationSeconds": duration,
    }


def frame_uri_fn(strip: dict[str, Any]):
    bucket, stem, digits, ext = strip["bucket"], strip["stem"], strip["digits"], strip["ext"]
    return lambda i: f"s3://{bucket}/{stem}{i:0{digits}d}.{ext}"


def fetch_fn(s3_client: Any):
    def fetch(uri: str) -> bytes:
        bucket, key = _split(uri)
        return s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()

    return fetch


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data or {}
    cfg = ctx.config or {}
    # The middleware pre-resolves the declared subject (consumes: still/filmstrip): the asset and
    # the winning filmstrip copy. The representation list is still read for the filmstrip's
    # technical block and the source's MediaInfo, which the resolved subject does not carry.
    subject = ctx.subject
    asset_id = subject.asset_id if subject is not None else _asset_id(ctx, data)
    window = float(cfg.get("windowSeconds") or 3)
    s3_client = ctx.s3.client

    reps = ctx.assets.list_representations(asset_id)
    strip_rep = (
        next((r for r in reps if r.get("representationId") == subject.representation_id), None)
        if subject is not None
        else None
    ) or _rep(reps, "still/filmstrip")
    if strip_rep is None:
        raise EvidenceError(f"asset {asset_id} has no still/filmstrip representation")
    strip = filmstrip_info(strip_rep, s3_client)
    source = _rep(reps, "source/original") or {}
    facts = technical_facts(source.get("technical") or {})
    has_audio = (
        _rep(reps, "proxy/audio") is not None
        # Kept for assets registered before the full-mix MP3 became proxy/audio (and a
        # separated stem proves the essence has sound just as well).
        or _rep(reps, "stem/audio") is not None
        or bool((source.get("technical") or {}).get("audio"))
    )

    selected = ev.select_evidence(
        frame_count=strip["frameCount"],
        interval_seconds=strip["intervalSeconds"],
        frame_uri=frame_uri_fn(strip),
        fetch=fetch_fn(s3_client),
        window_seconds=window,
    )
    sheet = ev.select_evidence(
        frame_count=strip["frameCount"],
        interval_seconds=strip["intervalSeconds"],
        frame_uri=frame_uri_fn(strip),
        fetch=fetch_fn(s3_client),
        positions=ev.SHEET_POSITIONS,
        window_seconds=ev.SHEET_WINDOW_SECONDS,
    )
    manifest = ev.manifest(
        asset_id,
        ctx.tenant_id,
        {
            k: strip[k]
            for k in ("representationId", "version_id", "prefix", "frameCount", "intervalSeconds")
        },
        strip["durationSeconds"],
        selected,
    )
    manifest["technicalFacts"] = facts
    manifest["sheetFrames"] = [f.to_dict() for f in sheet]
    evidence_uri = ctx.save_artifact(
        "evidence.json", json.dumps(manifest, indent=1).encode(), "application/json"
    )
    frames = [
        {
            "uri": f.uri,
            "timestampSeconds": f.timestamp_seconds,
            "target": f.target,
            "batch": f.batch,
        }
        for f in selected
        if f.uri
    ]
    if not frames:
        # Near-duplicates cannot cause this: a duplicate is only refused against a frame
        # already chosen, so a static picture always keeps its first one. Zero means every
        # candidate was black, flat, blurred or unreadable.
        if any(r["reason"].startswith("unreadable") for f in selected for r in f.rejected):
            raise FramesUnreadableError(
                "no usable frame, and some frames could not be read; the read is retried"
            )
        raise EvidenceError(
            "no frame passes the quality gates (every candidate is black, flat or blurred)"
        )
    if len(frames) < FULL_EVIDENCE_FRAMES:
        # A static or near-static video (a slate, a held graphic, a locked-off talking head)
        # has only a few different looks, and the duplicate gate keeps one of each. That is
        # what the video shows, so it is routed on them; 1.2.1 refused anything under four.
        ctx.logger.warning(
            "content-routing-evidence: reduced evidence",
            extra={
                "asset_id": asset_id,
                "frames": len(frames),
                "duplicates": sum(
                    1 for f in selected for r in f.rejected if r["reason"] == "duplicate"
                ),
            },
        )
    ctx.logger.info(
        "content-routing-evidence: selected frames",
        extra={
            "asset_id": asset_id,
            "frames": len(frames),
            "rejected": sum(len(f.rejected) for f in selected),
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "frames": frames,
            "technical_facts": facts,
            "duration_seconds": strip["durationSeconds"],
            "has_audio": has_audio,
            "audio_regions": audio_windows(strip["durationSeconds"]) if has_audio else [],
            "sheet_frames": [
                {"uri": f.uri, "timestampSeconds": f.timestamp_seconds, "target": f.target}
                for f in sheet
                if f.uri
            ],
            "filmstrip": {
                k: strip[k]
                for k in (
                    "representationId",
                    "version_id",
                    "prefix",
                    "bucket",
                    "stem",
                    "digits",
                    "ext",
                    "frameCount",
                    "intervalSeconds",
                    "durationSeconds",
                )
            },
            "evidence_uri": evidence_uri,
            "sampling_policy": ev.SAMPLING_POLICY_VERSION,
        }
    )
