"""Live stories for reconcile-live-partition 1.8.0 (live stories spec).

Pure: no I/O, no clock (``now`` is passed in as an ISO string). The handler reads and
writes the documents; these functions decide.

**The stories document** (slot ``stories``, group = the source asset id, shape
``live-source-stories/1``): the source's open stories with their parts, the hosts seen,
the hours that took parts, ``parts_index`` (one entry per ``{hour}:{seq}`` part, so a
re-settled segment reuses its story), tombstones of final stories, and the story outbox
(ids ``s{n}``). One document per source, so every hour of the source reads and extends the
same stories. Its own budget is 2 MiB of compact JSON.

**Assignment** (:func:`assign`). For each storyable segment settled in a
run (a minted interview, or a monologue of 20 s or more), in time order:

1. a part already in ``parts_index`` is reused (no second story action);
2. the prompt's ``story`` claim is read; an invalid one is a ``new`` titled by the subject;
3. ``continues`` is the model's call (1.8.0) and is accepted unless the story is not
   open or lies beyond the maximum gap of its nearest part. Neither title wording nor
   entities refuse it. A refused claim starts a separate story and a
   ``possibly-same-story`` proposal; a claim that met a closed story inside the gap
   records ``continues_claim`` so the hour-close merge joins the two
   (:func:`_merge_adjacent`, case B). The hard-conflict test (:func:`_hard_conflict`:
   both have a named interview guest, the guests differ, and no key person or
   organization is shared once guest affiliations are left out) applies only to joins
   the model did not ask for: a ``new`` claim's same-subject join and the hour-close
   merge of adjacent stories (case A);
4. ``new`` starts a story, with a ``possible_continuation`` proposal to every other open
   story close in time that shares two key entities;
5. an introduction joins the interview it introduces (:func:`_apply_intro_rule`): the
   monologue right before an interview moves to the interview's story when it names the
   guest, shares a key person or organization, or shares two subject words with it.

**Actions** go to the story outbox: the story mint (``upsert_entity``), the monologue mint
and its ``contains-monologue`` link, ``part-of-story``, ``contains-story`` per (story,
hour), the complete ``entity.story`` block (``update_entity_metadata``), ``has-key-entity``
links, proposals and one ``summarize_story`` per story touched, after its metadata. The
outbox keeps at most one pending metadata write, one summary and one ``contains-story`` per
(story, hour): a newer one replaces the older (supersession), so a late retry never writes
an older block over a newer one.

**Closing.** A story goes final when the source's settled media time passes its last part
by the idle timeout (:func:`close_idle`), when no hour of the source is open and the wall
clock does (:func:`close_idle_wall`), at its 200th part, or when its entity is merged or
removed (in:func:`acknowledge`). Its rows stay on the hour's story lane.
An hour entry no run refreshes for the idle timeout plus 3 h is stale (:func:`hour_is_stale`)
and holds neither close back; with ``liveStories`` off, :func:`record_hour` still records
the hour and runs the idle close (review B1).
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import live as lv

SCHEMA = "live-source-stories/1"
INDEX_SCHEMA = "live-story-sources/1"
STORY_TYPE = "story"
MONOLOGUE_TYPE = "monologue"
STORY_NAMESPACE = "entity.story"
MONOLOGUE_NAMESPACE = "entity.monologue"
INTERVIEW = "interview"
MONOLOGUE = "monologue"

#: Design bounds.
BUDGET_BYTES = 2_097_152
MAX_OPEN = 50
MAX_PARTS_PER_STORY = 200
MAX_PARTS_TOTAL = 1500
MAX_KEY_ENTITIES = 40
MAX_HOSTS = 50
PART_SUMMARY_CHARS = 400
EXCERPT_CHARS = 600
STORY_SUMMARY_CHARS = 1200
NAME_CHARS = 200
TITLE_MIN, TITLE_MAX = 3, 120
PRUNE_SECONDS = 48 * 3600
#: An ``open`` hour entry is refreshed at least this often by the hour's runs, even when
#: nothing else in it changed, so a live hour never looks stale (review B1).
HOUR_HEARTBEAT_SECONDS = 900
#: An ``open`` hour entry not refreshed for ``idle_seconds`` plus this long is stale: no
#: run of that hour is coming (it was abandoned, or its document went away). It then stops
#: holding the analysed point back and stops blocking :func:`close_idle_wall`. The margin
#: is the prepare step's default stall-close window (7,200 s), after which a stalled hour
#: is closed, plus one hourly sweep.
STALE_HOUR_MARGIN_SECONDS = 7200 + 3600
#: The key entities and topics a story links to.
TOP_KEY_ENTITIES = 12
TOP_TOPICS = 3
#: A monologue shorter than this never joins a story.
MONOLOGUE_MIN_MS = 20_000
#: ``contains-story`` carries at most this many parts (the player's ``MAX_RANGE_PARTS``).
MAX_CONTAINS_PARTS = 16
#: ``summarize_story`` sends this many newest parts in full.
SUMMARY_FULL_PARTS = 40
#: defaults and bounds of the package variables.
DEFAULT_MAX_GAP_SECONDS = 1200
DEFAULT_IDLE_SECONDS = 1800
MAX_GAP_BOUNDS = (300, 7200)
IDLE_BOUNDS = (600, 14400)
NS_PER_MS = 1_000_000
NS_PER_S = 1_000_000_000

DECISIONS = ("continues", "new", "none")
EVIDENCE = ("same_event", "same_subject", "same_key_entities", "anchor_return")
CLAIM_KEYS = (
    "decision",
    "story_key",
    "title",
    "evidence",
    "evidence_note",
    "key_people",
    "key_organizations",
    "key_locations",
)
#: The claim's key lists, their limits and the entity type each resolves to.
CLAIM_LISTS = {
    "key_people": (6, "person"),
    "key_organizations": (6, "organization"),
    "key_locations": (4, "location"),
}
STORY_KEY = re.compile(r"^(S[0-9]{1,6}|N[0-9]{1,3})$")
#: A failed story-entity action with one of these codes closes the story (resolved
#: finding 1): the user merged, trashed or deleted it. Link failures never close one.
UNAVAILABLE_CODES = frozenset({"ENTITY_MERGED", "ENTITY_TRASHED", "ENTITY_PURGING", "NOT_FOUND"})
STORY_ENTITY_KINDS = frozenset({"upsert_entity", "update_entity_metadata", "summarize_story"})
#: 1.8.0: why a ``continues`` claim was refused. Only these two remain: the story is
#: not open, or it is beyond ``storyMaxGapSeconds``. The model's call is otherwise
#: trusted; neither title similarity nor entities refuse it.
REFUSAL_CHECKS = ("story_not_open", "gap")
#: 1.7.0: a new story joins an open story of the source with this title similarity
#: inside ``storyMaxGapSeconds`` instead of being minted twice (live story issue 3).
SAME_SUBJECT_MIN = 0.6
#: 1.7.6: two final stories whose parts are at most this far apart, with no other story's
#: part between them, are adjacent; adjacent stories that share a key person or
#: organization and are not in hard conflict are merged (:func:`_mergeable` case A).
ADJACENT_GAP_SECONDS = 30
#: The key-entity types that identify a story's subject for the hard-conflict test and
#: the merges: people and organizations, never places or topics.
ADJACENT_KEY_TYPES = frozenset({"person", "organization"})
#: 1.8.0 introduction rule: the content words a monologue's subject must share with the
#: interview that follows it, and the shortest guest last name matched in its words.
INTRO_WORDS_MIN = 2
INTRO_NAME_MIN = 3
#: 1.7.6: a tombstone keeps its parts (and so stays mergeable) up to this many.
TOMBSTONE_PARTS_MAX = 16
#: Words that carry no subject.
_STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "over",
        "says",
        "said",
        "than",
        "that",
        "the",
        "their",
        "this",
        "to",
        "up",
        "was",
        "what",
        "when",
        "why",
        "will",
        "with",
    ]
)


class StoriesUnreadable(ValueError):
    """The stored document is not ``live-source-stories/1``: never overwrite it."""


# ---------------------------------------------------------------- helpers


def fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def cut(text: Any, limit: int) -> str:
    """``text`` cut to ``limit`` characters at a word boundary."""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    head = value[:limit]
    space = head.rfind(" ")
    return (head[:space] if space > limit // 2 else head).rstrip()


def iso_ns(ns: int) -> str:
    """Epoch nanoseconds as ISO UTC with milliseconds (``2026-11-23T18:02:42.580Z``)."""
    seconds, rem = divmod(int(ns), NS_PER_S)
    moment = datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=rem // 1000)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def parse_iso(value: Any) -> float | None:
    """An ISO timestamp as epoch seconds; ``None`` when it does not parse."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def doc_bytes(value: Any) -> int:
    """The store's measure: compact, sorted UTF-8 JSON (``state.put``)."""
    return len(
        json.dumps(
            value, separators=(",", ":"), sort_keys=True, ensure_ascii=False, default=str
        ).encode("utf-8")
    )


def _range(start_ms: int, end_ms: int) -> dict[str, Any]:
    return {
        "start_time": {"value": round(start_ms / 1000.0, 3), "rate": 1},
        "duration": {"value": round((end_ms - start_ms) / 1000.0, 3), "rate": 1},
    }


def _drop_empty(values: dict[str, Any]) -> dict[str, Any]:
    """Leave out ``None`` and empty values (resolved finding 9, as ``_interview_entity``)."""
    return {k: v for k, v in values.items() if v is not None and v != "" and v != [] and v != {}}


def policy_of(policy: dict[str, Any] | None) -> dict[str, int]:
    """``{max_gap_seconds, idle_seconds}`` with the defaults."""
    policy = policy or {}
    gap = policy.get("max_gap_seconds")
    idle = policy.get("idle_seconds")
    return {
        "max_gap_seconds": int(DEFAULT_MAX_GAP_SECONDS if gap is None else gap),
        "idle_seconds": int(DEFAULT_IDLE_SECONDS if idle is None else idle),
    }


# ---------------------------------------------------------------- the document


def blank(source_asset_id: str = "") -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source_asset_id": source_asset_id,
        "next_n": 1,
        "hosts": {},
        "hours": {},
        "parts_index": {},
        "stories": {},
        "tombstones": {},
        "outbox": {"seq": 0, "pending": [], "failed": []},
    }


def load(value: Any, source_asset_id: str = "") -> dict[str, Any]:
    """The stored document (a copy), or a blank one when absent.

    Raises :class:`StoriesUnreadable` for any other schema: a document this code cannot
    read is never overwritten.
    """
    if value is None:
        return blank(source_asset_id)
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        found = value.get("schema") if isinstance(value, dict) else type(value).__name__
        raise StoriesUnreadable(f"the stories document is {found!r}, not {SCHEMA!r}")
    doc = copy.deepcopy(value)
    base = blank(source_asset_id or str(doc.get("source_asset_id") or ""))
    for key, default in base.items():
        doc.setdefault(key, default)
    if not doc.get("source_asset_id"):
        doc["source_asset_id"] = source_asset_id
    return doc


# ---------------------------------------------------------------- the claim


def _names(value: Any, limit: int) -> list[dict[str, str]] | None:
    if not isinstance(value, list) or len(value) > limit:
        return None
    out: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return None
        name = " ".join(item["name"].split())
        if not 1 <= len(name) <= NAME_CHARS:
            return None
        out.append({"name": name})
    return out


def _valid_claim(raw: Any) -> dict[str, Any] | None:
    """The claim normalized, or ``None`` when it breaks the contract."""
    if not isinstance(raw, dict) or any(key not in raw for key in CLAIM_KEYS):
        return None
    decision = raw.get("decision")
    if decision not in DECISIONS:
        return None
    if decision == "none":
        # The model said the segment belongs to no story: never turned into a new one.
        return {"decision": "none", "story_key": None, "title": None, "evidence": [],
                "evidence_note": "", "key_people": [], "key_organizations": [],
                "key_locations": []}  # fmt: skip
    key = raw.get("story_key")
    if key is not None and (not isinstance(key, str) or not STORY_KEY.fullmatch(key)):
        return None
    if decision == "continues" and key is None:
        return None
    if decision == "new" and key is not None and not key.startswith("N"):
        return None
    title = raw.get("title")
    if title is None and decision in ("continues", "new"):
        # The output schema lets the model send a null title, and it does for a segment
        # that carries on an open story (the story keeps its first part's name). Refusing
        # the claim for it turned a verified continuation into a silent new story with no
        # key entities and so no proposal; parse_claim supplies the subject instead.
        title = ""
    elif not isinstance(title, str) or not TITLE_MIN <= len(title.strip()) <= TITLE_MAX:
        return None
    evidence = raw.get("evidence")
    if not isinstance(evidence, list) or len(evidence) > 4:
        return None
    if any(e not in EVIDENCE for e in evidence):
        return None
    if decision == "continues" and not evidence:
        return None
    note = raw.get("evidence_note")
    if not isinstance(note, str) or len(note) > 300:
        return None
    claim: dict[str, Any] = {
        "decision": decision,
        "story_key": key,
        "title": " ".join(title.split()),
        "evidence": list(dict.fromkeys(evidence)),
        "evidence_note": note,
    }
    for name, (limit, _type) in CLAIM_LISTS.items():
        values = _names(raw.get(name), limit)
        if values is None:
            return None
        claim[name] = values
    return claim


def _subject_title(segment: dict[str, Any]) -> str:
    title = cut(segment.get("subject") or segment.get("boundary_reason") or "", TITLE_MAX)
    return title if len(title) >= TITLE_MIN else "Story"


def parse_claim(segment: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """``(claim, valid)``. A missing or invalid claim is ``new`` titled by the subject."""
    claim = _valid_claim(segment.get("story"))
    if claim is not None:
        # A null continues/new title stands in as the subject; a "none" claim names no
        # story and keeps its title None.
        if claim["decision"] != "none" and not claim["title"]:
            claim["title"] = _subject_title(segment)
        return claim, True
    return (
        {
            "decision": "new",
            "story_key": None,
            "title": _subject_title(segment),
            "evidence": [],
            "evidence_note": "",
            "key_people": [],
            "key_organizations": [],
            "key_locations": [],
        },
        False,
    )


# ---------------------------------------------------------------- key entities


def k_seg(
    doc: dict[str, Any], hour: dict[str, Any], segment: dict[str, Any], claim: dict[str, Any]
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """``(key entities, hosts)`` of a segment.

    Key entities, id -> ``{type, name}``: the claim's resolved key people, organizations
    and places, and the participants with ``side: guest`` with their resolved
    affiliation. A name the hour has not resolved is kept as ``name:<folded>`` for the
    overlap check. ``mentioned_people`` and the segment's ``locations`` are never key
    entities: a passing mention (Donald Trump in seq 4, 6 and 12 of the reference hour)
    must not tie unrelated stories together. Hosts (``side: host``) are returned so the
    caller records them, and every known host is removed.
    """
    found: dict[str, dict[str, str]] = {}
    for list_name, (_limit, entity_type) in CLAIM_LISTS.items():
        for item in claim.get(list_name) or []:
            name = item.get("name") if isinstance(item, dict) else None
            if not fold(name):
                continue
            ident = lv.resolved_id(hour, entity_type, name) or f"name:{fold(name)}"
            found.setdefault(ident, {"type": entity_type, "name": str(name)})
    hosts: dict[str, str] = {}
    host_names: set[str] = set()
    for p in segment.get("participants") or []:
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        side = p.get("side")
        if side == "host":
            person = lv.participant_id(hour, p)
            if person:
                hosts[person] = str(name or person)
            if fold(name):
                host_names.add(fold(name))
            continue
        if side != "guest":
            # Only an explicit guest is a key entity: an anchor whose side is missing
            # must never tie stories together.
            continue
        person = lv.participant_id(hour, p) or (f"name:{fold(name)}" if fold(name) else "")
        if person:
            found.setdefault(person, {"type": "person", "name": str(name or "")})
        affiliation = p.get("affiliation")
        if fold(affiliation):
            org = lv.resolved_id(hour, "organization", affiliation) or f"name:{fold(affiliation)}"
            # 1.8.0: flagged, so the hard-conflict test can leave it out: two guests who
            # work for the same organization do not make their interviews one subject.
            found.setdefault(org, {"type": "organization", "name": str(affiliation)})[
                "affiliation"
            ] = True
    known = set(doc.get("hosts") or {}) | set(hosts)
    known_names = (
        host_names
        | {fold(n) for n in (doc.get("hosts") or {}).values()}
        | {fold(n) for n in hosts.values()}
    )
    # 1.7.1: this segment's own guests stay key entities even when a past mislabel
    # recorded them as hosts of the source (see :func:`segment_guests`).
    guest_ids, guest_names = segment_guests(hour, segment)
    known -= guest_ids - set(hosts)
    known_names -= guest_names - host_names
    for ident in list(found):
        info = found[ident]
        if ident in known or (info["type"] == "person" and fold(info["name"]) in known_names):
            del found[ident]
    return found, hosts


def segment_guests(hour: dict[str, Any], segment: dict[str, Any]) -> tuple[set[str], set[str]]:
    """1.7.1: ``(person ids, folded names)`` of the participants ``segment`` labels
    ``side: guest``.

    One ``side: host`` label records a person in the source's hosts for good, so a guest
    the model once called the host lost every later story key and interview. The
    segment's own guest label wins over that record: :func:`k_seg` keeps the guest as a
    key entity, :func:`assign` removes them from the recorded hosts, and the guest rule
    (``live.has_guest``) keeps the interview.
    """
    ids: set[str] = set()
    names: set[str] = set()
    for p in segment.get("participants") or []:
        if not isinstance(p, dict) or p.get("side") != "guest":
            continue
        person = lv.participant_id(hour, p)
        if person:
            ids.add(person)
        if fold(p.get("name")):
            names.add(fold(p.get("name")))
    return ids, names


def content_words(text: Any) -> set[str]:
    """The folded content words of ``text`` (no stop words, at least 3 characters)."""
    words = re.findall(r"[0-9a-z]+", fold(text))
    return {w for w in words if len(w) >= 3 and w not in _STOP_WORDS}


def subject_similarity(title: Any, story: dict[str, Any] | str) -> float:
    """Jaccard of the content words of ``title`` and of the story's title and top topics.

    ``story`` may be a title string. 0.0 when either side has no content word.
    """
    if isinstance(story, dict):
        topics = sorted(
            (story.get("topics") or {}).values(),
            key=lambda t: -int((t or {}).get("parts") or 0),
        )[:TOP_TOPICS]
        other = content_words(story.get("title")) | {
            w for t in topics for w in content_words((t or {}).get("name"))
        }
    else:
        other = content_words(story)
    mine = content_words(title)
    if not mine or not other:
        return 0.0
    return len(mine & other) / len(mine | other)


def overlap(seg: dict[str, dict[str, str]], story: dict[str, Any]) -> list[str]:
    """The key entities a segment shares with a story: ids, then folded names."""
    entities = story.get("key_entities") or {}
    shared = sorted(set(seg) & set(entities))
    if shared:
        return shared
    seg_names = {
        fold(info.get("name")): ident for ident, info in seg.items() if fold(info.get("name"))
    }
    story_names = {fold(e.get("name")) for e in entities.values() if isinstance(e, dict)}
    return sorted(seg_names[name] for name in set(seg_names) & story_names)


def gap_ns(start_ns: int, end_ns: int, story: dict[str, Any]) -> int | None:
    """The minimum over the story's parts of the distance to ``[start_ns, end_ns)``."""
    distances = [
        max(0, start_ns - int(p["end_ns"]), int(p["start_ns"]) - end_ns)
        for p in story.get("parts") or []
        if isinstance(p, dict)
    ]
    return min(distances) if distances else None


def _add_keys(story: dict[str, Any], keys: dict[str, dict[str, Any]], end_ns: int) -> None:
    """Count one part's key entities into ``story``; 1.8.0: an ``affiliation`` flag, once
    set on either side, stays set (so a guest's employer never becomes a shared subject)."""
    entities = story.setdefault("key_entities", {})
    for ident, info in keys.items():
        record = dict(entities.get(ident) or {"type": info["type"], "name": info["name"],
                                              "parts": 0, "last_ns": 0})  # fmt: skip
        record["parts"] = int(record.get("parts") or 0) + 1
        record["last_ns"] = max(int(record.get("last_ns") or 0), int(end_ns))
        if info.get("name"):
            record["name"] = info["name"]
        if info.get("affiliation"):
            record["affiliation"] = True
        entities[ident] = record
    while len(entities) > MAX_KEY_ENTITIES:
        weakest = min(
            entities.items(),
            key=lambda item: (int(item[1].get("parts") or 0), int(item[1].get("last_ns") or 0),
                              item[0]),
        )  # fmt: skip
        entities.pop(weakest[0])


def _drop_keys(story: dict[str, Any], keys: Any) -> None:
    """1.8.0: take back the key entities one part contributed (a moved introduction). A
    legacy part without ``keys`` takes nothing back."""
    entities = story.get("key_entities") or {}
    for ident in keys or []:
        record = entities.get(ident)
        if not isinstance(record, dict):
            continue
        left = int(record.get("parts") or 1) - 1
        if left <= 0:
            entities.pop(ident)
        else:
            entities[ident] = {**record, "parts": left}


def top_entities(story: dict[str, Any], hosts: Any) -> dict[str, str]:
    """id -> entity kind: the top 12 key entities (by parts, then last seen) and top 3
    topics. Unresolved names and hosts are never linked."""
    host_ids = set(hosts or {})
    ranked = sorted(
        (
            (ident, e)
            for ident, e in (story.get("key_entities") or {}).items()
            if not ident.startswith("name:") and ident not in host_ids and isinstance(e, dict)
        ),
        key=lambda item: (-int(item[1].get("parts") or 0), -int(item[1].get("last_ns") or 0),
                          item[0]),
    )  # fmt: skip
    out = {ident: str(e.get("type") or "") for ident, e in ranked[:TOP_KEY_ENTITIES]}
    topics = sorted(
        (story.get("topics") or {}).items(),
        key=lambda item: (-int((item[1] or {}).get("parts") or 0), item[0]),
    )
    for ident, _t in topics[:TOP_TOPICS]:
        out.setdefault(ident, "topic")
    return out


# ---------------------------------------------------------------- the metadata block


def story_metadata(story: dict[str, Any], now: str) -> dict[str, Any]:
    """The complete ``entity.story`` block, written whole every time.

    REPLACE semantics per namespace: a partial block would erase what it leaves out, so
    this builds every field from the stories document. ``None`` and empty values are left
    out (resolved finding 9).
    """
    parts = [p for p in story.get("parts") or [] if isinstance(p, dict)]
    final = story.get("status") == "final"
    source = str(story.get("source_asset_id") or "")
    summary = cut(story.get("summary"), STORY_SUMMARY_CHARS)
    starts = [int(p["start_ns"]) for p in parts]
    ends = [int(p["end_ns"]) for p in parts]
    block = {
        "name": str(story.get("title") or ""),
        "description": summary,
        "summary": summary,
        "summaryStatus": story.get("summary_status") or "pending",
        "summaryReason": story.get("summary_reason"),
        "analysisStatus": "final" if final else "live",
        "closedReason": story.get("closed_reason") if final else None,
        "startAt": iso_ns(min(starts)) if starts else None,
        "endAt": iso_ns(max(ends)) if ends else None,
        "hourAssetIds": sorted(
            {str(p.get("hour_asset_id")) for p in parts if p.get("hour_asset_id")}
        ),
        "sourceAssetId": source,
        "sourceAssetIds": [source] if source else [],
        "partCount": len(parts),
        "keyEntityIds": sorted(str(x) for x in story.get("linked_key_entities") or []),
        "lastAnalysedAt": now,
    }
    return _drop_empty(block)


def _story_entity(story: dict[str, Any], hour_asset_id: str, seq: int, now: str) -> dict[str, Any]:
    source = str(story.get("source_asset_id") or "")
    return {
        "mintKey": story["mint_key"],
        "entityTypeId": STORY_TYPE,
        "name": str(story.get("title") or "Story"),
        "externalIds": {"medialake:story": f"{source}:{hour_asset_id}:{seq}"},
        "metadataNamespace": STORY_NAMESPACE,
        "metadata": story_metadata(story, now),
    }


def monologue_mint_key(hour_asset_id: str, seq: int) -> str:
    """``live-monologue:{hourAssetId}:{seq}``."""
    return f"live-monologue:{hour_asset_id}:{seq}"


def story_mint_key(source_asset_id: str, hour_asset_id: str, seq: int) -> str:
    """``live-story:{source}:{firstHour}:{firstSeq}``: a lost or expired
    document can never make a new story reuse an old one's entity."""
    return f"live-story:{source_asset_id}:{hour_asset_id}:{seq}"


# ---------------------------------------------------------------- the outbox


class _Box:
    """The story outbox: ids ``s{n}`` and per-story supersession."""

    def __init__(self, doc: dict[str, Any]) -> None:
        box = doc.get("outbox") or {}
        self.seq = int(box.get("seq") or 0)
        self.pending = [a for a in box.get("pending") or [] if isinstance(a, dict)]
        self.failed = list(box.get("failed") or [])
        self.new: list[dict[str, Any]] = []

    def add(self, kind: str, *, story_key: str, supersede: str | None = None, **body: Any) -> str:
        if supersede:
            self.pending = [a for a in self.pending if a.get("supersedeKey") != supersede]
            self.new = [a for a in self.new if a.get("supersedeKey") != supersede]
        self.seq += 1
        action = {
            "id": f"s{self.seq}",
            "kind": kind,
            "attempts": 0,
            "last_error": None,
            "storyKey": story_key,
            **({"supersedeKey": supersede} if supersede else {}),
            **{k: v for k, v in body.items() if v is not None},
        }
        if not action.get("dependsOn"):
            action.pop("dependsOn", None)
        self.new.append(action)
        return action["id"]

    def find(self, action_id: str) -> dict[str, Any] | None:
        return next((a for a in self.new if a.get("id") == action_id), None)

    def dump(self) -> dict[str, Any]:
        return {"seq": self.seq, "pending": self.pending + self.new, "failed": self.failed}


def _link(rel: str, source: dict[str, Any], target: dict[str, Any], meta: dict[str, Any]):
    return {"relationshipType": rel, "from": source, "to": target, "metadata": _drop_empty(meta)}


# ---------------------------------------------------------------- one run


@dataclass
class StoryRun:
    """What one run of :func:`assign` (or a close) decided."""

    doc: dict[str, Any]
    #: Actions this run added to the story outbox (some may be superseded already).
    actions: list[dict[str, Any]] = field(default_factory=list)
    #: Whether the document differs from the one read (the handler writes only then).
    changed: bool = False
    #: 1.7.0: parts taken out of their story (a re-settled or retracted segment).
    dropped: list[dict[str, Any]] = field(default_factory=list)
    #: Whether this run appended to ``hour.story_lane``.
    lane_changed: bool = False
    claim_invalid: int = 0
    refused: dict[str, int] = field(default_factory=dict)
    without_origin: bool = False
    closed: list[str] = field(default_factory=list)
    assigned: list[dict[str, Any]] = field(default_factory=list)
    #: 1.7.6: adjacent final stories merged, ``{"loser", "survivor"}`` story keys.
    merged: list[dict[str, str]] = field(default_factory=list)
    #: 1.8.0: introductions moved to the interview they introduce: ``moved`` (a part of a
    #: story with other parts), ``merged`` (a story of the introduction alone) and
    #: ``skipped`` (a tombstone with other parts, left alone).
    intro: dict[str, int] = field(default_factory=dict)
    #: ``(bytes before, bytes after)`` of the budget pass.
    budget: tuple[int, int] = (0, 0)


class _Run:
    def __init__(
        self,
        doc: dict[str, Any],
        hour: dict[str, Any] | None,
        policy: dict[str, Any] | None,
        now: str,
        *,
        tenant_id: str = "",
        cues: list[dict[str, Any]] | None = None,
        interview_mints: dict[int, str] | None = None,
    ) -> None:
        self.original = copy.deepcopy(doc)
        self.doc = doc
        self.hour = hour
        self.policy = policy_of(policy)
        self.now = now
        self.tenant_id = tenant_id
        self.cues = cues or []
        self.interview_mints = interview_mints or {}
        self.box = _Box(doc)
        #: Story key -> the id of its ``upsert_entity`` when minted in this run.
        self.upserts: dict[str, str] = {}
        #: Story keys touched (a part added or closed), in order, and the hours touched.
        self.touched: list[str] = []
        self.touched_hours: dict[str, list[str]] = {}
        self.result = StoryRun(doc=doc)
        self.proposed: set[tuple[str, str]] = set()

    # -- small helpers --------------------------------------------------

    @property
    def stories(self) -> dict[str, dict[str, Any]]:
        return self.doc.setdefault("stories", {})

    def _open(self) -> list[dict[str, Any]]:
        return [s for s in self.stories.values() if s.get("status") == "open"]

    def _touch(self, key: str, hour_asset_id: str | None = None) -> None:
        if key not in self.touched:
            self.touched.append(key)
        if hour_asset_id:
            hours = self.touched_hours.setdefault(key, [])
            if hour_asset_id not in hours:
                hours.append(hour_asset_id)

    def _depends(self, *ids: str | None) -> list[str] | None:
        out = [i for i in ids if i]
        return out or None

    # -- closing ----------------------------------------------------------

    def close(self, key: str, reason: str) -> None:
        story = self.stories.get(key)
        if story is None or story.get("status") != "open":
            return
        story.update({"status": "final", "closed_reason": reason, "final_at": self.now})
        self.result.closed.append(key)
        self._touch(key)

    def _make_room(self) -> None:
        """The 50-open and 1,500-part bounds, before a part is added or a story created."""
        total = sum(len(s.get("parts") or []) for s in self.stories.values())
        if total >= MAX_PARTS_TOTAL:
            largest = max(self._open(), key=lambda s: (len(s.get("parts") or []), s["key"]),
                          default=None)  # fmt: skip
            if largest is not None:
                self.close(largest["key"], "part_limit")

    # -- creating and adding ---------------------------------------------

    def create(self, segment: dict[str, Any], title: str) -> dict[str, Any]:
        opened = self._open()
        if len(opened) >= MAX_OPEN:
            oldest = min(opened, key=lambda s: (int(s.get("last_end_ns") or 0), s["key"]))
            self.close(oldest["key"], "idle")
        hour_asset_id = str(self.hour.get("hour_asset_id") or "")
        source = str(self.doc.get("source_asset_id") or "")
        seq = int(segment["seq"])
        number = int(self.doc.get("next_n") or 1)
        self.doc["next_n"] = number + 1
        key = f"S{number}"
        story = {
            "key": key,
            "mint_key": story_mint_key(source, hour_asset_id, seq),
            "source_asset_id": source,
            "status": "open",
            "closed_reason": None,
            "final_at": None,
            "title": cut(title, TITLE_MAX) or "Story",
            "summary": "",
            "summary_status": "pending",
            "summary_reason": None,
            "summary_part_count": 0,
            "first_start_ns": 0,
            "last_end_ns": 0,
            "last_activity_at": self.now,
            "key_entities": {},
            "topics": {},
            "linked_key_entities": [],
            "parts": [],
        }
        self.stories[key] = story
        # The block is filled in by finish(), once this run's parts are all added.
        self.upserts[key] = self.box.add(
            "upsert_entity",
            story_key=key,
            entity=_story_entity(story, hour_asset_id, seq, self.now),
            metadataNamespace=STORY_NAMESPACE,
            storyMintKey=story["mint_key"],
            storyEntity=True,
        )
        return story

    def _excerpt(self, start_ms: int, end_ms: int) -> str:
        texts = [
            str(c.get("text") or "")
            for c in self.cues
            if isinstance(c, dict) and start_ms <= int(c.get("start_ms", -1)) < end_ms
        ]
        return cut(" ".join(t for t in texts if t), EXCERPT_CHARS)

    def _lane_add(self, mint_key: str, story_key: str, label: str, row: dict[str, Any]) -> None:
        lane = self.hour.setdefault("story_lane", {})
        band = lane.get(mint_key)
        if band is None:
            band = {
                "story_key": story_key,
                "story_entity_id": (
                    lv.entity_id_for_mint_key(self.tenant_id, mint_key) if self.tenant_id else None
                ),
                "label": label,
                "parts": [],
            }
            lane[mint_key] = band
            self.result.lane_changed = True
        if all(int(p.get("seq") or 0) != int(row["seq"]) for p in band.get("parts") or []):
            band.setdefault("parts", []).append(row)
            band["parts"].sort(key=lambda p: (int(p["start_ms"]), int(p["seq"])))
            self.result.lane_changed = True

    def _lane_row(self, seq: int, start_ms: int, end_ms: int, label: str, kind: str, mint: str):
        return {
            "seq": seq,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "label": label,
            "part_kind": kind,
            "part_mint_key": mint,
            "part_entity_id": (
                lv.entity_id_for_mint_key(self.tenant_id, mint) if self.tenant_id else None
            ),
        }

    def add_part(
        self,
        story: dict[str, Any],
        segment: dict[str, Any],
        keys: dict[str, dict[str, str]],
        assigned_by: str,
        evidence: list[str],
    ) -> None:
        hour = self.hour
        hour_asset_id = str(hour.get("hour_asset_id") or "")
        source = str(self.doc.get("source_asset_id") or "")
        origin = int(hour["origin_ns"])
        seq = int(segment["seq"])
        kind = str(segment.get("kind"))
        start_ms, end_ms = int(segment["start_ms"]), int(segment["end_ms"])
        start_ns, end_ns = origin + start_ms * NS_PER_MS, origin + end_ms * NS_PER_MS
        name = cut(segment.get("subject") or segment.get("boundary_reason") or kind, NAME_CHARS)
        key = story["key"]
        story_upsert = self.upserts.get(key)
        mint_dep: str | None = None
        if kind == MONOLOGUE:
            part_mint = monologue_mint_key(hour_asset_id, seq)
            mint_dep = self.box.add(
                "upsert_entity",
                story_key=key,
                entity={
                    "mintKey": part_mint,
                    "entityTypeId": MONOLOGUE_TYPE,
                    "name": name,
                    "externalIds": {"medialake:monologue": f"{hour_asset_id}:{seq}"},
                    "metadataNamespace": MONOLOGUE_NAMESPACE,
                    "metadata": _drop_empty(
                        {
                            "name": name,
                            "description": cut(segment.get("boundary_reason"), 1000),
                            "analysisStatus": "final",
                            "startTime": lv.fmt_hms(start_ms),
                            "endTime": lv.fmt_hms(end_ms),
                            "hourAssetId": hour_asset_id,
                            "sourceAssetId": source,
                        }
                    ),
                },
                metadataNamespace=MONOLOGUE_NAMESPACE,
            )
            self.box.add(
                "set_links",
                story_key=key,
                links=[
                    _link(
                        "contains-monologue",
                        {"assetId": hour_asset_id},
                        {"mintKey": part_mint},
                        {"startTime": lv.fmt_hms(start_ms), "endTime": lv.fmt_hms(end_ms)},
                    )
                ],
                dependsOn=[mint_dep],
            )
        else:
            part_mint = str((segment.get("entity") or {}).get("mint_key") or "")
            mint_dep = self.interview_mints.get(seq)
        guests = [
            str(p.get("name"))
            for p in segment.get("participants") or []
            if isinstance(p, dict) and p.get("side") == "guest" and p.get("name")
        ]
        guest_ms = lv.guest_start_ms(segment) if kind == INTERVIEW else None
        guest_valid = guest_ms is not None
        part = {
            "hour_asset_id": hour_asset_id,
            "seq": seq,
            "kind": kind,
            "entity_mint_key": part_mint,
            "name": name,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "start_ns": start_ns,
            "end_ns": end_ns,
            "guests": guests,
            "summary": "",
            "excerpt": self._excerpt(start_ms, end_ms) if kind == MONOLOGUE else "",
            "assigned_by": assigned_by,
            "evidence": list(evidence),
            # 1.8.0: the key entities this part contributed, so a move can take them back.
            "keys": sorted(keys),
        }
        parts = story.setdefault("parts", [])
        parts.append(part)
        parts.sort(key=lambda p: (int(p["start_ns"]), str(p["hour_asset_id"]), int(p["seq"])))
        story["first_start_ns"] = min(int(p["start_ns"]) for p in parts)
        story["last_end_ns"] = max(int(p["end_ns"]) for p in parts)
        story["last_activity_at"] = self.now
        _add_keys(story, keys, end_ns)
        topics = story.setdefault("topics", {})
        for t in segment.get("topics") or []:
            if not isinstance(t, dict) or not t.get("category"):
                continue
            topic = lv.resolved_id(hour, "topic", t.get("category"))
            if topic:
                record = dict(topics.get(topic) or {"name": str(t["category"]), "parts": 0})
                record["parts"] = int(record.get("parts") or 0) + 1
                topics[topic] = record
        self.doc.setdefault("parts_index", {})[f"{hour_asset_id}:{seq}"] = {
            "key": key,
            "mint_key": story["mint_key"],
            "story_name": story["title"],
            "kind": kind,
            "part_mint_key": part_mint,
            "name": name,
            "start_ms": start_ms,
            "end_ms": end_ms,
        }
        segment["story_assignment"] = {"key": key, "mint_key": story["mint_key"]}
        self._lane_add(
            story["mint_key"], key, story["title"],
            self._lane_row(seq, start_ms, end_ms, name, kind, part_mint),
        )  # fmt: skip
        link_meta: dict[str, Any] = {
            "startTime": lv.fmt_hms(start_ms),
            "endTime": lv.fmt_hms(end_ms),
            **(lv.interview_parts(segment) if kind == INTERVIEW else {}),
            "guestStartTime": lv.fmt_hms(guest_ms) if guest_valid else None,
            "startAt": iso_ns(start_ns),
            "hourAssetId": hour_asset_id,
            "sourceAssetId": source,
            "partKind": kind,
            "assignedBy": assigned_by,
            "evidence": list(evidence),
        }
        # 1.7.6: kept so a merge can link the part to another story with the same spans.
        part["link"] = _drop_empty(
            {k: v for k, v in link_meta.items() if k not in ("assignedBy", "evidence")}
        )
        self.box.add(
            "set_links",
            story_key=key,
            links=[
                _link(
                    "part-of-story",
                    {"mintKey": part_mint},
                    {"mintKey": story["mint_key"]},
                    link_meta,
                )
            ],  # fmt: skip
            dependsOn=self._depends(story_upsert, mint_dep),
            # An interview's upsert is in the HOUR outbox (an `a…` id): only that hour's
            # batch holds it, so other hours' runs hold this link back (batch_actions).
            dependsOnHour=hour_asset_id if mint_dep and kind != MONOLOGUE else None,
        )
        self._touch(key, hour_asset_id)
        self.result.assigned.append({"seq": seq, "key": key, "assigned_by": assigned_by})
        if len(parts) >= MAX_PARTS_PER_STORY:
            self.close(key, "part_limit")

    # -- 1.7.0: one story per segment ----------------------------------------

    def drop_part(self, hour_asset_id: str, seq: int) -> str | None:
        """Take ``hour_asset_id:seq`` out of its story (its lane row and its
        ``part-of-story`` link too); return the story key, or ``None``."""
        index = self.doc.setdefault("parts_index", {})
        entry = index.pop(f"{hour_asset_id}:{seq}", None)
        if not entry:
            return None
        key = str(entry.get("key") or "")
        story = self.stories.get(key)
        if story is not None:
            parts = [
                p
                for p in story.get("parts") or []
                if not (p.get("hour_asset_id") == hour_asset_id and int(p.get("seq") or 0) == seq)
            ]
            story["parts"] = parts
            if parts:
                story["first_start_ns"] = min(int(p["start_ns"]) for p in parts)
                story["last_end_ns"] = max(int(p["end_ns"]) for p in parts)
            self._touch(key, hour_asset_id)
        if self.hour is not None and hour_asset_id == str(self.hour.get("hour_asset_id") or ""):
            band = (self.hour.get("story_lane") or {}).get(str(entry.get("mint_key") or ""))
            if isinstance(band, dict):
                band["parts"] = [
                    p for p in band.get("parts") or [] if int(p.get("seq") or 0) != seq
                ]
                self.result.lane_changed = True
        part_mint = str(entry.get("part_mint_key") or "")
        if part_mint:
            self.box.add(
                "delete_links",
                story_key=key,
                links=[
                    _link(
                        "part-of-story",
                        {"mintKey": part_mint},
                        {"mintKey": str(entry.get("mint_key") or "")},
                        {},
                    )
                ],
            )
        self.result.dropped.append({"hour_asset_id": hour_asset_id, "seq": seq, "key": key})
        return key

    def resettled_story(
        self, hour_asset_id: str, seq: int, start_ms: int, end_ms: int
    ) -> str | None:
        """The story of another seq of the same hour this segment re-settles: a part whose
        time overlaps it by at least half of the shorter of the two. That part leaves."""
        index = self.doc.get("parts_index") or {}
        prefix = f"{hour_asset_id}:"
        for ident, entry in sorted(index.items()):
            if not ident.startswith(prefix) or not isinstance(entry, dict):
                continue
            other_seq = int(ident[len(prefix) :] or 0)
            if other_seq == seq:
                continue
            a, b = int(entry.get("start_ms") or 0), int(entry.get("end_ms") or 0)
            shared = max(0, min(b, end_ms) - max(a, start_ms))
            shorter = min(b - a, end_ms - start_ms)
            if shorter > 0 and shared * 2 >= shorter:
                key = str(entry.get("key") or "")
                self.drop_part(hour_asset_id, other_seq)
                return key
        return None

    def same_subject(
        self,
        title: str,
        start_ns: int,
        end_ns: int,
        max_gap_ns: int,
        keys: dict[str, dict[str, Any]] | None = None,
        part: dict[str, Any] | None = None,
    ):
        """The open story of the source (any hour) with this subject inside the gap.

        1.8.0: a story in hard conflict with the segment (:func:`_hard_conflict`, given
        its ``keys`` and ``part``) is never joined, whatever its title: two interviews
        with different guests and no key person or organization in common are two
        stories even when the model gave them the same title."""
        best: tuple[float, int, str] | None = None
        for story in self._open():
            gap = gap_ns(start_ns, end_ns, story)
            if gap is None or gap > max_gap_ns:
                continue
            similarity = subject_similarity(title, str(story.get("title") or ""))
            if similarity < SAME_SUBJECT_MIN:
                continue
            if part is not None and _hard_conflict(
                story.get("key_entities"), story.get("parts"), keys or {}, [part]
            ):
                continue
            rank = (similarity, -gap, str(story["key"]))
            if best is None or rank > best:
                best = rank
        return self.stories.get(best[2]) if best else None

    def adjacent(
        self,
        story: dict[str, Any],
        start_ns: int,
        end_ns: int,
        max_gap_ns: int = ADJACENT_GAP_SECONDS * NS_PER_S,
    ) -> bool:
        """1.7.6: ``[start_ns, end_ns)`` is within ``max_gap_ns`` (by default
        :data:`ADJACENT_GAP_SECONDS`) of the story's nearest part and no other story's
        part lies between them."""
        return _adjacent(self.stories.values(), story, start_ns, end_ns, max_gap_ns=max_gap_ns)

    # -- 1.7.6: merging adjacent final stories --------------------------------

    def _waits(self, key: str) -> list[str]:
        """The ids of every pending action of story ``key`` (a relink waits for them, so
        nothing the old story still had to write lands after the part has left it)."""
        return [
            str(a["id"])
            for a in self.box.pending + self.box.new
            if str(a.get("storyKey") or "") == key and a.get("id")
        ]

    def _relink(
        self,
        part: dict[str, Any],
        old_mint: str,
        survivor: dict[str, Any],
        waits: list[str],
        assigned_by: str,
    ) -> None:
        """Move one part's ``part-of-story`` link from ``old_mint`` to ``survivor``.

        ``part-of-story`` is many_to_one (SCHEMA-024), so the old link is deleted first
        and the new one depends on that delete (and on the survivor's mint when it is
        pending in this run)."""
        part_mint = str(part.get("entity_mint_key") or "")
        if not part_mint:
            return
        skey = str(survivor["key"])
        link = part.get("link") or {}
        meta = {
            **link,
            "startTime": link.get("startTime") or lv.fmt_hms(int(part.get("start_ms") or 0)),
            "endTime": link.get("endTime") or lv.fmt_hms(int(part.get("end_ms") or 0)),
            "startAt": iso_ns(int(part["start_ns"])),
            "hourAssetId": part.get("hour_asset_id"),
            "sourceAssetId": str(self.doc.get("source_asset_id") or ""),
            "partKind": part.get("kind"),
            "assignedBy": assigned_by,
            "evidence": list(part.get("evidence") or []),
        }
        removed = self.box.add(
            "delete_links",
            story_key=skey,
            links=[_link("part-of-story", {"mintKey": part_mint}, {"mintKey": old_mint}, {})],
            dependsOn=self._depends(*waits),
        )
        self.box.add(
            "set_links",
            story_key=skey,
            links=[_link("part-of-story", {"mintKey": part_mint},
                         {"mintKey": str(survivor["mint_key"])}, meta)],
            dependsOn=self._depends(removed, self.upserts.get(skey)),
        )  # fmt: skip

    def _lane_part(self, story: dict[str, Any], part: dict[str, Any]) -> None:
        """Draw ``part`` on ``story``'s band of this run's hour (when it is this hour's)."""
        hour_asset_id = str((self.hour or {}).get("hour_asset_id") or "")
        if not hour_asset_id or str(part.get("hour_asset_id") or "") != hour_asset_id:
            return
        self._lane_add(
            str(story["mint_key"]), str(story["key"]), str(story.get("title") or ""),
            self._lane_row(int(part.get("seq") or 0), int(part.get("start_ms") or 0),
                           int(part.get("end_ms") or 0), str(part.get("name") or ""),
                           str(part.get("kind") or ""), str(part.get("entity_mint_key") or "")),
        )  # fmt: skip

    def _index_part(self, story: dict[str, Any], part: dict[str, Any]) -> None:
        ident = f"{part.get('hour_asset_id')}:{int(part.get('seq') or 0)}"
        entry = self.doc.setdefault("parts_index", {}).get(ident)
        if isinstance(entry, dict):
            entry.update({"key": str(story["key"]), "mint_key": story["mint_key"],
                          "story_name": story.get("title")})  # fmt: skip
        for segment in (self.hour or {}).get("segments") or []:
            if (
                isinstance(segment, dict)
                and str((self.hour or {}).get("hour_asset_id") or "") == part.get("hour_asset_id")
                and int(segment.get("seq") or -1) == int(part.get("seq") or 0)
            ):
                segment["story_assignment"] = {"key": str(story["key"]),
                                               "mint_key": story["mint_key"]}  # fmt: skip

    def move_part(
        self, part: dict[str, Any], from_story: dict[str, Any], to_story: dict[str, Any]
    ) -> None:
        """1.8.0: move one part (an introduction) from ``from_story`` to ``to_story``.

        The part's link, its parts-index entry, its lane row and the key entities it
        contributed follow it; both stories are touched so their blocks and summaries are
        written again. ``from_story`` keeps its other parts."""
        fkey, tkey = str(from_story["key"]), str(to_story["key"])
        self._relink(part, str(from_story["mint_key"]), to_story, self._waits(fkey), "intro")
        seq, hour_asset_id = int(part.get("seq") or 0), str(part.get("hour_asset_id") or "")
        from_story["parts"] = [
            p for p in from_story.get("parts") or []
            if not (p.get("hour_asset_id") == hour_asset_id and int(p.get("seq") or 0) == seq)
        ]  # fmt: skip
        left = from_story["parts"]
        if left:
            from_story["first_start_ns"] = min(int(p["start_ns"]) for p in left)
            from_story["last_end_ns"] = max(int(p["end_ns"]) for p in left)
        entities = from_story.get("key_entities") or {}
        mine = {
            ident: dict(entities[ident])
            for ident in part.get("keys") or []
            if isinstance(entities.get(ident), dict) and entities[ident].get("type")
        }
        _drop_keys(from_story, part.get("keys"))
        moved = {**part, "assigned_by": "intro"}
        parts = to_story.setdefault("parts", [])
        parts.append(moved)
        parts.sort(key=lambda p: (int(p["start_ns"]), str(p["hour_asset_id"]), int(p["seq"])))
        to_story["first_start_ns"] = min(int(p["start_ns"]) for p in parts)
        to_story["last_end_ns"] = max(int(p["end_ns"]) for p in parts)
        _add_keys(to_story, mine, int(part["end_ns"]))
        self._index_part(to_story, moved)
        lane = (self.hour or {}).get("story_lane") or {}
        band = lane.get(str(from_story["mint_key"]))
        if isinstance(band, dict) and hour_asset_id == str((self.hour or {}).get("hour_asset_id")):
            band["parts"] = [p for p in band.get("parts") or [] if int(p.get("seq") or 0) != seq]
            self.result.lane_changed = True
        self._lane_part(to_story, moved)
        self._touch(fkey, hour_asset_id or None)
        self._touch(tkey, hour_asset_id or None)

    def merge(self, loser: dict[str, Any], survivor: dict[str, Any]) -> None:
        """Move ``loser``'s parts into ``survivor`` and archive the loser's entity.

        Every part's ``part-of-story`` link is moved, the parts index and this hour's
        story lane follow, and ``merge_interview`` archives the loser naming the
        survivor (a pipeline may archive a story it minted; it may not merge one). Each
        action waits for the loser's pending actions, so nothing the loser still had to
        write lands after the archive.
        """
        lkey, skey = str(loser["key"]), str(survivor["key"])
        waits = self._waits(lkey)
        lane = (self.hour or {}).get("story_lane") or {}
        moved = [p for p in loser.get("parts") or [] if isinstance(p, dict)]
        for part in moved:
            self._relink(part, str(loser["mint_key"]), survivor, waits, "merged")
            part = {**part, "assigned_by": "merged"}
            survivor.setdefault("parts", []).append(part)
            self._index_part(survivor, part)
            self._lane_part(survivor, part)
            self._touch(skey, str(part.get("hour_asset_id") or "") or None)
        if lane.pop(str(loser["mint_key"]), None) is not None:
            self.result.lane_changed = True
        parts = survivor["parts"]
        parts.sort(key=lambda p: (int(p["start_ns"]), str(p["hour_asset_id"]), int(p["seq"])))
        survivor["first_start_ns"] = min(int(p["start_ns"]) for p in parts)
        survivor["last_end_ns"] = max(int(p["end_ns"]) for p in parts)
        entities = survivor.setdefault("key_entities", {})
        for ident, info in (loser.get("key_entities") or {}).items():
            if not isinstance(info, dict):
                continue
            record = dict(entities.get(ident) or {**info, "parts": 0, "last_ns": 0})
            record["parts"] = int(record.get("parts") or 0) + int(info.get("parts") or 1)
            record["last_ns"] = max(int(record.get("last_ns") or 0), int(info.get("last_ns") or 0))
            if info.get("affiliation"):
                record["affiliation"] = True
            entities[ident] = record
        topics = survivor.setdefault("topics", {})
        for ident, info in (loser.get("topics") or {}).items():
            if isinstance(info, dict):
                record = dict(topics.get(ident) or {"name": info.get("name"), "parts": 0})
                record["parts"] = int(record.get("parts") or 0) + int(info.get("parts") or 1)
                topics[ident] = record
        closing = None
        if lkey in self.stories:
            final = {**loser, "status": "final", "closed_reason": "merged",
                     "final_at": loser.get("final_at") or self.now}  # fmt: skip
            closing = story_metadata(final, self.now)
        self.box.add(
            "merge_interview",
            story_key=skey,
            entityRef={"mintKey": str(loser["mint_key"])},
            into={"mintKey": str(survivor["mint_key"])},
            metadataNamespace=STORY_NAMESPACE,
            metadata=closing,
            dependsOn=self._depends(*waits),
        )
        self.stories.pop(lkey, None)
        if lkey in self.touched:
            self.touched.remove(lkey)
        self.touched_hours.pop(lkey, None)
        self.doc.setdefault("tombstones", {})[lkey] = {
            "mint_key": loser.get("mint_key"),
            "final_at": loser.get("final_at") or self.now,
            "first_start_ns": int(loser.get("first_start_ns") or 0),
            "title": loser.get("title"),
            "merged_into": skey,
        }
        self.result.merged.append({"loser": lkey, "survivor": skey})

    # -- proposals --------------------------------------------------------

    def propose(self, new: dict[str, Any], other: dict[str, Any], reason: str, **meta: Any) -> None:
        """A ``possibly-same-story`` link, newer -> older."""
        pair = sorted(
            [new, other],
            key=lambda s: (int(s.get("first_start_ns") or 0), str(s.get("mint_key"))),
            reverse=True,
        )
        newer, older = pair[0], pair[1]
        ident = (str(newer["mint_key"]), str(older["mint_key"]))
        if ident in self.proposed or ident[0] == ident[1]:
            return
        self.proposed.add(ident)
        metadata = {
            "reason": reason,
            "proposedBy": "live-stories",
            "proposedAt": self.now,
            **meta,
        }
        self.box.add(
            "set_links",
            story_key=str(new["key"]),
            links=[
                _link("possibly-same-story", {"mintKey": ident[0]}, {"mintKey": ident[1]}, metadata)
            ],  # fmt: skip
            skipIfEitherDirection=True,
            dependsOn=self._depends(
                self.upserts.get(str(newer.get("key") or "")),
                self.upserts.get(str(older.get("key") or "")),
            ),
        )

    # -- the run's closing emission ---------------------------------------

    def _contains(self, story: dict[str, Any], hour_asset_id: str) -> None:
        parts = [p for p in story.get("parts") or [] if p.get("hour_asset_id") == hour_asset_id]
        if not parts:
            return
        listed = sorted(parts, key=lambda p: int(p["end_ms"]) - int(p["start_ms"]), reverse=True)
        listed = sorted(listed[:MAX_CONTAINS_PARTS], key=lambda p: int(p["start_ms"]))
        meta = {
            "startTime": lv.fmt_hms(min(int(p["start_ms"]) for p in parts)),
            "endTime": lv.fmt_hms(max(int(p["end_ms"]) for p in parts)),
            "positionIdentity": "open",
            "sourceAssetId": str(story.get("source_asset_id") or ""),
            "hourAssetId": hour_asset_id,
            "partCount": len(parts),
            "parts": [
                {
                    "startTime": lv.fmt_hms(int(p["start_ms"])),
                    "endTime": lv.fmt_hms(int(p["end_ms"])),
                }
                for p in listed
            ],
        }
        key = str(story["key"])
        self.box.add(
            "set_links",
            story_key=key,
            supersede=f"contains:{key}:{hour_asset_id}",
            links=[
                _link(
                    "contains-story",
                    {"assetId": hour_asset_id},
                    {"mintKey": story["mint_key"]},
                    meta,
                )
            ],  # fmt: skip
            dependsOn=self._depends(self.upserts.get(key)),
        )

    def _summary_action(self, story: dict[str, Any], block: dict[str, Any]) -> None:
        key = str(story["key"])
        parts = [p for p in story.get("parts") or [] if isinstance(p, dict)]
        cut_at = max(0, len(parts) - SUMMARY_FULL_PARTS)
        listed: list[dict[str, Any]] = []
        for index, p in enumerate(parts):
            entry: dict[str, Any] = {
                "kind": p.get("kind"),
                "startAt": iso_ns(int(p["start_ns"])),
                "name": p.get("name"),
            }
            if index >= cut_at:
                entry.update(
                    {
                        "guests": list(p.get("guests") or []),
                        "summary": p.get("summary") or "",
                        "excerpt": p.get("excerpt") or "",
                        "partMintKey": p.get("entity_mint_key"),
                    }
                )
            listed.append(entry)
        by_kind: dict[str, list[str]] = {"people": [], "organizations": [], "locations": [],
                                         "topics": []}  # fmt: skip
        plural = {"person": "people", "organization": "organizations", "location": "locations"}
        ranked = sorted(
            (story.get("key_entities") or {}).values(),
            key=lambda e: (-int(e.get("parts") or 0), str(e.get("name") or "")),
        )
        for e in ranked:
            bucket = by_kind.get(plural.get(str(e.get("type")), ""))
            if bucket is not None and e.get("name") and e["name"] not in bucket:
                bucket.append(str(e["name"]))
        for t in sorted(
            (story.get("topics") or {}).values(), key=lambda t: -int(t.get("parts") or 0)
        ):
            if t.get("name") and t["name"] not in by_kind["topics"]:
                by_kind["topics"].append(str(t["name"]))
        self.box.add(
            "summarize_story",
            story_key=key,
            supersede=f"summary:{key}",
            entityRef={"mintKey": story["mint_key"]},
            storyMintKey=story["mint_key"],
            sourceAssetId=str(story.get("source_asset_id") or ""),
            final=story.get("status") == "final",
            title=str(story.get("title") or ""),
            metadataNamespace=STORY_NAMESPACE,
            metadata=block,
            keyEntities=by_kind,
            parts=listed,
            storyEntity=True,
            dependsOn=self._depends(self.upserts.get(key)),
        )

    def finish(self) -> StoryRun:
        hosts = self.doc.get("hosts") or {}
        for key in self.touched:
            story = self.stories.get(key)
            if story is None:
                continue
            for hour_asset_id in self.touched_hours.get(key, []):
                self._contains(story, hour_asset_id)
            top = top_entities(story, hosts)
            linked = [str(x) for x in story.get("linked_key_entities") or []]
            fresh = [ident for ident in top if ident not in linked]
            if fresh:
                self.box.add(
                    "set_links",
                    story_key=key,
                    links=[
                        _link("has-key-entity", {"mintKey": story["mint_key"]},
                              {"entityId": ident}, {"entityKind": top[ident]})
                        for ident in fresh
                    ],
                    dependsOn=self._depends(self.upserts.get(key)),
                )  # fmt: skip
                linked += fresh
            if story.get("status") == "final":
                stale = [ident for ident in linked if ident not in top]
                if stale:
                    # The story is the source, so materialize reads the story's own list
                    # (resolved finding 6), never a host's.
                    self.box.add(
                        "delete_links",
                        story_key=key,
                        links=[
                            _link("has-key-entity", {"mintKey": story["mint_key"]},
                                  {"entityId": ident}, {})
                            for ident in stale
                        ],
                    )  # fmt: skip
                    linked = [ident for ident in linked if ident in top]
            story["linked_key_entities"] = linked
            block = story_metadata(story, self.now)
            upsert = self.box.find(self.upserts.get(key) or "")
            if upsert is not None:
                upsert["entity"]["metadata"] = block
            else:
                self.box.add(
                    "update_entity_metadata",
                    story_key=key,
                    supersede=f"meta:{key}",
                    entityRef={"mintKey": story["mint_key"]},
                    metadata=block,
                    metadataNamespace=STORY_NAMESPACE,
                    storyMintKey=story["mint_key"],
                    storyEntity=True,
                )
            # After the story's metadata, carrying the same complete block.
            self._summary_action(story, block)
        self.doc["outbox"] = self.box.dump()
        before, after = fit_budget(self.doc)
        self.result.doc = self.doc
        self.result.actions = list(self.box.new)
        self.result.changed = self.doc != self.original
        self.result.budget = (before, after)
        return self.result


# ---------------------------------------------------------------- assignment


def _storyable(segment: dict[str, Any]) -> bool:
    """A minted final interview, or a monologue of at least 20 s."""
    kind = segment.get("kind")
    if segment.get("start_ms") is None or segment.get("end_ms") is None:
        return False
    if kind == MONOLOGUE:
        return int(segment["end_ms"]) - int(segment["start_ms"]) >= MONOLOGUE_MIN_MS
    if kind == INTERVIEW:
        entity = segment.get("entity") or {}
        return (
            bool(entity.get("minted") and entity.get("mint_key"))
            and entity.get("status") == "final"
        )
    return False


def _short_return(segment: dict[str, Any]) -> bool:
    """1.7.6: a monologue below :data:`MONOLOGUE_MIN_MS` that the model says continues a
    story (``S…``): :func:`assign` adds it when it is adjacent to that open story."""
    if segment.get("kind") != MONOLOGUE or _storyable(segment):
        return False
    if segment.get("start_ms") is None or segment.get("end_ms") is None:
        return False
    story = segment.get("story") if isinstance(segment.get("story"), dict) else {}
    return story.get("decision") == "continues" and str(story.get("story_key") or "").startswith(
        "S"
    )


def _record_hour(doc: dict[str, Any], hour: dict[str, Any], status: str, now: str) -> None:
    """Record the hour's progress in ``stories.hours``; ``status`` ``final`` is sticky.

    An unchanged ``open`` entry is still rewritten once :data:`HOUR_HEARTBEAT_SECONDS`
    have passed since its ``updated_at``, so only an hour whose runs stopped goes stale
    (:func:`hour_is_stale`).
    """
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    hours = doc.setdefault("hours", {})
    old = dict(hours.get(hour_asset_id) or {})
    settled = int(hour.get("settled_until_ms") or 0)
    end = hour.get("hour_end_ms")
    entry = {
        "origin_ns": int(hour["origin_ns"]),
        "end_ms": int(end) if end is not None else settled,
        "settled_until_ms": settled,
        "status": "final" if status == "final" or old.get("status") == "final" else "open",
        "final_at": old.get("final_at") or (now if status == "final" else None),
    }
    changed = {k: old.get(k) for k in entry} != entry
    if not changed and entry["status"] == "open":
        moment, then = parse_iso(now), parse_iso(old.get("updated_at"))
        changed = moment is not None and (then is None or moment - then >= HOUR_HEARTBEAT_SECONDS)
    if changed:
        hours[hour_asset_id] = {**entry, "updated_at": now}


def stale_after_seconds(idle_seconds: int) -> int:
    """How long an ``open`` hour entry may go unrefreshed before it is stale."""
    return int(idle_seconds) + STALE_HOUR_MARGIN_SECONDS


def batch_actions(
    doc: dict[str, Any] | None, hour_asset_id: str, now: str | None, idle_seconds: int
) -> list[dict[str, Any]]:
    """The stories outbox's pending actions for one apply batch (review finding 4).

    The outbox is per source, so every hour run of the source (and the stories-only run)
    applies it. A ``part-of-story`` whose ``dependsOn`` names an interview upsert in
    ANOTHER hour's outbox (``dependsOnHour``) is held back while that hour is ``open`` and
    not stale in ``hours``: only that hour's batch can mint the interview, and posting the
    link first would fail and count an attempt toward the dead letter. Once that hour is
    final, stale or unknown the link is offered to every batch again, so nothing waits
    for ever.
    """
    box = (doc or {}).get("outbox") or {}
    hours = (doc or {}).get("hours") or {}
    out: list[dict[str, Any]] = []
    for action in box.get("pending") or []:
        if not isinstance(action, dict):
            continue
        owner = str(action.get("dependsOnHour") or "")
        if owner and owner != hour_asset_id:
            entry = hours.get(owner)
            if (
                isinstance(entry, dict)
                and entry.get("status") == "open"
                and not hour_is_stale(entry, now, idle_seconds)
            ):
                continue
        out.append(action)
    return out


def hour_is_stale(entry: dict[str, Any], now: str | None, idle_seconds: int) -> bool:
    """An ``open`` entry whose hour has not run for :func:`stale_after_seconds` (review
    B1): an abandoned hour, or one whose document is gone. A missing or unreadable
    ``updated_at`` counts as long ago, so a malformed entry cannot block the source for
    ever. ``final`` entries and an unreadable ``now`` are never stale."""
    if entry.get("status") != "open":
        return False
    moment = parse_iso(now)
    if moment is None:
        return False
    then = parse_iso(entry.get("updated_at"))
    return then is None or moment - then >= stale_after_seconds(idle_seconds)


def analysed_point_ns(
    doc: dict[str, Any], now: str | None = None, idle_seconds: int | None = None
) -> int | None:
    """The source's analysed point: the least settled point of its open
    hours; with none open, the greatest end of its final hours.

    With ``now`` and ``idle_seconds``, a stale open hour (:func:`hour_is_stale`) no longer
    holds the point back; it counts with its settled point, as if it ended there.
    """
    hours = [h for h in (doc.get("hours") or {}).values() if isinstance(h, dict)]
    stale = {
        id(h) for h in hours
        if idle_seconds is not None and hour_is_stale(h, now, int(idle_seconds))
    }  # fmt: skip
    open_points = [
        int(h["origin_ns"]) + int(h.get("settled_until_ms") or 0) * NS_PER_MS
        for h in hours
        if h.get("status") == "open" and id(h) not in stale
    ]
    if open_points:
        return min(open_points)
    ends = [
        int(h["origin_ns"])
        + int((h.get("settled_until_ms") if id(h) in stale else h.get("end_ms")) or 0) * NS_PER_MS
        for h in hours
    ]
    return max(ends) if ends else None


def prune(doc: dict[str, Any], now: str) -> None:
    """Drop hours (and their ``parts_index`` entries) and tombstones 48 h after final.

    An ``open`` hour entry not refreshed for 48 h (an abandoned hour) is dropped too, so
    it does not stay in the document for ever.
    """
    moment = parse_iso(now)
    if moment is None:
        return
    cutoff = moment - PRUNE_SECONDS
    hours = doc.get("hours") or {}
    for hour_asset_id in [
        h for h, e in hours.items()
        if isinstance(e, dict) and (
            (e.get("status") == "final" and (parse_iso(e.get("final_at")) or moment) < cutoff)
            or (e.get("status") == "open" and (parse_iso(e.get("updated_at")) or moment) < cutoff)
        )
    ]:  # fmt: skip
        hours.pop(hour_asset_id)
        index = doc.get("parts_index") or {}
        for key in [k for k in index if k.startswith(f"{hour_asset_id}:")]:
            index.pop(key)
    tombstones = doc.get("tombstones") or {}
    for key in [
        k for k, t in tombstones.items()
        if (parse_iso((t or {}).get("final_at")) or moment) < cutoff
    ]:  # fmt: skip
        tombstones.pop(key)


def _close_idle(run: _Run, idle_seconds: int) -> None:
    point = analysed_point_ns(run.doc, run.now, idle_seconds)
    if point is None:
        return
    for story in list(run._open()):
        if int(story.get("last_end_ns") or 0) + int(idle_seconds) * NS_PER_S <= point:
            run.close(story["key"], "idle")


def record_hour(
    stories: dict[str, Any] | None,
    hour: dict[str, Any],
    policy: dict[str, Any] | None,
    now: str,
    *,
    hour_status: str = "open",
) -> StoryRun | None:
    """A decide run with ``liveStories`` off on a source that has stories (review B1).

    No segment is assigned, but the hour's entry in ``stories.hours`` is still recorded
    (so a finalize or close moves it to ``final``) and the settled-media idle close runs,
    so the stories that exist go final. ``None`` when the source has no
    stories document or the hour has no ``origin_ns``: there is nothing to record.
    """
    if stories is None or hour.get("origin_ns") is None:
        return None
    doc = load(stories, str(hour.get("source_asset_id") or ""))
    run = _Run(doc, hour, policy, now)
    prune(doc, now)
    _record_hour(doc, hour, hour_status, now)
    _close_idle(run, run.policy["idle_seconds"])
    return run.finish()


def _propose_continuations(
    run: _Run,
    story: dict[str, Any],
    keys: Any,
    start_ns: int,
    end_ns: int,
    max_gap_ns: int,
) -> None:
    """Propose ``possible_continuation`` from a just-created story to each open story
    within the gap that shares at least two resolved key entities (never a merge)."""
    resolved = {k for k in keys if not k.startswith("name:")}
    for other in run._open():
        if other["key"] == story["key"]:
            continue
        gap = gap_ns(start_ns, end_ns, other)
        shared_ids = sorted(resolved & set(other.get("key_entities") or {}))
        if gap is not None and gap <= max_gap_ns and len(shared_ids) >= 2:
            run.propose(story, other, "possible_continuation", sharedEntityIds=shared_ids)


def _adjacent(
    stories: Any,
    story: dict[str, Any],
    start_ns: int,
    end_ns: int,
    *others: dict[str, Any],
    max_gap_ns: int = ADJACENT_GAP_SECONDS * NS_PER_S,
) -> bool:
    """1.7.6: whether ``[start_ns, end_ns)`` is within ``max_gap_ns`` (by default
    :data:`ADJACENT_GAP_SECONDS`) of ``story``'s nearest part with no part of another
    story (of ``stories`` or ``others``) between them."""
    parts = [p for p in story.get("parts") or [] if isinstance(p, dict)]
    if not parts:
        return False
    nearest = min(
        parts,
        key=lambda p: max(0, start_ns - int(p["end_ns"]), int(p["start_ns"]) - end_ns),
    )
    a, b = int(nearest["start_ns"]), int(nearest["end_ns"])
    gap = max(0, start_ns - b, a - end_ns)
    if gap > max_gap_ns:
        return False
    low, high = (b, start_ns) if b <= start_ns else (end_ns, a)
    if high <= low:
        return True
    for other in [*stories, *others]:
        if not isinstance(other, dict) or other.get("key") == story.get("key"):
            continue
        for p in other.get("parts") or []:
            if isinstance(p, dict) and int(p["start_ns"]) < high and int(p["end_ns"]) > low:
                return False
    return True


def _people_orgs(entities: Any, *, drop_affiliations: bool = False) -> dict[str, str]:
    """id -> folded name of the key persons and organizations in ``entities``."""
    return {
        ident: fold(e.get("name")) or ident
        for ident, e in (entities or {}).items()
        if isinstance(e, dict)
        and e.get("type") in ADJACENT_KEY_TYPES
        and not (drop_affiliations and e.get("affiliation"))
    }


def _shared(one: Any, two: Any, *, drop_affiliations: bool = False) -> set[str]:
    """1.8.0: the key persons and organizations in both ``one`` and ``two`` (key-entity
    maps), matched by id, else by folded name; one entity counts once.

    With ``drop_affiliations``, an organization flagged ``affiliation`` on either side
    is left out: it reached the story only as a guest's employer (:func:`k_seg`), which
    says nothing about the subject (two reporters of one news organization)."""
    flagged: set[str] = set()
    if drop_affiliations:
        for entities in (one, two):
            for ident, e in (entities or {}).items():
                if isinstance(e, dict) and e.get("affiliation"):
                    flagged |= {ident, fold(e.get("name"))}
    a, b = _people_orgs(one), _people_orgs(two)
    a = {i: n for i, n in a.items() if i not in flagged and n not in flagged}
    b = {i: n for i, n in b.items() if i not in flagged and n not in flagged}
    same_ids = set(a) & set(b)
    names = {a[i] for i in same_ids}
    by_name = ({n for i, n in a.items() if i not in same_ids}
               & {n for i, n in b.items() if i not in same_ids}) - names  # fmt: skip
    return same_ids | {f"name:{n}" for n in by_name}


def _guests(parts: Any) -> set[str]:
    """1.8.0: the folded names of the named guests of the interview parts in ``parts``;
    empty when there is none (a monologue, or interviews without a named guest)."""
    return {
        fold(g)
        for p in parts or []
        if isinstance(p, dict) and p.get("kind") == INTERVIEW
        for g in p.get("guests") or []
        if fold(g)
    }


def _hard_conflict(entities_a: Any, parts_a: Any, entities_b: Any, parts_b: Any) -> bool:
    """1.8.0: two stories, or a story and a segment, that a join the model did not ask
    for (a ``new`` claim's same-subject join, the hour-close merge of adjacent stories)
    must never put together. An explicit ``continues`` is never tested against it: the
    model saw both and made the call (Chang Shu and Terri Spath continuing the Asia
    markets story, the India delimitation bill with two guests).

    Both sides hold at least one named interview guest, the guest sets are disjoint, and
    they share no key person or organization once guest affiliations are left out
    (:func:`_shared`). Two interviews with different guests about different things are
    two stories even when the guests work for the same organization (the Spain election,
    then Israel's unity talks, each with a reporter of the same news organization). A
    monologue or a story without a named guest is never in conflict, and title wording
    never is: that is the model's call (rounds 1-7 of the live speed-up each found a
    real introduction or same-subject part the old title and entity vetoes split off)."""
    guests_a, guests_b = _guests(parts_a), _guests(parts_b)
    if not guests_a or not guests_b or guests_a & guests_b:
        return False
    return not _shared(entities_a, entities_b, drop_affiliations=True)


def _as_part(segment: dict[str, Any]) -> dict[str, Any]:
    """The ``kind``, ``name`` and ``guests`` a part of ``segment`` would record
    (:meth:`_Run.add_part`)."""
    return {
        "kind": segment.get("kind"),
        "name": cut(
            segment.get("subject") or segment.get("boundary_reason") or segment.get("kind"),
            NAME_CHARS,
        ),
        "guests": [
            str(p.get("name"))
            for p in segment.get("participants") or []
            if isinstance(p, dict) and p.get("side") == "guest" and p.get("name")
        ],
    }


def _follow(doc: dict[str, Any], key: str) -> str:
    """1.8.0: a story key with every tombstone ``merged_into`` followed to the survivor, so
    a claim that names a merged-away story continues the story it became."""
    tombstones = doc.get("tombstones") or {}
    seen: set[str] = set()
    while key not in (doc.get("stories") or {}) and key not in seen:
        seen.add(key)
        into = (tombstones.get(key) or {}).get("merged_into")
        if not into:
            break
        key = str(into)
    return key


def _holder(run: _Run, key: str) -> dict[str, Any] | None:
    """The story ``key`` in the document, else its tombstone (as a story-shaped copy)."""
    story = run.stories.get(key)
    if story is not None:
        return story
    tomb = (run.doc.get("tombstones") or {}).get(key)
    return {"key": key, **tomb} if isinstance(tomb, dict) else None


# ---------------------------------------------------------------- 1.8.0: introductions


def _segment_text(run: _Run, part: dict[str, Any]) -> tuple[str, str]:
    """``(subject, boundary_reason)`` of a part's segment in this run's hour; the part's
    name when the hour no longer holds the segment."""
    for segment in (run.hour or {}).get("segments") or []:
        if isinstance(segment, dict) and int(segment.get("seq") or -1) == int(part.get("seq") or 0):
            return str(segment.get("subject") or ""), str(segment.get("boundary_reason") or "")
    return str(part.get("name") or ""), ""


def _words(*texts: Any) -> set[str]:
    out: set[str] = set()
    for text in texts:
        out |= content_words(text)
    return out


def _part_entities(story: dict[str, Any], part: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The key entities ``part`` contributed to ``story`` (empty for a legacy part)."""
    entities = story.get("key_entities") or {}
    return {i: entities[i] for i in part.get("keys") or [] if isinstance(entities.get(i), dict)}


def _introduces(
    run: _Run,
    m_story: dict[str, Any],
    m_part: dict[str, Any],
    interview: dict[str, Any],
    keys: dict[str, dict[str, Any]],
    claim_title: str,
) -> bool:
    """1.8.0: whether the monologue ``m_part`` introduces ``interview``.

    (a) its key persons or organizations meet the interview's guests or key persons or
    organizations; (b) a guest's full name, or a last name of at least
    :data:`INTRO_NAME_MIN` characters, is a whole word of its subject or boundary reason;
    or (c) its subject shares :data:`INTRO_WORDS_MIN` content words with the interview's
    subject, title and claim title. The monologue's own claim title is never used: on a
    ``continues`` the model copies the earlier story's title into it."""
    mine = _part_entities(m_story, m_part)
    guests = _as_part(interview)["guests"]
    guest_entities = {f"name:{fold(g)}": {"type": "person", "name": g} for g in guests}
    if _shared(mine, {**keys, **guest_entities}):
        return True
    subject, reason = _segment_text(run, m_part)
    said = f" {' '.join(re.findall(r'[0-9a-z]+', fold(subject + ' ' + reason)))} "
    for guest in guests:
        tokens = re.findall(r"[0-9a-z]+", fold(guest))
        if tokens and f" {' '.join(tokens)} " in said:
            return True
        if tokens and len(tokens[-1]) >= INTRO_NAME_MIN and f" {tokens[-1]} " in said:
            return True
    theirs = _words(interview.get("subject"), interview.get("title"), claim_title)
    return len(content_words(subject) & theirs) >= INTRO_WORDS_MIN


def _intro_score(
    run: _Run, m_story: dict[str, Any], m_part: dict[str, Any], entities: Any, words: set[str]
) -> tuple[int, int]:
    """``(shared key persons and organizations, shared content words)`` of the monologue
    with one side: the interview, or the rest of the monologue's own story."""
    subject, _reason = _segment_text(run, m_part)
    return (
        len(_shared(_part_entities(m_story, m_part), entities)),
        len(content_words(subject) & words),
    )


def _apply_intro_rule(
    run: _Run,
    segment: dict[str, Any],
    keys: dict[str, dict[str, Any]],
    claim_title: str,
    max_gap_ns: int,
) -> None:
    """1.8.0: an introduction joins the story of the interview it introduces.

    Runs after the interview ``segment`` has its story T, whatever the path. M is the
    latest part of any story of this hour that ends at or before the interview starts;
    it must be a monologue within ``max_gap_ns`` of the interview, in a story S_M other
    than T, and introduce the interview (:func:`_introduces`). When S_M is M alone, S_M
    merges into T. When S_M has other parts, M moves only when it scores higher against
    the interview than against them (:func:`_intro_score`): an anchor's wrap-up of the
    last story that names the next one stays where it is. A tombstoned S_M with other
    parts is left alone (``intro.skipped``)."""
    hour_asset_id = str((run.hour or {}).get("hour_asset_id") or "")
    seq = int(segment["seq"])
    entry = (run.doc.get("parts_index") or {}).get(f"{hour_asset_id}:{seq}")
    target = run.stories.get(str((entry or {}).get("key") or ""))
    if target is None:
        return
    origin = int(run.hour["origin_ns"])
    start_ns = origin + int(segment["start_ms"]) * NS_PER_MS
    holders = list(run.stories.values()) + [
        {"key": k, **t}
        for k, t in (run.doc.get("tombstones") or {}).items()
        if isinstance(t, dict) and t.get("parts") and not t.get("merged_into")
    ]
    latest: tuple[int, dict[str, Any], dict[str, Any]] | None = None
    for story in holders:
        for part in story.get("parts") or []:
            if not isinstance(part, dict) or part.get("hour_asset_id") != hour_asset_id:
                continue
            if int(part.get("seq") or 0) == seq or int(part["start_ns"]) >= start_ns:
                continue
            end = int(part["end_ns"])
            if end <= start_ns + NS_PER_S and (latest is None or end > latest[0]):
                latest = (end, story, part)
    if latest is None:
        return
    end, m_story, m_part = latest
    if (
        m_story.get("key") == target.get("key")
        or m_part.get("kind") != MONOLOGUE
        or start_ns - end > max_gap_ns
        or not _introduces(run, m_story, m_part, segment, keys, claim_title)
    ):
        return
    others = [
        p for p in m_story.get("parts") or []
        if isinstance(p, dict)
        and not (p.get("hour_asset_id") == hour_asset_id and int(p.get("seq") or 0) == int(m_part["seq"]))
    ]  # fmt: skip
    if not others:
        run.merge(m_story, target)
        run.result.intro["merged"] = run.result.intro.get("merged", 0) + 1
        return
    if m_story.get("key") not in run.stories:
        run.result.intro["skipped"] = run.result.intro.get("skipped", 0) + 1
        return
    guests = {f"name:{fold(g)}": {"type": "person", "name": g} for g in _as_part(segment)["guests"]}
    to_interview = _intro_score(
        run, m_story, m_part, {**keys, **guests},
        _words(segment.get("subject"), segment.get("title"), claim_title),
    )  # fmt: skip
    mine = set(m_part.get("keys") or [])
    rest = {
        ident: e
        for ident, e in (m_story.get("key_entities") or {}).items()
        if isinstance(e, dict) and int(e.get("parts") or 0) > (1 if ident in mine else 0)
    }
    to_own = _intro_score(
        run, m_story, m_part, rest,
        _words(m_story.get("title"), *(p.get("name") for p in others)),
    )  # fmt: skip
    if to_interview > to_own:
        run.move_part(m_part, m_story, target)
        run.result.intro["moved"] = run.result.intro.get("moved", 0) + 1


# ---------------------------------------------------------------- merging


def _merge_adjacent(run: _Run, *, include_open: bool = False) -> None:
    """Merge two final stories of the source that are one subject (1.8.0, :func:`_mergeable`).

    Runs at hour close and whenever a run closes a story. A tombstone that kept its
    parts can be the merged-away story; the survivor is always a story still in the
    document (the longer of two). The merged-away story's parts must all be in this
    hour, whose story lane the run rewrites. A pair with a part of another story between
    them is never merged.

    1.8.1: at hour close (``include_open``) open stories are candidates too. A story
    still open when its hour closed, with every part in that hour, was never checked:
    the run that later closed it is in another hour, whose lane it cannot rewrite. On
    a test deployment two adjacent stories of one conversation with the same reporter both went
    final in the next hour and were never merged.
    """
    hour_asset_id = str((run.hour or {}).get("hour_asset_id") or "")
    statuses = ("final", "open") if include_open else ("final",)
    for _round in range(MAX_OPEN):
        tombs = [
            {"key": k, **t}
            for k, t in (run.doc.get("tombstones") or {}).items()
            if isinstance(t, dict) and t.get("parts") and not t.get("merged_into")
        ]
        finals = [s for s in run.stories.values() if s.get("status") in statuses and s.get("parts")]
        candidates = sorted(
            finals + tombs, key=lambda s: (int(s.get("first_start_ns") or 0), str(s["key"]))
        )
        everything = list(run.stories.values()) + tombs
        pair: tuple[dict[str, Any], dict[str, Any]] | None = None
        for i, early in enumerate(candidates):
            for late in candidates[i + 1 :]:
                found = _mergeable(run, early, late, everything, hour_asset_id)
                if found is not None:
                    pair = found
                    break
            if pair is not None:
                break
        if pair is None:
            return
        loser, survivor = pair
        run.merge(loser, survivor)


def _duration(story: dict[str, Any]) -> int:
    return sum(
        int(p["end_ns"]) - int(p["start_ns"])
        for p in story.get("parts") or []
        if isinstance(p, dict)
    )


def _mergeable(
    run: _Run,
    early: dict[str, Any],
    late: dict[str, Any],
    everything: list[dict[str, Any]],
    hour_asset_id: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(loser, survivor)`` when ``early`` and ``late`` merge, else ``None``.

    1.8.0, two cases, never with another story's part between them:

    A. adjacent (at most :data:`ADJACENT_GAP_SECONDS` apart), sharing a key person or
       organization and not in hard conflict (:func:`_hard_conflict`): an introduction
       and its interview split by an earlier run. The model did not ask for this join,
       so two interviews with different guests never merge on shared hosts alone;
    B. ``late`` was created by a ``continues`` claim naming ``early`` that met a closed
       story (``continues_claim``), inside ``storyMaxGapSeconds``: the model's explicit
       call, made after the story closed, trusted as an open-story ``continues`` is.
    """
    in_doc = {k for k, s in run.stories.items() if s is early or s is late}
    if not in_doc:
        return None
    first = int(late.get("first_start_ns") or 0)
    last = int(early.get("last_end_ns") or 0)
    if first < last - NS_PER_S:
        return None
    others = [s for s in everything if s.get("key") not in (early["key"], late["key"])]
    claim = late.get("continues_claim")
    claimed = bool(claim) and _follow(run.doc, str(claim)) == str(early["key"])
    max_gap_ns = int(run.policy["max_gap_seconds"]) * NS_PER_S
    adjacent = first - last <= ADJACENT_GAP_SECONDS * NS_PER_S and _adjacent(
        others, early, first, first + 1
    )
    case_a = (
        adjacent
        and bool(_shared(early.get("key_entities"), late.get("key_entities")))
        and not _hard_conflict(
            early.get("key_entities"),
            early.get("parts"),
            late.get("key_entities"),
            late.get("parts"),
        )
    )
    if case_a and "open" in (early.get("status"), late.get("status")):
        # 1.8.1: a story still open at hour close may yet grow, so an adjacent merge the
        # model did not ask for needs the same named guest on both sides: one
        # conversation the partition split, never a running thread and the next piece.
        case_a = bool(_guests(early.get("parts")) & _guests(late.get("parts")))
    case_b = (
        claimed
        and first - last <= max_gap_ns
        and _adjacent(others, early, first, first + 1, max_gap_ns=max_gap_ns)
    )
    if not (case_a or case_b):
        return None
    if not any(
        p.get("hour_asset_id") == hour_asset_id
        for s in (early, late)
        for p in s.get("parts") or []
        if isinstance(p, dict)
    ):
        return None
    order = sorted((s for s in (early, late) if s["key"] in in_doc), key=_duration, reverse=True)
    for survivor in order:
        loser = late if survivor is early else early
        if all(
            p.get("hour_asset_id") == hour_asset_id
            for p in loser.get("parts") or []
            if isinstance(p, dict)
        ):
            return loser, survivor
    return None


def assign(
    stories: dict[str, Any] | None,
    hour: dict[str, Any],
    segments: list[dict[str, Any]],
    policy: dict[str, Any] | None,
    now: str,
    *,
    tenant_id: str = "",
    cues: list[dict[str, Any]] | None = None,
    hour_status: str = "open",
    interview_mints: dict[int, str] | None = None,
    removed_seqs: list[int] | None = None,
) -> StoryRun:
    """Assign this run's settled segments to stories.

    1.7.0 (decision 8): a segment belongs to exactly one story. A segment that overlaps
    another seq's part of the same hour by at least half of the shorter is a re-settled
    version of it and takes its story (the old part leaves); a seq in ``removed_seqs``
    (retracted or merged away) leaves its story. 1.8.0: a ``continues`` claim is refused
    only as ``story_not_open`` or ``gap``, never on wording or entities; a claim
    naming a merged-away story continues its survivor. Before a story is created, an open
    story of the source with the same subject (:data:`SAME_SUBJECT_MIN`) inside the gap
    is joined instead (``assignedBy: same_subject``) unless the two are in hard
    conflict. After each interview is placed, the monologue that introduces it joins its
    story (:func:`_apply_intro_rule`).

    ``stories`` is the stored document (``None`` when absent); ``hour`` the hour state
    after the run's reconcile, updated in place with each part's ``story_assignment``
    and ``story_lane``. ``hour_status`` is ``final`` when the hour commits
    ``finalizing``. ``interview_mints`` maps a seq to the id of its ``upsert_interview``
    in the hour outbox this run, so its ``part-of-story`` link waits for it.

    An hour without ``origin_ns`` (created before 1.3.0 of the prepare step) takes no
    parts and changes nothing (``without_origin``).
    """
    source = str(hour.get("source_asset_id") or "")
    doc = load(stories, source)
    if hour.get("origin_ns") is None:
        return StoryRun(doc=doc, without_origin=True)
    run = _Run(doc, hour, policy, now, tenant_id=tenant_id, cues=cues,
               interview_mints=interview_mints)  # fmt: skip
    prune(doc, now)
    max_gap_ns = run.policy["max_gap_seconds"] * NS_PER_S
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    origin = int(hour["origin_ns"])
    run_map: dict[str, str] = {}
    for gone in sorted(set(removed_seqs or [])):
        run.drop_part(hour_asset_id, int(gone))

    def create_or_join(segment: dict[str, Any], title: str, assigned_by: str, keys, evidence):
        """``run.create`` unless the source has an open story of this subject in the gap
        that is not in hard conflict with the segment."""
        start_ns = origin + int(segment["start_ms"]) * NS_PER_MS
        end_ns = origin + int(segment["end_ms"]) * NS_PER_MS
        joined = run.same_subject(title, start_ns, end_ns, max_gap_ns, keys, _as_part(segment))
        if joined is not None:
            run.add_part(joined, segment, keys, "same_subject", evidence)
            return joined, True
        story = run.create(segment, title)
        run.add_part(story, segment, keys, assigned_by, evidence)
        return story, False

    def place(segment: dict[str, Any], claim: dict[str, Any], keys, start_ns: int, end_ns: int):
        """1.8.0: the model's ``continues`` is accepted unless the story is not open or
        lies beyond ``storyMaxGapSeconds``."""
        story_key = claim.get("story_key")
        if claim["decision"] != "continues":
            story, joined = create_or_join(
                segment, claim["title"], "new_story", keys, claim["evidence"]
            )
            if story_key:
                run_map[story_key] = story["key"]
            if not joined:
                _propose_continuations(run, story, keys, start_ns, end_ns, max_gap_ns)
            return
        target_key = run_map.get(story_key) if story_key.startswith("N") else story_key
        if story_key.startswith("N") and target_key is None:
            # The segment that introduced N… was not storyable (an interview below the
            # minimum, a frame): this one is the first part of what the model started
            # there.
            story, joined = create_or_join(
                segment, claim["title"], "new_story", keys, claim["evidence"]
            )
            run_map[story_key] = story["key"]
            # The same check a `new` claim gets: a story started here is never a silent
            # split from an open story it plainly continues.
            if not joined:
                _propose_continuations(run, story, keys, start_ns, end_ns, max_gap_ns)
            return
        # 1.8.0: a claim naming a story merged away continues the story it became.
        target_key = _follow(doc, str(target_key))
        target = _holder(run, target_key)
        gap = gap_ns(start_ns, end_ns, target) if target is not None else None
        failed: str | None = None
        if target is None or target.get("status") != "open":
            failed = "story_not_open"
        elif gap is None or gap > max_gap_ns:
            failed = "gap"
        if failed is None:
            run.add_part(target, segment, keys, "model_verified", claim["evidence"])
            return
        run.result.refused[failed] = run.result.refused.get(failed, 0) + 1
        title = claim["title"]
        if target is not None and fold(title) == fold(target.get("title")):
            # On a `continues` the model copies the story's title; a refused part is
            # its own story, so it is named by its own subject, not given a duplicate.
            title = _subject_title(segment)
        story, joined = create_or_join(segment, title, "disagreement", keys, claim["evidence"])
        if (
            failed == "story_not_open"
            and not joined
            and target is not None
            and target.get("parts")
            and gap is not None
            and gap <= max_gap_ns
        ):
            # 1.8.0: the model's call, made after the story closed: the hour-close merge
            # joins the two (:func:`_mergeable` case B).
            story["continues_claim"] = target_key
        if target is not None and target.get("key") != story.get("key"):
            run.propose(
                story,
                target,
                "assignment_disagreement",
                failedCheck=failed,
                evidence=list(claim["evidence"]),
                sharedEntityIds=[s for s in overlap(keys, target) if not s.startswith("name:")],
            )

    ordered = sorted(
        (s for s in segments if isinstance(s, dict) and (_storyable(s) or _short_return(s))),
        key=lambda s: (int(s["start_ms"]), int(s["seq"])),
    )
    for segment in ordered:
        seq = int(segment["seq"])
        start_ns = origin + int(segment["start_ms"]) * NS_PER_MS
        end_ns = origin + int(segment["end_ms"]) * NS_PER_MS
        if f"{hour_asset_id}:{seq}" not in (doc.get("parts_index") or {}):
            # 1.7.0: a re-settled version of another seq's part takes its story.
            inherited = run.resettled_story(
                hour_asset_id, seq, int(segment["start_ms"]), int(segment["end_ms"])
            )
            target = run.stories.get(inherited) if inherited else None
            if target is not None and target.get("status") == "open":
                claim, _valid = parse_claim(segment)
                keys, _hosts = k_seg(doc, hour, segment, claim)
                run._make_room()
                run.add_part(target, segment, keys, "resettled", claim["evidence"])
                if segment.get("kind") == INTERVIEW:
                    _apply_intro_rule(run, segment, keys, claim["title"] or "", max_gap_ns)
                continue
        known = (doc.get("parts_index") or {}).get(f"{hour_asset_id}:{seq}")
        if known:
            # A re-settled segment (the hour put lost a race after
            # the stories put) keeps its story; no second story action.
            segment["story_assignment"] = {"key": known["key"], "mint_key": known["mint_key"]}
            run._lane_add(
                known["mint_key"], known["key"], str(known.get("story_name") or ""),
                run._lane_row(seq, int(known["start_ms"]), int(known["end_ms"]),
                              str(known.get("name") or ""), str(known.get("kind") or ""),
                              str(known.get("part_mint_key") or "")),
            )  # fmt: skip
            continue
        claim, valid = parse_claim(segment)
        if not _storyable(segment):
            # 1.7.6 (round-6 validation): a monologue too short to be a story's part on
            # its own (the anchor's 7 s return after an interview) joins the open story
            # it continues when it is adjacent to it; otherwise it stays out.
            target = run.stories.get(str(claim.get("story_key") or ""))
            if (
                valid
                and claim["decision"] == "continues"
                and target is not None
                and target.get("status") == "open"
                and run.adjacent(target, start_ns, end_ns)
            ):
                keys, _hosts = k_seg(doc, hour, segment, claim)
                run._make_room()
                run.add_part(target, segment, keys, "short_return", claim["evidence"])
            continue
        if not valid:
            run.result.claim_invalid += 1
        if claim["decision"] == "none":
            continue
        keys, hosts = k_seg(doc, hour, segment, claim)
        guest_ids, _guest_names = segment_guests(hour, segment)
        evicted = guest_ids - set(hosts)
        if hosts or evicted & set(doc.get("hosts") or {}):
            recorded = {k: v for k, v in (doc.get("hosts") or {}).items() if k not in evicted}
            recorded.update(hosts)
            while len(recorded) > MAX_HOSTS:
                recorded.pop(next(iter(recorded)))
            doc["hosts"] = recorded
        run._make_room()
        place(segment, claim, keys, start_ns, end_ns)
        if segment.get("kind") == INTERVIEW:
            _apply_intro_rule(run, segment, keys, claim["title"] or "", max_gap_ns)
    _record_hour(doc, hour, hour_status, now)
    _close_idle(run, run.policy["idle_seconds"])
    if hour_status == "final" or run.result.closed:
        _merge_adjacent(run, include_open=hour_status == "final")
    return run.finish()


def close_idle(
    stories: dict[str, Any] | None, now: str, idle_seconds: int, source_asset_id: str = ""
) -> StoryRun:
    """Close every open story the source's settled media time has passed by ``idle``."""
    doc = load(stories, source_asset_id)
    run = _Run(doc, None, {"idle_seconds": idle_seconds}, now)
    _close_idle(run, idle_seconds)
    return run.finish()


def close_idle_wall(
    stories: dict[str, Any] | None, now: str, idle_seconds: int, source_asset_id: str = ""
) -> StoryRun:
    """The stories-only run's close: an open story whose last activity is
    ``idle_seconds`` of wall time old goes final.

    A no-op while any hour of the source is still ``open`` in the document (resolved
    finding 8): the settled-media rule decides then, and an hour run is still coming. A
    stale open entry (:func:`hour_is_stale`, review B1) does not count: no run of that
    hour is coming, so it must not keep the source's stories open for ever.
    """
    doc = load(stories, source_asset_id)
    run = _Run(doc, None, {"idle_seconds": idle_seconds}, now)
    if any(
        isinstance(h, dict)
        and h.get("status") == "open"
        and not hour_is_stale(h, now, idle_seconds)
        for h in (doc.get("hours") or {}).values()
    ):
        return StoryRun(doc=doc)
    moment = parse_iso(now)
    if moment is not None:
        for story in list(run._open()):
            last = parse_iso(story.get("last_activity_at"))
            if last is None or moment - last >= int(idle_seconds):
                run.close(story["key"], "idle")
    prune(doc, now)
    return run.finish()


def recover_too_large(stories: dict[str, Any], now: str) -> StoryRun:
    """The ``StateTooLarge`` recovery: close the open story with the most
    parts (``part_limit``), drop the text of every final story's parts, fit the budget."""
    doc = load(stories)
    run = _Run(doc, None, None, now)
    largest = max(run._open(), key=lambda s: (len(s.get("parts") or []), s["key"]), default=None)
    if largest is not None:
        run.close(largest["key"], "part_limit")
    for story in run.stories.values():
        if story.get("status") == "final":
            for part in story.get("parts") or []:
                part["summary"] = ""
                part["excerpt"] = ""
    return run.finish()


# ---------------------------------------------------------------- the budget


def fit_budget(doc: dict[str, Any], budget: int = BUDGET_BYTES) -> tuple[int, int]:
    """Trim the document under ``budget`` bytes; returns ``(bytes before, bytes after)``.

    In order: the ``excerpt``, then the ``summary``, of the oldest part of
    the story with the most parts that still has one; then the oldest tombstones; then the
    oldest final hours' ``parts_index`` entries. A part without its text still counts for
    every check. The size is estimated per drop and measured again at the end.
    """
    before = size = doc_bytes(doc)
    if size <= budget:
        return before, size
    for _round in range(3):
        for text_field in ("excerpt", "summary"):
            while size > budget:
                holders = [
                    s for s in (doc.get("stories") or {}).values()
                    if any(p.get(text_field) for p in s.get("parts") or [])
                ]  # fmt: skip
                if not holders:
                    break
                story = max(holders, key=lambda s: (len(s.get("parts") or []), s.get("key")))
                part = next(p for p in story["parts"] if p.get(text_field))
                size -= max(1, doc_bytes(part[text_field]) - 2)
                part[text_field] = ""
        tombstones = doc.get("tombstones") or {}
        for key in sorted(tombstones, key=lambda k: str((tombstones[k] or {}).get("final_at"))):
            if size <= budget:
                break
            size -= doc_bytes({key: tombstones.pop(key)})
        hours = doc.get("hours") or {}
        index = doc.get("parts_index") or {}
        finals = sorted(
            (h for h, e in hours.items() if isinstance(e, dict) and e.get("status") == "final"),
            key=lambda h: str(hours[h].get("final_at")),
        )
        for hour_asset_id in finals:
            if size <= budget:
                break
            for key in [k for k in index if k.startswith(f"{hour_asset_id}:")]:
                size -= doc_bytes({key: index.pop(key)})
        size = doc_bytes(doc)
        if size <= budget:
            break
    return before, size


# ---------------------------------------------------------------- acknowledge


def acknowledge(
    stories: dict[str, Any] | None,
    applied: list[str],
    failed: list[dict[str, Any]],
    *,
    now: str,
    dead_letter_after: int = 3,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Apply the apply step's report to the story outbox.

    Returns ``(doc, dead_lettered, closed)``. Only ``s…`` ids are read; an id the outbox
    does not hold (another hour's run applied it, or it was superseded) is ignored. The
    rules are ``reconcile.acknowledge``'s: an applied action leaves ``pending``; a failed
    one counts an attempt and, at ``dead_letter_after``, moves to ``failed`` with its
    dependants.

    A failed ``upsert_entity``, ``update_entity_metadata`` or ``summarize_story`` on the
    story entity itself with ``code`` ``ENTITY_MERGED``, ``ENTITY_TRASHED``,
    ``ENTITY_PURGING`` or ``NOT_FOUND`` closes the story ``entity_unavailable`` and drops
    its pending actions (resolved finding 1); later segments start a new one.
    A link failure (a ``part-of-story`` 404 at an hour boundary) never closes a story.
    A final story with nothing pending moves to ``tombstones``.
    """
    doc = load(stories)
    box = doc.get("outbox") or {}
    pending = [a for a in box.get("pending") or [] if isinstance(a, dict)]
    dead = list(box.get("failed") or [])
    done = {str(x) for x in applied if str(x).startswith("s")}
    errors = {
        str(f.get("id")): f
        for f in failed
        if isinstance(f, dict) and str(f.get("id") or "").startswith("s")
    }
    keep: list[dict[str, Any]] = []
    moved: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for action in pending:
        action_id = str(action.get("id") or "")
        if action_id in done:
            continue
        error = errors.get(action_id)
        if error is not None:
            code = str(error.get("code") or "")
            action = {
                **action,
                "attempts": int(action.get("attempts") or 0) + 1,
                "last_error": f"{error.get('status') or ''} {code}".strip(),
            }
            if (
                action.get("kind") in STORY_ENTITY_KINDS
                and action.get("storyEntity") is True
                and code in UNAVAILABLE_CODES
                and action.get("storyKey")
            ):
                unavailable.append(str(action["storyKey"]))
            if action["attempts"] >= dead_letter_after:
                moved.append({**action, "failed_at": now})
                continue
        keep.append(action)
    moved_ids = {a["id"] for a in moved}
    while True:
        dependants = [a for a in keep if any(str(d) in moved_ids for d in a.get("dependsOn") or [])]
        if not dependants:
            break
        for action in dependants:
            keep.remove(action)
            moved.append({**action, "last_error": "dependency_failed", "failed_at": now})
            moved_ids.add(action["id"])
    closed: list[str] = []
    stories_map = doc.get("stories") or {}
    for key in dict.fromkeys(unavailable):
        story = stories_map.get(key)
        if story is None:
            continue
        if story.get("status") == "open":
            closed.append(key)
        story.update(
            {
                "status": "final",
                "closed_reason": "entity_unavailable",
                "final_at": story.get("final_at") or now,
            }
        )
        for action in [a for a in keep if a.get("storyKey") == key]:
            keep.remove(action)
            moved.append({**action, "last_error": "entity_unavailable", "failed_at": now})
    doc["outbox"] = {"seq": int(box.get("seq") or 0), "pending": keep, "failed": dead + moved}
    waiting = {str(a.get("storyKey")) for a in keep}
    tombstones = doc.setdefault("tombstones", {})
    for key in [
        k for k, s in stories_map.items() if s.get("status") == "final" and k not in waiting
    ]:
        story = stories_map.pop(key)
        tombstones[key] = _tombstone(story, now)
    return doc, moved, closed


def _tombstone(story: dict[str, Any], now: str) -> dict[str, Any]:
    """A final story's tombstone. 1.7.6: with its end, its key people and organizations
    and, up to :data:`TOMBSTONE_PARTS_MAX` parts, its parts without their text, so a
    later run can still merge it into an adjacent story (:func:`_merge_adjacent`)."""
    tomb: dict[str, Any] = {
        "mint_key": story.get("mint_key"),
        "final_at": story.get("final_at") or now,
        "first_start_ns": int(story.get("first_start_ns") or 0),
        "title": story.get("title"),
    }
    parts = [p for p in story.get("parts") or [] if isinstance(p, dict)]
    if story.get("closed_reason") == "entity_unavailable" or not parts:
        return tomb
    if len(parts) > TOMBSTONE_PARTS_MAX:
        return tomb
    tomb["last_end_ns"] = int(story.get("last_end_ns") or 0)
    tomb["key_entities"] = {
        ident: {"type": e.get("type"), "name": e.get("name"), "parts": int(e.get("parts") or 1),
                **({"affiliation": True} if e.get("affiliation") else {})}
        for ident, e in (story.get("key_entities") or {}).items()
        if isinstance(e, dict) and e.get("type") in ADJACENT_KEY_TYPES
    }  # fmt: skip
    if story.get("continues_claim"):
        tomb["continues_claim"] = story["continues_claim"]
    tomb["parts"] = [{k: v for k, v in p.items() if k not in ("summary", "excerpt")} for p in parts]
    return tomb


# ---------------------------------------------------------------- the index


def index_entry(doc: dict[str, Any], now: str) -> dict[str, Any] | None:
    """The source's ``open-story-sources`` entry; ``None`` when it has no
    open story and no pending story action (then the entry is removed)."""
    opened = [s for s in (doc.get("stories") or {}).values() if s.get("status") == "open"]
    pending = len((doc.get("outbox") or {}).get("pending") or [])
    if not opened and not pending:
        return None
    activity = sorted(str(s.get("last_activity_at") or "") for s in opened)
    return {
        "last_activity_at": activity[-1] if activity else None,
        "open": len(opened),
        "pending": pending,
        "updated_at": now,
    }


def index_update(source_asset_id: str, entry: dict[str, Any] | None, no_change: Any):
    """An ``update`` function writing (or, for ``None``, removing) one source's entry."""

    def apply(current: dict[str, Any] | None) -> Any:
        sources = dict((current or {}).get("sources") or {})
        if entry is None:
            if source_asset_id not in sources:
                return no_change
            sources.pop(source_asset_id)
        else:
            sources[source_asset_id] = entry
        return {**(current or {}), "schema": INDEX_SCHEMA, "sources": sources}

    return apply


# ---------------------------------------------------------------- the lane


def lane_items(hour: dict[str, Any], tenant_id: str) -> list[dict[str, Any]]:
    """The ``editorial.stories`` rows of the hour, from
    ``hour.story_lane``: per story with parts here, one band per maximal run of its parts
    that no other story's part interrupts (1.7.0; 1.6.1 drew one band from the first
    part to the last, over the stories in between), then one row per part. On an equal
    start the band comes first, so the parts draw on top. A close never removes rows."""
    rows: list[tuple[int, int, str, dict[str, Any]]] = []
    timeline: list[tuple[int, int, str, dict[str, Any]]] = []
    bands: dict[str, tuple[str, str]] = {}
    for mint_key, band in sorted((hour.get("story_lane") or {}).items()):
        if not isinstance(band, dict):
            continue
        parts = [p for p in band.get("parts") or [] if isinstance(p, dict)]
        if not parts:
            continue
        story_id = band.get("story_entity_id") or lv.entity_id_for_mint_key(tenant_id, mint_key)
        bands[mint_key] = (str(story_id), str(band.get("label") or "Story"))
        for p in parts:
            timeline.append((int(p["start_ms"]), int(p["seq"]), mint_key, p))
    timeline.sort(key=lambda t: (t[0], t[1], t[2]))
    runs: list[tuple[str, list[dict[str, Any]]]] = []
    for _start, _seq, mint_key, part in timeline:
        if runs and runs[-1][0] == mint_key:
            runs[-1][1].append(part)
        else:
            runs.append((mint_key, [part]))
    for index, (mint_key, parts) in enumerate(runs):
        story_id, label = bands[mint_key]
        start = min(int(p["start_ms"]) for p in parts)
        end = max(int(p["end_ms"]) for p in parts)
        rows.append(
            (start, 0, f"{mint_key}:band:{index:04d}",
             {"timeRange": _range(start, end), "label": label, "headline": label,
              "kind": "story", "storyEntityId": story_id})
        )  # fmt: skip
        for p in parts:
            part_id = p.get("part_entity_id") or lv.entity_id_for_mint_key(
                tenant_id, str(p.get("part_mint_key") or "")
            )
            rows.append(
                (int(p["start_ms"]), 1, f"{mint_key}:{int(p['seq']):06d}",
                 {"timeRange": _range(int(p["start_ms"]), int(p["end_ms"])),
                  "label": str(p.get("label") or ""), "kind": "part",
                  "partKind": str(p.get("part_kind") or ""), "storyEntityId": story_id,
                  "partEntityId": part_id})
            )  # fmt: skip
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return [row for *_k, row in rows]
