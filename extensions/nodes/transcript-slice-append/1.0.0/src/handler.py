"""transcript-slice-append 1.0.0: add one chunk's cues to a transcript lane while it grows.

A transcript made while a video is still uploading arrives a chunk at a time, one run per
chunk, in parallel. Each run owns one SLICE of the asset timeline (``[sliceStartMs,
sliceEndMs)``) and must add its cues without replacing the slices other runs published.

The segment plane on this platform publishes a lane as a WHOLE version, so a slice is
added by read-merge-publish:

1. Read the lane's production rows and version.
2. Keep every row that does not start inside this slice (a re-run of the slice replaces
   its own rows), add this chunk's cues (shifted onto the asset timeline, and only those
   that START inside the slice: the stem's padding belongs to the neighbouring slices).
3. Publish the merged lane with ``base: {production, version}``: the Asset Service
   refuses it with 409 when another chunk published in between, and the run re-reads and
   tries again.
4. Read back and confirm this slice's rows are in production. That covers the one case
   the base cannot express, two chunks both creating a lane that does not exist yet, and
   a lane over one call's 1,000 rows, which is published as an unguarded assembly.

Each publish is a full lane version, so the lane gets one version per chunk. When slice
writes land (``update-asset-metadata`` 3.1.0 on the live-source branch, which replaces
only a slice in place), templates switch to that and this node retires.
"""

from __future__ import annotations

import logging
import os
import random
import time
from typing import Any
from urllib.parse import urlencode

from node_middleware import NodeContext, NodeInput, NodeOutput, NodePermanentError, node_handler

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_CALL = 1000
DEFAULT_NAMESPACE = "audio.transcript"
DEFAULT_ATTEMPTS = 8
#: How long an unguarded (lane-creating) write waits before confirming it again.
DEFAULT_SETTLE_SECONDS = 10.0
#: Re-reads while the rows lag the production count the alias reports.
READ_CONSISTENCY_ATTEMPTS = 8
STALE_CODES = {"SEGMENT_STALE_BASE", "SEGMENT_VERSION_CONFLICT"}


class LaneMoved(Exception):
    """Another writer published between this run's read and its write."""


# --- time ---------------------------------------------------------------------------


def _seconds(value: Any) -> float | None:
    """OTIO RationalTime ``{value, rate}`` (or a bare number) in seconds."""
    if isinstance(value, dict):
        try:
            rate = float(value.get("rate") or 1)
            return float(value.get("value")) / rate if rate else None
        except (TypeError, ValueError):
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _bounds_ms(item: dict[str, Any]) -> tuple[int, int] | None:
    tr = item.get("timeRange") or item.get("time_range") or {}
    start = _seconds(tr.get("start_time") or tr.get("startTime"))
    duration = _seconds(tr.get("duration"))
    if start is None or duration is None or duration <= 0:
        return None
    return round(start * 1000), round((start + duration) * 1000)


def _time_range_ms(start_ms: int, end_ms: int) -> dict[str, Any]:
    return {
        "start_time": {"value": start_ms, "rate": 1000},
        "duration": {"value": end_ms - start_ms, "rate": 1000},
    }


def _int(config: dict[str, Any], name: str, *, required: bool = True) -> int | None:
    raw = config.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if required:
            raise NodePermanentError(f"transcript-slice-append: '{name}' is required")
        return None
    if isinstance(raw, str) and "{{" in raw:
        raise NodePermanentError(
            f"transcript-slice-append: '{name}' ({raw!r}) did not resolve; the chunk's place "
            "on the timeline is unknown, so nothing was written"
        )
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"transcript-slice-append: '{name}' must be a number") from exc
    if value != int(value) or value < 0:
        raise NodePermanentError(f"transcript-slice-append: '{name}' must be a whole number >= 0")
    return int(value)


# --- the slice --------------------------------------------------------------------------


def _trim_to_slice(
    text: str, start: int, end: int, slice_start: int, slice_end: int
) -> tuple[str, int, int] | None:
    """The part of a cue that belongs to the slice: the words that start inside it.

    The Models Service hands back cue-level times only (no per-word times), so a word's
    start is estimated from its position in the text, spread over the cue's duration by
    character count. A cue wholly inside the slice is returned unchanged. ``None`` when
    no word of the cue starts in the slice.
    """
    if slice_start <= start and end <= slice_end:
        return text, start, end
    words = text.split()
    if not words:
        return None
    total = sum(len(w) + 1 for w in words)
    span = end - start
    kept: list[str] = []
    first_start = last_end = None
    pos = 0
    for word in words:
        w_start = start + span * pos / total
        pos += len(word) + 1
        w_end = start + span * pos / total
        if slice_start <= w_start < slice_end:
            kept.append(word)
            first_start = w_start if first_start is None else first_start
            last_end = w_end
    if not kept:
        return None
    return " ".join(kept), round(first_start), round(min(end, last_end))


def slice_items(
    cues: list[dict[str, Any]], *, offset_ms: int, slice_start_ms: int, slice_end_ms: int
) -> list[dict[str, Any]]:
    """This chunk's cues on the asset timeline, cut to the words that start in the slice.

    The stem carries a couple of seconds of each neighbour's audio, and a word that starts
    there belongs to that neighbour, whose own stem carries it with the context around it,
    so each word is published once. A cue that crosses the slice's edge (a line spoken
    across the boundary, or a long cue over unpaused speech) keeps only its words that
    start inside. Ids are deterministic per slice and order, so a re-run of the chunk
    writes the same rows.
    """
    out: list[dict[str, Any]] = []
    for cue in cues:
        if not isinstance(cue, dict):
            continue
        bounds = _bounds_ms(cue)
        if bounds is None:
            continue
        start, end = bounds[0] + offset_ms, bounds[1] + offset_ms
        payload = dict(cue.get("payload") or {})
        trimmed = _trim_to_slice(
            str(payload.get("label") or ""), start, end, slice_start_ms, slice_end_ms
        )
        if trimmed is None:
            continue
        label, start, end = trimmed
        if end <= start:
            continue
        payload["label"] = label
        out.append(
            {
                "id": f"tx-{slice_start_ms}-{len(out)}",
                "timeRange": _time_range_ms(start, end),
                "payload": payload,
            }
        )
    return out


def merge(
    existing: list[dict[str, Any]],
    new: list[dict[str, Any]],
    *,
    slice_start_ms: int,
    slice_end_ms: int,
) -> list[dict[str, Any]]:
    """The lane with this slice replaced: rows starting inside it dropped, ``new`` added."""
    kept: list[dict[str, Any]] = []
    for row in existing:
        start = row.get("startMs")
        if start is None:
            bounds = _bounds_ms(row)
            start = bounds[0] if bounds else None
        if start is not None and slice_start_ms <= int(start) < slice_end_ms:
            continue
        item: dict[str, Any] = {
            "timeRange": row.get("timeRange") or row.get("time_range"),
            "payload": row.get("payload") or {},
        }
        if row.get("id"):
            item["id"] = row["id"]
        kept.append(item)
    merged = kept + new

    def _start(item: dict[str, Any]) -> int:
        bounds = _bounds_ms(item)
        return bounds[0] if bounds else 0

    return sorted(merged, key=_start)


# --- the Asset Service ------------------------------------------------------------------


class Lane:
    def __init__(self, ctx: NodeContext, asset_id: str, namespace: str) -> None:
        base = os.environ.get("ASSET_SERVICE_URL", "").rstrip("/")
        if not base:
            raise NodePermanentError("ASSET_SERVICE_URL is not configured")
        self.ctx, self.asset_id, self.namespace = ctx, asset_id, namespace
        self.url = f"{base}/v1/assets/{asset_id}/segments"

    def read(self) -> tuple[list[dict[str, Any]], int | None]:
        """Production rows and version; ``([], None)`` when the lane does not exist.

        Re-read until the rows are as many as the lane says production holds. The alias
        (version and count) and the version's rows are separate items, and a read can
        see the new version before all its rows (found live: a chunk merged from an
        incomplete read and published over another chunk's slice, which then vanished
        although its own read-back had passed).
        """
        for attempt in range(READ_CONSISTENCY_ATTEMPTS):
            rows, version, expected = self._read_once()
            if expected is None or len(rows) >= expected:
                return rows, version
            time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(
            f"lane read stayed incomplete: {len(rows)} of {expected} rows at version {version}"
        )

    def _read_once(self) -> tuple[list[dict[str, Any]], int | None, int | None]:
        rows: list[dict[str, Any]] = []
        version: int | None = None
        expected: int | None = None
        cursor: str | None = None
        while True:
            params = {"namespace": self.namespace, "alias": "production", "limit": "500"}
            if cursor:
                params["cursor"] = cursor
            response = self.ctx.http.get(f"{self.url}?{urlencode(params)}")
            if response.status_code == 404:
                # The lane does not exist yet (the route answers 404 for a namespace the
                # asset does not carry, as AssetAccessor.list_segments reads it). A missing
                # ASSET surfaces at the write instead.
                return [], None, None
            if response.status_code != 200:
                raise RuntimeError(f"lane read failed with {response.status_code}")
            data = (response.json() or {}).get("data") or {}
            page = data.get("segments") or {}
            if page.get("version") is not None:
                version = int(page["version"])
            for group in data.get("groups") or []:
                if (
                    group.get("namespace") == self.namespace
                    and group.get("productionCount") is not None
                ):
                    expected = int(group["productionCount"])
            rows.extend(r for r in page.get("items") or [] if isinstance(r, dict))
            cursor = (page.get("pagination") or {}).get("nextCursor")
            if not cursor:
                return rows, version, expected

    def _post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        response = self.ctx.http.post(url, json=body)
        if response.status_code == 409:
            code = (((response.json() or {}).get("error") or {}).get("code")) or ""
            if code in STALE_CODES or not code:
                raise LaneMoved(code)
        if response.status_code == 422:
            raise NodePermanentError(f"the lane write was rejected: {response.text[:800]}")
        if response.status_code == 404:
            raise NodePermanentError(f"asset {self.asset_id} was not found")
        if response.status_code not in (200, 201):
            raise RuntimeError(
                f"lane write failed with {response.status_code}: {response.text[:300]}"
            )
        return (response.json() or {}).get("data") or {}

    def publish(
        self, items: list[dict[str, Any]], *, base_version: int | None, produced_by: dict[str, Any]
    ) -> int | None:
        """Publish ``items`` as the lane's next version. Guarded by ``base_version`` when
        it fits one call; a larger lane is an assembly, checked by the read-back."""
        body: dict[str, Any] = {"namespace": self.namespace, "producedBy": produced_by}
        if len(items) <= MAX_ITEMS_PER_CALL:
            body.update(items=items, commit=True)
            if base_version is not None:
                body["base"] = {"alias": "production", "version": base_version}
            return self._post(self.url, body).get("version")
        version: int | None = None
        for start in range(0, len(items), MAX_ITEMS_PER_CALL):
            chunk = {**body, "items": items[start : start + MAX_ITEMS_PER_CALL], "commit": False}
            if version is not None:
                chunk["version"] = version
            data = self._post(self.url, chunk)
            version = data.get("version") if version is None else version
        self._post(f"{self.url}/commit", {**body, "version": version})
        return version


# --- the node ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config or {})
    data = dict(inputs.data or {})
    log = ctx.logger or logger

    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()
    if not asset_id or "{{" in asset_id:
        raise NodePermanentError("transcript-slice-append: no asset id")
    namespace = str(config.get("segmentsNamespace") or DEFAULT_NAMESPACE).strip()
    offset_ms = _int(config, "timeOffsetMs")
    slice_start = _int(config, "sliceStartMs")
    slice_end = _int(config, "sliceEndMs")
    if slice_end <= slice_start:
        raise NodePermanentError("transcript-slice-append: sliceEndMs must be after sliceStartMs")
    attempts = max(1, min(20, int(config.get("maxAttempts") or DEFAULT_ATTEMPTS)))

    cues = data.get("segments")
    cues = cues if isinstance(cues, list) else []
    new = slice_items(cues, offset_ms=offset_ms, slice_start_ms=slice_start, slice_end_ms=slice_end)
    produced_by: dict[str, Any] = {"runId": getattr(ctx, "node_run_id", "") or ""}
    label = str(config.get("producerLabel") or "").strip()
    if label:
        produced_by["label"] = label

    lane = Lane(ctx, asset_id, namespace)
    want = {item["id"] for item in new}
    settle = float(config.get("settleSeconds") or DEFAULT_SETTLE_SECONDS)
    for attempt in range(1, attempts + 1):
        rows, version = lane.read()
        merged = merge(rows, new, slice_start_ms=slice_start, slice_end_ms=slice_end)
        if not merged:
            # Nothing on the lane and nothing to add: there is no empty version to publish.
            return _output(
                asset_id, namespace, slice_start, slice_end, new, version, attempt, "empty"
            )
        # Unguarded: creating the lane (there is no version to base on) or an assembly.
        # Another chunk that ALSO read "no lane" can publish right after this one and
        # drop its rows, after this run's read-back has passed (found live: chunk 1
        # replaced chunk 0's first version one second later). So an unguarded write is
        # confirmed twice: now, and again once the other creators have had time to land.
        unguarded = version is None or len(merged) > MAX_ITEMS_PER_CALL
        try:
            published = lane.publish(merged, base_version=version, produced_by=produced_by)
        except LaneMoved:
            log.info("TRANSCRIPT_SLICE_RETRY", extra={"attempt": attempt, "reason": "lane moved"})
            time.sleep(min(4.0, 0.3 * attempt) + random.random() * 0.5)  # noqa: S311
            continue
        confirmed, after_version = _confirmed(lane, want, slice_start, slice_end)
        if confirmed and unguarded:
            time.sleep(settle)
            confirmed, after_version = _confirmed(lane, want, slice_start, slice_end)
        if confirmed:
            log.info(
                "TRANSCRIPT_SLICE_PUBLISHED",
                extra={
                    "asset_id": asset_id,
                    "version": published,
                    "cues": len(new),
                    "attempt": attempt,
                },
            )
            return _output(
                asset_id,
                namespace,
                slice_start,
                slice_end,
                new,
                after_version,
                attempt,
                "published",
            )
        log.info("TRANSCRIPT_SLICE_RETRY", extra={"attempt": attempt, "reason": "overwritten"})
        time.sleep(min(4.0, 0.3 * attempt) + random.random() * 0.5)  # noqa: S311
    raise RuntimeError(
        f"transcript-slice-append: the slice {slice_start}-{slice_end} ms could not be published "
        f"in {attempts} attempts; other chunks kept publishing in between"
    )


def _confirmed(
    lane: Lane, want: set[str], slice_start: int, slice_end: int
) -> tuple[bool, int | None]:
    """Whether production holds exactly this run's rows for its slice."""
    after, version = lane.read()
    present = {row.get("id") for row in after}
    others = {
        row.get("id")
        for row in after
        if slice_start
        <= int(row.get("startMs") if row.get("startMs") is not None else -1)
        < slice_end
    } - want
    return want <= present and not others, version


def _output(asset_id, namespace, start, end, new, version, attempts, status) -> NodeOutput:
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "namespace": namespace,
            "slice_start_ms": start,
            "slice_end_ms": end,
            "cue_count": len(new),
            "version": version,
            "attempts": attempts,
            "status": status,
        }
    )
