"""The live hour's ``audio.speaker-turns`` lane — the pure rules (decision D17–).

The ``turns`` step writes one row per speaker turn of the hour so far, so the transcript
reader can show who is speaking without ever showing a window-scoped label
(``w03_spk_1``). Labels show as soon as they are known and are rewritten when a later
window merges, splits or renames a speaker: each run builds the rows the hour
should have now, compares them with the lane, and rewrites from the first row that
differs. ``audio.transcript`` is never written: it is the pipeline's own trigger.

**Who a cue's speaker is.** In ``voiceprint`` mode the cue's local id goes through
``assign``'s ``speaker_map`` to its hour speaker ``H{k}``. In ``model_hint`` mode it goes
through the hour's recorded ``locals`` joins to an hour-record key (or stays itself), and
in ``window`` mode it is itself; those keys are numbered by this step's own state, in
first-heard order, never reused, so a join leaves a gap and shifts no other number.

**Which name a turn shows** (record): a confirmation in the hour (``human``), the
speaker's own name card (``name_card``), the speaker's global voice cluster bound to a
person, sentence voice tag (``voice_match``), a spoken name
(``transcript_inference``), else nothing. Person-faces when the hour carries
``reconcile-live-partition`` 1.6.0's decision for the speaker (``decided``), the row takes
its person and ``nameSource`` (adding ``voice_face_match`` and ``face_match``), so the
lane, the participants and the appearance rows agree. ``speakerName`` is written only on a row with
no ``personId``, so erasure's ``personId`` redaction is complete; an erased person's row
falls to no name at all, never to their spoken name.

No clock and no I/O.
"""

from __future__ import annotations

from typing import Any

#: The ``turns`` step's own state document and its schema.
TURNS_DOC = "turns"
TURNS_SCHEMA = "speaker-turns/1"
#: ``update-asset-metadata``'s per-slice cap.
MAX_SLICE_ROWS = 1000

#: The hour document's ``name_source`` → the row's ``nameSource``.
_NAME_SOURCES = {
    "confirmed": "human",
    "own_turn": "name_card",
    "voice_match": "voice_match",
    "transcript": "transcript_inference",
    # 1.2.0 (person-faces): a speaker named through the on-screen face under the
    # co-occurrence rule, and one whose voice and face agree. reconcile-live-partition
    # 1.6.0's decision (``hour.speakers[H].decided``) writes them; :func:`_decided`.
    "face_match": "face_match",
    "voice_face_match": "voice_face_match",
}
#: The ``nameSource`` values a decision (``hour.speakers[H].decided``) may carry.
_DECIDED_SOURCES = frozenset(
    {"human", "name_card", "voice_face_match", "voice_match", "face_match", "transcript_inference"}
)
#: Decided sources whose name stands on a row with no person (a card or a confirmation not
#: resolved yet, a spoken name); a biometric source without a person names nobody.
_NAMED_WITHOUT_PERSON = frozenset({"human", "name_card", "transcript_inference"})
#: Fields compared row by row; a difference in any of them rewrites from that row.
_COMPARED = ("speaker", "speakerName", "personId", "nameSource", "globalSpeakerId", "label")


# ---------------------------------------------------------------- cues (from prepare)


def _rational_ms(value: Any) -> int | None:
    """An OTIO RationalTime ``{value, rate}`` (or a bare number of seconds) in ms."""
    if isinstance(value, dict):
        try:
            number = float(value.get("value"))
            rate = float(value.get("rate") or 1.0)
        except (TypeError, ValueError):
            return None
        return round(number / rate * 1000)
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value) * 1000)
    except (TypeError, ValueError):
        return None


def _row_bounds_ms(row: dict[str, Any]) -> tuple[int, int] | None:
    time_range = row.get("timeRange") or {}
    start = _rational_ms(time_range.get("start_time") or time_range.get("startTime"))
    duration = _rational_ms(time_range.get("duration"))
    if start is not None and duration is not None:
        return start, start + duration
    try:
        return int(row["startMs"]), int(row["endMs"])
    except (KeyError, TypeError, ValueError):
        return None


def _dig(obj: Any, path: str) -> Any:
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _scope_key(row: dict[str, Any]) -> str | None:
    run_id = row.get("createdByRunId")
    if run_id:
        return f"run:{run_id}"
    chunk = row.get("chunk")
    return None if chunk is None else f"chunk:{chunk}"


def build_cues(
    rows: list[dict[str, Any]], *, text_field: str = "label", speaker_field: str = "speaker"
) -> list[dict[str, Any]]:
    """Transcript lane rows to cues ``{start_ms, end_ms, speaker_id, text, confidence}``.

    Copied from ``live-hour-advance-prepare`` 1.2.0 (``hour.build_cues``) so the two give
    every cue the same ``wNN_spk_N`` id: the ordinal of the run that wrote the row, in
    the time order of each run's first row over the rows given, read from the hour's
    start. ``confidence`` is carried as well, for the turn's mean.
    """
    timed: list[tuple[int, int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bounds = _row_bounds_ms(row)
        if bounds is None or bounds[0] < 0 or bounds[1] <= bounds[0]:
            continue
        text = str(_dig(row.get("payload") or {}, text_field) or "").strip()
        if not text:
            continue
        timed.append((bounds[0], bounds[1], row))
    timed.sort(key=lambda item: (item[0], item[1]))
    ordinals: dict[str, int] = {}
    for _, _, row in timed:
        key = _scope_key(row)
        if key is not None and key not in ordinals:
            ordinals[key] = len(ordinals) + 1
    width = max(2, len(str(len(ordinals))))
    cues: list[dict[str, Any]] = []
    for start, end, row in timed:
        payload = row.get("payload") or {}
        speaker = str(_dig(payload, speaker_field) or "").strip()
        key = _scope_key(row)
        if speaker and key is not None:
            speaker = f"w{ordinals[key]:0{width}d}_{speaker}"
        confidence = payload.get("confidence")
        cues.append(
            {
                "start_ms": start,
                "end_ms": end,
                "speaker_id": speaker,
                "text": str(_dig(payload, text_field)).strip(),
                "confidence": float(confidence)
                if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
                else None,
            }
        )
    return cues


# ---------------------------------------------------------------- the lane as it is


def existing_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lane's rows as plain turns ``{start_ms, end_ms, speaker, …}``, in time order."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bounds = _row_bounds_ms(row)
        if bounds is None or bounds[1] <= bounds[0]:
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
        turn: dict[str, Any] = {"start_ms": bounds[0], "end_ms": bounds[1]}
        for field in (*_COMPARED, "speakerAssignmentId", "confidence", "notes"):
            value = payload.get(field)
            if value not in (None, ""):
                turn[field] = value
        out.append(turn)
    out.sort(key=lambda t: (t["start_ms"], t["end_ms"]))
    return out


# ---------------------------------------------------------------- final speakers


def hint_map(hour_speakers: dict[str, Any]) -> dict[str, str]:
    """Local id -> hour-record key, from the ``locals`` the reconcile step records."""
    mapping: dict[str, str] = {}
    for speaker, record in (hour_speakers or {}).items():
        if isinstance(record, dict):
            for local in record.get("locals") or []:
                mapping[str(local)] = str(speaker)
    return mapping


def final_keys(
    cues: list[dict[str, Any]],
    mode: str,
    speaker_map: dict[str, str] | None,
    hour_speakers: dict[str, Any],
) -> list[str | None]:
    """The final speaker key of each cue; ``None`` when it is unknown.

    ``voiceprint``: through ``speaker_map`` to ``H{k}`` (a local missing from the map,
    a cue older than a reset of ``assign``'s state, is unknown). ``model_hint``: the
    hour's joins, else the local itself. ``window``: the local itself.
    """
    joins = hint_map(hour_speakers)
    out: list[str | None] = []
    for cue in cues:
        local = str(cue.get("speaker_id") or "")
        if not local:
            out.append(None)
        elif mode == "voiceprint":
            out.append((speaker_map or {}).get(local))
        elif mode == "model_hint":
            out.append(joins.get(local, local))
        else:
            out.append(local)
    return out


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> int:
    return max(0, min(a["end_ms"], b["end_ms"]) - max(a["start_ms"], b["start_ms"]))


def _number_of(speaker: Any) -> int | None:
    text = str(speaker or "")
    if text.startswith("H") and text[1:].isdigit():
        return int(text[1:])
    return None


def number(
    cues: list[dict[str, Any]],
    keys: list[str | None],
    state: dict[str, Any] | None,
    existing: list[dict[str, Any]],
    *,
    mode: str,
    hour_speakers: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Number the keys of a non-voiceprint mode. Returns ``(state, reset)``.

    Numbers follow first-heard order (the hour record's ``first_ms``, then the key's
    first cue, then the key) and are never reused. A missing state is re-seeded from the
    lane: each row's number goes to the key whose cues it overlaps most, the lower
    number on a tie. A mode change resets the numbering (``reset``).
    """
    reset = False
    if state and state.get("schema") == TURNS_SCHEMA and state.get("mode") == mode:
        state = {**state, "numbers": dict(state.get("numbers") or {})}
    else:
        reset = bool(state) and state.get("mode") not in (None, mode)
        state = {"schema": TURNS_SCHEMA, "mode": mode, "numbers": {}, "next": 1}
        if not reset:
            seeded: dict[str, int] = {}
            highest = 0
            for row in existing:
                n = _number_of(row.get("speaker"))
                if n is None:
                    continue
                highest = max(highest, n)
                best_key, best = None, 0
                for cue, key in zip(cues, keys, strict=True):
                    if key is None:
                        continue
                    share = _overlap(cue, row)
                    if share > best:
                        best_key, best = key, share
                if best_key is not None:
                    seeded[best_key] = min(n, seeded.get(best_key, n))
            state["numbers"] = seeded
            state["next"] = highest + 1
    numbers: dict[str, int] = state["numbers"]
    first_cue: dict[str, int] = {}
    for cue, key in zip(cues, keys, strict=True):
        if key is not None and key not in first_cue:
            first_cue[key] = int(cue["start_ms"])

    def heard(key: str) -> tuple[int, int, str]:
        record = (hour_speakers or {}).get(key)
        first_ms = record.get("first_ms") if isinstance(record, dict) else None
        try:
            first = int(first_ms) if first_ms is not None else first_cue[key]
        except (TypeError, ValueError):
            first = first_cue[key]
        return (first, first_cue[key], key)

    for key in sorted((k for k in first_cue if k not in numbers), key=heard):
        numbers[key] = int(state.get("next") or 1)
        state["next"] = numbers[key] + 1
    return state, reset


# ---------------------------------------------------------------- names


def records_for(
    key: str, hour_speakers: dict[str, Any], absorbed: dict[str, list[str]]
) -> list[dict[str, Any]]:
    """The survivor's hour record, then the records it absorbed, in key order."""
    out: list[dict[str, Any]] = []
    for name in [key, *sorted(absorbed.get(key) or [])]:
        record = (hour_speakers or {}).get(name)
        if isinstance(record, dict):
            out.append(record)
    return out


def absorbed_records(
    hour_speakers: dict[str, Any], speaker_map: dict[str, str] | None, mode: str
) -> dict[str, list[str]]:
    """Per final key, the other hour records whose locals now map to it (voiceprint)."""
    if mode != "voiceprint" or not speaker_map:
        return {}
    out: dict[str, list[str]] = {}
    for name, record in (hour_speakers or {}).items():
        if not isinstance(record, dict):
            continue
        targets = {speaker_map.get(str(local)) for local in record.get("locals") or []}
        targets.discard(None)
        for target in targets:
            if target != name:
                out.setdefault(str(target), []).append(str(name))
    return out


def _alive(person: str, persons: dict[str, Any]) -> str | None:
    """The person to show, merges followed, or ``None`` when deleted or erased."""
    if not person:
        return None
    info = persons.get(person)
    if info is None:
        return person
    if info.get("status") != "active":
        return None
    return str(info.get("resolvedId") or person)


def precedence(
    records: list[dict[str, Any]],
    tag: dict[str, Any] | None,
    cluster_person: str | None,
    persons: dict[str, Any],
) -> dict[str, Any]:
    """``{speakerName?, personId?, nameSource?}`` of one speaker (record table).

    ``records``: the survivor's hour record first, then absorbed ones (used only for what
    the survivor lacks). ``tag``: the hour's voice tag of the speaker. ``cluster_person``:
    the person the speaker's global cluster is bound to (the labels read). ``persons``:
    the labels read's ``persons`` (``status``, ``resolvedId``). A person that is deleted
    or erased drops the person AND the name: an erased person's spoken name is the same
    personal data.
    """
    tag = tag if isinstance(tag, dict) else {}
    dead = {p for p, info in persons.items() if (info or {}).get("status") in ("deleted", "erased")}

    # Person-faces the hour's decision (reconcile-live-partition 1.6.0's one
    # precedence over the human, the card, the voice cluster, the face, the voice tag and
    # the spoken name) names the speaker when the survivor's record carries one. Only an
    # hour written before 1.6.0 falls to the rules below.
    decided = records[0].get("decided") if records and isinstance(records[0], dict) else None
    if isinstance(decided, dict) and decided.get("name_source"):
        return _decided(decided, persons, dead)

    def card_person(record: dict[str, Any]) -> str:
        if record.get("entity_id"):
            return str(record["entity_id"])
        if tag.get("via") in ("card", "confirmed") and tag.get("entity_id"):
            return str(tag["entity_id"])
        return ""

    for wanted in ("confirmed", "own_turn"):
        for record in records:
            if record.get("name_source") != wanted or not str(record.get("name") or "").strip():
                continue
            raw = card_person(record)
            if raw and raw in dead:
                return {}
            person = _alive(raw, persons)
            out: dict[str, Any] = {"nameSource": _NAME_SOURCES[wanted]}
            if person:
                out["personId"] = person
            else:
                out["speakerName"] = str(record["name"]).strip()
            return out

    voice_tag = str(tag.get("entity_id") or "") if tag.get("via") == "voice_match" else ""
    cluster = str(cluster_person or "")
    if cluster and voice_tag and cluster != voice_tag:
        cluster = voice_tag = ""  # two voice signals that disagree are evidence for neither
    for raw in (cluster, voice_tag):
        if not raw:
            continue
        if raw in dead:
            return {}
        person = _alive(raw, persons)
        if person:
            return {"personId": person, "nameSource": "voice_match"}

    for record in records:
        if record.get("name_source") == "transcript" and str(record.get("name") or "").strip():
            raw = str(record.get("entity_id") or "")
            if raw and raw in dead:
                return {}
            return {
                "speakerName": str(record["name"]).strip(),
                "nameSource": "transcript_inference",
            }
    return {}


def _decided(decided: dict[str, Any], persons: dict[str, Any], dead: set[str]) -> dict[str, Any]:
    """A row's ``{personId?, speakerName?, nameSource}`` from the hour's decision.

    The decided person follows merges and is dropped, with the name, when deleted or
    erased, exactly as the 1.1.0 rules do; a source the row vocabulary does not know
    names nobody.
    """
    source = str(decided.get("name_source") or "")
    if source not in _DECIDED_SOURCES:
        return {}
    raw = str(decided.get("person_id") or "")
    if raw:
        if raw in dead:
            return {}
        person = _alive(raw, persons)
        return {"personId": person, "nameSource": source} if person else {}
    name = str(decided.get("name") or "").strip()
    if name and source in _NAMED_WITHOUT_PERSON:
        return {"speakerName": name, "nameSource": source}
    return {}


def voice_conflict(tag: dict[str, Any] | None, cluster_person: str | None) -> bool:
    """Whether the speaker's cluster person and its voice tag name different people."""
    tag = tag if isinstance(tag, dict) else {}
    voice_tag = str(tag.get("entity_id") or "") if tag.get("via") == "voice_match" else ""
    return bool(cluster_person and voice_tag and cluster_person != voice_tag)


# ---------------------------------------------------------------- rows


def desired_rows(
    cues: list[dict[str, Any]],
    keys: list[str | None],
    existing: list[dict[str, Any]],
    *,
    head_ms: int,
    speaker_of: dict[str, str],
    names: dict[str, dict[str, Any]],
    global_ids: dict[str, str],
    assignment_id: str | None,
) -> list[dict[str, Any]]:
    """The rows the lane should hold for ``[0, head_ms)``.

    Consecutive cues of one final speaker are one turn. A cue whose speaker is unknown
    (``keys`` holds ``None``) keeps the existing row that covers it most, unchanged, so a
    raw window-scoped label never reaches the lane. ``notes`` carry over from an existing
    row with the same bounds and ``speaker``.
    """
    rows: list[dict[str, Any]] = []
    carried: set[int] = set()
    current: dict[str, Any] | None = None
    texts: list[str] = []
    scores: list[float] = []

    def close() -> None:
        nonlocal current, texts, scores
        if current is not None:
            current["label"] = " ".join(t for t in texts if t).strip() or "…"
            if scores:
                current["confidence"] = round(sum(scores) / len(scores), 4)
            rows.append(current)
        current, texts, scores = None, [], []

    for cue, key in zip(cues, keys, strict=True):
        if cue["start_ms"] >= head_ms:
            break
        if key is None:
            close()
            best, best_share = None, 0
            for index, row in enumerate(existing):
                share = _overlap(cue, row)
                if share > best_share:
                    best, best_share = index, share
            if best is not None and best not in carried:
                carried.add(best)
                rows.append(dict(existing[best]))
            continue
        speaker = speaker_of.get(key)
        if speaker is None:
            close()
            continue
        if current is not None and current["speaker"] == speaker and current["_key"] == key:
            current["end_ms"] = max(current["end_ms"], min(int(cue["end_ms"]), head_ms))
        else:
            close()
            current = {
                "_key": key,
                "start_ms": int(cue["start_ms"]),
                "end_ms": min(int(cue["end_ms"]), head_ms),
                "speaker": speaker,
                **names.get(key, {}),
            }
            if global_ids.get(key):
                current["globalSpeakerId"] = global_ids[key]
            if assignment_id:
                current["speakerAssignmentId"] = assignment_id
        texts.append(str(cue.get("text") or ""))
        if cue.get("confidence") is not None:
            scores.append(float(cue["confidence"]))
    close()
    by_bounds = {(r["start_ms"], r["end_ms"], r.get("speaker")): r for r in existing}
    out: list[dict[str, Any]] = []
    for row in rows:
        row.pop("_key", None)
        if row["end_ms"] <= row["start_ms"]:
            continue
        old = by_bounds.get((row["start_ms"], row["end_ms"], row.get("speaker")))
        if old and old.get("notes") and "notes" not in row:
            row["notes"] = old["notes"]
        out.append(row)
    out.sort(key=lambda r: (r["start_ms"], r["end_ms"]))
    return out


def names_only(
    existing: list[dict[str, Any]],
    *,
    key_of: dict[str, str],
    names: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """The close route's pass: every row's bounds, label, speaker and global id kept;
    only ``speakerName``, ``personId`` and ``nameSource`` recomputed by the row's speaker."""
    out: list[dict[str, Any]] = []
    for row in existing:
        new = {k: v for k, v in row.items() if k not in ("speakerName", "personId", "nameSource")}
        key = key_of.get(str(row.get("speaker") or ""))
        if key is not None:
            new.update(names.get(key, {}))
        out.append(new)
    return out


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if (a["start_ms"], a["end_ms"]) != (b["start_ms"], b["end_ms"]):
        return False
    return all(a.get(f) == b.get(f) for f in _COMPARED)


def diff_slice(
    desired: list[dict[str, Any]], existing: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """The write this run needs: ``("write", {from_ms, to_ms, items})`` or ``("skip", {reason})``.

    The rewrite starts at the first row that differs (the earlier start of the two rows),
    so every row before it is identical and the slice starts on a turn boundary; it ends
    at the later of the last desired and the last existing row. A slice that would hold
    no desired row widens back to the previous desired row; no desired row at all is
    ``no_rows`` (removing a whole lane is never a labelling change). More than
    :data:`MAX_SLICE_ROWS` rows narrow the start forward and leave the rest to the next
    run.
    """
    if not desired:
        return "skip", {"reason": "no_rows"}
    first = None
    for index in range(max(len(desired), len(existing))):
        a = desired[index] if index < len(desired) else None
        b = existing[index] if index < len(existing) else None
        if a is None or b is None or not _same(a, b):
            first = index
            break
    if first is None:
        return "skip", {"reason": "no_change"}
    starts = [r["start_ms"] for r in (desired[first : first + 1] + existing[first : first + 1])]
    rewrite_from = min(starts)
    to_ms = max(desired[-1]["end_ms"], existing[-1]["end_ms"] if existing else 0)
    items = [r for r in desired if r["end_ms"] > rewrite_from]
    if not items:
        previous = desired[first - 1] if 0 < first <= len(desired) else desired[-1]
        rewrite_from = previous["start_ms"]
        items = [r for r in desired if r["end_ms"] > rewrite_from]
    narrowed = False
    if len(items) > MAX_SLICE_ROWS:
        items = items[-MAX_SLICE_ROWS:]
        rewrite_from = items[0]["start_ms"]
        narrowed = True
    return "write", {"from_ms": rewrite_from, "to_ms": to_ms, "items": items, "narrowed": narrowed}


def _rational(ms: int) -> dict[str, Any]:
    return {"value": round(ms / 1000.0, 3), "rate": 1}


def lane_item(row: dict[str, Any]) -> dict[str, Any]:
    """One ``update-asset-metadata`` item: ``timeRange`` plus the row's payload fields."""
    item: dict[str, Any] = {
        "timeRange": {
            "start_time": _rational(int(row["start_ms"])),
            "duration": _rational(int(row["end_ms"]) - int(row["start_ms"])),
        },
        "label": str(row.get("label") or "…"),
        "speaker": str(row["speaker"]),
    }
    for field in (
        "speakerName",
        "personId",
        "nameSource",
        "globalSpeakerId",
        "speakerAssignmentId",
        "confidence",
        "notes",
    ):
        value = row.get(field)
        if value not in (None, ""):
            item[field] = value
    if item.get("personId"):
        item.pop("speakerName", None)
    return item
