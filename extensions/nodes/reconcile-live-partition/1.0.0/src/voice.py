"""Hour speakers, voice tags and stored voiceprints in the hour's state.

Pure: no I/O, no clock. ``reconcile.decide_run`` calls these in order:

1. :func:`accept_hint` (``model_hint`` mode) keeps the live prompt's ``speaker_map``
   entries that are one-to-one inside a window and name a known hour speaker.
2. :func:`apply_merges` folds hour speakers the speaker step merged.
3. :func:`record_locals` remembers which window-local ids each hour speaker carried.
4. :func:`bind_cards` records name evidence: a speaker named by its own lower third (or a
   human confirmation) whose person is known is tagged ``via: card``.
5. :func:`tag_voices` tags a speaker by voice only when every safeguard holds, and makes
   every other qualifying candidate a proposal.
6. At finalize only, :func:`unbind_unsafe_cards` drops card tags that went stale or
   name two voices, then :func:`select_store` picks the voiceprints to store for the
   card-bound speakers left, and the ``attach_voice_evidence`` action that binds them.

``acknowledge_voice`` is the ``ack`` half: an applied attach marks the speaker attached;
a dead-lettered one, and at finalize any stored speaker never attached, moves its keys to
``discard``, which the handler deletes from the index.
"""

from __future__ import annotations

import re
from typing import Any

#: Name sources that are name evidence (a voiceprint may be stored only behind them).
CARD_SOURCES = ("own_turn", "confirmed")
#: ``hour.voice.tags[H].via`` values written for name evidence.
TAG_CARD_VIAS = ("card", "confirmed")
DEFAULTS: dict[str, Any] = {
    # The proposal floor: voice-index-match's 0.8 and 2 votes.
    "min_score": 0.8,
    "min_votes": 2,
    # An unattended tag names someone without review, so it is stricter than a proposal.
    "tag_min_score": 0.85,
    # The best person must lead the runner-up by this much mean similarity.
    "lead": 0.05,
    "store_min_seconds": 2.0,
    "store_per_speaker": 3,
    "vector_index_id": "vidx-audio-speaker-segment",
}
#: Proposals kept on the hour (the newest win); more is a review backlog, not state.
MAX_PROPOSALS = 50
MODEL_ID = "wespeaker-voxceleb-resnet34-lm-onnx"
MODEL_VERSION = "1.0.0"

_WINDOW = re.compile(r"^(w\d+)_")


def _window(local: str) -> str:
    m = _WINDOW.match(local or "")
    return m.group(1) if m else (local or "")


def blank_voice() -> dict[str, Any]:
    return {
        "tags": {},
        "stored": {},
        "attached": {},
        "discard": [],
        "proposals": [],
        "conflicts": 0,
    }


def voice_of(state: dict[str, Any]) -> dict[str, Any]:
    voice = state.get("voice")
    if not isinstance(voice, dict):
        voice = {}
    for key, value in blank_voice().items():
        voice.setdefault(key, value)
    state["voice"] = voice
    return voice


def _fold(name: Any) -> str:
    return str(name or "").strip().casefold()


# ---------------------------------------------------------------- speaker ids


def accept_hint(
    entries: Any, hour_speakers: dict[str, Any]
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """The live prompt's ``speaker_map`` entries ``decide`` applies (``model_hint``).

    Kept: the hour speaker exists, the local id is not already an hour speaker, no other
    local of the same window maps to the same hour speaker (in this map or in its recorded
    locals). Everything else is refused with a reason, so the prompt cannot make two
    voices of one window one person.
    """
    accepted: dict[str, str] = {}
    refused: list[dict[str, Any]] = []
    rows = [e for e in entries or [] if isinstance(e, dict)]
    claims: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        local, target = str(row.get("speaker_id") or ""), str(row.get("hour_speaker") or "")
        if not local or not target or local == target:
            continue
        if target not in hour_speakers:
            refused.append({"speaker_id": local, "hour_speaker": target, "reason": "unknown"})
            continue
        if local in hour_speakers:
            refused.append({"speaker_id": local, "hour_speaker": target, "reason": "known"})
            continue
        claims.setdefault((_window(local), target), []).append(local)
    for (window, target), locals_ in sorted(claims.items()):
        recorded = {_window(x) for x in (hour_speakers.get(target) or {}).get("locals") or []}
        if len(set(locals_)) > 1 or window in recorded:
            refused.extend(
                {"speaker_id": loc, "hour_speaker": target, "reason": "not_one_to_one"}
                for loc in sorted(set(locals_))
            )
            continue
        accepted[locals_[0]] = target
    return accepted, refused


def rename_participants(fields: dict[str, Any], mapping: dict[str, str]) -> None:
    """Rename speaker ids inside one partition segment's fields, in place."""
    if not mapping:
        return
    for participant in fields.get("participants") or []:
        if isinstance(participant, dict) and participant.get("speaker_id") in mapping:
            participant["speaker_id"] = mapping[participant["speaker_id"]]
    screen = fields.get("on_screen_speakers")
    if isinstance(screen, list):
        renamed: list[Any] = []
        for entry in screen:
            if isinstance(entry, str):
                renamed.append(mapping.get(entry, entry))
            elif isinstance(entry, dict) and entry.get("speaker_id") in mapping:
                renamed.append({**entry, "speaker_id": mapping[entry["speaker_id"]]})
            else:
                renamed.append(entry)
        fields["on_screen_speakers"] = renamed


def _identity(state: dict[str, Any], speaker: str) -> dict[str, str]:
    """Who the hour says ``speaker`` is: card or confirmed name (folded), bound person."""
    record = (state.get("speakers") or {}).get(speaker)
    record = record if isinstance(record, dict) else {}
    tag = (voice_of(state)["tags"].get(speaker)) or {}
    known: dict[str, str] = {}
    if record.get("name_source") in CARD_SOURCES and _fold(record.get("name")):
        known["name"] = _fold(record.get("name"))
    entity_id = str(record.get("entity_id") or tag.get("entity_id") or "")
    if entity_id:
        known["entity_id"] = entity_id
    return known


def merge_conflict(state: dict[str, Any], a: str, b: str) -> str:
    """Why hour speakers ``a`` and ``b`` are known to be two people, or ``""``."""
    ia, ib = _identity(state, a), _identity(state, b)
    if ia.get("name") and ib.get("name") and ia["name"] != ib["name"]:
        return "names_differ"
    if ia.get("entity_id") and ib.get("entity_id") and ia["entity_id"] != ib["entity_id"]:
        return "people_differ"
    return ""


def apply_merges(
    state: dict[str, Any], merges: Any, refused: list[dict[str, Any]] | None = None
) -> dict[str, str]:
    """Fold merged hour speakers (``Hb`` into ``Ha``) everywhere in the hour.

    The surviving record keeps its name unless it had none, takes the earlier first and
    later last time, and both locals lists. Voice tags, stored keys and proposals move.

    A backstop to the speaker step's own rule: a merge of two speakers the hour knows to
    be two people (different card or confirmed names, or different bound persons) is
    dropped and appended to ``refused``, so voice never overrides name evidence here.
    """
    mapping: dict[str, str] = {}
    for m in merges or []:
        if not (isinstance(m, dict) and m.get("from") and m.get("into")):
            continue
        gone, keep = str(m["from"]), str(m["into"])
        reason = merge_conflict(state, gone, keep)
        if reason:
            if refused is not None:
                refused.append({"from": gone, "into": keep, "reason": reason})
            continue
        mapping[gone] = keep
    if not mapping:
        return {}
    speakers = dict(state.get("speakers") or {})
    for gone, keep in mapping.items():
        lost = speakers.pop(gone, None)
        if not isinstance(lost, dict):
            continue
        kept = dict(speakers.get(keep) or {})
        for key, value in lost.items():
            if key == "locals":
                kept["locals"] = sorted(set(kept.get("locals") or []) | set(value or []))
            elif key == "first_ms":
                kept["first_ms"] = min(int(kept.get("first_ms", value)), int(value))
            elif key == "last_ms":
                kept["last_ms"] = max(int(kept.get("last_ms", value)), int(value))
            else:
                kept.setdefault(key, value)
        speakers[keep] = kept
    state["speakers"] = speakers
    for segment in state.get("segments") or []:
        if isinstance(segment, dict):
            rename_participants(segment, mapping)
    voice = voice_of(state)
    for section in ("tags", "attached"):
        for gone, keep in mapping.items():
            if gone in voice[section]:
                voice[section].setdefault(keep, voice[section].pop(gone))
    for gone, keep in mapping.items():
        if gone in voice["stored"]:
            voice["stored"][keep] = list(voice["stored"].get(keep) or []) + list(
                voice["stored"].pop(gone)
            )
    for proposal in voice["proposals"]:
        proposal["speaker"] = mapping.get(proposal.get("speaker"), proposal.get("speaker"))
    return mapping


def record_locals(state: dict[str, Any], speaker_map: dict[str, str]) -> None:
    """Remember the window-local ids each hour speaker carried (``hour.speakers[H].locals``)."""
    if not speaker_map:
        return
    speakers = dict(state.get("speakers") or {})
    for local, target in speaker_map.items():
        if not local or not target or local == target:
            continue
        record = dict(speakers.get(target) or {})
        record["locals"] = sorted(set(record.get("locals") or []) | {local})
        speakers[target] = record
    state["speakers"] = speakers


# ---------------------------------------------------------------- tags


def _person(people: dict[str, Any], name: Any) -> str:
    record = (people or {}).get(_fold(name))
    return str(record.get("entity_id") or "") if isinstance(record, dict) else ""


def _propose(voice: dict[str, Any], speaker: str, cand: dict[str, Any], reason: str) -> dict:
    proposal = {
        "speaker": speaker,
        "entity_id": cand.get("entity_id"),
        "name": cand.get("name"),
        "score": cand.get("mean_score"),
        "votes": cand.get("votes"),
        "reason": reason,
    }
    rest = [
        p
        for p in voice["proposals"]
        if (p.get("speaker"), p.get("entity_id")) != (speaker, cand.get("entity_id"))
    ]
    voice["proposals"] = (rest + [proposal])[-MAX_PROPOSALS:]
    return proposal


def bind_cards(state: dict[str, Any], people: dict[str, Any]) -> dict[str, Any]:
    """Tag card-named speakers ``via: card`` once their person is known.

    The hour's own name evidence wins over a voice tag for this hour: a speaker tagged by
    voice whom a card now names as someone else is re-tagged by the card, and the voice
    result becomes a conflict proposal. A card binding person P also revokes the voice tag
    of any *other* speaker of the hour tagged as P (one person, one speaker: safeguards 4
    and 5): that speaker's record loses P's name and its tag becomes a conflict proposal.
    Each counts a conflict on ``hour.voice.conflicts``. Returns ``{bound, unresolved,
    conflicts, revoked}``.
    """
    voice = voice_of(state)
    bound: list[str] = []
    unresolved: list[dict[str, Any]] = []
    revoked: list[str] = []
    conflicts = 0
    for speaker, record in sorted((state.get("speakers") or {}).items()):
        if not isinstance(record, dict) or record.get("name_source") not in CARD_SOURCES:
            continue
        name = record.get("name")
        if not name:
            continue
        tag = voice["tags"].get(speaker) or {}
        if tag.get("via") in TAG_CARD_VIAS and _fold(tag.get("name")) == _fold(name):
            continue
        entity_id = _person(people, name)
        if not entity_id:
            unresolved.append({"speaker_id": speaker, "name": name})
            continue
        if tag.get("via") == "voice_match" and tag.get("entity_id") != entity_id:
            conflicts += 1
            _propose(voice, speaker, {**tag, "mean_score": tag.get("score")}, "card_conflict")
        via = "confirmed" if record.get("name_source") == "confirmed" else "card"
        voice["tags"][speaker] = {"entity_id": entity_id, "name": name, "via": via}
        record["entity_id"] = entity_id
        bound.append(speaker)
        for other, other_tag in sorted(voice["tags"].items()):
            if other == speaker or not isinstance(other_tag, dict):
                continue
            if other_tag.get("via") != "voice_match" or other_tag.get("entity_id") != entity_id:
                continue
            _revoke_voice_tag(state, other, other_tag)
            _propose(voice, other, {**other_tag, "mean_score": other_tag.get("score")},
                     "card_conflict")  # fmt: skip
            revoked.append(other)
            conflicts += 1
    voice["conflicts"] = int(voice.get("conflicts") or 0) + conflicts
    return {"bound": bound, "unresolved": unresolved, "conflicts": conflicts, "revoked": revoked}


def _revoke_voice_tag(state: dict[str, Any], speaker: str, tag: dict[str, Any]) -> None:
    """Drop ``speaker``'s voice tag and give its record back what it was before the tag."""
    voice = voice_of(state)
    voice["tags"].pop(speaker, None)
    speakers = state.setdefault("speakers", {})
    record = dict(speakers.get(speaker) or {})
    if record.get("name_source") == "voice_match":
        for key in ("name", "name_source", "entity_id"):
            record.pop(key, None)
        record.update({k: v for k, v in (tag.get("prior") or {}).items() if v})
    elif record.get("entity_id") == tag.get("entity_id"):
        record.pop("entity_id", None)
    speakers[speaker] = record


def tag_voices(
    state: dict[str, Any], matches: Any, people: dict[str, Any], cfg: dict[str, Any]
) -> dict[str, Any]:
    """Tag speakers by voice under every safeguard of; propose the rest.

    A candidate below the proposal floor (``min_votes``, ``min_score``) is ignored. One
    above it is a tag only when (1) its mean is at least ``tag_min_score``, (2) it leads
    the runner-up by ``lead``, (3) holds by construction (only voiceprints bound by name
    evidence are stored, so only they vote), (4) no other speaker of the hour passes for
    the same person, and (5) the hour's own card does not name the speaker as someone
    else. Otherwise it is a proposal with the reason. Returns ``{tagged, proposed,
    conflicts}``.
    """
    voice = voice_of(state)
    speakers = state.get("speakers") or {}
    tentative: dict[str, dict[str, Any]] = {}
    proposed: list[dict[str, Any]] = []
    conflicts = 0
    held_people = {
        str(t.get("entity_id"))
        for t in voice["tags"].values()
        if isinstance(t, dict) and t.get("entity_id")
    }
    for match in matches or []:
        if not isinstance(match, dict):
            continue
        speaker = str(match.get("speaker_id") or "")
        if not speaker or speaker in voice["tags"]:
            continue
        cands = [c for c in match.get("candidates") or [] if isinstance(c, dict)]
        cands.sort(key=lambda c: (-int(c.get("votes") or 0), -float(c.get("mean_score") or 0.0)))
        if not cands:
            continue
        best = cands[0]
        votes, score = int(best.get("votes") or 0), float(best.get("mean_score") or 0.0)
        if votes < int(cfg["min_votes"]) or score < float(cfg["min_score"]):
            continue
        reasons: list[str] = []
        if score < float(cfg["tag_min_score"]):
            reasons.append("below_tag_score")
        if len(cands) > 1 and score - float(cands[1].get("mean_score") or 0.0) < float(cfg["lead"]):
            reasons.append("runner_up_close")
        record = speakers.get(speaker) or {}
        if record.get("name_source") in CARD_SOURCES and record.get("name"):
            card_id = _person(people, record.get("name"))
            same = (
                card_id == best.get("entity_id")
                if card_id
                else _fold(record.get("name")) == _fold(best.get("name"))
            )
            if same:
                continue  # the card already names this person; bind_cards binds it
            reasons.append("card_conflict")
            conflicts += 1
        if str(best.get("entity_id")) in held_people:
            reasons.append("person_already_in_hour")
        if reasons:
            proposed.append(_propose(voice, speaker, best, ",".join(reasons)))
        else:
            tentative[speaker] = best
    by_person: dict[str, list[str]] = {}
    for speaker, cand in tentative.items():
        by_person.setdefault(str(cand.get("entity_id")), []).append(speaker)
    tagged: list[str] = []
    for person, group in sorted(by_person.items()):
        if len(group) > 1:
            for speaker in group:
                proposed.append(_propose(voice, speaker, tentative[speaker], "not_one_to_one"))
            continue
        speaker = group[0]
        cand = tentative[speaker]
        voice["tags"][speaker] = {
            "entity_id": person,
            "name": cand.get("name"),
            "via": "voice_match",
            "score": cand.get("mean_score"),
            "votes": cand.get("votes"),
        }
        record = dict(speakers.get(speaker) or {})
        if record.get("name_source") not in CARD_SOURCES:
            # What the record said before, restored if a card later revokes this tag.
            voice["tags"][speaker]["prior"] = {
                k: record.get(k) for k in ("name", "name_source", "entity_id") if record.get(k)
            }
            record.update(
                {"name": cand.get("name"), "name_source": "voice_match", "entity_id": person}
            )
            state.setdefault("speakers", {})[speaker] = record
        tagged.append(speaker)
    voice["conflicts"] = int(voice.get("conflicts") or 0) + conflicts
    return {"tagged": tagged, "proposed": proposed, "conflicts": conflicts}


# ---------------------------------------------------------------- store


def unbind_unsafe_cards(state: dict[str, Any]) -> dict[str, Any]:
    """Drop the card tags that cannot stand behind a stored voiceprint, before storing.

    Two cases, both found on tams1, where one programme listing (a "Later Today" panel
    naming a guest of another show) was read as a name card during the turns of several
    speakers:

    - **stale**: the speaker's record no longer carries the tagged name as card evidence
      (a later run named the speaker otherwise);
    - **not one to one**: two speakers of the hour are card-bound to one person. One
      person speaks with one voice in an hour, so a card that names two voices names
      neither; both tags become ``card_not_one_to_one`` proposals and count conflicts.

    A human confirmation (``via: confirmed``) is kept in both cases. Returns ``{unbound,
    conflicts}``.
    """
    voice = voice_of(state)
    speakers = state.get("speakers") or {}
    unbound: list[dict[str, Any]] = []
    for speaker, tag in sorted(voice["tags"].items()):
        if not isinstance(tag, dict) or tag.get("via") != "card":
            continue
        record = speakers.get(speaker) or {}
        if record.get("name_source") not in CARD_SOURCES or _fold(record.get("name")) != _fold(
            tag.get("name")
        ):
            voice["tags"].pop(speaker)
            unbound.append({"speaker": speaker, "entity_id": tag.get("entity_id"),
                            "reason": "stale"})  # fmt: skip
    by_person: dict[str, list[str]] = {}
    for speaker, tag in sorted(voice["tags"].items()):
        if isinstance(tag, dict) and tag.get("via") == "card" and tag.get("entity_id"):
            by_person.setdefault(str(tag["entity_id"]), []).append(speaker)
    conflicts = 0
    for person, group in sorted(by_person.items()):
        if len(group) < 2:
            continue
        for speaker in group:
            tag = voice["tags"].pop(speaker)
            _propose(voice, speaker, {**tag, "mean_score": None}, "card_not_one_to_one")
            unbound.append({"speaker": speaker, "entity_id": person,
                            "reason": "card_not_one_to_one"})  # fmt: skip
            conflicts += 1
    voice["conflicts"] = int(voice.get("conflicts") or 0) + conflicts
    return {"unbound": unbound, "conflicts": conflicts}


def select_store(
    state: dict[str, Any],
    candidates: Any,
    cfg: dict[str, Any],
    *,
    tenant_id: str,
    skip: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The voiceprints to store and the attach bodies that bind them.

    1.6.0: a speaker in ``skip`` (a reviewer's decision names someone other than the
    speaker's voice tag) stores nothing, so a voiceprint is never attached to a person a
    reviewer said the speaker is not.

    Only a speaker bound to a person by name evidence (``via`` card or confirmed) whose
    voiceprints are not stored yet, up to ``store_per_speaker`` voiceprints of at least
    ``store_min_seconds`` clean audio each, longest first. Each vector is in the shape
    ``store-embeddings`` keys itself (``{hour}#seg:{start}-{end}#opt:speaker``), and the
    key is recorded in ``hour.voice.stored`` before the vector is written.
    """
    voice = voice_of(state)
    hour = str(state.get("hour_asset_id") or "")
    vectors: list[dict[str, Any]] = []
    attaches: list[dict[str, Any]] = []
    for speaker, tag in sorted(voice["tags"].items()):
        if not isinstance(tag, dict) or tag.get("via") not in ("card", "confirmed"):
            continue
        if speaker in voice["stored"] or not tag.get("entity_id") or speaker in skip:
            continue
        rows = [
            r
            for r in (candidates or {}).get(speaker) or []
            if isinstance(r, dict)
            and float(r.get("retained_sec") or 0.0) >= float(cfg["store_min_seconds"])
            and isinstance(r.get("vector"), list)
        ]
        rows.sort(key=lambda r: (-float(r.get("retained_sec") or 0.0), str(r.get("key"))))
        rows = rows[: int(cfg["store_per_speaker"])]
        if not rows:
            continue
        keys = []
        for row in rows:
            key = f"{hour}#seg:{int(row['start_ms'])}-{int(row['end_ms'])}#opt:speaker"
            keys.append(key)
            vectors.append(
                {
                    "vector": row["vector"],
                    "metadata": {
                        "startMs": int(row["start_ms"]),
                        "endMs": int(row["end_ms"]),
                        "embeddingOption": "speaker",
                        "scope": "clip",
                        "tenant_id": tenant_id,
                        "asset_id": hour,
                        "speaker_id": speaker,
                        "sentence_id": row.get("sentence_id"),
                        "retained_sec": row.get("retained_sec"),
                    },
                }
            )
        voice["stored"][speaker] = keys
        attaches.append(
            {
                "speaker": speaker,
                "entity_id": tag["entity_id"],
                "keys": keys,
                "evidence": [
                    {
                        "entityRef": {"entityId": tag["entity_id"]},
                        "vectorIndexId": cfg["vector_index_id"],
                        "vectorKey": key,
                        "sourceAssetId": hour,
                    }
                    for key in keys
                ],
            }
        )
    return vectors, attaches


# ---------------------------------------------------------------- acknowledge


def acknowledge_voice(
    state: dict[str, Any],
    applied: list[dict[str, Any]],
    dead: list[dict[str, Any]],
    *,
    finalized: bool,
) -> list[str]:
    """Record attaches; queue for deletion every stored key that will never be bound.

    ``applied`` / ``dead``: the attach actions applied this run and the ones that left
    the outbox unapplied (dead-lettered, or pending when the hour went final). A dead
    attach that failed with a 409 (the voiceprint is already held by another person) also raises a ``pointer_held`` proposal for the speaker and person and
    counts a conflict on ``hour.voice.conflicts``. Returns the keys newly added to
    ``hour.voice.discard``.
    """
    voice = voice_of(state)
    for action in applied:
        if action.get("kind") == "attach_voice_evidence" and action.get("speaker"):
            voice["attached"][str(action["speaker"])] = action.get("entity_id")
    queued: list[str] = []
    for action in dead:
        if action.get("kind") != "attach_voice_evidence":
            continue
        speaker = str(action.get("speaker") or "")
        if speaker in voice["attached"]:
            continue
        if str(action.get("last_error") or "").startswith("409"):
            tag = voice["tags"].get(speaker) or {}
            _propose(
                voice,
                speaker,
                {"entity_id": action.get("entity_id"), "name": tag.get("name")},
                "pointer_held",
            )
            voice["conflicts"] = int(voice.get("conflicts") or 0) + 1
        queued.extend(str(k) for k in action.get("keys") or [])
        voice["stored"].pop(speaker, None)
    if finalized:
        for speaker in sorted(voice["stored"]):
            if speaker not in voice["attached"]:
                queued.extend(str(k) for k in voice["stored"].pop(speaker) or [])
    discard = list(voice.get("discard") or [])
    for key in queued:
        if key not in discard:
            discard.append(key)
    voice["discard"] = discard
    return queued


# ---------------------------------------------------------------- both stores (1.6.0)


def stores(state: dict[str, Any], speaker: str, label: Any) -> dict[str, str]:
    """What the two voice stores say about one hour speaker (person-faces).

    The sentence tag (``hour.voice.tags[H]``, written by:func:`tag_voices`) and the voice cluster (the labels read's entry for the speaker under the current speaker
    assignment) both enter the one person evidence record the decision point reads, so
    they are weighed by one rule (``precedence.decide_person``: the cluster is row 4, the
    tag row 6, and two that disagree are evidence for neither). Only a tag made by voice
    counts as the tag store: a card or confirmed tag is the hour's own name evidence,
    already on the speaker's record. Their disagreement also stays a
    ``voice.voice_tag_conflict`` proposal, raised by ``assign-hour-speakers``' bind call.
    """
    tag = (((state.get("voice") or {}).get("tags") or {}).get(speaker)) or {}
    tag = tag if isinstance(tag, dict) else {}
    label = label if isinstance(label, dict) else {}
    by_voice = tag.get("via") == "voice_match"
    return {
        "tag_person": str(tag.get("entity_id") or "") if by_voice else "",
        "tag_name": str(tag.get("name") or "") if by_voice else "",
        "cluster_person": str(label.get("personId") or ""),
        "cluster_name": str(label.get("personName") or ""),
        "cluster_via": str(label.get("boundVia") or ""),
    }
