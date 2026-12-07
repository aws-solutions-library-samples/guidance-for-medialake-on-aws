"""Pure helpers of summarize-live-interview: the interview's cues, the prompt's slots, the
node-side checks on an answer, and the rewrite of the outbox actions. No AWS, no I/O.

Times: a ``summarize_interview`` request gives ``startMs``/``endMs`` and its ``parts`` in
milliseconds from the hour's start; a cue's ``start_time``/``end_time`` are
``hh:mm:ss.sss`` from the same origin (``live-hour-advance-prepare``'s transcript,
relabelled to hour speakers by ``assign-hour-speakers``).

1.1.0 adds the story helpers (live): a ``summarize_story`` action's parts
and slots, the checks on a story summary, the write-back to the stories document and the
cross-source proposal filter.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Any

SUMMARIZE = "summarize_interview"
UPSERT = "upsert_interview"
CLOSE = "close_interview"

CACHE_SCHEMA = "live-interview-summaries/1"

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
#: 1.3.0: the title interview-summary-titled-live-prompt 1.0.0 writes from the whole
#: interview. Optional: an answer without one, or with one these bounds refuse, keeps the
#: interview's name as it is and is otherwise judged as before.
TITLE_MIN = 10
TITLE_MAX = 120
#: 1.3.0: rejections a trim to the sentence limit cures (the answer is otherwise sound).
TRIMMABLE = frozenset({"too_many_sentences", "description_too_long"})
STORY_TRIMMABLE = frozenset({"too_many_sentences", "summary_too_long"})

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


def cues_for(
    request: dict[str, Any], transcript: Any, max_chars: int, action: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The interview's cues, ``{start_time, speaker, text}``, ad breaks cut out.

    1.2.0: the action's own ``cues`` (reconcile-live-partition 1.7.0 embeds the
    interview's transcript rows, because the summary runs one run after the decision)
    are read in place of ``transcript`` when present.

    A cue is kept when it overlaps one of the request's parts. Speakers are labelled from
    the request (the hour's speakers, then its participants). Past ``max_chars`` of JSON
    the middle is cut and a marker cue says how many cues are left out. Empty when the
    transcript is missing or holds none of the interview.
    """
    embedded = (action or {}).get("cues")
    rows = _as_list(embedded) if isinstance(embedded, list) and embedded else _as_list(transcript)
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


def _fold(value: Any) -> str:
    return re.sub(r"[^\w]+", " ", str(value or "").casefold()).strip()


def trim_sentences(text: str, limit: int) -> str:
    """1.3.0: the first ``limit`` sentences of ``text`` (as :func:`sentence_count` counts
    them), the rest dropped. A judge that refuses only a fifth sentence gets the first
    four instead of skipping the summary."""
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


def trimmed_answer(answer: Any, reasons: list[str], request: dict[str, Any]) -> Any:
    """1.3.0: the answer with its description cut to :data:`SENTENCES_MAX` sentences when
    that is all that was wrong with it, else ``None``."""
    if not reasons or not set(reasons) <= TRIMMABLE or not isinstance(answer, dict):
        return None
    out = dict(answer)
    out["description"] = trim_sentences(str(answer.get("description") or ""), SENTENCES_MAX)
    return out if not rejection_reasons(out, request) else None


def title_of(answer: Any) -> str | None:
    """1.3.0: the answer's ``title``, one line inside the bounds, not all capitals and no
    placeholder; ``None`` when absent or refused (the interview keeps its name)."""
    if not isinstance(answer, dict) or not isinstance(answer.get("title"), str):
        return None
    title = " ".join(answer["title"].split()).strip(" .")
    if not TITLE_MIN <= len(title) <= TITLE_MAX or _placeholder(title):
        return None
    letters = [c for c in title if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return None
    return title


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
    # 1.3.0: ``title`` is the titled prompt's optional field (:func:`title_of`).
    if set(answer) - {"description", "participants", "title"}:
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


def persons_of(answer: dict[str, Any], request: dict[str, Any]) -> list[dict[str, str]]:
    """``[{personId, name, summary}]``: the answer's summaries of the request's resolved people.

    A participant with no person id has no entity to describe and is left out.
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
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for p in request.get("participants") or []:
        if not isinstance(p, dict):
            continue
        person = _clean(p.get("personId"))
        summary = _summary_of(summaries, p)
        if not person or not summary or person in seen:
            continue
        seen.add(person)
        out.append({"personId": person, "name": _clean(p.get("name")), "summary": summary})
    return out


# ---------------------------------------------------------------- results and actions


def skipped(reason: str, **extra: Any) -> dict[str, Any]:
    """A ``summarize_interview`` result that leaves the interview's description alone."""
    return {
        "status": SKIPPED,
        "reason": reason,
        "description": None,
        "persons": [],
        "contribution": None,
        "attempts": 0,
        "latencyMs": 0,
        "usage": {"inputTokens": 0, "outputTokens": 0},
        "cached": False,
        **extra,
    }


def _summarised(metadata: Any, result: dict[str, Any]) -> dict[str, Any]:
    out = dict(metadata) if isinstance(metadata, dict) else {}
    if result.get("status") == SUMMARIZED and result.get("description"):
        out["description"] = result["description"]
        out["summaryStatus"] = SUMMARIZED
        out.pop("summaryReason", None)
    else:
        out["summaryStatus"] = SKIPPED
        out["summaryReason"] = str(result.get("reason") or "other")
    return out


def apply_result(
    actions: list[dict[str, Any]], action_id: str, result: dict[str, Any]
) -> list[dict[str, Any]]:
    """The actions with ``result`` applied to the ``summarize_interview`` action ``action_id``.

    The same-seq ``upsert_interview`` (``entity.metadata``) or ``close_interview``
    (``metadata``) gets the description and ``summaryStatus``/``summaryReason``, so the
    interview is minted or closed with the full text, and a summarized result's
    ``contribution`` as ``contributions``; the summarize action gets the same
    ``metadata`` and the ``result``. A skipped result keeps the description as it was.
    """
    out = copy.deepcopy(actions)
    target = next(
        (
            a
            for a in out
            if isinstance(a, dict) and a.get("id") == action_id and a.get("kind") == SUMMARIZE
        ),
        None,
    )
    if target is None:
        return out
    seq = target.get("seq")
    # The upsert or close writes the description first, which leaves the summarize
    # action's own write nothing to change; the contribution rides on it, so the version
    # holding the summary credits the prompt and model that wrote it.
    contribution = result.get("contribution") if result.get("status") == SUMMARIZED else None
    for action in out:
        if not isinstance(action, dict) or action.get("seq") != seq:
            continue
        if action.get("kind") == UPSERT and isinstance(action.get("entity"), dict):
            action["entity"]["metadata"] = _summarised(action["entity"].get("metadata"), result)
            if result.get("status") == SUMMARIZED and result.get("title"):
                # 1.3.0: minted with the title made from the whole interview.
                action["entity"]["name"] = str(result["title"])
        elif action.get("kind") == CLOSE:
            action["metadata"] = _summarised(action.get("metadata"), result)
        else:
            continue
        if isinstance(contribution, dict):
            action["contributions"] = [dict(contribution)]
    target["metadata"] = _summarised(target.get("metadata"), result)
    target["result"] = dict(result)
    return out


def merge_cache(current: dict[str, Any] | None, entries: dict[str, Any], no_change: Any):
    """The ``update`` result adding ``entries`` by mint key: same key, same value is no change."""
    body = dict(current or {"schema": CACHE_SCHEMA, "entries": {}})
    stored = dict(body.get("entries") or {})
    changed = False
    for key, value in entries.items():
        if stored.get(key) != value:
            stored[key] = value
            changed = True
    if not changed and current is not None:
        return no_change
    body["schema"] = CACHE_SCHEMA
    body["entries"] = stored
    return body


#: 1.1.1: how long a FINAL story's cached summary is kept after it was written. A final
#: story gets no new cache key, so its entry is only ever read again by a replay of the
#: same outbox action, which happens within the run's retries or the next hour's run.
#: idle timeout (30 minutes) bounds that comfortably.
STORY_CACHE_FINAL_KEEP_SECONDS = 1_800
_STORY_STATES = frozenset({"live", "final"})


def _story_key_parts(key: str) -> tuple[str, str] | None:
    """``(storyMintKey, live|final)`` of a ``story_cache_key``, or ``None`` for any other key.

    The mint key itself holds colons (``live-story:{source}:{hour}:{seq}``), so the two
    trailing fields are split off from the right.
    """
    parts = str(key).rsplit(":", 2)
    if len(parts) != 3 or not parts[0] or not parts[1].isdigit() or parts[2] not in _STORY_STATES:
        return None
    return parts[0], parts[2]


def merge_story_cache(
    current: dict[str, Any] | None,
    entries: dict[str, Any],
    no_change: Any,
    *,
    now_epoch: float,
    keep_final_seconds: float = STORY_CACHE_FINAL_KEEP_SECONDS,
):
    """``merge_cache`` for a source group's story summaries, pruned on write (1.1.1).

    1.1.0 added an entry per ``{storyMintKey}:{part count}:{final}`` and never removed
    one, so a long-running source's ``summaries`` document grew by one entry per story
    state for as long as the source lived. Only the newest state of a story can be read
    again (an older key is never asked for once the story gained a part), so writing a
    story's entry drops that story's other entries; and a final story's entry is dropped
    ``keep_final_seconds`` after it was written (``cachedAt``, epoch seconds). Entries
    from 1.1.0 carry no ``cachedAt``: a final one is dropped, a live one stays until its
    story's next entry replaces it. Keys that are not story keys are kept as they are.
    """
    body = dict(current or {"schema": CACHE_SCHEMA, "entries": {}})
    stored = dict(body.get("entries") or {})
    before = dict(stored)
    written: set[str] = set()
    for key, value in entries.items():
        story = _story_key_parts(key)
        if story is not None:
            for other in [
                k for k in stored if k != key and (_story_key_parts(k) or ("",))[0] == story[0]
            ]:
                del stored[other]
        previous = stored.get(key)
        same = (
            isinstance(previous, dict)
            and {k: v for k, v in previous.items() if k != "cachedAt"} == value
        )
        if not same:
            stored[key] = {**value, "cachedAt": int(now_epoch)} if story is not None else value
        written.add(key)
    for key in list(stored):
        story = _story_key_parts(key)
        if key in written or story is None or story[1] != "final":
            continue
        cached_at = stored[key].get("cachedAt") if isinstance(stored[key], dict) else None
        if not isinstance(cached_at, int | float) or now_epoch - cached_at > keep_final_seconds:
            del stored[key]
    if stored == before and current is not None:
        return no_change
    body["schema"] = CACHE_SCHEMA
    body["entries"] = stored
    return body


# ================================================================ stories (1.1.0)
#
# Live. A ``summarize_story`` action (reconcile-live-partition 1.5.0)
# names one story: its mint key, source, ``final``, title, the complete ``entity.story``
# block, its key entities by kind (names) and its parts in time order. The summary is
# one call to story-summary-live-prompt 1.0.0; the result rides on the action for
# materialize-entity-graph 1.8.0, and the stories document gets the summary back.

SUMMARIZE_STORY = "summarize_story"

STORIES_SCHEMA = "live-source-stories/1"

#: story-summary-live-prompt 1.0.0's output contract, checked here too.
STORY_SUMMARY_MIN = 80
STORY_SUMMARY_MAX = 1200
STORY_SENTENCES_MIN = 2
STORY_SENTENCES_MAX = 5
#: The newest parts sent in full; older ones as {kind, startAt, name}.
STORY_FULL_PARTS = 40
#: A part's summary as the stories document keeps it.
PART_SUMMARY_CHARS = 400

#: Cross-source proposals.
MATCH_WINDOW_SECONDS = 24 * 3600
MATCH_MIN_SHARED = 2
MATCH_MAX = 3

_NAME_RUN = re.compile(r"[A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+)+")

#: Capitalised words that open a sentence or a title, not a name ("The Nvidia board",
#: "President Biden"); stripped from the front of a candidate name.
_LEADING = frozenset(
    {
        "a", "an", "the", "in", "on", "at", "after", "before", "during", "while", "when",
        "but", "and", "or", "as", "by", "for", "from", "with", "without", "his", "her",
        "its", "their", "this", "that", "these", "those", "he", "she", "they", "it", "we",
        "also", "meanwhile", "however", "later", "earlier", "then", "both", "several",
        "some", "many", "most", "other", "others", "one", "two", "three", "former",
        "president", "prime", "minister", "chief", "executive", "ceo", "chair", "chairman",
        "chairwoman", "senator", "governor", "secretary", "mr", "mrs", "ms", "dr", "prof",
        "sir", "dame", "lord", "lady", "king", "queen", "prince", "princess", "pope",
        "judge", "justice", "general", "officer", "director", "founder", "co", "analyst",
        "analysts", "economist", "economists", "reporter", "correspondent", "anchor",
        "host", "guest", "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday", "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    }
)  # fmt: skip

#: Words that make a capitalised run an organisation, a place or an event rather than a
#: person ("Wall Street", "Federal Reserve", "Silicon Valley"): such a run is not checked.
_NOT_A_PERSON = frozenset(
    {
        "bank", "banks", "street", "house", "reserve", "inc", "corp", "corporation", "group",
        "company", "council", "ministry", "department", "university", "college",
        "association", "party", "union", "news", "times", "post", "journal", "board",
        "fund", "capital", "securities", "partners", "holdings", "exchange", "market",
        "markets", "court", "senate", "congress", "parliament", "government", "office",
        "agency", "commission", "committee", "institute", "foundation", "center", "centre",
        "airlines", "motors", "technologies", "technology", "systems", "labs", "federal",
        "national", "international", "global", "united", "republic", "kingdom", "states",
        "city", "county", "valley", "island", "islands", "east", "west", "north", "south",
        "new", "san", "los", "las", "saint", "st", "fort", "mount", "lake", "river", "sea",
        "ocean", "gulf", "bay", "coast", "europe", "european", "america", "american",
        "asia", "asian", "africa", "african", "china", "chinese", "india", "indian",
        "japan", "japanese", "russia", "russian", "ukraine", "ukrainian",
        "summit", "conference", "forum", "games", "cup", "league", "olympics", "war",
        "act", "bill", "treaty", "agreement", "deal", "index", "dow", "nasdaq",
        "ai", "gpu", "gpus", "chip", "chips", "nvidia", "microsoft", "google", "apple",
        "amazon", "meta", "openai", "tesla", "white", "downing", "capitol", "pentagon",
        "kremlin", "brussels", "beijing", "washington", "london", "paris", "tokyo",
        "day", "week", "year", "quarter",
    }
)  # fmt: skip


def entity_id_for_mint_key(tenant_id: str, mint_key: str) -> str:
    """The id the Entity Service derives for ``mint_key`` (``create_entity._entity_id_for``)."""
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{tenant_id}:{mint_key}')}"


def _part_list(action: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in action.get("parts") or [] if isinstance(p, dict)]


def story_cache_key(action: dict[str, Any]) -> str:
    """``{storyMintKey}:{part count}:{final}``: a story's summary is new when it gains a part
    or goes final, and a replay of the same state reuses the cached one."""
    final = "final" if action.get("final") is True else "live"
    return f"{_clean(action.get('storyMintKey'))}:{len(_part_list(action))}:{final}"


def story_parts(action: dict[str, Any], descriptions: dict[str, str]) -> list[dict[str, Any]]:
    """The parts the prompt reads, in time order.

    The newest :data:`STORY_FULL_PARTS` in full (``kind``, ``startAt``, ``name``,
    ``guests``, ``summary``, ``excerpt``), the earlier ones as ``{kind, startAt, name}``.
    A part whose summary is empty takes the description this batch just wrote for its
    ``partMintKey`` (an interview that became final in the same run). The mint
    key itself is not sent: the model has no use for it.
    """
    parts = _part_list(action)
    cut_at = max(0, len(parts) - STORY_FULL_PARTS)
    out: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        entry: dict[str, Any] = {
            "kind": _clean(part.get("kind")) or None,
            "startAt": _clean(part.get("startAt")) or None,
            "name": _clean(part.get("name")) or None,
        }
        if index >= cut_at:
            summary = _clean(part.get("summary"))
            if not summary:
                summary = _clean(descriptions.get(_clean(part.get("partMintKey"))))
            entry["guests"] = [_clean(g) for g in part.get("guests") or [] if _clean(g)]
            entry["summary"] = summary
            entry["excerpt"] = _clean(part.get("excerpt"))
        out.append(entry)
    return out


def _key_entities(action: dict[str, Any]) -> dict[str, list[str]]:
    raw = action.get("keyEntities") if isinstance(action.get("keyEntities"), dict) else {}
    return {
        kind: [_clean(n) for n in raw.get(kind) or [] if _clean(n)]
        for kind in ("people", "organizations", "topics", "locations")
    }


def story_slots(action: dict[str, Any], parts: list[dict[str, Any]]) -> dict[str, str]:
    """story-summary-live-prompt 1.0.0's slots, every one a string."""
    return {
        "title": _clean(action.get("title")) or "Story",
        "parts": _json(parts),
        "key_entities": _json(_key_entities(action)),
    }


def _tokens(text: Any) -> set[str]:
    return {t for t in _fold(text).split() if t}


def _corpus(action: dict[str, Any], parts: list[dict[str, Any]]) -> set[str]:
    words = _tokens(action.get("title"))
    for part in parts:
        for key in ("name", "summary", "excerpt"):
            words |= _tokens(part.get(key))
        for guest in part.get("guests") or []:
            words |= _tokens(guest)
    for names in _key_entities(action).values():
        for name in names:
            words |= _tokens(name)
    return words


def unknown_names(summary: str, action: dict[str, Any], parts: list[dict[str, Any]]) -> list[str]:
    """Person-like names in ``summary`` that neither the parts nor the key entities carry.

    A folded token match, best effort: a run of two or more capitalised words,
    with sentence openers and titles stripped from its front, is a candidate unless a word
    marks it as an organisation, place or event. It is unknown when none of its words
    appears in the title, the parts (name, guests, summary, excerpt) or the key entities,
    so "President Trump" passes on "Trump" and a misspelt or invented guest does not.
    """
    corpus = _corpus(action, parts)
    out: list[str] = []
    for match in _NAME_RUN.finditer(summary or ""):
        words = match.group(0).split()
        while words and _fold(words[0]) in _LEADING:
            words = words[1:]
        if len(words) < 2:
            continue
        folded = [_fold(w) for w in words]
        if any(w in _NOT_A_PERSON for w in folded):
            continue
        if not any(token in corpus for w in folded for token in w.split()):
            out.append(" ".join(words))
    return list(dict.fromkeys(out))


def story_rejection_reasons(
    answer: Any, action: dict[str, Any], parts: list[dict[str, Any]]
) -> list[str]:
    """Why the answer is not a usable story summary; empty when it is.

    The prompt's contract (an object of exactly ``summary``, 80-1,200 characters), and the
    checks a schema cannot make: two to five sentences, not a restatement of the title,
    no placeholder text, and no person the parts and key entities do not name.
    """
    if not isinstance(answer, dict):
        return ["not_a_json_object"]
    reasons: list[str] = []
    if set(answer) - {"summary"}:
        reasons.append("unexpected_keys")
    summary = answer.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return [*reasons, "summary_missing"]
    summary = summary.strip()
    if len(summary) < STORY_SUMMARY_MIN:
        reasons.append("summary_too_short")
    if len(summary) > STORY_SUMMARY_MAX:
        reasons.append("summary_too_long")
    sentences = sentence_count(summary)
    if sentences < STORY_SENTENCES_MIN:
        reasons.append("too_few_sentences")
    if sentences > STORY_SENTENCES_MAX:
        reasons.append("too_many_sentences")
    folded, title = _fold(summary), _fold(action.get("title"))
    if folded and title and folded in title:
        reasons.append("restates_title")
    if _placeholder(summary):
        reasons.append("placeholder")
    if unknown_names(summary, action, parts):
        reasons.append("unknown_person")
    return list(dict.fromkeys(reasons))


def trimmed_story_answer(
    answer: Any, reasons: list[str], action: dict[str, Any], parts: list[dict[str, Any]]
) -> Any:
    """1.3.0: the story answer cut to :data:`STORY_SENTENCES_MAX` sentences when that is
    all that was wrong with it, else ``None``."""
    if not reasons or not set(reasons) <= STORY_TRIMMABLE or not isinstance(answer, dict):
        return None
    out = dict(answer)
    out["summary"] = trim_sentences(" ".join(str(answer.get("summary") or "").split()),
                                    STORY_SENTENCES_MAX)  # fmt: skip
    return out if not story_rejection_reasons(out, action, parts) else None


def story_skipped(reason: str, **extra: Any) -> dict[str, Any]:
    """A ``summarize_story`` result that leaves the story's summary as it was."""
    return {
        "status": SKIPPED,
        "reason": reason,
        "summary": None,
        "contribution": None,
        "attempts": 0,
        "latencyMs": 0,
        "usage": {"inputTokens": 0, "outputTokens": 0},
        "cached": False,
        **extra,
    }


def apply_story_result(
    actions: list[dict[str, Any]], action_id: str, result: dict[str, Any]
) -> list[dict[str, Any]]:
    """The actions with ``result`` on the ``summarize_story`` action ``action_id``."""
    out = copy.deepcopy(actions)
    for action in out:
        if (
            isinstance(action, dict)
            and action.get("id") == action_id
            and action.get("kind") == SUMMARIZE_STORY
        ):
            action["result"] = dict(result)
    return out


def _cut(text: Any, limit: int) -> str:
    clean = _clean(text)
    if len(clean) <= limit:
        return clean
    head = clean[: limit - 1].rstrip()
    return f"{head}…"


def write_back(
    current: dict[str, Any] | None,
    stories: dict[str, dict[str, Any]],
    part_summaries: dict[str, str],
    no_change: Any,
):
    """The ``update`` of one source's stories document.

    ``stories``: story mint key -> ``{status, reason, summary, partCount}`` of this
    batch's story summaries. A summarized one sets the story's ``summary`` (≤ 1,200
    characters), ``summary_status``, ``summary_reason`` and ``summary_part_count``; a
    skipped one records its status and reason and keeps the summary it had.
    ``part_summaries``: part mint key -> this batch's interview description, kept on every
    part with that ``entity_mint_key`` (≤ 400 characters). Every other key, and the
    schema, is kept. An absent or unreadable document is left alone.
    """
    if not isinstance(current, dict) or current.get("schema") != STORIES_SCHEMA:
        return no_change
    body = copy.deepcopy(current)
    changed = False
    for story in (body.get("stories") or {}).values():
        if not isinstance(story, dict):
            continue
        update = stories.get(_clean(story.get("mint_key")))
        if update is not None:
            if update.get("status") == SUMMARIZED and _clean(update.get("summary")):
                fields = {
                    "summary": _cut(update["summary"], STORY_SUMMARY_MAX),
                    "summary_status": SUMMARIZED,
                    "summary_reason": None,
                    "summary_part_count": int(update.get("partCount") or 0),
                }
            else:
                fields = {
                    "summary_status": SKIPPED,
                    "summary_reason": _clean(update.get("reason")) or "other",
                }
            for key, value in fields.items():
                if story.get(key) != value:
                    story[key] = value
                    changed = True
        for part in story.get("parts") or []:
            if not isinstance(part, dict):
                continue
            text = part_summaries.get(_clean(part.get("entity_mint_key")))
            if not text:
                continue
            cut = _cut(text, PART_SUMMARY_CHARS)
            if part.get("summary") != cut:
                part["summary"] = cut
                changed = True
    return body if changed else no_change


# ---------------------------------------------------------------- proposals


def _instant_seconds(value: Any) -> float | None:
    text = _clean(value)
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.timestamp()


def story_block(entity: dict[str, Any]) -> dict[str, Any]:
    """An entity's ``entity.story`` block, else its flat mint-time metadata."""
    metadata = entity.get("metadata") if isinstance(entity.get("metadata"), dict) else {}
    block = metadata.get("entity.story")
    return block if isinstance(block, dict) else metadata


def _span(block: dict[str, Any]) -> tuple[float, float] | None:
    start, end = _instant_seconds(block.get("startAt")), _instant_seconds(block.get("endAt"))
    if start is None:
        return None
    return start, end if end is not None and end >= start else start


def judge_candidate(
    story: dict[str, Any], candidate: dict[str, Any]
) -> tuple[str | None, list[str]]:
    """``(reason, shared ids)`` when ``candidate`` may be the same story, else ``(None, [])``.

    ``story`` is the action's metadata block; ``candidate`` the entity read back. Kept
    when the candidate is not merged, its span lies within 24 h of the story's, it shares
    at least two key entity ids, and it comes from another source (``cross_source``) or
    from the same source and is final (``resumed_after_idle``).
    """
    lifecycle = _clean(candidate.get("lifecycleState") or candidate.get("lifecycle_state"))
    if lifecycle == "merged" or _clean(candidate.get("mergedInto") or candidate.get("merged_into")):
        return None, []
    block = story_block(candidate)
    mine, theirs = _span(story), _span(block)
    if mine is None or theirs is None:
        return None, []
    gap = max(0.0, theirs[0] - mine[1], mine[0] - theirs[1])
    if gap > MATCH_WINDOW_SECONDS:
        return None, []
    own = {_clean(x) for x in story.get("keyEntityIds") or [] if _clean(x)}
    shared = sorted(own & {_clean(x) for x in block.get("keyEntityIds") or [] if _clean(x)})
    if len(shared) < MATCH_MIN_SHARED:
        return None, []
    source, other = _clean(story.get("sourceAssetId")), _clean(block.get("sourceAssetId"))
    if source and other and source != other:
        return "cross_source", shared
    if source and other == source and _clean(block.get("analysisStatus")) == "final":
        return "resumed_after_idle", shared
    return None, []


def _sha8(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def proposal_action(
    action: dict[str, Any],
    candidate_id: str,
    candidate_block: dict[str, Any],
    *,
    reason: str,
    score: float,
    shared: list[str],
    now: str,
) -> dict[str, Any]:
    """One ``possibly-same-story`` ``set_links`` action, newer -> older.

    The id ``p-{sha256(storyMintKey)[:8]}-{sha256(candidateId)[:8]}`` is stable, so the
    same pair proposed again replays; ``skipIfEitherDirection`` writes a pair once
    whichever story proposed it. Best effort: ack ignores ``p-`` ids.
    """
    mint = _clean(action.get("storyMintKey"))
    story = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
    mine, theirs = _span(story), _span(candidate_block)
    own_ref: dict[str, str] = {"mintKey": mint}
    their_ref: dict[str, str] = {"entityId": candidate_id}
    newer_first = mine is None or theirs is None or mine[0] >= theirs[0]
    source, target = (own_ref, their_ref) if newer_first else (their_ref, own_ref)
    out: dict[str, Any] = {
        "id": f"p-{_sha8(mint)}-{_sha8(candidate_id)}",
        "kind": "set_links",
        "storyKey": action.get("storyKey"),
        "links": [
            {
                "relationshipType": "possibly-same-story",
                "from": source,
                "to": target,
                "metadata": {
                    "reason": reason,
                    "score": round(float(score), 4),
                    "sharedEntityIds": list(shared),
                    "proposedBy": "live-stories",
                    "proposedAt": now,
                },
            }
        ],
        "skipIfEitherDirection": True,
    }
    if action.get("id"):
        # Written only once the story's own summary write applied.
        out["dependsOn"] = [str(action["id"])]
    return out


# ---------------------------------------------------------------- 1.2.0 canonical names


def canonical_text(text: Any, request: dict[str, Any]) -> Any:
    """``text`` with each participant's ``variants`` replaced by its ``name`` (1.2.0).

    reconcile-live-partition 1.7.0 sends each participant's resolved person's name as
    ``name`` and the spellings it replaces as ``variants``; the model may still echo a
    variant it heard. Non-strings are returned unchanged.
    """
    if not isinstance(text, str) or not text:
        return text
    out = text
    for p in request.get("participants") or []:
        if not isinstance(p, dict) or not _clean(p.get("name")):
            continue
        name = _clean(p.get("name"))
        names = {name, *(_clean(v) for v in p.get("variants") or [] if _clean(v))}
        if len(names) < 2:
            continue
        # One alternation, longest first, with the name itself among the alternatives: an
        # occurrence of the name is consumed unchanged, so a shorter variant inside it
        # ("Sarah" in "Sarah Jones") is never rewritten. Word boundaries keep a variant out
        # of an unrelated word ("Ed" in "education"); a possessive "'s" still matches.
        alternation = "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))
        pattern = re.compile(rf"(?<![\w'-])(?:{alternation})(?![\w-]|'(?!s\b))", re.IGNORECASE)
        out = pattern.sub(lambda _m, name=name: name, out)
    return out


def canonical_result(result: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """A summarized result with :func:`canonical_text` applied to its description, its
    contribution's strings and each person's summary."""
    if result.get("status") != SUMMARIZED:
        return result

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return canonical_text(value, request)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    out = dict(result)
    out["description"] = canonical_text(result.get("description"), request)
    if result.get("title"):
        # 1.3.0: the title names people by their resolved person's spelling too.
        out["title"] = canonical_text(result.get("title"), request)
    if isinstance(result.get("persons"), list):
        out["persons"] = [
            {**p, "summary": canonical_text(p.get("summary"), request)}
            if isinstance(p, dict)
            else p
            for p in result["persons"]
        ]
    if result.get("contribution") is not None:
        out["contribution"] = walk(result["contribution"])
    return out
