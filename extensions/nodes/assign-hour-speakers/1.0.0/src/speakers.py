"""Hour-wide speakers of a live hour — the pure rules.

A live hour is transcribed window by window, and Transcribe numbers each window's speakers
from ``spk_0``, so the transcript's speaker ids (``w03_spk_1``) only mean something inside
one window. This module turns them into hour speakers (``H1``, ``H2``, …) that keep one id
for one voice over the whole hour.

**Modes** (chosen from the tenant's voiceprint switch):

* ``voiceprint`` (switch ``hour_only`` or ``persistent``): each new local speaker's
  centroid of sentence voiceprints is compared with the hour speakers' centroids (cosine
  on L2-normalised vectors). Assignment inside one window is one-to-one: two speakers of
  one window are never one hour speaker, because diarization already says they differ. A
  match takes that hour speaker and moves its centroid as a running mean; no match mints a
  new one. Two hour speakers whose centroids converge, and that never spoke in the same
  window, merge (the higher id into the lower), unless the hour already knows them to be
  two people (different card or confirmed names, or different bound persons): voice
  alone never overrides name evidence, so such a merge is refused and reported.
* ``model_hint`` (switch ``off``): no voiceprint. Local speakers the hour already mapped
  are relabelled to their hour speaker, and the live prompt is told the hour speakers'
  names and recent lines so it can return a ``speaker_map`` for the new window, which the
  reconcile step applies when it is one-to-one.
* ``window``: the window ids are the hour ids (the transcript as it is).

**Global speakers** (1.1.0). Under the switch ``persistent`` each hour
speaker with enough speech is resolved against the tenant's voice registry. The state
keeps an ``assignment_id`` (minted with the state, so an ``H`` reused after a reset is a
different key to the registry), each speaker's clean-speech time (``speech_ms``) and the
registry's latest answer (``global``). :func:`resolve_request` decides whether a run
calls the registry and builds the request; :func:`apply_resolve` folds the answer in.

No clock and no I/O, so the thresholds are testable without a pipeline.
"""

from __future__ import annotations

import json
import math
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

MODES = ("voiceprint", "model_hint", "window")
SWITCH_VALUES = ("off", "hour_only", "persistent")

#: Same voice inside one hour: ``link-speakers-by-voiceprint``'s default threshold.
DEFAULT_SIMILARITY = 0.6
#: Two established hour speakers merge only when their centroids are this close. Stricter
#: than a first assignment, because a merge rewrites everything both already said.
DEFAULT_MERGE_SIMILARITY = 0.75
#: Clean audio a voiceprint needs to be kept as one of a speaker's best (and stored).
DEFAULT_STORE_MIN_SECONDS = 2.0
#: Best voiceprints kept per hour speaker: the store's per-hour selection and the probes.
BEST_PER_SPEAKER = 3
#: Sentences a speaker needs before it is matched across hours.
PROBES_PER_SPEAKER = 3
#: Decimal places a stored vector keeps (the step state stays well under its 1 MiB).
VECTOR_DECIMALS = 6
STATE_SCHEMA = "hour-speakers/2"
#: The 1.0.0 state an hour in flight at the upgrade still carries; read as version 2.
LEGACY_STATE_SCHEMA = "hour-speakers/1"
#: Clean speech an hour speaker needs before the registry resolves it (record).
GLOBAL_MIN_SPEECH_MS = 6000
#: New clean sentences since its last contribution before a resolved speaker is re-sent.
GLOBAL_RESEND_SENTENCES = 3
#: Hour speakers one resolve call may ask to resolve (the registry's limit).
GLOBAL_MAX_RESOLVE = 50

_WINDOW = re.compile(r"^(w\d+)_")


def speaker_mode(configured: str, switch: str) -> str:
    """The mode to run: ``auto`` follows the switch; nothing exceeds it.

    ``off`` gives ``model_hint`` (no voiceprint is computed at all); ``hour_only`` and
    ``persistent`` give ``voiceprint``. An explicit ``voiceprint`` under ``off`` is
    narrowed to ``model_hint``, because the switch is the tenant's decision about
    biometric processing and a pipeline setting cannot widen it.
    """
    switch = switch if switch in SWITCH_VALUES else "off"
    configured = (configured or "auto").strip()
    if configured == "auto":
        return "model_hint" if switch == "off" else "voiceprint"
    if configured not in MODES:
        raise ValueError(f"speakers must be auto or one of {list(MODES)}; got {configured!r}")
    if configured == "voiceprint" and switch == "off":
        return "model_hint"
    return configured


def window_of(local: str) -> str:
    """``w03`` for ``w03_spk_1``; the id itself for a label with no window prefix."""
    m = _WINDOW.match(local or "")
    return m.group(1) if m else (local or "")


def parse_ms(value: Any) -> int | None:
    """``hh:mm:ss(.sss)`` or seconds as ms; ``None`` when it does not parse."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    parts = text.split(":")
    try:
        if len(parts) == 3:
            seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        else:
            seconds = float(text)
    except ValueError:
        return None
    return round(seconds * 1000) if seconds == seconds else None


def load_cues(transcript: Any) -> list[dict[str, Any]]:
    """The prompt cues (``prepare``'s ``transcript``, a JSON string or a list)."""
    if isinstance(transcript, str):
        transcript = json.loads(transcript) if transcript.strip() else []
    return [c for c in transcript or [] if isinstance(c, dict)]


# ---------------------------------------------------------------- utterances


def new_utterances(
    cues: list[dict[str, Any]], from_ms: int, *, limit: int = 200
) -> list[dict[str, Any]]:
    """The cues of the new stretch as utterances to voiceprint, times relative to it.

    A cue is the unit (one speaker's sentence or turn as Transcribe cut it). At most
    ``limit`` (the voiceprint request's cap), longest first when more qualify, returned
    in time order so ids stay stable across a re-run.
    """
    rows: list[dict[str, Any]] = []
    for cue in cues:
        start, end = parse_ms(cue.get("start_time")), parse_ms(cue.get("end_time"))
        speaker = str(cue.get("speaker_id") or "")
        if start is None or end is None or end <= start or start < from_ms or not speaker:
            continue
        rows.append({"speaker_id": speaker, "start_ms": start, "end_ms": end})
    if len(rows) > limit:
        rows = sorted(rows, key=lambda r: (-(r["end_ms"] - r["start_ms"]), r["start_ms"]))[:limit]
    rows.sort(key=lambda r: (r["start_ms"], r["speaker_id"]))
    for row in rows:
        row["id"] = f"u{row['start_ms']}_{row['speaker_id']}"
        row["start"] = round((row["start_ms"] - from_ms) / 1000.0, 3)
        row["end"] = round((row["end_ms"] - from_ms) / 1000.0, 3)
    return rows


# ---------------------------------------------------------------- vectors


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm > 0 else list(vector)


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def _mean(vectors: list[list[float]]) -> list[float]:
    width = len(vectors[0])
    return [sum(v[i] for v in vectors) / len(vectors) for i in range(width)]


def _rounded(vector: list[float]) -> list[float]:
    return [round(float(x), VECTOR_DECIMALS) for x in vector]


def vector_key(asset_id: str, start_ms: int, end_ms: int) -> str:
    """The key ``store-embeddings`` builds for a keyless speaker voiceprint of the hour.

    ``{asset}#seg:{start}-{end}#opt:speaker`` (``store-embeddings``' ``vector_key`` with
    no representation): the key starts with the hour asset id, so asset deletion finds
    it by prefix, and a re-run of the same sentence overwrites it.
    """
    return f"{asset_id}#seg:{int(start_ms)}-{int(end_ms)}#opt:speaker"


# ---------------------------------------------------------------- state


def new_assignment_id() -> str:
    """16 random lowercase hex characters: one per step state (record)."""
    return secrets.token_hex(8)


def blank_state(first_number: int = 1) -> dict[str, Any]:
    return {
        "schema": STATE_SCHEMA,
        "assignment_id": new_assignment_id(),
        "next": max(1, int(first_number)),
        "centroids": {},
        "counts": {},
        "speech_ms": {},
        "locals": {},
        "windows": {},
        "best": {},
        "merged": {},
        "global": {},
        "pending_merges": [],
    }


def migrate(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """A 1.0.0 state read as version 2: a new assignment id, no global ids, no speech time.

    Its speakers resolve once they have spoken :data:`GLOBAL_MIN_SPEECH_MS` of new clean
    speech. A state of an unknown schema is returned unchanged (the caller resets it).
    """
    if not state:
        return state
    state = json.loads(json.dumps(state))
    if state.get("schema") == LEGACY_STATE_SCHEMA:
        state["schema"] = STATE_SCHEMA
        state["assignment_id"] = new_assignment_id()
        state["global"] = {}
        state["speech_ms"] = {}
        state["pending_merges"] = []
    return state


def first_number(hour_speakers: dict[str, Any] | None) -> int:
    """One above the highest ``H`` the hour document already shows (a reset never reuses one)."""
    highest = 0
    for key in hour_speakers or {}:
        m = re.match(r"^H(\d+)$", str(key))
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def resolve(state: dict[str, Any], speaker: str) -> str:
    """The hour speaker a local or hour id stands for now (locals, then merges)."""
    current = (state.get("locals") or {}).get(speaker, speaker)
    merged = state.get("merged") or {}
    seen: set[str] = set()
    while current in merged and current not in seen:
        seen.add(current)
        current = merged[current]
    return current


@dataclass
class Assignment:
    """One run's result."""

    state: dict[str, Any]
    speaker_map: dict[str, str] = field(default_factory=dict)
    merges: list[dict[str, Any]] = field(default_factory=list)
    new_speakers: list[str] = field(default_factory=list)
    unvoiced: list[str] = field(default_factory=list)
    refused_merges: list[dict[str, Any]] = field(default_factory=list)


def _mint(state: dict[str, Any]) -> str:
    number = int(state.get("next") or 1)
    state["next"] = number + 1
    return f"H{number}"


def _h_number(speaker: str) -> int:
    try:
        return int(speaker[1:])
    except ValueError:
        return 10**9


def _keep_best(
    state: dict[str, Any], speaker: str, rows: list[dict[str, Any]], store_min_seconds: float
) -> None:
    best = list((state.get("best") or {}).get(speaker) or [])
    by_id = {str(r["id"]): r for r in best}
    for row in rows:
        retained = float(row.get("retained_sec") or 0.0)
        if retained < store_min_seconds or row.get("quality", "high") != "high":
            continue
        by_id[str(row["id"])] = {
            "id": str(row["id"]),
            "start_ms": int(row["start_ms"]),
            "end_ms": int(row["end_ms"]),
            "retained_sec": round(retained, 3),
            "vector": _rounded(row["embedding"]),
        }
    ranked = sorted(by_id.values(), key=lambda r: (-float(r["retained_sec"]), r["id"]))
    state.setdefault("best", {})[speaker] = ranked[:BEST_PER_SPEAKER]


def assign(
    state: dict[str, Any] | None,
    embedded: list[dict[str, Any]],
    locals_seen: list[str],
    *,
    similarity: float = DEFAULT_SIMILARITY,
    merge_similarity: float = DEFAULT_MERGE_SIMILARITY,
    store_min_seconds: float = DEFAULT_STORE_MIN_SECONDS,
    identities: dict[str, dict[str, str]] | None = None,
    first_number: int = 1,
) -> Assignment:
    """Assign this run's local speakers to hour speakers (mode ``voiceprint``).

    ``embedded``: ``{id, speaker_id (local), start_ms, end_ms, embedding, retained_sec,
    quality}`` per voiceprinted sentence of the new stretch. ``locals_seen``: every local
    speaker in the tail, so one with no voiceprint (too little clean audio) still gets an
    hour id. ``identities``: :func:`identities` of the hour document, so voice never merges
    two speakers the hour already knows to be different people. Pure: returns the next
    state.
    """
    state = json.loads(json.dumps(state)) if state else blank_state(first_number)
    for key, value in blank_state().items():
        state.setdefault(key, value)
    result = Assignment(state=state)

    rows_by_local: dict[str, list[dict[str, Any]]] = {}
    for row in embedded:
        vector = row.get("embedding")
        if not isinstance(vector, list) or not vector:
            continue
        rows_by_local.setdefault(str(row["speaker_id"]), []).append(row)

    centroids: dict[str, list[float]] = state["centroids"]
    counts: dict[str, int] = state["counts"]
    windows: dict[str, list[str]] = state["windows"]

    speech: dict[str, int] = state["speech_ms"]

    def local_centroid(local: str) -> tuple[list[float] | None, int]:
        clean = [
            normalize(r["embedding"])
            for r in rows_by_local.get(local, [])
            if r.get("quality", "high") == "high"
        ]
        return (normalize(_mean(clean)), len(clean)) if clean else (None, 0)

    def local_speech_ms(local: str) -> int:
        return sum(
            max(0, int(r.get("end_ms") or 0) - int(r.get("start_ms") or 0))
            for r in rows_by_local.get(local, [])
            if r.get("quality", "high") == "high"
        )

    def absorb(speaker: str, centroid: list[float] | None, count: int, local: str) -> None:
        if centroid is not None and count:
            old = centroids.get(speaker)
            n = int(counts.get(speaker) or 0)
            if old is None or n == 0:
                centroids[speaker] = _rounded(centroid)
            else:
                mixed = [
                    (o * n + c * count) / (n + count) for o, c in zip(old, centroid, strict=True)
                ]
                centroids[speaker] = _rounded(normalize(mixed))
            counts[speaker] = n + count
            speech[speaker] = int(speech.get(speaker) or 0) + local_speech_ms(local)
        window = window_of(local)
        if window not in (windows.get(speaker) or []):
            windows.setdefault(speaker, []).append(window)
        _keep_best(state, speaker, rows_by_local.get(local, []), store_min_seconds)

    by_window: dict[str, list[str]] = {}
    for local in sorted(set(locals_seen) | set(rows_by_local)):
        by_window.setdefault(window_of(local), []).append(local)

    for window in sorted(by_window):
        locals_here = by_window[window]
        used = {resolve(state, loc) for loc in locals_here if loc in state["locals"]}
        # Speakers already mapped keep their hour speaker and feed its centroid.
        for local in locals_here:
            if local in state["locals"]:
                centroid, count = local_centroid(local)
                absorb(resolve(state, local), centroid, count, local)
        pending = [loc for loc in locals_here if loc not in state["locals"]]
        scored: list[tuple[float, str, str]] = []
        voiced: dict[str, tuple[list[float], int]] = {}
        for local in pending:
            centroid, count = local_centroid(local)
            if centroid is None:
                continue
            voiced[local] = (centroid, count)
            for speaker, other in centroids.items():
                if speaker in used or speaker in (state.get("merged") or {}):
                    continue
                if window in (windows.get(speaker) or []):
                    continue
                score = cosine(centroid, other)
                if score >= similarity:
                    scored.append((score, local, speaker))
        taken_locals: set[str] = set()
        taken_speakers: set[str] = set(used)
        for _score, local, speaker in sorted(scored, key=lambda s: (-s[0], s[1], s[2])):
            if local in taken_locals or speaker in taken_speakers:
                continue
            taken_locals.add(local)
            taken_speakers.add(speaker)
            state["locals"][local] = speaker
            absorb(speaker, *voiced[local], local)
        for local in pending:
            if local in taken_locals:
                continue
            speaker = _mint(state)
            state["locals"][local] = speaker
            result.new_speakers.append(speaker)
            if local in voiced:
                absorb(speaker, *voiced[local], local)
            else:
                result.unvoiced.append(local)
                absorb(speaker, None, 0, local)

    result.merges, result.refused_merges = _merge_converged(
        state, merge_similarity, store_min_seconds, identities or {}
    )
    result.speaker_map = {loc: resolve(state, loc) for loc in sorted(state["locals"])}
    return result


def _fold(name: Any) -> str:
    return str(name or "").strip().casefold()


def identities(hour: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Who the hour document says each hour speaker is: ``{H: {name?, entity_id?}}``.

    ``name`` is name evidence only (``name_source`` ``own_turn`` or ``confirmed``, folded);
    ``entity_id`` is the speaker's bound person (its record, else its voice tag, card or
    voice). A speaker the hour knows nothing about is absent.
    """
    tags = (hour.get("voice") or {}).get("tags") or {}
    out: dict[str, dict[str, str]] = {}
    for speaker, record in (hour.get("speakers") or {}).items():
        record = record if isinstance(record, dict) else {}
        tag = tags.get(speaker) if isinstance(tags.get(speaker), dict) else {}
        known: dict[str, str] = {}
        if record.get("name_source") in ("own_turn", "confirmed") and _fold(record.get("name")):
            known["name"] = _fold(record.get("name"))
        entity_id = str(record.get("entity_id") or tag.get("entity_id") or "")
        if entity_id:
            known["entity_id"] = entity_id
        if known:
            out[str(speaker)] = known
    return out


def identity_conflict(a: dict[str, str] | None, b: dict[str, str] | None) -> str:
    """Why two hour speakers are known to be different people, or ``""``.

    ``names_differ``: both carry name evidence that folds differently. ``people_differ``:
    both are bound to different persons. A merge by voice alone never overrides either.
    """
    a, b = a or {}, b or {}
    if a.get("name") and b.get("name") and a["name"] != b["name"]:
        return "names_differ"
    if a.get("entity_id") and b.get("entity_id") and a["entity_id"] != b["entity_id"]:
        return "people_differ"
    return ""


def _merge_converged(
    state: dict[str, Any],
    merge_similarity: float,
    store_min_seconds: float,
    known: dict[str, dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge hour speakers whose centroids converged and that never shared a window.

    A pair the hour document knows to be two people (:func:`identity_conflict`) is never
    merged, however close the voices: it is returned as refused, and the next closest pair
    is tried. The survivor takes the identity of the speaker it absorbs when it had none,
    so a later merge in the same run is checked against both.
    """
    merges: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    blocked: set[tuple[str, str]] = set()
    known = {k: dict(v) for k, v in known.items()}
    centroids: dict[str, list[float]] = state["centroids"]
    while True:
        best: tuple[float, str, str] | None = None
        live = sorted((s for s in centroids if s not in state["merged"]), key=_h_number)
        for i, a in enumerate(live):
            for b in live[i + 1 :]:
                if (a, b) in blocked:
                    continue
                if set(state["windows"].get(a) or []) & set(state["windows"].get(b) or []):
                    continue
                score = cosine(centroids[a], centroids[b])
                if score < merge_similarity or (best is not None and score <= best[0]):
                    continue
                reason = identity_conflict(known.get(a), known.get(b))
                if reason:
                    blocked.add((a, b))
                    refused.append({"a": a, "b": b, "score": round(score, 4), "reason": reason})
                    continue
                best = (score, a, b)
        if best is None:
            return merges, refused
        score, keep, gone = best
        if gone in known:
            for key, value in known.pop(gone).items():
                known.setdefault(keep, {}).setdefault(key, value)
        n_keep = int(state["counts"].get(keep) or 0)
        n_gone = int(state["counts"].get(gone) or 0)
        total = max(1, n_keep + n_gone)
        mixed = [
            (x * n_keep + y * n_gone) / total
            for x, y in zip(centroids[keep], centroids[gone], strict=True)
        ]
        centroids[keep] = _rounded(normalize(mixed))
        state["counts"][keep] = n_keep + n_gone
        speech = state.setdefault("speech_ms", {})
        speech[keep] = int(speech.get(keep) or 0) + int(speech.pop(gone, 0) or 0)
        centroids.pop(gone, None)
        state["counts"].pop(gone, None)
        state["windows"][keep] = sorted(
            set(state["windows"].get(keep) or []) | set(state["windows"].pop(gone, []) or [])
        )
        rows = [
            {**r, "embedding": r["vector"], "quality": "high"}
            for r in (state["best"].get(keep) or []) + (state["best"].pop(gone, []) or [])
        ]
        state["best"][keep] = []
        _keep_best(state, keep, rows, store_min_seconds)
        state["merged"][gone] = keep
        merges.append({"from": gone, "into": keep, "score": round(score, 4)})
        # The registry hears of an in-hour merge that involves a resolved speaker, so its
        # clusters merge too (or the refusal becomes a proposal).
        known_global = state.get("global") or {}
        if gone in known_global or keep in known_global:
            state.setdefault("pending_merges", []).append({"from": gone, "into": keep})


# ---------------------------------------------------------------- relabelling


def relabel_cues(cues: list[dict[str, Any]], mapping: dict[str, str]) -> list[dict[str, Any]]:
    return [{**c, "speaker_id": mapping.get(str(c.get("speaker_id") or ""), c.get("speaker_id"))}
            for c in cues]  # fmt: skip


def relabel_rows(rows: Any, mapping: dict[str, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        speaker = str(row.get("speaker_id") or "")
        out.append({**row, "speaker_id": mapping.get(speaker, row.get("speaker_id"))})
    return out


# ---------------------------------------------------------------- model_hint


def hint_map(hour_speakers: dict[str, Any]) -> dict[str, str]:
    """Local id -> hour speaker, from the ``locals`` the reconcile step records."""
    mapping: dict[str, str] = {}
    for speaker, record in (hour_speakers or {}).items():
        if not isinstance(record, dict):
            continue
        for local in record.get("locals") or []:
            mapping[str(local)] = str(speaker)
    return mapping


def hint_slot(
    hour_speakers: dict[str, Any], cues: list[dict[str, Any]], *, recent: int = 2
) -> list[dict[str, Any]]:
    """The prompt's ``hour_speakers`` with ``hour_speaker`` ids and recent lines.

    The live prompt returns a ``speaker_map`` only when ``hour_speakers`` carries
    ``hour_speaker`` ids, naming which known speaker a new window's speaker is.
    """
    lines: dict[str, list[str]] = {}
    for cue in cues:
        lines.setdefault(str(cue.get("speaker_id") or ""), []).append(str(cue.get("text") or ""))
    out: list[dict[str, Any]] = []
    for speaker, record in sorted((hour_speakers or {}).items()):
        if not isinstance(record, dict):
            continue
        entry = {
            "speaker_id": speaker,
            "hour_speaker": speaker,
            "name": record.get("name"),
            "role": record.get("role"),
            "affiliation": record.get("affiliation"),
            "recent_lines": [t for t in lines.get(speaker, []) if t][-recent:],
        }
        if entry["name"] or entry["recent_lines"]:
            out.append(entry)
    return out


# ---------------------------------------------------------------- persistent


def candidates(state: dict[str, Any], asset_id: str) -> dict[str, list[dict[str, Any]]]:
    """Per hour speaker, its best voiceprints with the key ``store-embeddings`` will build."""
    out: dict[str, list[dict[str, Any]]] = {}
    for speaker, rows in sorted((state.get("best") or {}).items()):
        if speaker in (state.get("merged") or {}) or not rows:
            continue
        out[speaker] = [
            {
                "key": vector_key(asset_id, r["start_ms"], r["end_ms"]),
                "sentence_id": r["id"],
                "start_ms": r["start_ms"],
                "end_ms": r["end_ms"],
                "retained_sec": r["retained_sec"],
                "vector": r["vector"],
            }
            for r in rows
        ]
    return out


def probes(
    state: dict[str, Any], tagged: set[str], *, per_speaker: int = PROBES_PER_SPEAKER
) -> list[dict[str, Any]]:
    """The sentences to match across hours: untagged speakers with enough clean audio."""
    out: list[dict[str, Any]] = []
    for speaker, rows in sorted((state.get("best") or {}).items()):
        if speaker in tagged or speaker in (state.get("merged") or {}):
            continue
        if len(rows or []) < per_speaker:
            continue
        for row in rows[:per_speaker]:
            out.append({"speaker_id": speaker, "sentence_id": row["id"], "vector": row["vector"]})
    return out


def vote(
    sentence_hits: list[tuple[str, list[dict[str, Any]]]],
    holders: dict[str, str],
    *,
    asset_id: str,
    min_score: float,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Votes per hour speaker per PERSON, not per vector.

    ``sentence_hits``: ``(speaker, hits)`` per probe sentence. ``holders``: vector key ->
    the person whose ``voice`` evidence holds it; a vector nobody holds never votes (it is
    unbound, so no name evidence stands behind it). Each sentence gives a person at most
    one vote, scored by its best hit for that person. Hits on this hour's own vectors and
    hits below ``min_score`` are dropped.
    """
    per: dict[str, dict[str, dict[str, Any]]] = {}
    for speaker, hits in sentence_hits:
        best: dict[str, float] = {}
        for hit in hits:
            if str(hit.get("assetId") or "") == asset_id:
                continue
            try:
                score = float(hit.get("score"))
            except (TypeError, ValueError):
                continue
            if score < min_score:
                continue
            person = holders.get(str(hit.get("key") or ""))
            if not person:
                continue
            best[person] = max(score, best.get(person, -1.0))
        bucket = per.setdefault(speaker, {})
        for person, score in best.items():
            entry = bucket.setdefault(person, {"entity_id": person, "votes": 0, "scores": []})
            entry["votes"] += 1
            entry["scores"].append(round(score, 6))
    return per


# ---------------------------------------------------------------- global speakers


def _window_ordinals(windows: list[str]) -> list[int]:
    """``["w03", "w07"]`` as ``[3, 7]`` (the registry's window ordinals)."""
    out: set[int] = set()
    for window in windows or []:
        m = re.match(r"^w(\d+)$", str(window))
        if m and int(m.group(1)) >= 1:
            out.add(int(m.group(1)))
    return sorted(out)


def resolve_identity(hour: dict[str, Any], speaker: str) -> dict[str, str] | None:
    """What the hour says one hour speaker is, as NAME EVIDENCE only (record).

    ``own_turn`` and ``confirmed`` names, and a person bound by a card or a confirmation.
    A spoken name and a person matched by voice are never sent: a voice match must not
    carry a name onward to another voice (rule 3).
    """
    record = (hour.get("speakers") or {}).get(speaker)
    record = record if isinstance(record, dict) else {}
    tag = ((hour.get("voice") or {}).get("tags") or {}).get(speaker)
    tag = tag if isinstance(tag, dict) else {}
    out: dict[str, str] = {}
    source = str(record.get("name_source") or "")
    if source in ("own_turn", "confirmed") and str(record.get("name") or "").strip():
        out["name"] = str(record["name"]).strip()[:256]
        out["nameSource"] = source
        if record.get("entity_id"):
            out["personId"] = str(record["entity_id"])
    if "personId" not in out and tag.get("via") in ("card", "confirmed") and tag.get("entity_id"):
        out["personId"] = str(tag["entity_id"])
    return out or None


def _live_speakers(state: dict[str, Any]) -> list[str]:
    merged = state.get("merged") or {}
    return sorted((s for s in state.get("centroids") or {} if s not in merged), key=_h_number)


def resolve_request(
    state: dict[str, Any], hour: dict[str, Any], *, finalize: bool = False
) -> tuple[bool, dict[str, Any]]:
    """Whether this run calls the registry, and the request's speakers and merges.

    Called when (record): a speaker has enough speech and no global id; a resolved
    speaker grew by :data:`GLOBAL_RESEND_SENTENCES` clean sentences; two resolved
    speakers newly share a window; an in-hour merge involves a resolved speaker; or the
    hour finalizes. Every hour speaker with a window is listed, most with ``resolve:
    false``, so the registry's co-occurrence set stays current.
    """
    known = state.get("global") or {}
    counts = state.get("counts") or {}
    speech = state.get("speech_ms") or {}
    windows = state.get("windows") or {}
    centroids = state.get("centroids") or {}
    pending = [m for m in state.get("pending_merges") or [] if isinstance(m, dict)]
    live = _live_speakers(state)
    listed = list(dict.fromkeys(live + [m["from"] for m in pending] + [m["into"] for m in pending]))

    def ordinals(speaker: str) -> list[int]:
        own = _window_ordinals(windows.get(speaker) or [])
        if not own and speaker in (state.get("merged") or {}):
            own = _window_ordinals(windows.get(resolve(state, speaker)) or [])
        return own

    wants: list[tuple[int, str]] = []
    for speaker in live:
        sentences = int(counts.get(speaker) or 0)
        enough = (
            sentences >= PROBES_PER_SPEAKER
            and int(speech.get(speaker) or 0) >= GLOBAL_MIN_SPEECH_MS
        )
        if not enough or not centroids.get(speaker):
            continue
        entry = known.get(speaker)
        if (
            entry is None
            or finalize
            or sentences - int(entry.get("resolvedSentences") or 0) >= GLOBAL_RESEND_SENTENCES
        ):
            wants.append((sentences, speaker))
    wants.sort(key=lambda w: (-w[0], _h_number(w[1])))
    to_resolve = {speaker for _, speaker in wants[:GLOBAL_MAX_RESOLVE]}

    new_pair = False
    resolved = [s for s in live if s in known]
    for i, a in enumerate(resolved):
        for b in resolved[i + 1 :]:
            if set(ordinals(a)) & set(ordinals(b)) and b not in (known[a].get("coocSent") or []):
                new_pair = True

    speakers: list[dict[str, Any]] = []
    for speaker in listed:
        own = ordinals(speaker)
        if not own:
            continue
        entry: dict[str, Any] = {"hourSpeakerId": speaker, "windows": own[:200]}
        if speaker in to_resolve:
            entry.update(
                resolve=True,
                centroid=[float(x) for x in centroids[speaker]],
                sentences=int(counts.get(speaker) or 0),
                speechSeconds=round(int(speech.get(speaker) or 0) / 1000.0, 3),
            )
            identity = resolve_identity(hour, speaker)
            if identity:
                entry["identity"] = identity
        else:
            entry["resolve"] = False
        speakers.append(entry)
    listed_ids = {s["hourSpeakerId"] for s in speakers}
    merges = [
        {"from": m["from"], "into": m["into"]}
        for m in pending
        if m["from"] in listed_ids and m["into"] in listed_ids and m["from"] != m["into"]
    ][:50]
    should = bool(speakers) and bool(to_resolve or new_pair or merges or (finalize and known))
    return should, {"speakers": speakers[:200], "merges": merges}


def apply_resolve(state: dict[str, Any], request: dict[str, Any], answer: dict[str, Any]) -> None:
    """Fold the registry's answer into the state (pure, in place).

    A matched, minted or kept speaker records its global id, number, person and the
    clean sentences behind it; a deferred one stays as it was. Pairs of resolved
    speakers that share a window are remembered as sent, and the pending in-hour merges
    are cleared.
    """
    known = state.setdefault("global", {})
    counts = state.get("counts") or {}
    for result in answer.get("speakers") or []:
        if not isinstance(result, dict) or result.get("status") not in (
            "matched",
            "minted",
            "kept",
        ):
            continue
        speaker = str(result.get("hourSpeakerId") or "")
        if not speaker or not result.get("globalSpeakerId"):
            continue
        previous = known.get(speaker) or {}
        known[speaker] = {
            "globalSpeakerId": str(result["globalSpeakerId"]),
            "number": result.get("number"),
            "personId": result.get("personId"),
            "resolvedSentences": int(counts.get(speaker) or 0),
            "coocSent": list(previous.get("coocSent") or []),
        }
    by_speaker = {
        s["hourSpeakerId"]: set(s.get("windows") or []) for s in request.get("speakers") or []
    }
    resolved = [s for s in by_speaker if s in known]
    for a in resolved:
        sent = set(known[a].get("coocSent") or [])
        for b in resolved:
            if a != b and by_speaker[a] & by_speaker[b]:
                sent.add(b)
        known[a]["coocSent"] = sorted(sent, key=_h_number)
    merged_clusters = {
        str(m.get("from")): str(m.get("into"))
        for m in answer.get("merged") or []
        if isinstance(m, dict) and m.get("from") and m.get("into")
    }
    for entry in known.values():
        seen: set[str] = set()
        while (
            entry.get("globalSpeakerId") in merged_clusters and entry["globalSpeakerId"] not in seen
        ):
            seen.add(entry["globalSpeakerId"])
            entry["globalSpeakerId"] = merged_clusters[entry["globalSpeakerId"]]
    state["pending_merges"] = []


def global_speakers(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{H: {globalSpeakerId, number, personId}}`` for every hour speaker with a global id.

    A speaker merged away inside the hour answers its survivor's id.
    """
    known = state.get("global") or {}
    out: dict[str, dict[str, Any]] = {}
    speakers = set(known) | set(state.get("merged") or {})
    for speaker in sorted(speakers, key=_h_number):
        entry = known.get(speaker) or known.get(resolve(state, speaker))
        if not entry:
            continue
        out[speaker] = {
            "globalSpeakerId": entry.get("globalSpeakerId"),
            "number": entry.get("number"),
            "personId": entry.get("personId"),
        }
    return out
