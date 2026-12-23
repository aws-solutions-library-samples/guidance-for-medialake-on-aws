"""``face-window-detect`` — the faces of a live hour, window by window (person-faces).

Runs once per incremental run of ``live-hour-interviews-incremental`` 1.7.0, on
``n_prepare —go→``, before the speaker steps. It is **not** outcome-routed: it has one
output, ``output``, which passes ``n_prepare``'s data through unchanged and adds
``faces_window``, so the next step sees the same input as before. Every "skip" is a value
of ``faces_window.status`` (``done`` or ``skipped``), never a route, and a skipped run
still passes through.

**Where its state lives.** Detector results the assign, appearances and seal steps read
are kept in the pipeline-scope slot ``faces`` (document ``hour-faces``, the hour's group,
7 days, sensitive); the step's own carry (``covered_until_ms``, ``open_tracks``,
``next_track``) is in its step state, which only this instance reads.

**One run.**

1. The tenant's effective face mode. ``off`` → ``skipped: faces_off``, and an existing
   ``hour-faces`` document is replaced by ``{}``, so no face data outlives the switch.
2. The ``hour-faces`` document is created when absent with a new ``assignment_id``
   (``secrets.token_hex(8)``). If the step state shows the hour already had faces, the
   document was reset or expired: ``retire_pending`` is set (the assign step retires the
   earlier assignment's share in the registry) and the step state restarts.
3. ``POST /entities/faces/transient-collections {scope: hour, key: hourAssetId}`` opens
   (or touches) the hour's collection; the entities domain creates and **registers** it
   for teardown (``{prefix}-{env}-ft-hour-{tenant_hash8}-{k}``). The node never creates
   or deletes a collection; it indexes into and searches it under the pipeline's
   tenant-scoped ``ft-hour`` statement.
4. The coverage cursor (``cursor.py``) picks the contiguous ``faces/`` frames from
   ``covered_until_ms`` towards ``head_ms``; holes over 120 s behind the head are gaps.
5. ``DetectFaces`` on 30-frame grids (``grid.py``), tracking by IoU that a shot cut ends
   (1.0.3: the padded face region's dhash, ``tracks.py``),
   up to ``cropsPerTrack`` (default 2) best crops of at least ``minBoxHeightPx`` (default
   120 px) per new or extended track to
   ``tenants/{t}/faces/live/{hour}/{trackId}/{t_ms}.jpg`` (Derived bucket, tagged
   ephemeral), each indexed into the hour collection (``ExternalImageId = trackId``) and,
   for a new track, searched to join an hour face ``F{n}`` (``hour_cluster.py``).
6. The detector part of ``hour-faces`` (optimistic update) and the step state.

**1.0.4: the same calls, made concurrently.** Grids are detected two at a time, each
frame that yields crops is decoded once and its crops are cut and published on a pool,
and a run's searches are issued together before the serial join. 3008 MB gives libvips
about 1.7 vCPU instead of 0.6, and the pyvips logger is held at WARNING. The calls, their
inputs and every result are 1.0.3's.

**Failures.** An entities 5xx, timeout or busy answer on the transient ``POST``, or a
Rekognition throttle after the SDK's retries, ends ``skipped: degraded`` (WARNING) with the
document and step state unchanged, so the next run covers the same frames again. A state
failure raises (the store never answers "absent" on failure). Nothing else fails the run.

Crop keys are under ``tenants/{t}/`` rather than the hour's ``tenant/{t}/assets/`` prefix
because the registry accepts only crops under ``tenants/{t}/``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "..", "layers", "node-middleware-python", "python"
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import cursor  # noqa: E402
import grid  # noqa: E402
import hour_cluster  # noqa: E402
import tracks  # noqa: E402
from medialake_node_core.service_urls import get_base_url  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

SLOT = "faces"
CURSOR_DOC = "cursor"
DOC_SCHEMA = "hour-faces/1"
CURSOR_SCHEMA = "face-window-cursor/1"
POLICY_REF = "faces/live-hour@v1"
DEFAULT_INTERVAL_MS = 2000
#: The filmstrip's ephemeral size name (live-source-filmstrip-pipeline 1.1.0).
FACES_SIZE = "faces"
#: Gaps kept in the document (the oldest are dropped).
MAX_GAPS = 100
CROP_PADDING = 0.25
FETCH_CONCURRENCY = 8
REKOGNITION_CONCURRENCY = 8
#: 1.0.4: grids detected at once (each holds up to 30 decoded rasters, about 83 MB).
GRID_CONCURRENCY = 2
#: 1.0.4: frames cut into crops, and crops published, at once.
CROP_CONCURRENCY = 8
SEARCH_MAX_FACES = 20

STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"

_SEPARATOR = "\x1f"
_FACE_MODE_CODES = ("FACES_OFF", "FACES_NOT_PERSISTENT")
_THROTTLE_CODES = (
    "ThrottlingException",
    "ProvisionedThroughputExceededException",
    "LimitExceededException",
    "ServiceUnavailableException",
    "InternalServerError",
)


class Degraded(Exception):  # noqa: N818 - an outcome, not a bug
    """A dependency failed transiently; the run changes nothing and the next one retries."""


class FacesRefused(Exception):  # noqa: N818
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- small helpers


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return "" if "{{" in text else text


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def crop_settings(config: dict[str, Any]) -> tuple[float, int]:
    """``(minBoxHeightPx, cropsPerTrack)`` (1.0.2), each defaulted and bounded.

    Both are pipeline variables so a channel whose layout shows larger or smaller faces
    can tune the cost without a release. A value outside its bounds is a configuration
    error and fails every run, rather than silently cropping at a different size.
    """
    raw_height = config.get("minBoxHeightPx")
    raw_crops = config.get("cropsPerTrack")
    try:
        height = (
            hour_cluster.MIN_BOX_HEIGHT_PX
            if raw_height in (None, "") or "{{" in str(raw_height)
            else float(raw_height)
        )
        crops = (
            hour_cluster.CROPS_PER_TRACK
            if raw_crops in (None, "") or "{{" in str(raw_crops)
            else float(raw_crops)
        )
    except (TypeError, ValueError):
        raise NodePermanentError(
            f"minBoxHeightPx and cropsPerTrack must be numbers; got {raw_height!r}, {raw_crops!r}"
        ) from None
    if not hour_cluster.REGISTRY_MIN_BOX_HEIGHT_PX <= height <= hour_cluster.MAX_MIN_BOX_HEIGHT_PX:
        raise NodePermanentError(
            f"minBoxHeightPx must be from {hour_cluster.REGISTRY_MIN_BOX_HEIGHT_PX:g} (the "
            f"registry's floor) to {hour_cluster.MAX_MIN_BOX_HEIGHT_PX:g}; got {raw_height!r}"
        )
    if crops != int(crops) or not 1 <= crops <= hour_cluster.MAX_CROPS_PER_TRACK:
        raise NodePermanentError(
            f"cropsPerTrack must be an integer from 1 to {hour_cluster.MAX_CROPS_PER_TRACK}; "
            f"got {raw_crops!r}"
        )
    return height, int(crops)


def filmstrip_representation_id(tenant_id: str, asset_id: str) -> str:
    """The hour's filmstrip representation id (``append-window-filmstrip``'s rule)."""
    digest = hashlib.sha256(_SEPARATOR.join((tenant_id, asset_id, "live-filmstrip")).encode()).hexdigest()
    return f"rep-filmstrip-{digest[:20]}"


def faces_prefix(tenant_id: str, asset_id: str) -> str:
    rep = filmstrip_representation_id(tenant_id, asset_id)
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{rep}/{FACES_SIZE}/"


def crop_key(tenant_id: str, asset_id: str, track_id: str, t_ms: int) -> str:
    return f"tenants/{tenant_id}/faces/live/{asset_id}/{track_id}/{int(t_ms):08d}.jpg"


def _error_code(response: Any) -> str:
    try:
        body = response.json() or {}
    except Exception:  # noqa: BLE001 - an unreadable body has no code
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    source = error if isinstance(error, dict) else body
    return str(source.get("code") or source.get("errorCode") or "")


def _data(response: Any) -> dict[str, Any]:
    try:
        payload = response.json() or {}
    except Exception:  # noqa: BLE001
        return {}
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    return data if isinstance(data, dict) else {}


def _merge_interval(intervals: list[list[int]], t_ms: int, interval_ms: int) -> list[list[int]]:
    """Add one grid time to a face's sorted, inclusive ``[first, last]`` presence intervals."""
    out = [list(i) for i in intervals or []]
    for item in out:
        if item[0] <= t_ms <= item[1]:
            return out
        if item[1] + interval_ms == t_ms:
            item[1] = t_ms
            return _coalesce(out, interval_ms)
        if t_ms + interval_ms == item[0]:
            item[0] = t_ms
            return _coalesce(out, interval_ms)
    out.append([t_ms, t_ms])
    return _coalesce(out, interval_ms)


def _coalesce(intervals: list[list[int]], interval_ms: int) -> list[list[int]]:
    merged: list[list[int]] = []
    for first, last in sorted(intervals):
        if merged and first <= merged[-1][1] + interval_ms:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return merged


# ---------------------------------------------------------------- Entity Service


class _Entities:
    def __init__(self, ctx: NodeContext) -> None:
        self._http = ctx.http
        self._run = str(ctx.node_run_id or ctx.execution_id or "")
        self.calls = 0

    def face_mode(self) -> str:
        self.calls += 1
        try:
            response = self._http.get(f"{get_base_url()}/entities/settings/faces")
        except Exception as exc:  # noqa: BLE001 - a timeout or dropped connection
            raise Degraded(f"settings read failed: {type(exc).__name__}") from exc
        status = int(getattr(response, "status_code", 500) or 500)
        if status != 200:
            raise Degraded(f"settings read answered {status}")
        return str(_data(response).get("effective") or "off")

    def open_hour(self, hour_id: str) -> str:
        self.calls += 1
        body = {
            "scope": "hour",
            "key": hour_id,
            "authorization": {"policyRef": POLICY_REF, "runId": self._run},
        }
        try:
            response = self._http.post(f"{get_base_url()}/entities/faces/transient-collections", json=body)
        except Exception as exc:  # noqa: BLE001
            raise Degraded(f"transient open failed: {type(exc).__name__}") from exc
        status = int(getattr(response, "status_code", 500) or 500)
        if status < 300:
            collection_id = str(_data(response).get("collectionId") or "")
            if not collection_id:
                raise Degraded("the transient-collections route returned no collectionId")
            return collection_id
        code = _error_code(response)
        if status == 409 and code in _FACE_MODE_CODES:
            raise FacesRefused(code)
        if status >= 500 or status == 429 or (status == 409 and code == "TRANSIENT_COLLECTION_BUSY"):
            raise Degraded(f"transient open answered {status} {code}")
        raise NodePermanentError(f"the transient-collections route refused the hour ({status} {code})")

    def close(self, collection_id: str) -> bool:
        """``DELETE`` the hour collection (the route has no face-mode check); best effort."""
        self.calls += 1
        try:
            response = self._http.delete(
                f"{get_base_url()}/entities/faces/transient-collections/{collection_id}"
            )
        except Exception:  # noqa: BLE001 - the sweeper's hour rule is the backstop
            return False
        status = int(getattr(response, "status_code", 500) or 500)
        return status < 300 or status == 404


# ---------------------------------------------------------------- Rekognition


def _rekognition(ctx: NodeContext) -> Any:
    injected = getattr(ctx, "rekognition", None)
    if injected is not None:
        return injected
    import boto3  # noqa: PLC0415
    from botocore.config import Config  # noqa: PLC0415

    # Three SDK retries, then the run is degraded: an hour run must not spend its
    # window waiting on a throttled account-wide quota.
    return boto3.client(
        "rekognition",
        config=Config(max_pool_connections=REKOGNITION_CONCURRENCY, retries={"max_attempts": 4, "mode": "standard"}),
    )


def _client_code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


def _is_throttle(exc: Exception) -> bool:
    return _client_code(exc) in _THROTTLE_CODES


def _load_imaging() -> Any:
    try:
        import imaging  # noqa: PLC0415 - sibling module; needs the imaging layer

        return imaging
    except ImportError as exc:  # pragma: no cover - layer presence is a deploy concern
        raise RuntimeError(
            "face-window-detect requires the 'imaging-python' layer (pyvips + numpy); a "
            f"missing layer is a deploy fault ({exc})"
        ) from exc


# ---------------------------------------------------------------- storage


def _present_times(ctx: NodeContext, bucket: str, prefix: str, from_ms: int) -> set[int]:
    """Grid times of the stored ``faces`` frames at or after ``from_ms`` (every page)."""
    paginator = ctx.s3.client.get_paginator("list_objects_v2")
    kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
    if from_ms > 0:
        kwargs["StartAfter"] = f"{prefix}{from_ms - 1:08d}.jpg"
    times: set[int] = set()
    for page in paginator.paginate(**kwargs):
        for item in page.get("Contents") or []:
            name = str(item.get("Key") or "").rsplit("/", 1)[-1]
            stem = name[:-4] if name.endswith(".jpg") else ""
            if stem.isdigit():
                times.add(int(stem))
    return times


def _load_bodies(ctx: NodeContext, bucket: str, prefix: str, times: list[int]) -> dict[int, bytes]:
    """The run's ``faces`` frames as their stored JPEG bytes, keyed by grid time.

    Only the compressed bytes are kept for the whole run (a 1280 px frame is a few hundred
    KB); a frame is decoded only while its 30-frame grid is detected and again, once,
    when its crops are cut, so at most two grids of rasters (about 2.7 MB each) are alive
    at once in this 3008 MB Lambda (1.0.4).
    """

    def one(t_ms: int) -> tuple[int, bytes | None]:
        try:
            return t_ms, ctx.s3.client.get_object(Bucket=bucket, Key=f"{prefix}{t_ms:08d}.jpg")["Body"].read()
        except Exception:  # noqa: BLE001 - a frame that vanished (expired) is a hole
            return t_ms, None

    with ThreadPoolExecutor(max_workers=FETCH_CONCURRENCY) as pool:
        loaded = list(pool.map(one, times))
    return {t: body for t, body in loaded if body}


def _decode(imaging: Any, body: bytes | None) -> Any:
    if not body:
        return None
    try:
        return imaging.decode(body)
    except Exception:  # noqa: BLE001 - an undecodable frame is a hole
        return None


def _region_hash(imaging: Any, image: Any, box: dict[str, Any]) -> str:
    """dhash of the face box padded by :data:`tracks.REGION_PADDING` on each side (1.0.3).

    Empty when it cannot be cut: unknown continuity, so the tracker starts a new track.
    """
    if image is None:
        return ""
    try:
        return str(imaging.dhash(imaging.crop(image, box, padding=tracks.REGION_PADDING)))
    except Exception:  # noqa: BLE001 - an uncuttable region is a cut, never a crash
        return ""


# ---------------------------------------------------------------- the run


def _blank_doc(assignment_id: str, retire_pending: bool) -> dict[str, Any]:
    return {
        "schema": DOC_SCHEMA,
        "assignment_id": assignment_id,
        "retire_pending": retire_pending,
        "collection_id": "",
        "next": 1,
        "faces": {},
        "tracks": {},
        "track_meta": {},
        "frame_faces": {},
        "covered_until_ms": 0,
        "gaps": [],
    }


_DETECTOR_KEYS = (
    "schema",
    "assignment_id",
    "collection_id",
    "next",
    "faces",
    "tracks",
    "track_meta",
    "frame_faces",
    "covered_until_ms",
    "gaps",
)


def _summary(**kwargs: Any) -> dict[str, Any]:
    base = {
        "frames": 0,
        "detections": 0,
        "tracks_new": 0,
        "tracks_extended": 0,
        "faces_new": 0,
        "faces_total": 0,
        "crops": 0,
        "gaps": [],
        "covered_until_ms": None,
        "stopped": None,
    }
    base.update(kwargs)
    return base


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Detect, track and cluster the faces of the hour's newly covered frames."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    started = time.monotonic()
    calls = {"entities": 0, "detect_faces": 0, "index_faces": 0, "search_faces": 0}
    window: dict[str, Any] = {
        "status": STATUS_SKIPPED,
        "reason": None,
        "mode": None,
        "assignment_id": None,
        "collection_id": None,
        "summary": _summary(),
        "calls": calls,
        "duration_ms": 0,
    }

    def finish(status: str, reason: str | None = None) -> NodeOutput:
        window["status"] = status
        window["reason"] = reason
        window["duration_ms"] = int((time.monotonic() - started) * 1000)
        return NodeOutput(data={**data, "faces_window": window})

    hour_id = _text(config.get("hourAssetId")) or _text(data.get("hour_asset_id"))
    head_ms = _int(config.get("headMs"))
    if head_ms is None:
        head_ms = _int(data.get("head_ms"))
    interval_ms = int(round(float(config.get("intervalSeconds") or 2) * 1000)) or DEFAULT_INTERVAL_MS
    min_height_px, crops_per_track = crop_settings(config)
    window["crop_settings"] = {"min_box_height_px": min_height_px, "crops_per_track": crops_per_track}

    entities = _Entities(ctx)
    try:
        mode = entities.face_mode()
    except Degraded as exc:
        calls["entities"] = entities.calls
        log.warning("face-window-detect: the face switch could not be read", extra={"error": str(exc)})
        return finish(STATUS_SKIPPED, "degraded")
    calls["entities"] = entities.calls
    window["mode"] = mode
    scope = ctx.state.pipeline()
    if mode == "off":
        current = scope.get(SLOT)
        if current is not None and current.value:
            collection_id = str(current.value.get("collection_id") or "")
            if collection_id and not current.value.get("sealed"):
                # The DELETE route has no face-mode check, so the switch going off removes
                # the hour's vectors now; a failure is left to the sweeper's hour rule.
                if not entities.close(collection_id):
                    log.warning(
                        "face-window-detect: the hour collection was not deleted; the sweeper reaps it",
                        extra={"collection_id": collection_id},
                    )
            scope.put(SLOT, {}, expected_revision=current.revision)
            log.info("face-window-detect: faces are off; the hour's face document was emptied")
        calls["entities"] = entities.calls
        return finish(STATUS_SKIPPED, "faces_off")
    if not hour_id:
        return finish(STATUS_SKIPPED, "no_hour")
    if head_ms is None or head_ms <= 0:
        return finish(STATUS_SKIPPED, "no_head")

    step = ctx.state.step()
    stored_cursor = step.get(CURSOR_DOC)
    carry = dict(stored_cursor.value) if stored_cursor is not None else {}
    current = scope.get(SLOT)
    doc = dict(current.value) if current is not None and current.value else {}
    if doc.get("sealed"):
        # The hour's faces were sealed (its close path ran): a late run adds nothing.
        return finish(STATUS_SKIPPED, "sealed")
    if not doc.get("assignment_id"):
        reset = int(carry.get("covered_until_ms") or 0) > 0
        doc = _blank_doc(secrets.token_hex(8), retire_pending=reset)
        if reset:
            log.warning(
                "face-window-detect: the hour's face document was reset or expired; the hour's "
                "faces start again under a new assignment and the old share is retired"
            )
            carry = {}
    window["assignment_id"] = doc["assignment_id"]

    try:
        collection_id = entities.open_hour(hour_id)
    except FacesRefused as refused:
        calls["entities"] = entities.calls
        return finish(STATUS_SKIPPED, "faces_off" if refused.code == "FACES_OFF" else "faces_not_persistent")
    except Degraded as exc:
        calls["entities"] = entities.calls
        log.warning("face-window-detect: the hour collection could not be opened", extra={"error": str(exc)})
        return finish(STATUS_SKIPPED, "degraded")
    calls["entities"] = entities.calls
    doc["collection_id"] = collection_id
    window["collection_id"] = collection_id

    bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not bucket:
        raise NodePermanentError("no managed Derived bucket is configured (ctx.derived_bucket / DERIVED_BUCKET)")
    prefix = faces_prefix(ctx.tenant_id, hour_id)
    covered = int(carry.get("covered_until_ms") or 0)
    present = _present_times(ctx, bucket, prefix, covered)
    if not present and covered == 0:
        # An hour opened before the filmstrip captured faces frames (or none yet).
        _write(scope, doc, carry=None, step=None, stored_cursor=None)
        return finish(STATUS_SKIPPED, "no_faces_frames")
    adv = cursor.advance(covered, present, head_ms, interval_ms)

    try:
        result = _detect_and_cluster(
            ctx,
            doc,
            carry,
            adv,
            bucket,
            prefix,
            hour_id,
            collection_id,
            interval_ms,
            calls,
            log,
            min_height_px=min_height_px,
            crops_per_track=crops_per_track,
        )
    except Degraded as exc:
        log.warning("face-window-detect: Rekognition is throttled; the next run covers these frames", extra={"error": str(exc)})
        return finish(STATUS_SKIPPED, "degraded")

    new_doc, new_carry = result
    _write(scope, new_doc, carry=new_carry, step=step, stored_cursor=stored_cursor)
    window["summary"] = _summary(
        frames=len(adv.frames),
        detections=new_carry.pop("_detections", 0),
        tracks_new=new_carry.pop("_tracks_new", 0),
        tracks_extended=new_carry.pop("_tracks_extended", 0),
        faces_new=new_carry.pop("_faces_new", 0),
        faces_total=len(new_doc.get("faces") or {}),
        crops=new_carry.pop("_crops", 0),
        gaps=adv.gaps,
        covered_until_ms=adv.covered_until_ms,
        stopped=adv.stopped or None,
    )
    if adv.gaps:
        log.warning("face-window-detect: faces frames missing for over 120 s were skipped", extra={"gaps": adv.gaps})
    log.info("face-window-detect: window done", extra={"summary": window["summary"], "calls": calls})
    return finish(STATUS_DONE)


def _write(scope: Any, doc: dict[str, Any], *, carry: dict[str, Any] | None, step: Any, stored_cursor: Any) -> None:
    """The detector part of ``hour-faces`` (optimistic), then the step's carry."""
    detector = {k: doc[k] for k in _DETECTOR_KEYS if k in doc}
    retire = bool(doc.get("retire_pending"))

    def merge(current: dict[str, Any] | None) -> dict[str, Any]:
        base = dict(current or {})
        if base.get("assignment_id") and base["assignment_id"] != detector.get("assignment_id"):
            # Another writer reset the hour between our read and this write: start over
            # from the new document rather than mixing two assignments.
            base = {}
        base.update(detector)
        if retire:
            base["retire_pending"] = True
        return base

    scope.update(SLOT, merge)
    if step is not None and carry is not None:
        clean = {k: v for k, v in carry.items() if not k.startswith("_")}
        clean["schema"] = CURSOR_SCHEMA
        step.put(CURSOR_DOC, clean, expected_revision=stored_cursor.revision if stored_cursor else 0)


def _detect_and_cluster(  # noqa: C901, PLR0912, PLR0915
    ctx: NodeContext,
    doc: dict[str, Any],
    carry: dict[str, Any],
    adv: cursor.Advance,
    bucket: str,
    prefix: str,
    hour_id: str,
    collection_id: str,
    interval_ms: int,
    calls: dict[str, int],
    log: Any,
    *,
    min_height_px: float = hour_cluster.MIN_BOX_HEIGHT_PX,
    crops_per_track: int = hour_cluster.CROPS_PER_TRACK,
) -> tuple[dict[str, Any], dict[str, Any]]:
    doc = {**doc, "faces": {k: dict(v) for k, v in (doc.get("faces") or {}).items()}}
    doc["tracks"] = dict(doc.get("tracks") or {})
    doc["frame_faces"] = {k: dict(v) for k, v in (doc.get("frame_faces") or {}).items()}
    gaps = list(doc.get("gaps") or []) + [list(g) for g in adv.gaps]
    doc["gaps"] = gaps[-MAX_GAPS:]
    doc["covered_until_ms"] = adv.covered_until_ms
    new_carry: dict[str, Any] = {
        "covered_until_ms": adv.covered_until_ms,
        "open_tracks": dict(carry.get("open_tracks") or {}),
        "next_track": int(carry.get("next_track") or 1),
    }
    if not adv.frames:
        return doc, new_carry

    imaging = _load_imaging()
    rekognition = _rekognition(ctx)
    bodies = _load_bodies(ctx, bucket, prefix, adv.frames)

    def detect_faces(image_bytes: bytes) -> list[dict[str, Any]]:
        try:
            response = rekognition.detect_faces(Image={"Bytes": image_bytes}, Attributes=["DEFAULT"])
        except Exception as exc:
            if _is_throttle(exc):
                raise Degraded(_client_code(exc)) from exc
            raise
        return list(response.get("FaceDetails") or [])

    stats = grid.Stats()
    detections: list[dict[str, Any]] = []
    present_times = [t for t in adv.frames if t in bodies]

    def detect_chunk(times: list[int]) -> tuple[list[dict[str, Any]], grid.Stats]:
        # One grid's rasters per worker; they are released when the worker returns.
        chunk_stats = grid.Stats()
        chunk = [
            grid.Frame(t_ms=t, image=image)
            for t in times
            if (image := _decode(imaging, bodies.get(t))) is not None
        ]
        found = grid.detect(chunk, detect_faces, imaging.encode_jpeg, imaging.compose_grid, chunk_stats, log=log)
        # 1.0.3: the shot signal of each detection, cut while its frame is still decoded.
        images = {frame.t_ms: frame.image for frame in chunk}
        for det in found:
            det["region_hash"] = _region_hash(imaging, images.get(int(det["t_ms"])), det["box"])
        return found, chunk_stats

    # 1.0.4: a run's grids are detected concurrently (a run over a backlog has several);
    # results keep grid order, so tracking sees the detections in time order as before.
    chunks = [
        present_times[start : start + grid.GRID_MAX_CELLS]
        for start in range(0, len(present_times), grid.GRID_MAX_CELLS)
    ]
    with ThreadPoolExecutor(max_workers=GRID_CONCURRENCY) as pool:
        for found, chunk_stats in pool.map(detect_chunk, chunks):
            detections.extend(found)
            stats.calls += chunk_stats.calls
            stats.truncation_retries += chunk_stats.truncation_retries
    calls["detect_faces"] += stats.calls
    tracked = tracks.track_detections(detections, new_carry["open_tracks"], new_carry["next_track"], interval_ms)
    new_carry["open_tracks"] = tracked.open_tracks
    new_carry["next_track"] = tracked.next_track
    new_carry["_detections"] = len(detections)
    new_carry["_tracks_new"] = len(tracked.new_tracks)
    new_carry["_tracks_extended"] = len(tracked.extended)

    by_track: dict[str, list[dict[str, Any]]] = {}
    for det, track_id in zip(detections, tracked.track_of, strict=True):
        by_track.setdefault(track_id, []).append(det)
    track_meta: dict[str, dict[str, Any]] = {}
    for track_id, meta in (doc.get("track_meta") or {}).items():
        track_meta[track_id] = dict(meta)

    # Crops: up to cropsPerTrack per track in total, cut from the run's frames, published ephemeral.
    # 1.0.4: the choice is made first, in the same order; then each frame that yields a crop
    # is decoded once and its crops are cut, encoded and published concurrently.
    chosen_of: list[tuple[str, dict[str, Any]]] = []
    for track_id, dets in sorted(by_track.items(), key=lambda kv: min(int(d["t_ms"]) for d in kv[1])):
        have = int((track_meta.get(track_id) or {}).get("crops") or 0)
        room = max(0, crops_per_track - have)
        for det in hour_cluster.pick_crops(dets, room, min_height_px) if room else []:
            chosen_of.append((track_id, det))

    def cut_frame(t_ms: int) -> dict[int, bytes]:
        """Every chosen crop of one frame, as JPEG bytes keyed by its index in ``chosen_of``."""
        image = _decode(imaging, bodies.get(t_ms))
        if image is None:
            return {}
        out: dict[int, bytes] = {}
        for index, (_track, det) in enumerate(chosen_of):
            if int(det["t_ms"]) != t_ms:
                continue
            try:
                out[index] = imaging.encode_jpeg(
                    imaging.crop(image, det["box"], padding=CROP_PADDING), quality=imaging.CROP_JPEG_QUALITY
                )
            except Exception:  # noqa: BLE001 - one unusable crop is not the run
                continue
        return out

    def publish(index: int) -> None:
        track_id, det = chosen_of[index]
        ctx.s3.publish_managed_bytes(
            instance_id=ctx.instance_id,
            name=f"{track_id}-{int(det['t_ms']):08d}.jpg",
            body=cut[index],
            content_type="image/jpeg",
            destination_uri=f"s3://{bucket}/{crop_key(ctx.tenant_id, hour_id, track_id, int(det['t_ms']))}",
            retention="ephemeral",
        )

    cut: dict[int, bytes] = {}
    with ThreadPoolExecutor(max_workers=CROP_CONCURRENCY) as pool:
        for part in pool.map(cut_frame, sorted({int(det["t_ms"]) for _t, det in chosen_of})):
            cut.update(part)
        list(pool.map(publish, sorted(cut)))
    crops_of: dict[str, list[dict[str, Any]]] = {}
    for index, (track_id, det) in enumerate(chosen_of):
        if index not in cut:
            continue
        crops_of.setdefault(track_id, []).append(
            {
                "key": crop_key(ctx.tenant_id, hour_id, track_id, int(det["t_ms"])),
                "frameTimeMs": int(det["t_ms"]),
                "box": dict(det["box"]),
                # No sharpness: the grid's value measures a scaled cell (hour_cluster).
                "quality": {"heightPx": float(det["height_px"]), "yaw": float(det["yaw"])},
                "_bytes": cut[index],
            }
        )
    new_carry["_crops"] = sum(len(v) for v in crops_of.values())

    def index_one(item: tuple[str, dict[str, Any]]) -> tuple[str, str]:
        track_id, crop = item
        try:
            response = rekognition.index_faces(
                CollectionId=collection_id,
                Image={"Bytes": crop["_bytes"]},
                ExternalImageId=track_id,
                MaxFaces=1,
                QualityFilter="MEDIUM",
                DetectionAttributes=[],
            )
        except Exception as exc:
            if _is_throttle(exc) or _client_code(exc) == "ResourceNotFoundException":
                raise Degraded(_client_code(exc)) from exc
            return track_id, ""
        records = response.get("FaceRecords") or []
        return track_id, str(((records[0] if records else {}).get("Face") or {}).get("FaceId") or "")

    items = [(t, c) for t, cs in crops_of.items() for c in cs]
    with ThreadPoolExecutor(max_workers=REKOGNITION_CONCURRENCY) as pool:
        indexed = list(pool.map(index_one, items))
    calls["index_faces"] += len(items)
    face_ids: dict[str, list[str]] = {}
    for track_id, face_id in indexed:
        if face_id:
            face_ids.setdefault(track_id, []).append(face_id)

    def search_one(face_id: str) -> list[tuple[str, float]]:
        try:
            response = rekognition.search_faces(
                CollectionId=collection_id,
                FaceId=face_id,
                FaceMatchThreshold=hour_cluster.SEARCH_THRESHOLD,
                MaxFaces=SEARCH_MAX_FACES,
            )
        except Exception as exc:
            if _is_throttle(exc) or _client_code(exc) == "ResourceNotFoundException":
                raise Degraded(_client_code(exc)) from exc
            return []
        return [
            (str((m.get("Face") or {}).get("ExternalImageId") or ""), float(m.get("Similarity") or 0))
            for m in response.get("FaceMatches") or []
        ]

    faces = doc["faces"]
    face_of_track: dict[str, str] = dict(doc["tracks"])
    frame_faces = doc["frame_faces"]
    faces_new = 0
    ordered = sorted(by_track, key=lambda t: min(int(d["t_ms"]) for d in by_track[t]))
    # 1.0.4: every search a new track makes is issued up front, concurrently. A search
    # reads the hour collection, which this run has finished indexing into, so its answer
    # does not depend on the order the tracks are joined in below; the join stays serial.
    searched = [face_id for t in ordered if t not in face_of_track for face_id in face_ids.get(t, [])]
    with ThreadPoolExecutor(max_workers=REKOGNITION_CONCURRENCY) as pool:
        search_hits = dict(zip(searched, pool.map(search_one, searched), strict=True))
    for track_id in ordered:
        if track_id in face_of_track:
            continue
        times = {int(d["t_ms"]) for d in by_track[track_id]}
        co_present = {
            face
            for t in times
            for face in (frame_faces.get(str(t)) or {})
        } | {
            face_of_track[other]
            for other, dets in by_track.items()
            if other != track_id and other in face_of_track and times & {int(d["t_ms"]) for d in dets}
        }
        hits: list[tuple[str, float]] = []
        for face_id in face_ids.get(track_id, []):
            calls["search_faces"] += 1
            hits.extend((t, s) for t, s in search_hits.get(face_id, []) if t and t != track_id)
        face, _score = hour_cluster.join_face(hits, face_of_track, co_present)
        if not face:
            face = f"F{int(doc.get('next') or 1)}"
            doc["next"] = int(doc.get("next") or 1) + 1
            faces_new += 1
        face_of_track[track_id] = face
    new_carry["_faces_new"] = faces_new

    for track_id, dets in by_track.items():
        face = face_of_track.get(track_id)
        if not face:
            continue
        entry = faces.setdefault(face, {"tracks": [], "frames": [], "best_crops": [], "screen_ms": 0, "crop_rev": 0})
        if track_id not in entry["tracks"]:
            entry["tracks"] = [*entry["tracks"], track_id]
        frames_of = list(entry.get("frames") or [])
        before = {t for a, b in frames_of for t in range(int(a), int(b) + 1, interval_ms)}
        for det in dets:
            t_ms = int(det["t_ms"])
            frames_of = _merge_interval(frames_of, t_ms, interval_ms)
            area = round(float(det["box"].get("Width") or 0) * float(det["box"].get("Height") or 0), 6)
            cell = frame_faces.setdefault(str(t_ms), {})
            cell[face] = max(float(cell.get(face) or 0), area)
        after = {t for a, b in frames_of for t in range(int(a), int(b) + 1, interval_ms)}
        entry["frames"] = frames_of
        entry["screen_ms"] = int(entry.get("screen_ms") or 0) + (len(after) - len(before)) * interval_ms
        new_crops = [{k: v for k, v in c.items() if k != "_bytes"} for c in crops_of.get(track_id, [])]
        if new_crops:
            merged = hour_cluster.merge_best_crops(entry.get("best_crops") or [], new_crops)
            if [c["key"] for c in merged] != [c["key"] for c in entry.get("best_crops") or []]:
                entry["crop_rev"] = int(entry.get("crop_rev") or 0) + 1
            entry["best_crops"] = merged
        meta = track_meta.setdefault(track_id, {"crops": 0, "face": face})
        meta["crops"] = int(meta.get("crops") or 0) + len(crops_of.get(track_id, []))
        meta["face"] = face
        meta["last_ms"] = max(int(d["t_ms"]) for d in dets)
    # Every sampled frame is recorded, with or without faces: a frame of nobody counts
    # towards a turn's frames in the co-occurrence rule.
    for t_ms in adv.frames:
        if t_ms in bodies:
            frame_faces.setdefault(str(t_ms), {})
    doc["tracks"] = face_of_track
    doc["track_meta"] = track_meta
    return doc, new_carry
