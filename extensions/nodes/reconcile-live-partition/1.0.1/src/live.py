"""Live entities and the lane for reconcile-live-partition 1.2.0. Pure: no I/O, no clock.

**Resolutions.** ``collect-entities`` resolves (and in live mode mints) the people,
organizations, topics and locations a run's tail names, before ``decide``. Its lookup
(``{key: {case-folded name: {entity_id}}}``) is folded into ``hour.resolved``
(``"{type}:{case-folded name}" -> entity id``), so an interview that settles in a later
run, or in the model-free close, still knows its endpoints.

**Links (closed identity).** Under the default ``on_close`` an interview is
minted when it settles, so its start and end are both known and every link is written
once, closed, by the actions :func:`interview_link_actions` returns: the edges the
whole-hour pipeline's ``materialize-entity-graph`` writes (``contains-interview`` from the
hour, ``has-participant`` from the interview and from the hour, ``features-organization``,
``about-topic``, ``mentions``), with the same metadata plus the interview's ``startTime``
and ``endTime`` on every one.

**Late cards (step 6).** The person each speaker's links went to is kept on the
interview's segment; a card that later names that speaker re-points the links to the
card's person, or renames the person this hour minted for the spoken name
(:func:`late_card_changes`).

**Mentions, hour-wide.** A person mentioned in one interview who speaks in the same hour
is not a mention: a mention of someone already heard as a participant is not written, and
mentions written earlier of someone who speaks later are retracted
(``retract_mention``), the hour-wide form of ``collect-entities``' ``excludeMatching``.

**Lane rows.** :func:`lane_items` gives the interview rows of ``[from_ms, to_ms)`` for a
range write of the interview lane: an open interview is ``status: live`` (the lane view's
"In progress"), a settled one that met the minimum is ``status: final`` with its
``interviewEntityId``; a settled one below the minimum has no entity and no row.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

#: collect-entities lookup keys this node reads, and the entity type each holds.
#: 1.5.0: the story claim's key people, organizations and places (live stories).
LOOKUP_TYPES = {
    "person": "person",
    "mentionedPerson": "person",
    "onScreenSpeaker": "person",
    "topic": "topic",
    "organization": "organization",
    "location": "location",
    "storyPerson": "person",
    "storyOrganization": "organization",
    "storyLocation": "location",
}


def _fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def interview_parts(segment: dict[str, Any]) -> dict[str, Any]:
    """``{"parts": [...]}`` for an interview with ad breaks, else ``{}``.

    A link spans the whole interview, start and end staying its identity, and
    carries the parts with the breaks cut out.
    """
    if not segment.get("breaks"):
        return {}
    return {
        "parts": [
            {"startTime": fmt_hms(p["start_ms"]), "endTime": fmt_hms(p["end_ms"])}
            for p in segment.get("parts") or []
        ]
    }


def entity_id_for_mint_key(tenant_id: str, mint_key: str) -> str:
    """The id the Entity Service derives for ``mint_key`` (``create_entity._entity_id_for``)."""
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{tenant_id}:{mint_key}')}"


#: The guest's first turn must be at least this far into the interview.
GUEST_START_MIN_MS = 2000


def guest_start_ms(segment: dict[str, Any]) -> int | None:
    """The segment's ``guest_start_ms`` when it lies inside the interview:
    at least 2 s after the start and before the end; else ``None``."""
    value = segment.get("guest_start_ms")
    start, end = segment.get("start_ms"), segment.get("end_ms")
    if not isinstance(value, int) or isinstance(value, bool) or start is None or end is None:
        return None
    if int(start) + GUEST_START_MIN_MS <= value < int(end):
        return value
    return None


def guest_start_time(segment: dict[str, Any]) -> str | None:
    """``guestStartTime`` (``hh:mm:ss.sss``) of an interview segment, or ``None``."""
    value = guest_start_ms(segment)
    return fmt_hms(value) if value is not None else None


def fmt_hms(ms: int | None) -> str | None:
    if ms is None:
        return None
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


# ---------------------------------------------------------------- resolutions


def remember(state: dict[str, Any], lookup: Any) -> None:
    """Fold a ``collect-entities`` lookup into ``hour.resolved``; later runs keep earlier ids."""
    resolved = dict(state.get("resolved") or {})
    for key, bucket in (lookup or {}).items() if isinstance(lookup, dict) else ():
        entity_type = LOOKUP_TYPES.get(str(key))
        if entity_type is None or not isinstance(bucket, dict):
            continue
        for name, record in bucket.items():
            if isinstance(record, dict) and record.get("entity_id") and _fold(name):
                resolved[f"{entity_type}:{_fold(name)}"] = str(record["entity_id"])
                if entity_type == "person" and record.get("name"):
                    # 1.7.0: the resolved person's own name, for canonical titles.
                    names = dict(state.get("resolved_names") or {})
                    names[str(record["entity_id"])] = str(record["name"])
                    state["resolved_names"] = names
    state["resolved"] = resolved


# ---------------------------------------------------------------- 1.7.0 names


#: ``Mac`` surnames shown as ``MacX`` (merge-onscreen-names 1.6.0's list).
_MAC_NAMES = frozenset(
    {
        "macarthur",
        "macdonald",
        "macdougall",
        "macgregor",
        "macintyre",
        "mackenzie",
        "maclean",
        "macleod",
        "macmillan",
        "macneil",
        "macpherson",
    }
)


def _cap(part: str) -> str:
    low = part.lower()
    if len(low) > 3 and low.startswith("mc"):
        return "Mc" + low[2:].capitalize()
    if low in _MAC_NAMES:
        return "Mac" + low[3:].capitalize()
    return low.capitalize()


def display_name(name: Any) -> str:
    """An ALL-CAPS name title-cased for display (merge-onscreen-names 1.6.0's rule).

    A name with a lowercase letter is kept as written. Each word's hyphen and apostrophe
    parts are capitalised on their own; ``Mc`` gives ``McX``.
    """
    n = " ".join(str(name or "").split())
    if not n or any(ch.islower() for ch in n) or not any(ch.isalpha() for ch in n):
        return n
    return " ".join(
        "-".join("'".join(_cap(p) for p in h.split("'")) for h in word.split("-"))
        for word in n.split()
    )


def _edit_distance(a: str, b: str, limit: int = 2) -> int:
    """Levenshtein distance of ``a`` and ``b``, stopping past ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def canonical_names(state: dict[str, Any], segment: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """``(canonical name, variant spellings)`` for each participant with a resolved person.

    The canonical name is the resolved person's own name (``hour.resolved_names``, from
    the decide step's lookup; 1.7.5: else the name the speaker decision gave that person,
    :func:`person_name`), else the participant's name, shown by :func:`display_name`.
    The variants are the participant's other spellings (``name``, ``name_as_spoken``,
    ``name_on_screen``, ``name_on_screen_verbatim``) that differ from it.
    """
    out: list[tuple[str, list[str]]] = []
    for p in segment.get("participants") or []:
        if not isinstance(p, dict):
            continue
        canonical = _canonical_of(state, p)
        if not canonical:
            continue
        variants = []
        for field in ("name", "name_as_spoken", "name_on_screen", "name_on_screen_verbatim"):
            value = " ".join(str(p.get(field) or "").split())
            if value and value != canonical and value not in variants:
                variants.append(value)
        out.append((canonical, variants))
    return out


def replace_names(text: str, canonical: str, variants: list[str]) -> str:
    """``text`` with whole-word occurrences of ``variants`` replaced by ``canonical``.

    One alternation, longest first, with ``canonical`` itself among the alternatives, so an
    occurrence of the canonical name is consumed unchanged and a shorter variant inside it
    (``Sarah`` in ``Sarah Jones``) is never rewritten. Word boundaries keep a variant out of
    an unrelated word (``Ed`` in ``education``); a possessive ``'s`` still matches.
    """
    names = {" ".join(str(v).split()) for v in [canonical, *variants]}
    names.discard("")
    if not text or not canonical or len(names) < 2:
        return text
    alternation = "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))
    pattern = re.compile(rf"(?<![\w'-])(?:{alternation})(?![\w-]|'(?!s\b))", re.IGNORECASE)
    return pattern.sub(lambda _m: canonical, text)


def canonical_text(state: dict[str, Any], segment: dict[str, Any], text: Any) -> str:
    """``text`` with each participant's variant spellings replaced by the canonical name.

    Also an ALL-CAPS name and a same-first-name surname within edit distance 2 (an ASR
    spelling the participant record no longer carries).
    """
    out = str(text or "")
    if not out:
        return out
    for canonical, variants in canonical_names(state, segment):
        out = replace_names(out, canonical, variants)
        words = canonical.split()
        if len(words) >= 2:
            first, last = words[0], words[-1]
            pattern = re.compile(rf"\b({re.escape(first)})\s+([A-Za-z][\w'-]*)", re.IGNORECASE)

            def fix(m: re.Match[str], last: str = last, canonical: str = canonical) -> str:
                said = m.group(2)
                # A possessive stays on the name ("Sarah Jones's").
                suffix = said[-2:] if said[-2:].casefold() == "'s" else ""
                said = said[: len(said) - len(suffix)]
                if said.casefold() == last.casefold():
                    return canonical + suffix
                if _edit_distance(said.casefold(), last.casefold()) <= 2 and len(said) > 2:
                    return canonical + suffix
                return m.group(0)

            out = pattern.sub(fix, out)
    return out


def has_guest(
    state: dict[str, Any],
    segment: dict[str, Any],
    host_ids: set[str],
    host_names: set[str],
) -> bool:
    """Whether a segment holds a participant who is not a host (1.7.0, decision 9).

    A host is a participant with ``side: host``, a known host of the source (``host_ids``,
    ``host_names``: the stories document's recorded hosts and the hour's ``side: host``
    persons). Any other participant, named or not, is a guest.

    1.7.1: a participant this segment itself labels ``side: guest`` is a guest, whatever
    the recorded hosts say. One ``side: host`` label records a person as a host of the
    source, so a guest mislabelled once (a guest the model called the host in an earlier
    hour) turned every later interview of theirs into a monologue. The known hosts still
    decide for a participant whose side is missing.

    1.8.1: when the segment names a host, a participant nothing identifies (no name, no
    person, no affiliation and no role) is not a guest: it is another presenter. On
    a test deployment the closing hand-over between two anchor desks had one named host and two
    such speakers labelled ``guest``, and was minted as an interview without a guest.
    """
    named_host = any(
        isinstance(p, dict) and p.get("side") == "host" and _fold(p.get("name"))
        for p in segment.get("participants") or []
    )
    for p in segment.get("participants") or []:
        if not isinstance(p, dict):
            continue
        if p.get("side") == "host":
            continue
        person = participant_id(state, p)
        if named_host and not (
            person or _fold(p.get("name")) or _fold(p.get("affiliation")) or _fold(p.get("role"))
        ):
            continue
        if p.get("side") == "guest":
            return True
        if person and person in host_ids:
            continue
        if _fold(p.get("name")) and _fold(p.get("name")) in host_names:
            continue
        return True
    return False


def hour_hosts(state: dict[str, Any], recorded: dict[str, Any] | None) -> tuple[set[str], set[str]]:
    """``(host person ids, folded host names)``: the source's recorded hosts and every
    ``side: host`` participant of the hour.

    1.7.1: less every person the hour labels ``side: guest`` and never ``side: host``. A
    recorded host the hour plainly treats as a guest is not a host of this hour.
    """
    ids = {str(k) for k in (recorded or {})}
    names = {_fold(v) for v in (recorded or {}).values() if _fold(v)}
    host_ids: set[str] = set()
    host_names: set[str] = set()
    guest_ids: set[str] = set()
    guest_names: set[str] = set()
    for segment in state.get("segments") or []:
        for p in (segment or {}).get("participants") or [] if isinstance(segment, dict) else []:
            if not isinstance(p, dict) or p.get("side") not in ("host", "guest"):
                continue
            person = participant_id(state, p)
            name = _fold(p.get("name"))
            if p.get("side") == "host":
                if person:
                    host_ids.add(person)
                if name:
                    host_names.add(name)
            else:
                if person:
                    guest_ids.add(person)
                if name:
                    guest_names.add(name)
    ids = (ids - (guest_ids - host_ids)) | host_ids
    names = (names - (guest_names - host_names)) | host_names
    return ids, names


def _resolved(state: dict[str, Any], entity_type: str, name: Any) -> str:
    return str((state.get("resolved") or {}).get(f"{entity_type}:{_fold(name)}") or "")


def resolved_id(state: dict[str, Any], entity_type: str, name: Any) -> str:
    """The entity ``collect-entities`` resolved for ``name`` of ``entity_type``; ``""``."""
    return _resolved(state, entity_type, name) if _fold(name) else ""


def participant_id(state: dict[str, Any], participant: dict[str, Any]) -> str:
    """The person a participant is.

    1.6.0 (person-faces): the speaker's decided person (``hour.speakers[H].decided``,
    one rule over a confirmation, the card, the voice cluster, the face and the voice tag)
    replaces the 1.5.0 chain "name, hour speaker person, tag", so voice-registry and
    face persons reach the participants. A speaker the decision names nobody (a spoken name,
    or disagreeing biometrics) falls to the participant's name, as before. An hour written
    before 1.6.0 has no decision and keeps the old chain.
    """
    speaker = str(participant.get("speaker_id") or "")
    record = (state.get("speakers") or {}).get(speaker) or {}
    decided = record.get("decided") if isinstance(record, dict) else None
    if isinstance(decided, dict):
        if decided.get("person_id"):
            return str(decided["person_id"])
        # The decided name (a card the hour resolved to no one yet) outranks an older
        # name the segment still carries, so the links never name the earlier person.
        name = decided.get("name") or participant.get("name")
        found = _resolved(state, "person", name) if name else ""
        # A person the hour's identity read reported deleted or erased is never named by
        # the name fallback (its card was dropped as evidence for the same reason).
        gone = (state.get("fusion") or {}).get("gone") or []
        return "" if found and found in gone else found
    by_name = _resolved(state, "person", participant.get("name")) if participant.get("name") else ""
    if by_name:
        return by_name
    tag = ((state.get("voice") or {}).get("tags") or {}).get(speaker) or {}
    return str(record.get("entity_id") or tag.get("entity_id") or "")


def _hour_speaker_names(state: dict[str, Any]) -> set[str]:
    return {
        _fold(r.get("name"))
        for r in (state.get("speakers") or {}).values()
        if isinstance(r, dict) and r.get("name")
    }


# ---------------------------------------------------------------- links


def _drop_none(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v not in (None, "")}


def _link(rel: str, source: dict[str, Any], target: dict[str, Any], meta: dict[str, Any]):
    return {"relationshipType": rel, "from": source, "to": target, "metadata": _drop_none(meta)}


def _unique(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for link in links:
        key = json.dumps(link, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(link)
    return out


def participant_links(
    state: dict[str, Any], segment: dict[str, Any], mint_key: str, p: dict[str, Any], person: str
) -> list[dict[str, Any]]:
    """The two ``has-participant`` links of one participant: from the interview and the hour.

    Both carry the interview's start and end (closed identity), so a
    late card's re-point (:func:`late_card_changes`) deletes exactly the links this wrote.
    """
    hour_asset = {"assetId": str(state.get("hour_asset_id") or "")}
    span: dict[str, Any] = {
        "startTime": fmt_hms(segment.get("start_ms")),
        "endTime": fmt_hms(segment.get("end_ms")),
        **interview_parts(segment),
    }
    common = {
        "speakerId": p.get("speaker_id"),
        "nameSource": p.get("name_source"),
        "role": p.get("role"),
    }
    target = {"entityId": person}
    return [
        _link(
            "has-participant",
            {"mintKey": mint_key},
            target,
            {"evidenceModality": "voice", **common, **span},
        ),
        _link("has-participant", hour_asset, target, {**common, **span}),
    ]


def interview_links(
    state: dict[str, Any], segment: dict[str, Any], mint_key: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    """``(participant links, mention links, participant entity ids)`` of one settled interview.

    Endpoints the hour has not resolved are left out (a name ``collect-entities`` could
    not resolve has no entity to link to), as ``materialize-entity-graph`` does. Every
    link carries the interview's ``startTime`` and ``endTime``; the
    on-screen speaker's link starts at the card's time when the reading has one.
    """
    hour_asset = {"assetId": str(state.get("hour_asset_id") or "")}
    root = {"mintKey": mint_key}
    start, end = fmt_hms(segment.get("start_ms")), fmt_hms(segment.get("end_ms"))
    span: dict[str, Any] = {"startTime": start, "endTime": end, **interview_parts(segment)}
    # 1.5.0: the guest's first turn rides on the contains-interview link (a description,
    # not part of its identity), so the player can open the interview there.
    guest = guest_start_time(segment)
    contains = {**span, **({"guestStartTime": guest} if guest else {})}
    participants: list[dict[str, Any]] = [_link("contains-interview", hour_asset, root, contains)]
    people: set[str] = set()
    for p in segment.get("participants") or []:
        if not isinstance(p, dict):
            continue
        person = participant_id(state, p)
        if not person:
            continue
        people.add(person)
        participants.extend(participant_links(state, segment, mint_key, p, person))
        organization = _resolved(state, "organization", p.get("affiliation"))
        if p.get("affiliation") and organization:
            participants.append(
                _link(
                    "features-organization",
                    root,
                    {"entityId": organization},
                    {"evidenceModality": "text", "role": p.get("role"), **span},
                )
            )
    for o in segment.get("on_screen_speakers") or []:
        if not isinstance(o, dict):
            continue
        person = _resolved(state, "person", o.get("name"))
        if not person or person in people:
            continue
        participants.append(
            _link(
                "has-participant",
                hour_asset,
                {"entityId": person},
                {
                    "evidenceModality": "image",
                    "nameSource": "lower_third",
                    "speakerId": o.get("speaker_id"),
                    "role": o.get("role"),
                    "startTime": o.get("time") or start,
                    "endTime": end,
                },
            )
        )
    for t in segment.get("topics") or []:
        if not isinstance(t, dict):
            continue
        topic = _resolved(state, "topic", t.get("category"))
        if topic:
            participants.append(
                _link(
                    "about-topic",
                    root,
                    {"entityId": topic},
                    {"note": t.get("description"), **span},
                )
            )
    heard = _hour_speaker_names(state) | {
        _fold(p.get("name")) for p in segment.get("participants") or [] if isinstance(p, dict)
    }
    seen_people = set(state.get("participant_entities") or []) | people
    mentions: list[dict[str, Any]] = []
    for m in segment.get("mentioned_people") or []:
        if not isinstance(m, dict) or _fold(m.get("name")) in heard:
            continue
        person = _resolved(state, "person", m.get("name"))
        if not person or person in seen_people:
            continue
        mentions.append(
            _link("mentions", root, {"entityId": person}, {"evidenceModality": "text", **span})
        )
        mentions.append(_link("mentions", hour_asset, {"entityId": person}, span))
    for loc in segment.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        place = _resolved(state, "location", loc.get("name"))
        if place:
            mentions.append(
                _link("mentions", root, {"entityId": place}, {"note": loc.get("quote"), **span})
            )
            mentions.append(_link("mentions", hour_asset, {"entityId": place}, span))
    return _unique(participants), _unique(mentions), people


def _written(entry: Any) -> dict[str, Any]:
    """One ``hour.mentions`` entry: ``{mint_key, startTime, endTime}`` (a bare mint key is
    read as one without anchors)."""
    if isinstance(entry, dict):
        return entry
    return {"mint_key": str(entry)}


def retract_links(state: dict[str, Any], people: set[str]) -> list[dict[str, Any]]:
    """The mention links written earlier in the hour of people who now speak, and forget them.

    Each carries the anchors it was written with, so ``materialize-entity-graph``'s
    ``_find_link`` deletes that interview's mention, not another one of the same person.
    """
    written = dict(state.get("mentions") or {})
    hour_asset = {"assetId": str(state.get("hour_asset_id") or "")}
    links: list[dict[str, Any]] = []
    for person in sorted(people):
        entries = written.pop(person, None)
        if not entries:
            continue
        for entry in (_written(e) for e in entries):
            span = {"startTime": entry.get("startTime"), "endTime": entry.get("endTime")}
            target = {"entityId": person}
            links.append(_link("mentions", {"mintKey": entry["mint_key"]}, target, span))
            links.append(_link("mentions", hour_asset, target, span))
    state["mentions"] = written
    return _unique(links)


def record_links(
    state: dict[str, Any], mint_key: str, mentions: list[dict[str, Any]], people: set[str]
) -> None:
    """Remember who this interview mentioned (with the anchors), and who took part."""
    written = {k: [_written(e) for e in v] for k, v in (state.get("mentions") or {}).items()}
    for link in mentions:
        target = link["to"].get("entityId")
        if link["from"].get("mintKey") == mint_key and target:
            entries = written.setdefault(str(target), [])
            if all(e.get("mint_key") != mint_key for e in entries):
                meta = link.get("metadata") or {}
                entries.append(
                    _drop_none(
                        {
                            "mint_key": mint_key,
                            "startTime": meta.get("startTime"),
                            "endTime": meta.get("endTime"),
                        }
                    )
                )
    state["mentions"] = written
    state["participant_entities"] = sorted(set(state.get("participant_entities") or []) | people)


# ---------------------------------------------------------------- summaries


def _span_ms(values: Any) -> list[dict[str, int]]:
    return [
        {"startMs": int(p["start_ms"]), "endMs": int(p["end_ms"])}
        for p in values or []
        if isinstance(p, dict) and p.get("start_ms") is not None and p.get("end_ms") is not None
    ]


#: 1.7.0: most characters of JSON a ``summarize_interview`` action embeds as ``cues``. The
#: action lives in the hour document's outbox until it is applied, one run later; the
#: summary step trims again to its own ``maxTranscriptChars``.
SUMMARY_CUE_CHARS = 40_000


def summary_cues(
    cues: list[dict[str, Any]] | None, request: dict[str, Any], max_chars: int = SUMMARY_CUE_CHARS
) -> list[dict[str, Any]]:
    """The transcript rows of an interview's parts, as ``summarize-live-interview`` reads
    a transcript (``{start_time, end_time, speaker_id, text}``), in time order.

    ``cues`` are :func:`reconcile.parse_cues`' rows. Past ``max_chars`` of JSON the middle
    is dropped, keeping the head and the tail alternately, as the summary step trims.
    """
    parts = [
        (int(p.get("startMs") or 0), int(p.get("endMs") or 0))
        for p in request.get("parts") or []
        if isinstance(p, dict)
    ]
    rows: list[dict[str, Any]] = []
    for cue in cues or []:
        start, end = int(cue.get("start_ms") or 0), int(cue.get("end_ms") or 0)
        end = end if end > start else start + 1
        if not str(cue.get("text") or "").strip():
            continue
        if not any(start < b and end > a for a, b in parts):
            continue
        rows.append(
            {
                "start_time": _hms(start),
                "end_time": _hms(end),
                "speaker_id": str(cue.get("speaker_id") or ""),
                "text": str(cue.get("text") or ""),
            }
        )
    sizes = [len(json.dumps(r, ensure_ascii=False)) + 1 for r in rows]
    if sum(sizes) <= max_chars:
        return rows
    head, tail, used, take_head = 0, len(rows), 0, True
    while head < tail:
        index = head if take_head else tail - 1
        if used + sizes[index] > max_chars:
            break
        used += sizes[index]
        if take_head:
            head += 1
        else:
            tail -= 1
        take_head = not take_head
    return [*rows[:head], *rows[tail:]]


#: 1.7.3: the opening of a long open interview, kept on its segment for its summary.
HEAD_CUE_CHARS = SUMMARY_CUE_CHARS // 2
#: 1.7.3: only an open interview at least this long keeps its opening (a shorter one is
#: never cut: ``live-hour-advance-prepare`` 1.6.0 shows at least 120 s on each side).
HEAD_CUES_MIN_MS = 240_000


def head_cues(
    cues: list[dict[str, Any]] | None, start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    """1.7.3: the first cues of ``[start_ms, end_ms)``, up to :data:`HEAD_CUE_CHARS` of
    JSON, as :func:`reconcile.parse_cues` rows.

    A bounded tail (``tailCutMs``) no longer shows a long interview's opening, so the run
    that still saw it keeps it on the segment, and the summary and the story excerpt
    read it with the cut tail (:func:`with_head`).
    """
    out: list[dict[str, Any]] = []
    used = 0
    for cue in cues or []:
        at = int(cue.get("start_ms") or 0)
        if at < start_ms or at >= end_ms or not str(cue.get("text") or "").strip():
            continue
        row = {
            "start_ms": at,
            "end_ms": int(cue.get("end_ms") or at),
            "speaker_id": str(cue.get("speaker_id") or ""),
            "text": str(cue.get("text") or ""),
        }
        size = len(json.dumps(row, ensure_ascii=False)) + 1
        if used + size > HEAD_CUE_CHARS:
            break
        used += size
        out.append(row)
    return out


def with_head(
    segments: list[dict[str, Any]], cues: list[dict[str, Any]] | None
) -> list[dict[str, Any]] | None:
    """1.7.3: ``cues`` with the kept opening of each of ``segments`` that this run's cues
    no longer reach (the cues before the run's first), in time order."""
    if not cues:
        return cues
    first = int(cues[0].get("start_ms") or 0)
    extra = [
        c
        for segment in segments
        for c in segment.get("head_cues") or []
        if isinstance(c, dict) and int(c.get("start_ms") or 0) < first
    ]
    if not extra:
        return cues
    return sorted([*extra, *cues], key=lambda c: (int(c["start_ms"]), int(c["end_ms"])))


def _hms(ms: int) -> str:
    total, milli = divmod(max(0, int(ms)), 1000)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milli:03d}"


def person_name(state: dict[str, Any], person: str) -> str:
    """The name of resolved person ``person``, or ``""`` (1.7.5).

    ``hour.resolved_names`` holds only the persons the lookup found by name. A person the
    speaker decision named (a face or voice match: ``speakers[H].decided``) is not among
    them when the transcript spelled the name differently, so the decision's ``name``,
    the person's own, is used next. On a test deployment the host's face matched person "David
    Gura" while the transcript said "David Guerra", and the summaries wrote "Guerra".
    """
    if not person:
        return ""
    name = (state.get("resolved_names") or {}).get(person)
    if name:
        return str(name)
    for record in (state.get("speakers") or {}).values():
        decided = record.get("decided") if isinstance(record, dict) else None
        if (
            isinstance(decided, dict)
            and str(decided.get("person_id") or "") == person
            and decided.get("name")
        ):
            return str(decided["name"])
    return ""


def _canonical_of(state: dict[str, Any], participant: dict[str, Any]) -> str:
    person = participant_id(state, participant)
    return display_name(person_name(state, person) or participant.get("name") or "")


def _speaker_name(state: dict[str, Any], record: dict[str, Any]) -> Any:
    """An hour speaker's name for the summary's cue labels (1.7.5): the decided person's
    name (:func:`person_name`) when the decision named one, else the transcript's."""
    decided = record.get("decided") if isinstance(record.get("decided"), dict) else {}
    person = str(decided.get("person_id") or "")
    return display_name(person_name(state, person)) if person else record.get("name")


def _variants_of(state: dict[str, Any], participant: dict[str, Any]) -> list[str]:
    canonical = _canonical_of(state, participant)
    out: list[str] = []
    for field in ("name", "name_as_spoken", "name_on_screen", "name_on_screen_verbatim"):
        value = " ".join(str(participant.get(field) or "").split())
        if value and value != canonical and value not in out:
            out.append(value)
    return out


def summary_request(state: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any]:
    """The ``request`` of a ``summarize_interview`` action (1.4.0).

    Everything ``summarize-live-interview`` needs to cut the interview's transcript out of
    the hour and write its description: the span and its parts with the ad breaks cut out
    (``[start, end]`` when it has no break), who took part (with the person each is, so a
    person's own sentence reaches their page), the hour's speaker names for the cue
    labels, and the organizations, topics, places and people the interview named.
    """
    start, end = int(segment["start_ms"]), int(segment["end_ms"])
    participants: list[dict[str, Any]] = []
    organizations: list[str] = []
    for p in segment.get("participants") or []:
        if not isinstance(p, dict):
            continue
        participants.append(
            _drop_none(
                {
                    "speakerId": p.get("speaker_id"),
                    # 1.7.0: the resolved person's name, and the spellings it replaces.
                    "name": _canonical_of(state, p) or p.get("name"),
                    "variants": _variants_of(state, p) or None,
                    "role": p.get("role"),
                    "affiliation": p.get("affiliation"),
                    "personId": participant_id(state, p) or None,
                }
            )
        )
        affiliation = " ".join(str(p.get("affiliation") or "").split())
        if affiliation and _fold(affiliation) not in {_fold(o) for o in organizations}:
            organizations.append(affiliation)
    speakers = {
        str(speaker_id): _drop_none(
            {
                "name": _speaker_name(state, r) or r.get("name"),
                "role": r.get("role"),
                "affiliation": r.get("affiliation"),
            }
        )
        for speaker_id, r in sorted((state.get("speakers") or {}).items())
        if isinstance(r, dict)
    }
    return {
        "subject": canonical_text(state, segment, segment.get("subject") or ""),
        "boundaryReason": str(segment.get("boundary_reason") or ""),
        "startMs": start,
        "endMs": end,
        "parts": _span_ms(segment.get("parts")) or [{"startMs": start, "endMs": end}],
        "breaks": _span_ms(segment.get("breaks")),
        "participants": participants,
        "speakers": speakers,
        "organizations": organizations,
        "topics": [
            _drop_none({"category": t.get("category"), "description": t.get("description")})
            for t in segment.get("topics") or []
            if isinstance(t, dict) and t.get("category")
        ],
        "locations": [
            str(loc["name"])
            for loc in segment.get("locations") or []
            if isinstance(loc, dict) and loc.get("name")
        ],
        "mentionedPeople": [
            str(m["name"])
            for m in segment.get("mentioned_people") or []
            if isinstance(m, dict) and m.get("name")
        ],
    }


# ---------------------------------------------------------------- late card names


def normalize_name(name: Any) -> str:
    """``collect-entities``' ``normalize_name``: case-folded tokens joined by one hyphen."""
    return "-".join(t for t in re.split(r"[^\w']+", str(name or "").casefold()) if t)


def hour_minted_person_id(tenant_id: str, hour_asset_id: str, name: Any) -> str:
    """The id of the person this hour mints for ``name`` (``person:{hour}:{normalized}``,
    the live pipeline's ``mintKeyTemplate``); empty for an empty name."""
    normalized = normalize_name(name)
    if not normalized:
        return ""
    return entity_id_for_mint_key(tenant_id, f"person:{hour_asset_id}:{normalized}")


def record_participants(state: dict[str, Any], segment: dict[str, Any]) -> None:
    """Remember, on the segment's entity, the person each speaker's links were written to."""
    linked: dict[str, str] = {}
    for p in segment.get("participants") or []:
        if not isinstance(p, dict) or not p.get("speaker_id"):
            continue
        person = participant_id(state, p)
        if person:
            linked[str(p["speaker_id"])] = person
    segment.setdefault("entity", {})["participants"] = linked


def late_card_changes(
    state: dict[str, Any], segments: list[dict[str, Any]], *, tenant_id: str, card_sources: Any
) -> list[tuple[str, dict[str, Any]]]:
    """The actions a late card decides for interviews whose links are already written
    (step 6, "Interview boundary moves after links exist").

    A speaker of a minted interview whose hour record now has a card name, different from
    the participant's name, is either:

    * **re-pointed** when the card name resolves to another person: the interview's two
      participant links to the earlier person are deleted (``retract_mention``, which
      deletes any link by type, ends and anchors) and written to the card's person
      (``set_participants``). The earlier person is left as it is: renaming it too would
      leave two people of the card's name, the one ``collect-entities`` resolved and the
      renamed one;
    * **renamed** (``rename_participant``, the spoken form kept as an alias) when the
      card name resolves to no one and the earlier person is the one this hour minted for
      the spoken name (``person:{hourAssetId}:{normalized spoken name}``). A person that
      existed before the hour is never renamed: the spoken name may well be theirs.

    Returns ``(kind, body)`` pairs and updates the segments, so a later run decides nothing
    again for the same card.

    1.8.3: the earlier person's links are deleted only when no other speaker of the
    interview is linked to that person. A link is deleted by type, ends and anchors, not
    by speaker, so re-pointing one voice deleted another voice's link to the same person:
    on a test deployment the interviewer's voice, first named after the guest by the transcript, was
    re-pointed by a card, and three interviews lost their link to the guest.
    """
    hour_asset_id = str(state.get("hour_asset_id") or "")
    speakers = state.get("speakers") or {}

    def shared(linked: dict[str, Any], speaker: str, person: str) -> bool:
        return any(str(v or "") == person for k, v in linked.items() if k != speaker)

    out: list[tuple[str, dict[str, Any]]] = []
    for segment in segments:
        entity = segment.get("entity") or {}
        linked = entity.get("participants")
        mint = entity.get("mint_key")
        if not (entity.get("minted") and mint and isinstance(linked, dict)):
            continue
        seq = int(segment["seq"])
        for p in segment.get("participants") or []:
            if not isinstance(p, dict):
                continue
            speaker = str(p.get("speaker_id") or "")
            old = str(linked.get(speaker) or "")
            record = speakers.get(speaker) or {}
            # 1.6.0 (person-faces): a reviewer's decision outranks a late card. When
            # the hour's decision for the speaker is a human one naming someone other than
            # the linked person, the links are re-pointed to that person, and no card
            # re-points them elsewhere afterwards.
            decided = record.get("decided") if isinstance(record, dict) else None
            human = (
                str(decided.get("person_id") or "")
                if isinstance(decided, dict) and decided.get("row") == 1
                else ""
            )
            if human:
                if human != old:
                    # Re-point (or, for a speaker linked to nobody yet, link) to the
                    # reviewer's person; the hour's earlier mention links of that person
                    # go, as ordinary settlement retracts the mentions of people who speak.
                    if old and not shared(linked, speaker, old):
                        out.append(
                            (
                                "retract_mention",
                                {
                                    "seq": seq,
                                    "reason": "human_decision",
                                    "links": participant_links(state, segment, str(mint), p, old),
                                },
                            )
                        )
                    mentions = retract_links(state, {human})
                    if mentions:
                        out.append(
                            (
                                "retract_mention",
                                {"seq": seq, "reason": "human_decision", "links": mentions},
                            )
                        )
                    p.update({"name_source": "confirmed"})
                    out.append(
                        (
                            "set_participants",
                            {
                                "seq": seq,
                                "links": participant_links(state, segment, str(mint), p, human),
                            },
                        )
                    )
                    linked[speaker] = human
                    state["participant_entities"] = sorted(
                        set(state.get("participant_entities") or []) | {human}
                    )
                continue
            card = display_name(record.get("name")) or record.get("name")
            if not (old and card and record.get("name_source") in card_sources):
                continue
            if _fold(card) == _fold(p.get("name")):
                continue
            new = _resolved(state, "person", card) or str(record.get("entity_id") or "")
            spoken = p.get("name")
            if new == old:
                # Already the card's person (an earlier segment's rename this run).
                p.update({"name": card, "name_source": record.get("name_source")})
            elif new:
                if not shared(linked, speaker, old):
                    out.append(
                        (
                            "retract_mention",
                            {
                                "seq": seq,
                                "reason": "late_card",
                                "links": participant_links(state, segment, str(mint), p, old),
                            },
                        )
                    )
                p.update({"name": card, "name_source": record.get("name_source")})
                out.append(
                    (
                        "set_participants",
                        {
                            "seq": seq,
                            "links": participant_links(state, segment, str(mint), p, new),
                        },
                    )
                )
                linked[speaker] = new
                state["participant_entities"] = sorted(
                    set(state.get("participant_entities") or []) | {new}
                )
            elif old == hour_minted_person_id(tenant_id, hour_asset_id, spoken):
                out.append(
                    (
                        "rename_participant",
                        {
                            "seq": seq,
                            "entityRef": {"entityId": old},
                            "name": str(card),
                            "alias": str(spoken or ""),
                        },
                    )
                )
                p.update({"name": card, "name_source": record.get("name_source")})
                resolved = dict(state.get("resolved") or {})
                resolved[f"person:{_fold(card)}"] = old
                state["resolved"] = resolved
    return out


def card_renames(
    state: dict[str, Any], *, tenant_id: str, card_sources: Any
) -> list[tuple[str, dict[str, Any]]]:
    """1.8.1: rename a person this hour minted for a spoken name to the speaker's card name.

    A guest is often heard before their name card is read. The hour then mints a person
    for the spoken form (``person:{hourAssetId}:{normalized spoken name}``), and when the
    card arrives the speaker's decision names the card but the person keeps the spoken
    name. :func:`late_card_changes` renames only a participant whose interview links were
    written under the spoken name, so a card that came first left the person, and every
    title and summary that reads the person's name, wrong. On a test deployment the hour decided
    "Andrew Bialecki" and "Olivier Bron" from their cards while the persons stayed
    "Andrew Ballei" and "Olivier Abra".

    For each hour speaker whose name comes from a card (``card_sources``) and whose
    decided person is the one this hour minted for the person's current name, a
    ``rename_participant`` is emitted (the old name kept as an alias), unless the card
    name already resolves to someone else. ``hour.card_renamed`` remembers what was
    renamed, so a later run's lookup, which still reads the old name until the rename is
    applied, neither repeats the action nor puts the old name back.
    """
    hour_asset_id = str(state.get("hour_asset_id") or "")
    names = dict(state.get("resolved_names") or {})
    done = dict(state.get("card_renamed") or {})
    for person, card in done.items():
        names[str(person)] = str(card)
    out: list[tuple[str, dict[str, Any]]] = []
    for _speaker, record in sorted((state.get("speakers") or {}).items()):
        if not isinstance(record, dict) or record.get("name_source") not in card_sources:
            continue
        decided = record.get("decided") if isinstance(record.get("decided"), dict) else {}
        if decided.get("row") == 1:
            # A reviewer's decision: late_card_changes re-points the links; never rename.
            continue
        person = str(decided.get("person_id") or record.get("entity_id") or "")
        card = display_name(record.get("name"))
        current = str(names.get(person) or "")
        if not (person and card and current) or _fold(current) == _fold(card):
            continue
        if set(re.findall(r"\w+", _fold(current))) <= set(re.findall(r"\w+", _fold(card))):
            # The card only adds a title or a middle name ("Rep. Darrell Issa"): the
            # spoken form is the person's name already.
            continue
        if person != hour_minted_person_id(tenant_id, hour_asset_id, current):
            continue
        other = _resolved(state, "person", card)
        if other and other != person:
            continue
        out.append(
            (
                "rename_participant",
                {"entityRef": {"entityId": person}, "name": card, "alias": current},
            )
        )
        names[person] = card
        done[person] = card
        resolved = dict(state.get("resolved") or {})
        resolved[f"person:{_fold(card)}"] = person
        state["resolved"] = resolved
    if done:
        state["resolved_names"] = names
        state["card_renamed"] = done
    return out


# ---------------------------------------------------------------- lane


def lane_items(
    state: dict[str, Any],
    from_ms: int,
    to_ms: int,
    *,
    tenant_id: str,
    meets_minimum: Any,
) -> list[dict[str, Any]]:
    """Interview rows of ``[from_ms, to_ms)`` for a range write of the interview lane."""
    rows: list[dict[str, Any]] = []
    for segment in sorted(
        (s for s in state.get("segments") or [] if isinstance(s, dict)),
        key=lambda s: int(s["start_ms"]),
    ):
        kind = segment.get("kind")
        start = int(segment["start_ms"])
        end = int(segment.get("end_ms") or start)
        if end <= from_ms or start >= to_ms or end <= start:
            continue
        if kind == "ad_break":
            rows.append(_break_row(start, end, segment.get("status") == "open"))
            continue
        if kind != "interview":
            continue
        entity = segment.get("entity") or {}
        payload: dict[str, Any] = {
            "label": canonical_text(
                state, segment, segment.get("boundary_reason") or segment.get("subject")
            )
            or "Interview",
        }
        if segment.get("status") == "open":
            payload["status"] = "live"
        else:
            if not meets_minimum(segment):
                continue
            payload["status"] = "final"
        if entity.get("minted") and entity.get("mint_key"):
            payload["interviewEntityId"] = entity_id_for_mint_key(tenant_id, entity["mint_key"])
        # 1.7.4: the title the summary wrote from the whole interview wins over the
        # partition's subject, which saw only the part a run's tail showed.
        title = segment.get("title") or segment.get("subject")
        if title:
            payload["headline"] = canonical_text(state, segment, title)
        breaks = [b for b in segment.get("breaks") or [] if isinstance(b, dict)]
        if not breaks:
            rows.append({"timeRange": _range(start, end), **payload})
            continue
        # one row per part, the breaks cut out, each carrying all the parts
        # and its own index; the breaks are rows of their own kind.
        parts = [p for p in segment.get("parts") or [] if isinstance(p, dict)]
        listed = [
            {
                "start_time": round(int(p["start_ms"]) / 1000.0, 3),
                "end_time": round(int(p["end_ms"]) / 1000.0, 3),
            }
            for p in parts
        ]
        for number, p in enumerate(parts, start=1):
            rows.append(
                {
                    "timeRange": _range(int(p["start_ms"]), int(p["end_ms"])),
                    **payload,
                    "part": number,
                    "parts": listed,
                }
            )
        for b in breaks:
            rows.append(_break_row(int(b["start_ms"]), int(b["end_ms"]), False))
    rows.sort(key=lambda r: r["timeRange"]["start_time"]["value"])
    return rows


def _range(start: int, end: int) -> dict[str, Any]:
    return {
        "start_time": {"value": round(start / 1000.0, 3), "rate": 1},
        "duration": {"value": round((end - start) / 1000.0, 3), "rate": 1},
    }


def _break_row(start: int, end: int, open_: bool) -> dict[str, Any]:
    """An ad break's lane row: its own kind, ``live`` while it runs."""
    return {
        "timeRange": _range(start, end),
        "label": "Ad break",
        "kind": "ad_break",
        "status": "live" if open_ else "final",
    }


def tail_start_ms(hour: dict[str, Any]) -> int:
    """``live-hour-advance-prepare``'s tail rule: the oldest open segment, else the last
    settled one, else the hour's start. The lane range a run rewrites starts here, read on
    the hour *before* the run, so the rows of segments that settle in the run are rewritten.
    """
    segments = [s for s in hour.get("segments") or [] if isinstance(s, dict)]
    open_starts = [int(s["start_ms"]) for s in segments if s.get("status") == "open"]
    if open_starts:
        return min(open_starts)
    settled = [int(s["start_ms"]) for s in segments if s.get("status") == "settled"]
    return max(settled) if settled else 0
