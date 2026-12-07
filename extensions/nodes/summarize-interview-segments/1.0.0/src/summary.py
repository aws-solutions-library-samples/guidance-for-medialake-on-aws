"""Pure helpers of summarize-interview-segments: an interview's cues, the prompt's slots and
the node-side checks on an answer. No AWS, no I/O.

Copied from summarize-live-interview 1.1.1's ``summary.py`` (its interview half only), so a
whole-asset interview is cut, labelled, prompted and judged exactly as a live one is. Times:
a request gives ``startMs``/``endMs`` in milliseconds from the asset's start; a cue's
``start_time``/``end_time`` are ``hh:mm:ss.sss`` from the same origin (``load-output``'s
transcript).
"""

from __future__ import annotations

import json
import re
from typing import Any

SUMMARIZED = "summarized"
SKIPPED = "skipped"

#: The prompt's output contract (interview-summary-live-prompt 1.0.1), checked here too so
#: an answer the provider did not enforce natively is refused all the same.
DESCRIPTION_MIN = 200
DESCRIPTION_MAX = 1200
SUMMARY_MIN = 60
SUMMARY_MAX = 400
PARTICIPANTS_MAX = 10
NAME_MIN = 2
SENTENCES_MIN = 2
SENTENCES_MAX = 4

#: Room kept for the trim marker when the transcript is cut to ``max_chars``.
_MARKER_ROOM = 200

_HMS = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")

#: Placeholder text an answer must not carry (checked on the description and on every
#: participant summary). ``[``/``<`` marks catch an unfilled template ("[Guest name]").
_PLACEHOLDERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("todo", re.compile(r"\bTODO\b", re.IGNORECASE)),
    ("n/a", re.compile(r"(?<![A-Za-z])N/A(?![A-Za-z])", re.IGNORECASE)),
    ("lorem", re.compile(r"\blorem\b", re.IGNORECASE)),
    ("no summary", re.compile(r"\bno summary\b", re.IGNORECASE)),
    ("template mark", re.compile(r"\[[^\]]{0,80}\]|<[^>]{0,80}>|\{\{")),
)
_BARE_ELLIPSIS = re.compile(r"^\s*(\.{3,}|…)\s*$")

#: Words a full stop follows without ending the sentence ("Dr. Jane Doe", "U.S. banks").
_ABBREVIATIONS = frozenset(
    {
        "mr",
        "mrs",
        "ms",
        "dr",
        "prof",
        "st",
        "jr",
        "sr",
        "gen",
        "sen",
        "rep",
        "gov",
        "lt",
        "col",
        "capt",
        "inc",
        "corp",
        "ltd",
        "co",
        "vs",
        "etc",
        "no",
        "approx",
        "dept",
        "est",
    }
)
_SENTENCE_END = re.compile(r"[.!?]+[\"'”’)\]]*(?=\s+|$)")


# ---------------------------------------------------------------- times


def ms_of(value: Any) -> int | None:
    """``hh:mm:ss(.sss)`` or a bare number of seconds as milliseconds; ``None`` otherwise."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    m = _HMS.match(text)
    if m:
        seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        return int(round(seconds * 1000))
    try:
        number = float(text)
    except ValueError:
        return None
    return int(round(number * 1000)) if number == number else None


def fmt_hms(ms: int | None) -> str:
    if ms is None:
        return ""
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parts_of(request: dict[str, Any]) -> list[tuple[int, int]]:
    """The interview's parts in ms (ad breaks cut out); its whole span when it has none."""
    out: list[tuple[int, int]] = []
    for part in request.get("parts") or []:
        if not isinstance(part, dict):
            continue
        start, end = _int(part.get("startMs")), _int(part.get("endMs"))
        if start is not None and end is not None and end > start:
            out.append((start, end))
    if not out:
        start, end = _int(request.get("startMs")), _int(request.get("endMs"))
        if start is not None and end is not None and end > start:
            out.append((start, end))
    return sorted(out)


# ---------------------------------------------------------------- cues


def _clean(value: Any) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def speaker_label(request: dict[str, Any], speaker_id: Any) -> str:
    """``Name (role, affiliation)`` for a named hour speaker, else ``Unidentified speaker H_k``."""
    sid = _clean(speaker_id)
    record = (request.get("speakers") or {}).get(sid)
    if not isinstance(record, dict) or not _clean(record.get("name")):
        record = next(
            (
                p
                for p in request.get("participants") or []
                if isinstance(p, dict)
                and _clean(p.get("speakerId")) == sid
                and _clean(p.get("name"))
            ),
            None,
        )
    if not isinstance(record, dict) or not _clean(record.get("name")):
        return f"Unidentified speaker {sid}" if sid else "Unidentified speaker"
    details = [d for d in (_clean(record.get("role")), _clean(record.get("affiliation"))) if d]
    name = _clean(record["name"])
    return f"{name} ({', '.join(details)})" if details else name


def _as_list(value: Any) -> list[Any] | None:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _trim(cues: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """Keep the opening and the close of the interview; cut the middle past ``max_chars``."""
    sizes = [len(json.dumps(c, ensure_ascii=False)) + 2 for c in cues]
    if sum(sizes) <= max_chars:
        return cues
    budget = max(0, max_chars - _MARKER_ROOM)
    head, tail = 0, len(cues)  # cues[:head] and cues[tail:] are kept
    used = 0
    take_head = True
    while head < tail:
        index = head if take_head else tail - 1
        if used + sizes[index] > budget:
            break
        used += sizes[index]
        if take_head:
            head += 1
        else:
            tail -= 1
        take_head = not take_head
    omitted = tail - head
    if omitted <= 0:
        return cues
    marker = {
        "start_time": cues[head]["start_time"],
        "speaker": "(transcript trimmed)",
        "text": f"{omitted} cue(s) from the middle of the interview are left out to fit the "
        "input limit.",
    }
    return [*cues[:head], marker, *cues[tail:]]


def cues_for(request: dict[str, Any], transcript: Any, max_chars: int) -> list[dict[str, Any]]:
    """The interview's cues, ``{start_time, speaker, text}``, ad breaks cut out.

    A cue is kept when it overlaps one of the request's parts. Speakers are labelled from
    the request (the hour's speakers, then its participants). Past ``max_chars`` of JSON
    the middle is cut and a marker cue says how many cues are left out. Empty when the
    transcript is missing or holds none of the interview.
    """
    rows = _as_list(transcript)
    parts = parts_of(request)
    if not rows or not parts:
        return []
    kept: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        start, end = ms_of(row.get("start_time")), ms_of(row.get("end_time"))
        text = _clean(row.get("text"))
        if start is None or not text:
            continue
        end = end if end is not None and end > start else start + 1
        if not any(start < p_end and end > p_start for p_start, p_end in parts):
            continue
        kept.append(
            (
                start,
                {
                    "start_time": fmt_hms(start),
                    "speaker": speaker_label(request, row.get("speaker_id")),
                    "text": text,
                },
            )
        )
    kept.sort(key=lambda item: item[0])
    return _trim([cue for _, cue in kept], max_chars)


# ---------------------------------------------------------------- slots


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def slots_for(request: dict[str, Any], cues: list[dict[str, Any]]) -> dict[str, str]:
    """The prompt's slots (interview-summary-live-prompt 1.0.1), every one a string."""
    participants = [
        {
            "speaker_id": _clean(p.get("speakerId")),
            "name": _clean(p.get("name")) or None,
            "role": _clean(p.get("role")) or None,
            "affiliation": _clean(p.get("affiliation")) or None,
        }
        for p in request.get("participants") or []
        if isinstance(p, dict)
    ]
    topics = [
        {"category": _clean(t.get("category")), "description": _clean(t.get("description"))}
        for t in request.get("topics") or []
        if isinstance(t, dict)
    ]
    return {
        "transcript": _json(cues),
        "participants": _json(participants),
        "organizations": _json(
            [_clean(o) for o in request.get("organizations") or [] if _clean(o)]
        ),
        "topics": _json(topics),
        "locations": _json([_clean(loc) for loc in request.get("locations") or [] if _clean(loc)]),
        "subject": _clean(request.get("subject")),
        "start_time": fmt_hms(_int(request.get("startMs"))),
        "end_time": fmt_hms(_int(request.get("endMs"))),
    }


# ---------------------------------------------------------------- the answer


def parse_answer(text: Any) -> Any:
    """The model's answer as JSON; a code fence around it is tolerated. ``None`` if unparseable."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return None
    body = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", body, re.DOTALL)
    if fenced:
        body = fenced.group(1)
    try:
        return json.loads(body)
    except ValueError:
        return None


def sentence_count(text: str) -> int:
    """Sentences in ``text``; a full stop after an initial or a title does not end one."""
    count = 0
    start = 0
    for m in _SENTENCE_END.finditer(text):
        before = text[start : m.start()].strip()
        last = re.findall(r"[A-Za-z]+$", before)
        word = last[0] if last else ""
        if m.group(0).startswith(".") and (len(word) == 1 or word.lower() in _ABBREVIATIONS):
            continue
        if re.search(r"[A-Za-z]", text[start : m.start()]):
            count += 1
        start = m.end()
    if re.search(r"[A-Za-z]", text[start:]):
        count += 1
    return count


def first_sentences(text: str, limit: int) -> str:
    """The first ``limit`` sentences of ``text``, counted as :func:`sentence_count` counts.

    1.0.1: an answer whose only fault is one sentence too many is cut to the limit rather
    than discarded, so the interview keeps a summary instead of its boundary label.
    """
    count = 0
    start = 0
    for m in _SENTENCE_END.finditer(text):
        before = text[start : m.start()].strip()
        last = re.findall(r"[A-Za-z]+$", before)
        word = last[0] if last else ""
        if m.group(0).startswith(".") and (len(word) == 1 or word.lower() in _ABBREVIATIONS):
            continue
        if re.search(r"[A-Za-z]", text[start : m.start()]):
            count += 1
            if count == limit:
                return text[: m.end()].strip()
        start = m.end()
    return text.strip()


def trimmed_answer(answer: Any, request: dict[str, Any]) -> dict[str, Any] | None:
    """``answer`` with its description cut to ``SENTENCES_MAX`` sentences, when that fixes it.

    Only an answer rejected for ``too_many_sentences`` alone qualifies, and the cut answer
    must pass every check (the length floor among them); otherwise ``None``.
    """
    if not isinstance(answer, dict) or rejection_reasons(answer, request) != ["too_many_sentences"]:
        return None
    cut = {**answer, "description": first_sentences(str(answer["description"]), SENTENCES_MAX)}
    return cut if not rejection_reasons(cut, request) else None


def _fold(value: Any) -> str:
    return re.sub(r"[^\w]+", " ", str(value or "").casefold()).strip()


def _placeholder(text: str) -> bool:
    return bool(_BARE_ELLIPSIS.match(text)) or any(p.search(text) for _, p in _PLACEHOLDERS)


def rejection_reasons(answer: Any, request: dict[str, Any]) -> list[str]:
    """Why the answer is not a usable summary; empty when it is.

    The prompt's contract (an object of exactly ``description`` and ``participants``, the
    lengths), and the checks a schema cannot make: two to four sentences, not a
    restatement of the subject or the boundary reason, no placeholder text, and a summary
    for every named participant of the request.
    """
    if not isinstance(answer, dict):
        return ["not_a_json_object"]
    reasons: list[str] = []
    if set(answer) - {"description", "participants"}:
        reasons.append("unexpected_keys")
    description = answer.get("description")
    if not isinstance(description, str) or not description.strip():
        reasons.append("description_missing")
        description = ""
    else:
        description = description.strip()
        if len(description) < DESCRIPTION_MIN:
            reasons.append("description_too_short")
        if len(description) > DESCRIPTION_MAX:
            reasons.append("description_too_long")
        sentences = sentence_count(description)
        if sentences < SENTENCES_MIN:
            reasons.append("too_few_sentences")
        if sentences > SENTENCES_MAX:
            reasons.append("too_many_sentences")
        folded = _fold(description)
        for label in (request.get("subject"), request.get("boundaryReason")):
            if folded and _fold(label) and folded in _fold(label):
                reasons.append("restates_subject")
        if _placeholder(description):
            reasons.append("placeholder")

    participants = answer.get("participants")
    summaries: dict[str, str] = {}
    if not isinstance(participants, list):
        reasons.append("participants_invalid")
        participants = []
    elif len(participants) > PARTICIPANTS_MAX:
        reasons.append("too_many_participants")
    for entry in participants:
        if not isinstance(entry, dict) or set(entry) - {"speaker_id", "name", "summary"}:
            reasons.append("participant_invalid")
            continue
        sid, name, summary = entry.get("speaker_id"), entry.get("name"), entry.get("summary")
        if not isinstance(sid, str) or not sid.strip():
            reasons.append("participant_invalid")
        if not isinstance(name, str) or len(name.strip()) < NAME_MIN:
            reasons.append("participant_invalid")
        if not isinstance(summary, str) or not SUMMARY_MIN <= len(summary.strip()) <= SUMMARY_MAX:
            reasons.append("participant_summary_invalid")
            continue
        if _placeholder(summary):
            reasons.append("placeholder")
            continue
        if isinstance(sid, str) and sid.strip():
            summaries[f"id:{sid.strip()}"] = summary.strip()
        if isinstance(name, str) and name.strip():
            summaries[f"name:{_fold(name)}"] = summary.strip()

    for p in request.get("participants") or []:
        if not isinstance(p, dict) or not _clean(p.get("name")):
            continue
        if not _summary_of(summaries, p):
            reasons.append("participant_missing_summary")
    return list(dict.fromkeys(reasons))


def _summary_of(summaries: dict[str, str], participant: dict[str, Any]) -> str:
    sid = _clean(participant.get("speakerId"))
    return (
        summaries.get(f"id:{sid}") or summaries.get(f"name:{_fold(participant.get('name'))}") or ""
    )


def participant_summaries(answer: dict[str, Any], request: dict[str, Any]) -> dict[str, str]:
    """``{speaker_id: summary}`` for the request's participants the answer describes.

    A whole-asset item names no person ids yet (``collect-entities`` resolves them after
    this step), so the answer is keyed by the participant's speaker id, the key the item's
    participants carry.
    """
    summaries: dict[str, str] = {}
    for entry in answer.get("participants") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("summary"), str):
            continue
        summary = entry["summary"].strip()
        if _clean(entry.get("speaker_id")):
            summaries[f"id:{_clean(entry['speaker_id'])}"] = summary
        if _clean(entry.get("name")):
            summaries[f"name:{_fold(entry['name'])}"] = summary
    out: dict[str, str] = {}
    for p in request.get("participants") or []:
        if not isinstance(p, dict):
            continue
        sid = _clean(p.get("speakerId"))
        summary = _summary_of(summaries, p)
        if sid and summary and sid not in out:
            out[sid] = summary
    return out
