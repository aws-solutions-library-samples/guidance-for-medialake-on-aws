"""Deterministic voiceprint fallback linking of unlinked speakers.

Pure functions over plain dicts/lists. No AWS, no middleware, no model, no I/O — the handler
fetches the stitched document and the embeddings and hands them here. The distance convention
is kept identical to ``cluster-speakers``: cosine similarity on L2-normalised vectors, and a
pair is accepted when the similarity is at or above the threshold.

WHAT IT DOES

A stitched ``speech-transcript.v1`` document may carry speakers that overlap co-occurrence
could not link across windows (``link_method: none``) — typically someone who reappears after
an hour and never speaks inside a window overlap. This module takes the voiceprints of the
``voiceprint_utterances`` the stitch node emitted and, for each unlinked local speaker,
matches its centroid against the centroids of the already-global speakers computed over their
member natives in OTHER windows. The best match at or above ``similarity_threshold`` relabels
the unlinked speaker to that global (``link_method: voiceprint``); a same-window match is never
allowed (MOSS already says two natives of one window are different people). The document's
``speaker_scope`` is recomputed and the speakers relabelled to contiguous ``SPEAKER_xx``.

"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

__all__ = [
    "LinkParams",
    "VoiceprintLinkError",
    "relink_by_voiceprint",
    "cosine_similarity",
    "centroid",
]


class VoiceprintLinkError(ValueError):
    """The inputs cannot be relinked (malformed transcript or embeddings)."""


@dataclass(frozen=True)
class LinkParams:
    """Tunables, defaulted to the template's values."""

    #: Accept a voiceprint link at or above this cosine similarity on L2-normalised vectors.
    #: 0.6 matches cluster-speakers' convention (it clusters below a cosine DISTANCE of ~0.4,
    #: i.e. a similarity of ~0.6); staying consistent keeps the two speaker-identity paths
    #: from disagreeing about whether two voices are the same person.
    similarity_threshold: float = 0.6

    def __post_init__(self) -> None:
        if not -1.0 <= self.similarity_threshold <= 1.0:
            raise VoiceprintLinkError("similarity_threshold must be in [-1, 1]")


# ---------------------------------------------------------------------------
# Vector maths (same convention as cluster-speakers)
# ---------------------------------------------------------------------------


def _normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm <= 1e-10:
        return list(vector)
    return [x / norm for x in vector]


def centroid(vectors: list[list[float]]) -> list[float]:
    """L2-normalised mean of L2-normalised vectors (a direction, like cluster-speakers)."""
    if not vectors:
        raise VoiceprintLinkError("cannot take a centroid of no vectors")
    normalised = [_normalise(v) for v in vectors]
    dim = len(normalised[0])
    acc = [0.0] * dim
    for v in normalised:
        if len(v) != dim:
            raise VoiceprintLinkError("embeddings have inconsistent dimensions")
        for i, x in enumerate(v):
            acc[i] += x
    mean = [x / len(normalised) for x in acc]
    return _normalise(mean)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity of two vectors, in ``[-1, 1]`` (0.0 for a zero vector)."""
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na <= 1e-10 or nb <= 1e-10:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return max(-1.0, min(1.0, dot / (na * nb)))


# ---------------------------------------------------------------------------
# Index the embeddings by (window, native)
# ---------------------------------------------------------------------------


def _parse_utterance_id(uid: Any) -> tuple[int, str] | None:
    """A voiceprint utterance id is ``<window>:<native>:<n>`` (stitch node). Returns
    ``(window_index, native_speaker)`` or ``None`` when the id is not that shape."""
    if not isinstance(uid, str):
        return None
    parts = uid.split(":")
    if len(parts) != 3:
        return None
    try:
        window_index = int(parts[0])
    except ValueError:
        return None
    native = parts[1]
    if not native:
        return None
    return window_index, native


def _vectors_by_local_speaker(
    embeddings: list[dict[str, Any]],
) -> dict[tuple[int, str], list[list[float]]]:
    """Group embedding vectors by the (window, native) speaker their utterance id names."""
    grouped: dict[tuple[int, str], list[list[float]]] = {}
    for item in embeddings:
        if not isinstance(item, dict):
            continue
        key = _parse_utterance_id(item.get("id"))
        vector = item.get("embedding")
        if key is None or not isinstance(vector, list) or not vector:
            continue
        grouped.setdefault(key, []).append([float(x) for x in vector])
    return grouped


# ---------------------------------------------------------------------------
# Relink
# ---------------------------------------------------------------------------


def relink_by_voiceprint(
    document: dict[str, Any],
    embeddings: list[dict[str, Any]],
    params: LinkParams,
) -> dict[str, Any]:
    """Return a NEW relinked document plus the ``links`` list, or a pass-through result.

    The input ``document`` is never mutated. The result dict carries the rewritten
    ``document`` and the derived I4 fields (``sentences``, ``voiceprint_utterances`` echoed
    through, ``seams``, ``warnings``, ``speaker_scope``, ``speaker_count``, ``links``).
    """
    import copy

    doc = copy.deepcopy(document)
    speakers = doc.get("speakers")
    if not isinstance(speakers, list):
        raise VoiceprintLinkError("document has no speakers array")

    unlinked = [s for s in speakers if isinstance(s, dict) and s.get("link_method") == "none"]
    vectors = _vectors_by_local_speaker(embeddings)

    links: list[dict[str, Any]] = []
    if not unlinked or not vectors:
        # Nothing to resolve, or no embeddings: pass the document through unchanged.
        return _result(doc, links)

    # A global speaker's member (window, native) keys: for an already-linked speaker these
    # are every segment's (window_index, native_speaker) carrying that speaker_id; for an
    # unlinked one it is just its own.
    members = _speaker_members(doc)

    # Candidates a still-unlinked speaker may join: every linked global, then each unlinked
    # speaker that found no match (so two unlinked speakers of different windows — the same
    # person, never inside an overlap — can still be joined). Each candidate carries the
    # windows and vectors of everything merged into it so far.
    candidates: dict[str, dict[str, Any]] = {}
    for speaker in speakers:
        label = speaker.get("speaker_id")
        if speaker.get("link_method") == "none":
            continue
        keys = members.get(label, [])
        member_vectors = _member_vectors(keys, vectors)
        if member_vectors:
            candidates[label] = {"windows": {k[0] for k in keys}, "vectors": member_vectors}

    # Map old unlinked label -> chosen target label.
    relabel: dict[str, str] = {}
    for speaker in unlinked:
        label = speaker.get("speaker_id")
        own_keys = members.get(label, [])
        own_windows = {k[0] for k in own_keys}
        own_vectors = _member_vectors(own_keys, vectors)
        if not own_vectors:
            continue
        local_centroid = centroid(own_vectors)

        best_label = None
        best_sim = params.similarity_threshold
        for target_label, candidate in candidates.items():
            # Never join a speaker that already speaks in any of this speaker's windows:
            # MOSS labelled them differently within one call, so they are different people.
            if candidate["windows"] & own_windows:
                continue
            sim = cosine_similarity(local_centroid, centroid(candidate["vectors"]))
            if sim >= best_sim:
                best_sim = sim
                best_label = target_label
        if best_label is None:
            candidates[label] = {"windows": set(own_windows), "vectors": list(own_vectors)}
            continue

        relabel[label] = best_label
        candidates[best_label]["windows"] |= own_windows
        candidates[best_label]["vectors"].extend(own_vectors)
        for window_index, native in own_keys:
            links.append(
                {
                    "window_index": window_index,
                    "native_speaker": native,
                    "speaker_id": best_label,
                    "method": "voiceprint",
                    "similarity": round(best_sim, 6),
                }
            )

    if not relabel:
        return _result(doc, links)

    # A previously unlinked speaker that absorbed another is now linked by voiceprint.
    targets = set(relabel.values())
    for speaker in doc["speakers"]:
        if (
            isinstance(speaker, dict)
            and speaker.get("speaker_id") in targets
            and speaker.get("link_method") == "none"
        ):
            speaker["link_method"] = "voiceprint"

    _apply_relabel(doc, relabel)
    _relabel_contiguous(doc)
    _recompute_scope(doc)
    # Links name the label before contiguous relabelling; restate them in the final labels.
    final = _final_labels(doc, links)
    for link in links:
        link["speaker_id"] = final.get(
            (link["window_index"], link["native_speaker"]), link["speaker_id"]
        )
    return _result(doc, links)


def _final_labels(doc: dict[str, Any], links: list[dict[str, Any]]) -> dict[tuple[int, str], str]:
    """(window_index, native_speaker) -> the speaker_id it carries in the final document."""
    wanted = {(link["window_index"], link["native_speaker"]) for link in links}
    out: dict[tuple[int, str], str] = {}
    for seg in doc.get("segments", []):
        if not isinstance(seg, dict) or seg.get("window_index") is None:
            continue
        key = (int(seg["window_index"]), str(seg.get("native_speaker")))
        if key in wanted and seg.get("speaker_id"):
            out.setdefault(key, seg["speaker_id"])
    return out


def _speaker_members(doc: dict[str, Any]) -> dict[str, list[tuple[int, str]]]:
    """Each global speaker label -> its distinct (window_index, native_speaker) member keys."""
    members: dict[str, list[tuple[int, str]]] = {}
    for seg in doc.get("segments", []):
        if not isinstance(seg, dict):
            continue
        label = seg.get("speaker_id")
        native = seg.get("native_speaker")
        window_index = seg.get("window_index")
        if not label or native is None or window_index is None:
            continue
        key = (int(window_index), str(native))
        bucket = members.setdefault(label, [])
        if key not in bucket:
            bucket.append(key)
    return members


def _member_vectors(
    keys: list[tuple[int, str]], vectors: dict[tuple[int, str], list[list[float]]]
) -> list[list[float]]:
    out: list[list[float]] = []
    for key in keys:
        out.extend(vectors.get(key, []))
    return out


def _apply_relabel(doc: dict[str, Any], relabel: dict[str, str]) -> None:
    """Fold each relinked label into its chosen global, in segments, activity and speakers."""
    for seg in doc.get("segments", []):
        if isinstance(seg, dict) and seg.get("speaker_id") in relabel:
            seg["speaker_id"] = relabel[seg["speaker_id"]]
            seg["speaker_source"] = "voiceprint_link"
    for act in doc.get("speaker_activity", []):
        if isinstance(act, dict) and act.get("speaker_id") in relabel:
            act["speaker_id"] = relabel[act["speaker_id"]]

    # Drop the now-merged unlinked speaker rows; their segments now carry the target label.
    survivors: list[dict[str, Any]] = [
        speaker
        for speaker in doc.get("speakers", [])
        if isinstance(speaker, dict) and speaker.get("speaker_id") not in relabel
    ]
    doc["speakers"] = survivors


def _relabel_contiguous(doc: dict[str, Any]) -> None:
    """Relabel speaker ids to contiguous SPEAKER_xx by first appearance in segment order."""
    order: list[str] = []
    for seg in doc.get("segments", []):
        label = seg.get("speaker_id") if isinstance(seg, dict) else None
        if label and label not in order:
            order.append(label)
    mapping = {old: f"SPEAKER_{i:02d}" for i, old in enumerate(order)}
    for seg in doc.get("segments", []):
        if isinstance(seg, dict) and seg.get("speaker_id") in mapping:
            seg["speaker_id"] = mapping[seg["speaker_id"]]
    for act in doc.get("speaker_activity", []):
        if isinstance(act, dict) and act.get("speaker_id") in mapping:
            act["speaker_id"] = mapping[act["speaker_id"]]
    speakers = []
    for speaker in doc.get("speakers", []):
        if isinstance(speaker, dict) and speaker.get("speaker_id") in mapping:
            speaker = {**speaker, "speaker_id": mapping[speaker["speaker_id"]]}
        speakers.append(speaker)
    # Keep the speakers ordered by the new contiguous ordinal.
    speakers.sort(
        key=lambda s: (
            int(str(s.get("speaker_id", "SPEAKER_99")).split("_")[1]) if isinstance(s, dict) else 99
        )
    )
    doc["speakers"] = speakers


def _recompute_scope(doc: dict[str, Any]) -> None:
    has_unlinked = any(
        isinstance(s, dict) and s.get("link_method") == "none" for s in doc.get("speakers", [])
    )
    doc["speaker_scope"] = "window_partial" if has_unlinked else "asset"


def _result(doc: dict[str, Any], links: list[dict[str, Any]]) -> dict[str, Any]:
    speakers = [s for s in doc.get("speakers", []) if isinstance(s, dict)]
    return {
        "document": doc,
        "links": links,
        "sentences": _sentences(doc.get("segments", [])),
        "seams": doc.get("seams", []),
        "warnings": doc.get("warnings", []),
        "speaker_scope": doc.get("speaker_scope"),
        "speaker_count": len(speakers),
        "language": doc.get("language"),
        "duration_seconds": doc.get("duration_seconds"),
        "status": doc.get("status"),
        "incomplete_reason": doc.get("incomplete_reason"),
    }


def _sentences(segments: list[Any]) -> list[dict[str, Any]]:
    rows = []
    for index, seg in enumerate(segments):
        if not isinstance(seg, dict):
            continue
        rows.append(
            {
                "id": index,
                "text": seg.get("text", ""),
                "start": seg.get("start"),
                "end": seg.get("end"),
                "confidence": None,
                "speaker_id": seg.get("speaker_id") or "",
            }
        )
    return rows
