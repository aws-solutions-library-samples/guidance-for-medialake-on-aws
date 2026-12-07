"""Utterances → embeddable regions, graded into m2cv6's two tiers. Pure arithmetic.

EXTRACTED so two nodes can share it. ``voice-embed-submit`` sends ONE request and refuses above
the image's 256-region cap; ``voice-embed-batches`` splits past that cap into several requests.
Both have to grade utterances identically, because the grade decides which vectors get a vote on
how many speakers there are — and a node that graded differently would change the speaker count
without changing anything about the audio.

The two copies are byte-identical and gated by
``extensions/nodes/tests/test_embed_region_grading_agrees.py``. A node is packaged as its own
Lambda zip from its own ``src/``, so there is nothing to import and the file is duplicated;
copying it is the price of that packaging, and the gate is what keeps the price honest.

"""

from __future__ import annotations

from typing import Any, Final

from spans import subtract_intervals, total_duration

__all__ = [
    "MIN_EMBEDDING_DURATION_SEC",
    "QUALITY_HIGH",
    "QUALITY_LOW",
    "SOFT_EMBEDDING_MIN_SEC",
    "RegionError",
    "build_regions",
    "resolve_overlap",
]

#: m2cv6's ``embed_cfg.min_embedding_duration_sec``. Applied to the audio RETAINED after
#: overlap exclusion, not to the utterance's wall-clock span.
#:
#: This is the HIGH tier — the only one that votes on how many speakers there are.
MIN_EMBEDDING_DURATION_SEC: Final = 0.75

#: m2cv6's ``embed_cfg.soft_embedding_min_sec``. The LOW ("soft") tier: enough audio for a
#: usable vector, not enough to trust it with deciding where the speaker centroids are.
#:
#: WHY IT EXISTS. Between 0.30 s and 0.75 s live short replies and back-channels — "yeah",
#: "right", "exactly" — which are common in conversation and are exactly the sentences a
#: transcript most obviously wants attributed. Dropping them is why this pipeline published
#: 5 of 23, 18 of 45 and 10 of 48 sentences with no speaker while m2cv6 published none:
#: m2cv6 embeds them, excludes them from clustering, and then assigns each to the nearest
#: speaker centroid. Setting this equal to MIN_EMBEDDING_DURATION_SEC disables the tier.
SOFT_EMBEDDING_MIN_SEC: Final = 0.30

#: The tier names `cluster-speakers` reads. Duplicated as literals rather than imported:
#: these nodes are separate Lambda zips and none can import the others, and
#: `extensions/nodes/tests/test_embedding_tiers_agree.py` gates them against drift.
QUALITY_HIGH: Final = "high"
QUALITY_LOW: Final = "low"


class RegionError(ValueError):
    """The utterances cannot be graded.

    A plain ValueError subclass rather than the middleware's NodeContractError, so this module
    stays importable without the layer — which is what lets its arithmetic be tested on its own
    and keeps the two copies byte-identical across nodes whose handlers differ. Each handler
    re-raises it as a contract error.
    """


def resolve_overlap(
    config: Any,
    data: Any,
    *,
    overlap_path: str,
    resolve: Any,
) -> list[Any]:
    """The overlap timeline to exclude, refusing a reference that did not resolve.

    Excluding overlapped speech is the most consequential thing these nodes do: a voiceprint
    computed over two people talking at once sits between them, and the module docstring records
    the measured effect (0.0876 → 0.0075 cosine). So the failure mode this guards is the worst
    available one — silently embedding over the overlap, succeeding, and reporting nothing.

    That was reachable because the timeline arrives as a WHOLE-VALUE template
    (``{{nodes.<segment_alias>.output.overlap_regions}}``), which the resolver returns as a real
    list when it resolves and as the literal template STRING when it does not. The old code
    tested ``isinstance(..., list)``, fell through to the payload path, got ``None``, and
    ``build_regions`` coerced that to "no overlap to exclude". Every sibling reference in this
    subgraph already refuses an unresolved template; this one did not.

    Absence and non-resolution are deliberately treated differently:

    * ``exclude_overlap: false`` — exclusion is off, so no timeline is needed. Returns ``[]``.
    * ``overlapRegions`` present but not a list — a reference was declared and did not resolve.
      **Raises.** This is the defect above.
    * ``overlapPath`` explicitly configured and resolving to nothing — intent was declared and
      the payload did not carry it. **Raises.**
    * nothing declared at all — a pipeline embedding utterances that have no overlap timeline
      (speech regions straight from ``diarize-segment``, say) is legitimate. Returns ``[]``.

    ``resolve`` is injected rather than imported so this module stays free of the middleware and
    the two node copies stay byte-identical.
    """
    cfg = config if isinstance(config, dict) else {}
    if not cfg.get("exclude_overlap", True):
        return []

    declared = cfg.get("overlapRegions")
    if isinstance(declared, list):
        return declared
    if declared is not None:
        raise RegionError(
            f"overlapRegions did not resolve to a list of regions (got {declared!r}) — the "
            "referenced upstream output was not present. Overlapped speech would be embedded "
            "instead of excluded, which puts a voiceprint between two speakers; refusing "
            "rather than silently degrading every vector in the run. Point overlapRegions at "
            "a diarize-segment output, or set exclude_overlap: false to opt out deliberately."
        )

    path_was_configured = bool(str(cfg.get("overlapPath") or "").strip())
    resolved = resolve(data if isinstance(data, dict) else {}, overlap_path)
    if isinstance(resolved, list):
        return resolved
    if resolved is not None:
        raise RegionError(
            f"overlapPath {overlap_path!r} resolved to {resolved!r}, which is not a list of "
            "regions — see overlapRegions above for why this is refused rather than ignored."
        )
    if path_was_configured:
        raise RegionError(
            f"overlapPath {overlap_path!r} was configured but the payload carries nothing "
            "there — see overlapRegions above for why this is refused rather than ignored."
        )
    return []


def build_regions(
    utterances: Any,
    overlap: Any,
    *,
    min_duration_sec: float = MIN_EMBEDDING_DURATION_SEC,
    soft_min_duration_sec: float = SOFT_EMBEDDING_MIN_SEC,
    origin: str = "utterances",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split utterances into ``(embeddable, skipped)``, GRADED into m2cv6's two tiers.

    An utterance is graded by how much audio is left after every overlapped part is
    removed — not by its wall-clock span, because audio another speaker is talking over
    cannot characterise this one's voice:

    * ``>= min_duration_sec`` (0.75) → ``quality: "high"``. Clustered.
    * ``>= soft_min_duration_sec`` (0.30) → ``quality: "low"``. Embedded, EXCLUDED from
      clustering, then assigned to the nearest speaker centroid.
    * below that → ``skipped``, WITH A REASON. Still never dropped: it carries transcript
      text, and `cluster-speakers` now places it by diarization overlap.

    Returning two lists rather than filtering is what lets the collect step account for
    every utterance it was given: an id that appears in neither list is a bug, and that is
    checkable.
    """
    if soft_min_duration_sec > min_duration_sec:
        raise RegionError(
            f"soft_embedding_min_sec ({soft_min_duration_sec}) is above "
            f"min_embedding_duration_sec ({min_duration_sec}) — the soft tier is the "
            "LOWER floor, and inverting them would mark every high-quality embedding as "
            "assignment-only and collapse the speaker count"
        )
    if not isinstance(utterances, list) or not utterances:
        raise RegionError(
            f"{origin} resolved to no utterances — this node embeds the sentences that "
            "split-sentences produced, or the speech regions from diarize-segment"
        )

    gaps = [
        (float(region["start"]), float(region["end"]))
        for region in (overlap if isinstance(overlap, list) else [])
        if isinstance(region, dict) and "start" in region and "end" in region
    ]

    embeddable: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for index, item in enumerate(utterances):
        if not isinstance(item, dict):
            raise RegionError(f"{origin}[{index}] is not an object")
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RegionError(f"{origin}[{index}] needs numeric start/end: {exc}") from exc

        uid = item.get("id", index)
        surviving = subtract_intervals(start, end, gaps)
        retained = total_duration(surviving)

        if retained < soft_min_duration_sec:
            skipped.append(
                {
                    "id": uid,
                    "start": start,
                    "end": end,
                    "retained_sec": round(retained, 6),
                    "reason": (
                        "fully overlapped by another speaker"
                        if not surviving
                        else f"only {retained:.3f}s of clean audio, below the "
                        f"{soft_min_duration_sec}s soft embedding floor"
                    ),
                }
            )
            continue

        embeddable.append(
            {
                "id": uid,
                # The TIER. `cluster-speakers` clusters "high" and assigns "low" to the
                # nearest centroid, which is what gives a short reply a speaker instead
                # of an empty one.
                "quality": (QUALITY_HIGH if retained >= min_duration_sec else QUALITY_LOW),
                # Carried, not just used. `cluster-speakers` orders its speaker labels by
                # FIRST UTTERANCE so SPEAKER_00 is stable across runs — `collect-entities`
                # keys personas on {assetId}:{speaker_id}, and a label that moved would
                # mint a second persona for the same voice. That ordering needs a time,
                # and a voiceprint on its own does not carry one.
                "start": start,
                "end": end,
                # Spans, not start/end: the image concatenates them into one utterance.
                # Even an utterance with no overlap is sent this way, so the image takes
                # one code path and the "clean" case is not the untested one.
                "spans": [[round(a, 6), round(b, 6)] for a, b in surviving],
            }
        )

    return embeddable, skipped
