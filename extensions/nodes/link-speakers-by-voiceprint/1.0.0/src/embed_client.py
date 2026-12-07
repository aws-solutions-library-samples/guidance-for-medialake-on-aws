"""Voiceprint the stitch node's ``voiceprint_utterances`` through the Models Service.

Why this node embeds for itself instead of being wired after ``voice-embed-batches`` →
``voice-embed``: on the common path there is nothing to embed. An asset at or under the
single-pass window is one MOSS call, the stitch node emits ``voiceprint_utterances: []``, and
``voice-embed-batches`` refuses an empty list (``regions.build_regions``: "resolved to no
utterances"). Routing around that with a ``conditional-branch`` would switch the whole
pipeline to sequential + Choice emission. So the call is made here, and only when there is
something to link.

The request is the SAME one ``voice-embed-batches`` sends — same model, mode, region shape
(``{id, spans}``) and per-request cap — so a voiceprint here is comparable with one made by
the native diarization pipeline. Polling is bounded and inline: at most a few dozen short
regions per asset, against a Lambda model that answers in seconds.

"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Final

__all__ = [
    "EMBED_MODE",
    "EMBED_MODEL",
    "MAX_REGIONS_PER_REQUEST",
    "EmbedError",
    "embed_utterances",
    "regions_for",
]

#: Same model and mode as ``voice-embed-batches`` (``EMBED_MODEL_ID`` / ``EMBED_MODE``).
EMBED_MODE: Final = "audio-embed"
EMBED_MODEL: Final = {
    "providerId": "internal",
    "providerModelId": "wespeaker-voxceleb-resnet34-lm-onnx",
}

#: The Models Service's ``input.regions`` cap (``.max(200)`` in its request schema), which is
#: lower than the image's 256 — see ``voice-embed-batches``' ``MAX_REGIONS_PER_REQUEST``.
MAX_REGIONS_PER_REQUEST: Final = 200

_SUCCEEDED: Final = frozenset({"succeeded", "completed", "success"})
_FAILED: Final = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})


class EmbedError(RuntimeError):
    """The embedding job could not be submitted, failed, or did not finish in budget."""


def regions_for(
    utterances: list[dict[str, Any]], *, min_seconds: float
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(regions, skipped)`` — one ``{id, spans}`` region per utterance long enough to embed.

    No overlap subtraction: MOSS segments are single-speaker by construction, and the stitch
    node already picked each speaker's LONGEST segments.
    """
    regions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for index, item in enumerate(utterances):
        if not isinstance(item, dict):
            raise EmbedError(f"voiceprint_utterances[{index}] is not an object")
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbedError(
                f"voiceprint_utterances[{index}] needs numeric start/end: {exc}"
            ) from exc
        uid = str(item.get("id") or index)
        if end - start < min_seconds:
            skipped.append({"id": uid, "reason": f"shorter than {min_seconds}s"})
            continue
        regions.append({"id": uid, "spans": [[round(start, 6), round(end, 6)]]})
    return regions, skipped


def _status(job: Any) -> str:
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and ("status" in inner or "state" in inner):
        record = inner
    status = str(record.get("status") or record.get("state") or "").strip().lower()
    if not status:
        raise EmbedError(f"embedding job document carries no status (keys: {sorted(record)})")
    return status


def _items(job: dict[str, Any]) -> list[dict[str, Any]]:
    record = job
    inner = job.get("data")
    if isinstance(inner, dict) and "result" in inner:
        record = inner
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    items = result.get("items")
    return items if isinstance(items, list) else []


def embed_utterances(
    models: Any,
    utterances: list[dict[str, Any]],
    *,
    audio_uri: str,
    min_seconds: float,
    max_wait_seconds: float,
    poll_interval_seconds: float,
    metadata: dict[str, Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Embed the utterances; return ``(rows, skipped)`` with rows ``{id, embedding}``.

    Empty input → ``([], [])`` with no call made.
    """
    if not utterances:
        return [], []
    regions, skipped = regions_for(utterances, min_seconds=min_seconds)
    if not regions:
        return [], skipped
    if models is None:
        raise EmbedError("ctx.models is not configured; cannot reach the Models Service")
    if not audio_uri.startswith("s3://"):
        raise EmbedError(f"audioUri must be an s3:// URI, got {audio_uri!r}")

    # Batched at the Models Service's region cap (as voice-embed-batches does): one asset can
    # offer more voiceprint utterances than one request may carry. Every batch is submitted
    # first so they run concurrently, then all are awaited under one budget.
    batches = [
        regions[i : i + MAX_REGIONS_PER_REQUEST]
        for i in range(0, len(regions), MAX_REGIONS_PER_REQUEST)
    ]
    job_ids: list[str] = []
    for batch_index, batch in enumerate(batches):
        response = models.invoke(
            EMBED_MODEL,
            {"audioUri": audio_uri, "regions": batch, "minDurationSec": min_seconds},
            mode=EMBED_MODE,
            async_=True,
            metadata={**(metadata or {}), "batchIndex": batch_index},
        )
        job_id = str((response or {}).get("jobId") or "").strip()
        if not job_id:
            raise EmbedError("the embedding request was not queued (no jobId in the response)")
        job_ids.append(job_id)

    started = now()
    finished: dict[str, dict[str, Any]] = {}
    while True:
        for job_id in job_ids:
            if job_id in finished:
                continue
            job = models.get_job(job_id)
            status = _status(job)
            if status in _SUCCEEDED:
                finished[job_id] = job
            elif status in _FAILED:
                raise EmbedError(f"embedding job {job_id} ended {status}")
        if len(finished) == len(job_ids):
            break
        if now() - started >= max_wait_seconds:
            pending = [j for j in job_ids if j not in finished]
            raise EmbedError(
                f"{len(pending)} embedding job(s) unfinished after {max_wait_seconds:.0f}s "
                f"(first: {pending[0]})"
            )
        sleep(poll_interval_seconds)

    known = {region["id"] for region in regions}
    rows: list[dict[str, Any]] = []
    for job_id in job_ids:
        for item in _items(finished[job_id]):
            if not isinstance(item, dict):
                continue
            uid = str(item.get("id"))
            if uid not in known:
                raise EmbedError(
                    f"embedding job {job_id} returned id {uid!r}, which was never submitted"
                )
            vector = item.get("embedding")
            if vector is None:
                skipped.append({"id": uid, "reason": str(item.get("reason") or "not embedded")})
                continue
            rows.append({"id": uid, "embedding": vector})
    return rows, skipped
