"""Extract targeted still frames from a source video (ffmpeg via imageio-ffmpeg).

**What problem this solves.** The news-persona pipeline names people from the
spoken transcript, so a person named only by an on-screen *lower third* (name
card) is invisible to it. The lower-third read needs a still to look at, and the
strongest frames to look at are the ones a few seconds after each speaker change
— that is when a broadcaster's name card has settled. This node produces exactly
those stills and nothing else: ~one frame per speaker turn, not a blanket
sequence.

**Why it grabs targeted frames instead of a MediaConvert sequence.** A 1 fps
sequence of a 47-minute programme is ~2800 JPEGs to use ~20, and the filmstrip the
default video pipeline does produce is 320x180 — the bottom third of that is a
320x59 band, far too small to read a name card from, and a name read from it would
be confidently wrong rather than absent. So this node seeks the source directly at
the timecodes it needs, at full resolution, and writes only those frames.

**Which source it seeks (1.2.0).** The viewing proxy when one exists, the original
otherwise; see :data:`DEFAULT_SOURCE_ACCEPTS`. 1.1.0 read the original only, because
this pipeline used to trigger on connector ingest IN PARALLEL with the default video
pipeline and the proxy might not exist yet. That was a race, not a preference, and a
pipeline triggering on the proxy's own ``RepresentationRegistered`` removes it. The
change matters because per-frame cost tracks the source BITRATE: a 45-minute 50 Mbps
MXF master hit the 900 s guard without finishing 270 frames, while a 95-minute
1.28 Mbps deliverable finished 588 in 274 s.

**Pinned source (1.3.0).** ``sourceRepresentationId`` (+ optional ``sourceVersionId``)
names the exact representation to read — normally the compound trigger's
``conditions.proxy.representationId`` / ``.versionId`` — so this node reads the proxy
the trigger fired on, not whatever "current best" resolves to by the time it runs.
A superseded version is refused rather than substituted: the trigger has already
started (or will start) a newer generation on the new bytes.

**Why the grabs run concurrently (1.1.0).** Serially this costs a measured
0.713 s per frame, nearly all of it waiting on a ranged read of the source. A
3-hour programme at this sampling density needs about 1170 frames — roughly 836 s
— against a hard 900 s ceiling, and that ceiling cannot be lifted: a node's
timeout comes from its manifest and the deployer clamps it to Lambda's maximum,
with no per-node override available from a pipeline body. So 1.1.0 grabs
``concurrency`` frames at a time (default 8) through the same loopback proxy,
which is a ThreadingHTTPServer and already serves parallel ranged GETs. That
turns the wall clock from a hard limit on programme length into a budget with
room to spare, without splitting this node across a Map — which would have cost
a second aggregation step, since per-item results in a Map live in S3 behind a
manifest rather than on the pipeline's state.

Frame ORDER is preserved regardless of concurrency: results are collected through
``ThreadPoolExecutor.map``, which yields in input order.

**How it reads the source (the important runtime detail, inherited from
audio-proxy).** The bundled static ffmpeg cannot resolve hostnames inside the
Lambda base image, so a presigned ``https://`` S3 URL never connects. The source
is read through a loopback range proxy (:class:`S3RangeProxy`): ffmpeg fetches
``http://127.0.0.1:<port>/source`` and every ranged GET is forwarded to S3 by
boto3. A ranged read is exactly what ``-ss`` seek needs, so seeking to a single
frame costs one short Range request, not a download of the whole file.

**Crop is this node's job.** It emits the bottom ``cropBottomFraction`` of the
frame by default — the band a lower third occupies — halving the bytes the vision
model reads and removing most competing text. ``analyze-image`` stays
pixel-agnostic (it has no business re-encoding pixels).

**Output shape.** ``frames`` is a list of ``{time, speaker_id, frameUri}`` — one
per selected frame — so a following ``map-items`` fans out one frame per
``analyze-image`` invocation (``imageUri: {{item.frameUri}}``).

ffmpeg is provided by the container image (``imageio-ffmpeg`` bundles a static
binary), resolved lazily via :func:`_load_ffmpeg_exe` so unit tests inject a
fake without the binary present.

**Frames from a captured filmstrip (1.4.0).** ``frameSource: filmstrip`` decodes
nothing. A live hour's frames were already captured window by window
(``append-window-filmstrip``) into its managed ``still/filmstrip``: an ``index`` VTT
whose cues name the scrub frames, and a ``frames.ocr`` component holding the lower-
third crop of every frame under the same file name. This mode reads the VTT, picks
captured frames (``frameSelection``: nearest each turn offset, every frame, every
Nth, or the first at or after every T seconds), and emits the ``frames.ocr`` object
of each as ``frameUri``, used in place. The scrub frame (320 px wide) is never sent
to the model: its bottom third is too small to read a name card from. No ffmpeg,
range proxy or store read runs, which is why ``consumes.subject`` is ``optional``:
a refused subject resolve must not fail a run that never reads the subject.

``capStrategy: even`` spreads ``maxFrames`` over the whole target list instead of
keeping its first ``maxFrames`` (1.3.0's truncation, still the default), so a long
programme's later turns are read too. ``decode`` mode is 1.3.0 exactly.

**A range and a cap per window (1.5.0).** ``fromMs``/``toMs`` keep only the targets in
``[fromMs, toMs)`` (ms on the asset's timeline), so a run that analyses one new stretch of
a live hour reads frames from that stretch only, instead of the whole hour again. The
transcript may reach further back than the range (it carries context); its turns still
place the targets, and only the targets are cut. ``maxFramesPerWindow`` caps the targets
of each ``windowSeconds`` window (default 60, the live window) with ``capStrategy``, so the
cap follows the analysed stretch instead of the hour; ``maxFrames`` still bounds the run.
Both are off by default, which is 1.4.0's behaviour.
"""

from __future__ import annotations

import bisect
import logging
import os
import re
import subprocess
import sys
import tempfile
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = [
    "MissingSourceError",
    "S3RangeProxy",
    "cap_per_window",
    "cap_targets",
    "handler",
    "parse_vtt_cues",
    "range_targets",
    "redact_signed_urls",
    "select_filmstrip_frames",
    "select_frame_targets",
]

logger = logging.getLogger(__name__)

DEFAULT_OFFSET_SECONDS = 3.0
#: Multiple settle offsets sampled WITHIN each turn. A broadcaster alternates the
#: story-headline banner and the person's name card in the same lower-third slot,
#: so a single frame at one offset frequently lands on the headline beat and
#: misses the card (measured: Corey Waldstein's card at ~14:33 sat between a
#: single-offset sample at 14:29 (headline) and the next turn's sample at 15:07).
#: Several offsets across the turn catch whichever beat the card is on.
DEFAULT_OFFSETS_SECONDS = (3.0, 7.0, 12.0)
#: Keep a sampled offset from spilling into the NEXT speaker's turn.
DEFAULT_MIN_TURN_LEAD = 0.5
DEFAULT_CROP_BOTTOM_FRACTION = 0.33
DEFAULT_MAX_FRAMES = 40
DEFAULT_FRAME_WIDTH = 960

#: Frames grabbed concurrently (1.1.0). Each worker runs its own ffmpeg against
#: the loopback range proxy, which is a ThreadingHTTPServer, so the invocation
#: overlaps its S3 waits instead of serialising them. 8 keeps a 3-hour source
#: inside the Lambda ceiling with room to spare while staying well under the
#: HEAVY profile's memory: one seek-and-encode of a single 960px frame is small,
#: and only ``concurrency`` of them are alive at once.
_DEFAULT_CONCURRENCY = 8

#: Upper bound. Past this the ranged reads contend for the same proxy and the
#: same Lambda network budget, and the returns flatten while the failure modes
#: (socket exhaustion, ffmpeg spawn storms) get sharper.
_MAX_CONCURRENCY = 16

_SIGNED_URL_RE = re.compile(r"(https?://[^\s'\"]+?)\?[^\s'\"]*")


class MissingSourceError(ValueError):
    """Raised when no source video URI can be resolved."""


# ---------------------------------------------------------------------------
# ffmpeg loader (indirected for testability)
# ---------------------------------------------------------------------------


def _load_ffmpeg_exe() -> str:
    """Return the path of the bundled static ffmpeg binary (monkeypatched in tests)."""
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    """Run ffmpeg (indirected for testability)."""
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def redact_signed_urls(text: str) -> str:
    """Strip query strings from any http(s) URL, so SigV4 material never logs."""
    return _SIGNED_URL_RE.sub(r"\1?<redacted>", text or "")


# ---------------------------------------------------------------------------
# Loopback S3 range proxy (see module docstring; mirrors audio-proxy 1.1.0)
# ---------------------------------------------------------------------------


class S3RangeProxy:
    """Loopback HTTP proxy forwarding ranged GETs to one S3 object via boto3.

    The bundled static ffmpeg cannot resolve hostnames in the Lambda base image,
    so it reads ``http://127.0.0.1:<port>/source`` (numeric, no DNS) and every
    request is forwarded to S3 by boto3. Range requests pass through, which is
    what lets ``-ss`` seek to a single frame without downloading the file.
    """

    def __init__(self, s3_client: Any, bucket: str, key: str) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._key = key
        self._server: Any = None
        self._thread: Any = None

    def __enter__(self) -> str:
        import http.server  # noqa: PLC0415
        import threading  # noqa: PLC0415

        s3, bucket, key = self._s3, self._bucket, self._key

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # noqa: D102
                pass

            def do_HEAD(self) -> None:  # noqa: N802
                try:
                    head = s3.head_object(Bucket=bucket, Key=key)
                except Exception:  # noqa: BLE001
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(head["ContentLength"]))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                range_header = self.headers.get("Range")
                kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
                if range_header:
                    kwargs["Range"] = range_header
                try:
                    obj = s3.get_object(**kwargs)
                except Exception:  # noqa: BLE001
                    self.send_error(416 if range_header else 404)
                    return
                try:
                    if range_header:
                        self.send_response(206)
                        self.send_header("Content-Range", obj["ContentRange"])
                    else:
                        self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(obj["ContentLength"]))
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    body = obj["Body"]
                    while True:
                        chunk = body.read(1 << 20)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    obj["Body"].close()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/source"

    def __exit__(self, *exc_info: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def _remote_input_options() -> list[str]:
    """ffmpeg input options for reading through the loopback proxy (seekable)."""
    return [
        "-seekable",
        "1",
        "-multiple_requests",
        "1",
        "-reconnect",
        "1",
        "-reconnect_streamed",
        "1",
        "-reconnect_on_network_error",
        "1",
        "-reconnect_delay_max",
        "10",
    ]


# ---------------------------------------------------------------------------
# Source resolution (parity with audio-proxy / image-proxy)
# ---------------------------------------------------------------------------


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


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


def _subject_asset_id(ctx: NodeContext) -> str | None:
    """The run's subject asset id, as resolved by the middleware.

    Last resort behind config and payload, and it is what makes the declared
    ``consumes.subject`` contract usable past the first hop. The trigger worker's
    seeded input carries a flat ``assetId`` for ENTRY nodes, so a node wired
    DOWNSTREAM of another — whose output need not carry an asset id — was otherwise
    rejected for want of an id that was already on the context.

    Only a SINGLE subject is used. Several means the run fans out and this node
    cannot know which one it is for; the middleware already refuses that shape for a
    declaring node, so returning ``None`` here keeps the two consistent rather than
    silently picking the first.
    """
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


#: What this node reads, in preference order. Mirrored in the manifest as
#: ``consumes.accepts``: the middleware pre-resolves the run's subject from that,
#: and this constant drives the fallback resolve for an explicit config
#: ``asset_id`` that is not the run's subject. The two MUST agree — they are two
#: paths to the same decision, and a disagreement would mean the bytes depended on
#: how the run happened to start.
#:
#: THE VIEWING PROXY FIRST (1.2.0), where 1.1.0 took the original only. 1.1.0's
#: reason was a race, not a preference: this pipeline started from the connector
#: trigger IN PARALLEL with the default video pipeline, so a ``proxy/viewing``
#: representation might not exist yet. A pipeline that triggers on
#: ``RepresentationRegistered`` for the proxy removes the race by construction, and
#: the ordered list keeps the original as fallback for one that does not — an absent
#: proxy falls through to exactly 1.1.0's behaviour.
#:
#: WHY IT MATTERS, measured. Per-frame cost tracks the SOURCE BITRATE, not the
#: programme's length, because each grab reads a GOP: at 1.28 Mbps a GOP is ~0.08 MB
#: and a frame costs ~0.47 s, while at 50 Mbps it is ~3 MB and a frame costs 3.22 s.
#: A 95-minute 1.28 Mbps deliverable completes 588 frames in 274 s; a 45-minute
#: 50 Mbps XDCAM HD422 master died on the 900 s guard after 870.5 s without
#: finishing 270 — fewer than half the frames, on a shorter programme. No
#: ``concurrency`` or ``maxFrames`` value reaches that, because neither changes what
#: one frame costs. The proxy does: the same 45-minute asset is 17.7 GB as an MXF
#: master and ~395 MB as an H.264 proxy.
#:
#: WHAT IT COSTS. The model now reads a re-encode rather than the master. For a
#: lower third — large high-contrast type, cropped to the bottom third and scaled to
#: ``frameWidth`` anyway — that is a cheap trade, and it was verified on the failing
#: assets before this shipped. It is still a real change to the evidence, which is
#: why ``sourceAccepts`` can put the original back without a version rollback.
DEFAULT_SOURCE_ACCEPTS = ("proxy/viewing", "source/original")

#: Kept as the module-level name the tests and the manifest mirror.
SOURCE_ACCEPTS = DEFAULT_SOURCE_ACCEPTS


def resolve_source_accepts(config: dict[str, Any]) -> tuple[str, ...]:
    """The ordered purpose preference for this instance.

    ``sourceAccepts`` is the escape hatch: an author who needs the master back —
    graphics that do not survive the proxy encode, or a tenant whose proxy profile
    is unsuitable — sets ``["source/original"]`` and gets 1.1.0 behaviour exactly.
    An empty or non-list value is ignored rather than treated as "accept nothing",
    because resolving against an empty list raises at the Asset Service and a
    misconfigured field should not be a hard failure of the lane.
    """
    raw = config.get("sourceAccepts")
    if isinstance(raw, list):
        cleaned = tuple(str(entry).strip() for entry in raw if str(entry).strip())
        if cleaned:
            return cleaned
    return DEFAULT_SOURCE_ACCEPTS


def _clean_ref(value: Any) -> str:
    """A config string, with an unresolved ``{{...}}`` literal read as absent."""
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return "" if not text or "{{" in text else text


def _resolve_pinned_representation(
    ctx: Any, asset_id: str | None, representation_id: str, version_id: str
) -> str:
    """The primary s3 location of ONE named representation of the asset (1.3.0).

    Refuses — rather than degrading to the current best copy — when the id is not on
    the asset, when ``version_id`` is given and the representation has since moved to
    another version, or when it has no s3 location. A superseded proxy means the
    compound trigger has (or will have) started a NEWER generation on the new
    version; this stale run should stop, not read bytes the trigger never saw.
    """
    accessor = getattr(ctx, "assets", None)
    if accessor is None or not asset_id:
        raise MissingSourceError(
            f"Cannot resolve pinned representation {representation_id!r}: no asset id or "
            "asset accessor available."
        )
    reps = accessor.list_representations(asset_id)
    rep = next(
        (
            r
            for r in reps
            if str(r.get("representationId") or r.get("representation_id") or "")
            == representation_id
        ),
        None,
    )
    if rep is None:
        raise MissingSourceError(
            f"Pinned representation {representation_id!r} is not on asset {asset_id!r} "
            f"(have {[str(r.get('representationId') or r.get('representation_id')) for r in reps]})."
        )
    if version_id:
        current = str(rep.get("currentVersionId") or rep.get("versionId") or "")
        if current != str(version_id):
            raise MissingSourceError(
                f"Pinned representation {representation_id!r} on asset {asset_id!r} was "
                f"observed at version {version_id} but is now version {current or '?'} — the "
                "bytes this run was triggered on have been superseded. The trigger will "
                "start a new generation on the current version; this run must not read "
                "bytes it was not triggered on."
            )
    for component in rep.get("components") or []:
        if not isinstance(component, dict):
            continue
        for location in component.get("locations") or []:
            uri = str((location or {}).get("uri") or "")
            if uri.startswith("s3://"):
                return uri
    raise MissingSourceError(
        f"Pinned representation {representation_id!r} on asset {asset_id!r} has no s3:// "
        "location to read from."
    )


def resolve_source_uri(
    config: dict[str, Any],
    data: dict[str, Any],  # noqa: ARG001 - the shared resolve_source_uri signature
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the source video ``s3://`` URI.

    Priority:

    1. An explicit config ``source_uri`` — the author pointing at specific bytes,
       typically an execution-scoped intermediate an upstream node just wrote.
    2. The middleware-resolved SUBJECT (``ctx.subject``), selected by the Asset
       Service against this node's declared ``accepts`` — used only when this
       instance has not overridden the preference with ``sourceAccepts``.
    3. A direct resolve against the effective ``accepts``, for an explicit config
       ``asset_id`` that is not the run's subject, or for an overridden preference.

    Both resolving paths answer with the FIRST purpose in the ordered list that has
    an eligible representation, so ``("proxy/viewing", "source/original")`` reads the
    proxy where one exists and the master where it does not.

    What is deliberately NOT here any more: reading a location off the upstream
    payload (``detail.uri`` / ``location.uri`` / ``s3_uri`` / ``bucket``+``key``).
    A URI on an event is a cached authorization and storage decision — it goes
    stale, it encodes a storage class that may since have become Glacier, and it is
    only present at all when the trigger happened to be an ingest. Two pipelines
    differing only in their trigger behaved differently for exactly that reason.
    The subject is a reference; the location is derived from it, here, now.
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    # 1.3.0: a PINNED representation — the exact proxy the compound trigger fired on
    # (``{{nodes.<trigger>.output.conditions.proxy.representationId}}`` / ``.versionId``).
    # Read before any preference-based resolve: a preference answers "current best",
    # which can have moved on since the trigger; the pin answers "the one observed".
    pinned_id = _clean_ref(config.get("sourceRepresentationId"))
    if pinned_id:
        return _resolve_pinned_representation(
            ctx, asset_id, pinned_id, _clean_ref(config.get("sourceVersionId"))
        )

    accepts = resolve_source_accepts(config)

    # The pre-resolved subject is only usable when this instance wants what the
    # MANIFEST declared. The middleware resolved that subject against
    # ``consumes.accepts``, so honouring it while ``sourceAccepts`` asks for
    # something else would silently ignore the override — and the override exists
    # precisely for the author who must not get the proxy. When they differ, resolve
    # explicitly instead; it costs one call and the answer is the requested one.
    if accepts == DEFAULT_SOURCE_ACCEPTS:
        subject = getattr(ctx, "subject", None)
        if subject is not None and getattr(subject, "asset_id", None) == asset_id:
            uri = subject.primary().uri
            if uri:
                return uri

    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(accepts))
        uri = resolved.primary().uri
        if uri:
            return uri

    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"The Asset Service has no representation matching {list(accepts)}, and no "
        "explicit 'source_uri' was configured. This node does NOT read a location off the "
        "upstream payload: a URI on an event is a cached authorization and storage decision "
        "that goes stale, and it is only present when the trigger happened to be an ingest "
        "— which is why two pipelines differing only in their trigger behaved differently. "
        "Register the source representation, or set 'source_uri' explicitly."
    )


# ---------------------------------------------------------------------------
# Frame target selection
# ---------------------------------------------------------------------------


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts and lists; None on any missing segment."""
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _collapse_turns(
    segments: list[dict[str, Any]], *, start_field: str, speaker_field: str
) -> list[tuple[float, Any]]:
    """Collapse consecutive same-speaker segments into turns ``[(start, speaker)]``.

    A turn is a maximal run of one speaker; its start is the first segment's
    start. Dot-path field access so both flat diarization and OTIO segments
    resolve (see :func:`_walk`).
    """
    turns: list[tuple[float, Any]] = []
    prev_speaker: Any = object()  # sentinel so the first segment always opens a turn
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        start = _as_float(_walk(seg, start_field))
        if start is None:
            continue
        speaker = _walk(seg, speaker_field)
        if speaker == prev_speaker:
            continue  # same speaker — the turn continues, keep its opening start
        prev_speaker = speaker
        turns.append((start, speaker))
    return turns


def select_frame_targets(
    segments: list[dict[str, Any]],
    *,
    start_field: str,
    speaker_field: str,
    offsets_seconds: list[float],
    max_frames: int,
    min_turn_lead: float = DEFAULT_MIN_TURN_LEAD,
) -> list[dict[str, Any]]:
    """Several settled targets PER TURN, each bounded to the turn, then capped.

    A name card settles a few seconds into a turn (measured: ~1.5s is
    mid-animation, ~3s is clean) but a broadcaster also cycles the story headline
    through the same lower-third slot, so one offset often misses the card. This
    samples every offset in ``offsets_seconds`` within each turn, dropping any
    that would spill past ``min_turn_lead`` before the NEXT turn starts (so a
    frame is never grabbed from the following speaker's time). A turn that is too
    short for any offset still yields ONE mid-turn frame, so a brief caption is
    not skipped entirely. The whole set is capped at ``max_frames``.
    """
    offsets = sorted(o for o in offsets_seconds if o is not None and o >= 0)
    if not offsets:
        offsets = [DEFAULT_OFFSET_SECONDS]

    turns = _collapse_turns(segments, start_field=start_field, speaker_field=speaker_field)
    targets: list[dict[str, Any]] = []
    for i, (start, speaker) in enumerate(turns):
        turn_end = turns[i + 1][0] if i + 1 < len(turns) else None
        span = (turn_end - start) if turn_end is not None else None

        emitted_for_turn = 0
        for off in offsets:
            t = start + off
            if turn_end is not None and t > turn_end - min_turn_lead:
                break  # this and every larger offset spill into the next turn
            targets.append({"time": round(t, 3), "speaker_id": speaker})
            emitted_for_turn += 1
            if len(targets) >= max_frames:
                return targets

        # A turn too short for even the first offset still gets one mid-turn look,
        # provided it is long enough for a card to have settled at all.
        if emitted_for_turn == 0 and span is not None and span > min_turn_lead:
            targets.append({"time": round(start + span / 2.0, 3), "speaker_id": speaker})
            if len(targets) >= max_frames:
                return targets

    return targets


# ---------------------------------------------------------------------------
# Filmstrip mode (1.4.0): choose captured frames instead of decoding
# ---------------------------------------------------------------------------

FRAME_SOURCES = ("decode", "filmstrip")
FRAME_SELECTIONS = ("nearest_turn", "every", "every_nth", "every_seconds")
CAP_STRATEGIES = ("first", "even")
FILMSTRIP_PURPOSE = "still/filmstrip"
DEFAULT_FILMSTRIP_ROLE = "frames.ocr"
DEFAULT_FILMSTRIP_TOLERANCE = 1.5
DEFAULT_EVERY_N = 5
DEFAULT_EVERY_SECONDS = 10.0
#: The live source's window length: the grid maxFramesPerWindow caps on (1.5.0).
DEFAULT_WINDOW_SECONDS = 60.0
#: Large enough that select_frame_targets never truncates; the cap is applied after.
_UNCAPPED = 10**9

_VTT_TIMESTAMP = r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{1,3})"
_VTT_TIMING = re.compile(rf"^{_VTT_TIMESTAMP}\s*-->\s*{_VTT_TIMESTAMP}")


def _choice(config: dict[str, Any], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = _clean_ref(config.get(name)) or default
    if value not in allowed:
        raise NodePermanentError(f"{name} must be one of {list(allowed)}; got {value!r}")
    return value


def _bounded(config: dict[str, Any], name: str, default: float, low: float, high: float) -> float:
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    value = None if isinstance(raw, bool) else _as_float(raw)
    if value is None or not low <= value <= high:
        raise NodePermanentError(f"{name} must be a number from {low:g} to {high:g}; got {raw!r}")
    return value


def cap_targets(
    targets: list[dict[str, Any]], max_frames: int, strategy: str
) -> list[dict[str, Any]]:
    """Keep at most ``max_frames`` of a time-ordered target list.

    ``first`` keeps the head (1.3.0's truncation). ``even`` keeps the indices
    ``round(i·(n−1)/(m−1))`` for ``i = 0..m−1`` (index 0 when ``m = 1``), sampling by
    list position, which follows time order; with ``n ≤ m`` every target is kept.
    """
    n, m = len(targets), max(1, int(max_frames))
    if n <= m:
        return list(targets)
    if strategy == "first":
        return targets[:m]
    if m == 1:
        return [targets[0]]
    return [targets[round(i * (n - 1) / (m - 1))] for i in range(m)]


def range_targets(
    targets: list[dict[str, Any]], from_s: float | None, to_s: float | None
) -> list[dict[str, Any]]:
    """The targets whose time is in ``[from_s, to_s)``; either bound may be open."""
    return [
        t
        for t in targets
        if (from_s is None or float(t["time"]) >= from_s)
        and (to_s is None or float(t["time"]) < to_s)
    ]


def cap_per_window(
    targets: list[dict[str, Any]], per_window: int, window_seconds: float, strategy: str
) -> list[dict[str, Any]]:
    """At most ``per_window`` targets in each ``window_seconds`` window, by ``strategy``.

    Windows are ``floor(time / window_seconds)`` on the asset's timeline, the grid the
    live source's windows are cut on. ``per_window`` 0 keeps every target.
    """
    if per_window <= 0:
        return list(targets)
    windows: dict[int, list[dict[str, Any]]] = {}
    for target in targets:
        windows.setdefault(int(float(target["time"]) // window_seconds), []).append(target)
    kept: list[dict[str, Any]] = []
    for index in sorted(windows):
        kept.extend(cap_targets(windows[index], per_window, strategy))
    return kept


def _range_bound(config: dict[str, Any], name: str) -> float | None:
    """``fromMs``/``toMs`` in seconds; ``None`` when not set."""
    raw = config.get(name)
    if raw is None or raw == "":
        return None
    if isinstance(raw, str) and "{{" in raw:
        raise NodePermanentError(f"{name} {raw!r} did not resolve")
    value = None if isinstance(raw, bool) else _as_float(raw)
    if value is None or value < 0:
        raise NodePermanentError(f"{name} must be 0 or more milliseconds; got {raw!r}")
    return value / 1000.0


def _window_limits(config: dict[str, Any]) -> tuple[float | None, float | None, int, float]:
    """``(from_s, to_s, maxFramesPerWindow, windowSeconds)`` from the 1.5.0 settings."""
    from_s = _range_bound(config, "fromMs")
    to_s = _range_bound(config, "toMs")
    if from_s is not None and to_s is not None and to_s < from_s:
        raise NodePermanentError("toMs must not be before fromMs")
    per_window = _bounded(config, "maxFramesPerWindow", 0, 0, 400)
    if per_window != int(per_window):
        raise NodePermanentError(f"maxFramesPerWindow must be an integer; got {per_window!r}")
    window_seconds = _bounded(config, "windowSeconds", DEFAULT_WINDOW_SECONDS, 1, 3600)
    return from_s, to_s, int(per_window), window_seconds


def _limit(
    targets: list[dict[str, Any]],
    limits: tuple[float | None, float | None, int, float],
    max_frames: int,
    cap_strategy: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """Range, then the per-window cap, then ``maxFrames``: ``(kept, out_of_range, capped)``."""
    from_s, to_s, per_window, window_seconds = limits
    in_range = range_targets(targets, from_s, to_s)
    windowed = cap_per_window(in_range, per_window, window_seconds, cap_strategy)
    capped = cap_targets(windowed, max_frames, cap_strategy)
    return capped, len(targets) - len(in_range), len(in_range) - len(capped)


def _vtt_ms(hours: str | None, minutes: str, seconds: str, fraction: str) -> int:
    return (
        (int(hours) * 3_600_000 if hours else 0)
        + int(minutes) * 60_000
        + int(seconds) * 1000
        + int(fraction.ljust(3, "0"))
    )


def parse_vtt_cues(text: str) -> list[tuple[float, str]]:
    """``[(start_seconds, payload)]`` for every cue of a thumbnail VTT, in time order."""
    cues: list[tuple[float, str]] = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        match = _VTT_TIMING.match(line.strip())
        if not match:
            continue
        payload = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if not payload:
            continue
        cues.append((_vtt_ms(*match.groups()[:4]) / 1000.0, payload))
    cues.sort(key=lambda cue: cue[0])
    return cues


def _segment_bounds(seg: dict[str, Any], start_field: str) -> tuple[float, float | None] | None:
    """A segment's ``(start, end)`` in seconds; ``end`` is ``None`` when it carries none.

    OTIO segments carry ``timeRange.duration`` beside ``timeRange.start_time`` (rate 1
    from load-output), flat ones an ``end``.
    """
    start = _as_float(_walk(seg, start_field))
    if start is None:
        return None
    if "start_time" in start_field:
        duration = _as_float(_walk(seg, start_field.replace("start_time", "duration")))
        if duration is not None:
            return start, start + duration
    end = _as_float(seg.get("end"))
    return start, end


def _speaker_at(
    t: float,
    segments: list[dict[str, Any]],
    turns: list[tuple[float, Any]],
    *,
    start_field: str,
    speaker_field: str,
    tolerance: float,
) -> Any:
    """The speaker of the segment covering ``t``, else of the nearest turn within tolerance."""
    for seg in segments:
        bounds = _segment_bounds(seg, start_field)
        if bounds is None or bounds[1] is None:
            continue
        if bounds[0] <= t < bounds[1]:
            speaker = _walk(seg, speaker_field)
            if speaker not in (None, ""):
                return speaker
    best: tuple[float, Any] | None = None
    for start, speaker in turns:
        distance = abs(start - t)
        if speaker in (None, "") or distance > tolerance:
            continue
        if best is None or distance < best[0]:
            best = (distance, speaker)
    return None if best is None else best[1]


def select_filmstrip_frames(
    cues: list[tuple[float, str]], selection: str, *, every_n: int, every_seconds: float
) -> list[tuple[float, str]]:
    """The captured frames ``every`` / ``every_nth`` / ``every_seconds`` choose."""
    if selection == "every":
        return list(cues)
    if selection == "every_nth":
        return cues[:: max(1, every_n)]
    chosen: list[tuple[float, str]] = []
    if not cues:
        return chosen
    k = 0
    index = 0
    last = cues[-1][0]
    while k * every_seconds <= last:
        mark = k * every_seconds
        while index < len(cues) and cues[index][0] < mark:
            index += 1
        if index >= len(cues):
            break
        if not chosen or chosen[-1] is not cues[index]:
            chosen.append(cues[index])
        k += 1
    return chosen


def _filmstrip(ctx: Any, asset_id: str, representation_id: str) -> dict[str, Any] | None:
    reps = ctx.assets.list_representations(asset_id)
    if representation_id:
        return next(
            (
                r
                for r in reps
                if str(r.get("representationId") or r.get("representation_id") or "")
                == representation_id
            ),
            None,
        )
    return next((r for r in reps if FILMSTRIP_PURPOSE in (r.get("purposes") or [])), None)


def _component_uri(rep: dict[str, Any], role: str) -> str | None:
    for component in rep.get("components") or []:
        if isinstance(component, dict) and component.get("role") == role:
            for location in component.get("locations") or []:
                uri = str((location or {}).get("uri") or "")
                if uri.startswith("s3://"):
                    return uri
    return None


def _read_text(ctx: Any, uri: str) -> str:
    bucket, key = _parse_s3_uri(uri)
    body = ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        return body.read().decode("utf-8")
    finally:
        body.close()


def filmstrip_frames(
    ctx: Any,
    asset_id: str,
    segments: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    start_field: str,
    speaker_field: str,
    offsets_seconds: list[float],
    max_frames: int,
    cap_strategy: str,
    log: Any,
    limits: tuple[float | None, float | None, int, float] = (None, None, 0, 60.0),
) -> dict[str, Any]:
    """Choose captured filmstrip frames; the ``filmstrip`` mode's whole output."""
    selection = _choice(config, "frameSelection", FRAME_SELECTIONS, "nearest_turn")
    role = _clean_ref(config.get("filmstripComponentRole")) or DEFAULT_FILMSTRIP_ROLE
    tolerance = _bounded(
        config, "filmstripToleranceSeconds", DEFAULT_FILMSTRIP_TOLERANCE, 0.1, 10.0
    )
    every_n = _bounded(config, "selectionEveryN", DEFAULT_EVERY_N, 1, 100)
    if every_n != int(every_n):
        raise NodePermanentError(f"selectionEveryN must be an integer; got {every_n!r}")
    every_seconds = _bounded(config, "selectionEverySeconds", DEFAULT_EVERY_SECONDS, 1, 600)
    result: dict[str, Any] = {
        "frame_selection": selection,
        "source_uri": None,
        "frames": [],
        "target_count": 0,
        "dropped_no_frame": 0,
        "dropped_no_speaker": 0,
        "capped_count": 0,
        "out_of_range_count": 0,
    }

    rep = _filmstrip(ctx, asset_id, _clean_ref(config.get("filmstripRepresentationId")))
    index_uri = _component_uri(rep, "index") if rep else None
    frames_uri = _component_uri(rep, role) if rep else None
    if rep is None or index_uri is None or frames_uri is None:
        log.info(
            "extract-lower-third-frames: no filmstrip to read frames from",
            extra={"asset_id": asset_id, "has_representation": rep is not None, "role": role},
        )
        return result
    result["source_uri"] = index_uri
    cues = parse_vtt_cues(_read_text(ctx, index_uri))
    frames_prefix = frames_uri if frames_uri.endswith("/") else f"{frames_uri}/"
    turns = _collapse_turns(segments, start_field=start_field, speaker_field=speaker_field)

    targets: list[dict[str, Any]] = []
    if selection == "nearest_turn":
        targets = select_frame_targets(
            segments,
            start_field=start_field,
            speaker_field=speaker_field,
            offsets_seconds=offsets_seconds,
            max_frames=_UNCAPPED,
        )
    else:
        for time_s, _payload in select_filmstrip_frames(
            cues, selection, every_n=int(every_n), every_seconds=every_seconds
        ):
            speaker = _speaker_at(
                time_s,
                segments,
                turns,
                start_field=start_field,
                speaker_field=speaker_field,
                tolerance=tolerance,
            )
            if speaker is None:
                result["dropped_no_speaker"] += 1
                continue
            targets.append({"time": round(time_s, 3), "speaker_id": speaker})
    result["target_count"] = len(targets)
    capped, out_of_range, capped_count = _limit(targets, limits, max_frames, cap_strategy)
    result["out_of_range_count"] = out_of_range
    result["capped_count"] = capped_count

    cue_times = [time_s for time_s, _ in cues]
    seen: set[tuple[str, Any]] = set()
    for target in capped:
        t = float(target["time"])
        position = bisect.bisect_left(cue_times, t)
        nearest = min(
            (i for i in (position - 1, position) if 0 <= i < len(cues)),
            key=lambda i: abs(cue_times[i] - t),
            default=None,
        )
        if nearest is None or abs(cue_times[nearest] - t) > tolerance:
            result["dropped_no_frame"] += 1
            continue
        time_s, payload = cues[nearest]
        name = payload.rsplit("/", 1)[-1]
        key = (name, str(target["speaker_id"]))
        if key in seen:
            continue  # two targets picked the same frame for the same speaker
        seen.add(key)
        result["frames"].append(
            {
                "time": round(time_s, 3),
                "speaker_id": target["speaker_id"],
                "frameUri": f"{frames_prefix}{name}",
                "targetTime": target["time"],
            }
        )
    return result


def _crop_scale_filter(crop_bottom_fraction: float, frame_width: int) -> str | None:
    """Build the ffmpeg ``-vf`` value: bottom-crop then width-scale."""
    parts: list[str] = []
    frac = max(0.0, min(1.0, crop_bottom_fraction))
    if 0.0 < frac < 1.0:
        # bottom band: full width, height = ih*frac, y = ih - ih*frac
        parts.append(f"crop=iw:ih*{frac:.4f}:0:ih-ih*{frac:.4f}")
    if frame_width and frame_width > 0:
        parts.append(f"scale={int(frame_width)}:-2")
    return ",".join(parts) if parts else None


def _extract_one_frame(source_url: str, time_seconds: float, vf: str | None, dst_path: str) -> bool:
    """Seek to ``time_seconds`` and write a single JPEG. Returns success."""
    ffmpeg = _load_ffmpeg_exe()
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y", *_remote_input_options()]
    args += ["-ss", f"{time_seconds:.3f}", "-i", source_url, "-frames:v", "1"]
    if vf:
        args += ["-vf", vf]
    args += ["-q:v", "3", dst_path]
    result = _run_ffmpeg(args)
    if result.returncode != 0:
        logger.warning(
            "extract-lower-third-frames: ffmpeg failed for one frame",
            extra={
                "time": time_seconds,
                "stderr_tail": redact_signed_urls((result.stderr or "")[-500:]),
            },
        )
        return False
    return os.path.exists(dst_path) and os.path.getsize(dst_path) > 0


def _resolve_concurrency(config: dict[str, Any], target_count: int) -> int:
    """How many frames to grab at once. Clamped to [1, _MAX_CONCURRENCY].

    Frame extraction is I/O bound: each ffmpeg does a ranged read of the source
    through the loopback proxy and writes one small JPEG, so the invocation
    spends most of its wall clock waiting on S3. Grabbing several at once is what
    keeps a long programme inside the Lambda timeout — measured at 0.713 s/frame
    serially, a 3-hour source needs ~1170 frames, i.e. ~836 s against a 900 s
    hard ceiling. There is no per-node timeout override (the value comes from the
    node type's manifest and is clamped to Lambda's 900 s), so concurrency is the
    only lever that does not require splitting the node across a Map.

    Never more workers than frames, so a short asset does not spin up idle threads.
    """
    raw = config.get("concurrency")
    if raw is None or raw == "":
        value = _DEFAULT_CONCURRENCY
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = _DEFAULT_CONCURRENCY
    value = max(1, min(_MAX_CONCURRENCY, value))
    return max(1, min(value, target_count or 1))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Grab several settled frames per speaker turn, cropped to the lower third."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (str(config.get("asset_id") or "").strip()) or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an "
            "upstream payload carrying detail.asset_id."
        )

    frame_source = _choice(config, "frameSource", FRAME_SOURCES, "decode")
    cap_strategy = _choice(config, "capStrategy", CAP_STRATEGIES, "first")
    if frame_source == "decode":
        if _choice(config, "frameSelection", FRAME_SELECTIONS, "nearest_turn") != "nearest_turn":
            raise NodePermanentError(
                "frameSelection other than 'nearest_turn' needs frameSource 'filmstrip': "
                "decode mode has no captured frames to choose from"
            )
        source_uri = resolve_source_uri(config, data, asset_id, tenant_id, ctx=ctx)
        src_bucket, src_key = _parse_s3_uri(source_uri)

    segments_path = config.get("segmentsPath") or ""
    start_field = str(config.get("startField") or "start")
    speaker_field = str(config.get("speakerField") or "speaker_id")
    # Multiple within-turn offsets (preferred). Falls back to the single legacy
    # offsetSeconds, then to the multi-offset default, so an old config still
    # works and a new one gets denser coverage out of the box.
    raw_offsets = config.get("offsetsSeconds")
    if isinstance(raw_offsets, list) and raw_offsets:
        offsets_seconds = [float(o) for o in raw_offsets if o is not None]
    elif config.get("offsetSeconds") is not None:
        offsets_seconds = [float(config["offsetSeconds"])]
    else:
        offsets_seconds = list(DEFAULT_OFFSETS_SECONDS)
    crop_fraction = (
        DEFAULT_CROP_BOTTOM_FRACTION
        if config.get("cropBottomFraction") is None
        else float(config["cropBottomFraction"])
    )
    max_frames = int(config.get("maxFrames") or DEFAULT_MAX_FRAMES)
    limits = _window_limits(config)
    frame_width = int(config.get("frameWidth") or DEFAULT_FRAME_WIDTH)
    fail_on_empty = bool(config.get("failOnEmpty", False))

    raw_segments = _walk(data, segments_path or None)
    if isinstance(raw_segments, dict):
        # A transcript object may nest its turns under a common key.
        raw_segments = raw_segments.get("segments") or raw_segments.get("sentences") or []
    segments = (
        [s for s in raw_segments if isinstance(s, dict)] if isinstance(raw_segments, list) else []
    )

    if not segments and fail_on_empty:
        raise ValueError(
            f"extract-lower-third-frames: no segments at segmentsPath={segments_path!r}; "
            "nothing to select frames from."
        )

    if frame_source == "filmstrip":
        chosen = filmstrip_frames(
            ctx,
            asset_id,
            segments,
            config,
            start_field=start_field,
            speaker_field=speaker_field,
            offsets_seconds=offsets_seconds,
            max_frames=max_frames,
            cap_strategy=cap_strategy,
            log=log,
            limits=limits,
        )
        log.info(
            "EXTRACT_FRAMES_COMPLETED",
            extra={
                "journal_event": "EXTRACT_FRAMES_COMPLETED",
                "asset_id": asset_id,
                "frame_source": frame_source,
                "frame_selection": chosen["frame_selection"],
                "frames_selected": len(chosen["frames"]),
                "target_count": chosen["target_count"],
                "dropped_no_frame": chosen["dropped_no_frame"],
                "dropped_no_speaker": chosen["dropped_no_speaker"],
                "capped_count": chosen["capped_count"],
                "out_of_range_count": chosen["out_of_range_count"],
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "source_uri": chosen["source_uri"],
                "frames": chosen["frames"],
                "frame_count": len(chosen["frames"]),
                "frame_source": frame_source,
                "frame_selection": chosen["frame_selection"],
                "target_count": chosen["target_count"],
                "dropped_no_frame": chosen["dropped_no_frame"],
                "dropped_no_speaker": chosen["dropped_no_speaker"],
                "capped_count": chosen["capped_count"],
                "out_of_range_count": chosen["out_of_range_count"],
            }
        )

    # 1.4.0: the full target list, then the cap. With capStrategy 'first' this is
    # exactly 1.3.0's truncation (select_frame_targets stops at the same prefix).
    all_targets = select_frame_targets(
        segments,
        start_field=start_field,
        speaker_field=speaker_field,
        offsets_seconds=offsets_seconds,
        max_frames=_UNCAPPED,
    )
    targets, out_of_range_count, capped_count = _limit(
        all_targets, limits, max_frames, cap_strategy
    )

    log.info(
        "extract-lower-third-frames: selected frame targets",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "segment_count": len(segments),
            "target_count": len(targets),
            "offsets_seconds": offsets_seconds,
            "crop_bottom_fraction": crop_fraction,
            "tenant_id": tenant_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    vf = _crop_scale_filter(crop_fraction, frame_width)
    concurrency = _resolve_concurrency(config, len(targets))
    frames: list[dict[str, Any]] = []
    grabbed = failed = 0

    with (
        tempfile.TemporaryDirectory(prefix="extract-lower-third-frames-") as workdir,
        S3RangeProxy(ctx.s3.client, src_bucket, src_key) as source_url,
    ):

        def _one(i_target: tuple[int, dict[str, Any]]) -> dict[str, Any] | None:
            """Grab and stage one frame. Returns its record, or None on failure.

            Runs on a worker thread: every path here is per-frame (its own ffmpeg
            subprocess, its own dst_path, its own proxy connection) and the two
            shared objects are safe — ``S3RangeProxy`` is a ThreadingHTTPServer
            and a boto3 client is thread-safe.
            """
            i, target = i_target
            dst_path = os.path.join(workdir, f"frame_{i:03d}.jpg")
            if not _extract_one_frame(source_url, float(target["time"]), vf, dst_path):
                return None
            with open(dst_path, "rb") as fh:
                body = fh.read()
            staged_uri = ctx.s3.node_artifact_uri(ctx.instance_id, f"frame_{i:03d}.jpg")
            ctx.s3.put_bytes(staged_uri, body, "image/jpeg")
            return {
                "time": target["time"],
                "speaker_id": target["speaker_id"],
                "frameUri": staged_uri,
            }

        if concurrency <= 1:
            results = [_one(item) for item in enumerate(targets)]
        else:
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                # map() preserves input order, so frames stay in timeline order
                # without sorting — the downstream reader and merge step do not
                # depend on it, but a human reading the output does.
                results = list(pool.map(_one, enumerate(targets)))

        for record in results:
            if record is None:
                failed += 1
                continue
            frames.append(record)
            grabbed += 1

    log.info(
        "EXTRACT_FRAMES_COMPLETED",
        extra={
            "journal_event": "EXTRACT_FRAMES_COMPLETED",
            "asset_id": asset_id,
            "frames_grabbed": grabbed,
            "frames_failed": failed,
            "concurrency": concurrency,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "frames": frames,
            "frame_count": len(frames),
            "frame_source": frame_source,
            "frame_selection": "nearest_turn",
            "target_count": len(all_targets),
            "dropped_no_frame": 0,
            "dropped_no_speaker": 0,
            "capped_count": capped_count,
            "out_of_range_count": out_of_range_count,
        }
    )
