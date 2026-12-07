"""Reconcile one tail partition with a live hour's state.

Pure: no I/O, no clock. ``decide_run`` takes the ``hour`` document and this run's
partition of the hour's tail and returns the next ``hour`` document and the entity
actions it decided. ``acknowledge`` applies the apply steps' report to the outbox.

1.5.0: each interview records ``guest_start_ms``, the guest's
first turn, from the transcript the prompt saw (``guestStartTime`` on the final interview
and its ``contains-interview`` link), and in ``decide`` mode with ``live_stories`` the
segments a run settles are assigned to the source's stories (:mod:`stories`), whose
document and outbox the handler commits before the hour.

The rules, in order:

1. **Clip.** Partition segments ending at or before ``settled_until_ms`` are dropped; one
   starting before it is clipped to it. Settled segments are fixed. A clipped remnant
   shorter than :data:`SLIVER_MS` is folded into the next segment, because a remnant
   that short is the model drawing the settled boundary a cue later, not a subject.
2. **Match.** Each partition segment is matched to the open segment of the state it
   overlaps most (ties: the lower ``seq``). A matched segment keeps its ``seq``; an
   unmatched one takes ``next_seq``.
3. **Split and merge.** One open segment matched by two partition segments: the earlier
   keeps the ``seq``, the later gets a new one. An open segment matched by nothing is
   merged into the segment that took its time (``merge_interview`` when it was minted),
   or retracted when no segment overlaps it (``archive_interview`` when minted).
4. **Settle.** An open segment settles when the segment after it has held
   (same ``seq``, start within :data:`HOLD_TOLERANCE_MS`) for ``settle_k`` consecutive
   runs, or when the model marked it ended and the next segment has held for
   ``settle_k − 1``. Only a prefix of the open segments can settle, so the settled part
   of the hour stays contiguous. A finalize run settles every open segment, the last one
   ending at the hour's end (interviews do not cross hours).
5. **Speakers.** The speaker ids are hour speakers (``assign-hour-speakers``): voiceprint
   ids, or in ``model_hint`` mode window labels joined by the prompt's ``speaker_map``
   when it is one-to-one in a window, or window labels. Merged hour speakers are folded,
   each speaker's window-local ids are recorded, and the newest name found for it is
   remembered so the next run's prompt names it. With the tenant's switch
   ``persistent``, card-named speakers are bound to their person, voice tags are decided
   under the safeguards of (the rest become proposals), and the voiceprints to
   store are selected (:mod:`voice`).
6. **Actions.** Both modes emit ``attach_voice_evidence`` for the voiceprints selected
   for storage (so rollout phase 2 builds cross-hour voiceprints in shadow).
   ``mode: decide`` also emits, with deterministic ids ``a{outbox.seq}``,
   ``upsert_interview`` for an interview that settles (``on_close``) or opens
   (``on_open``, status ``live``), ``close_interview`` for a minted ``live`` one that
   settles, and ``merge_interview`` / ``archive_interview`` for a minted one that merges
   or is retracted. A card that names a speaker of an interview whose links are written
   re-points them or emits ``rename_participant`` (``live.late_card_changes``).
   ``mode: shadow`` emits none.
7. **Fusion (1.6.0, person-faces).** Every hour speaker is decided by one rule
   (:func:`apply_fusion`, :mod:`precedence`) from the hour's own evidence (a confirmation,
   the speaker's own card, a spoken name, the voice tag), the voice registry's labels
   read (the speaker's cluster person), the faces branch (the face the co-occurrence
   rule names for the speaker, and who that face is on screen) and the reviewers'
   ``HUMANDECISION#`` rows. The decision is stored on ``hour.speakers[H].decided`` and is
   what the participants, the turn rows and the appearance rows read. It runs once, after
   the voice tags and before the actions, so the links name the decided person.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

import live as lv
import precedence as pr
import stories as st
import voice as v

#: A start that moved by at most this much still "held" (step 4).
HOLD_TOLERANCE_MS = 5000
#: A clipped remnant shorter than this is folded into the next segment (step 1).
SLIVER_MS = 5000
#: Kinds whose segments are interviews: the only kind that becomes an entity.
INTERVIEW = "interview"
#: An advertisement break or promo block (live prompt 1.1.0). Inside an
#: interview it does not end it: :func:`join_across_breaks` joins the parts.
AD_BREAK = "ad_break"
#: A break longer than this never joins two interview parts: it is a programme change.
MAX_JOIN_BREAK_MS = 600_000
#: 1.7.4: a monologue segment (the presenter alone).
MONOLOGUE = "monologue"
#: 1.7.4: a monologue at most this long between two parts of one interview, spoken by the
#: interview's own people or about its guest, is part of the interview.
MAX_BRIDGE_MONOLOGUE_MS = 180_000
#: 1.7.4: a bridged monologue that starts at most this long after the part before it is
#: drawn in that part; a later one is a part of its own.
BRIDGE_CONTIGUOUS_MS = 5_000
#: 1.8.3: a host voice that has hosted this many earlier interviews of the hour takes a
#: name from a card read on its own turn only when it is also heard saying the name.
HOST_CARD_AFTER_INTERVIEWS = 2
#: The fields a refused host card wrote onto a participant (merge-onscreen-names).
_CARD_FIELDS = (
    "name_on_screen",
    "name_on_screen_origin",
    "name_on_screen_verified",
    "name_source",
    "name_spelling_corrected",
    "on_screen_role",
    "on_screen_organization",
)
#: Fields of a partition segment the state keeps. 1.5.0: ``story`` (the prompt's story
#: claim) and ``guest_start_ms`` (the guest's first turn), so a later run without new cues,
#: and the model-free close, still have them.
KEPT_FIELDS = (
    "kind",
    "subject",
    "boundary_reason",
    "participants",
    "mentioned_people",
    "topics",
    "locations",
    "on_screen_speakers",
    "resumes_interview",
    "story",
    "guest_start_ms",
)
DEFAULT_POLICY: dict[str, Any] = {
    "settle_k": 2,
    "provisional": "on_close",
    "speakers": "window",
    "voice_persistence": "off",
    "min_interview_speakers": 2,
    "min_interview_ms": 60_000,
}

_HMS = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")


def parse_ms(value: Any) -> int | None:
    """``hh:mm:ss(.sss)`` or a number of seconds as ms; ``None`` when it does not parse."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    m = _HMS.match(text)
    if m:
        seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        return round(seconds * 1000) if math.isfinite(seconds) else None
    try:
        number = float(text)
    except ValueError:
        return None
    # NaN and infinity ("1e309") do not parse: round() would raise on infinity.
    return round(number * 1000) if math.isfinite(number) else None


def fmt_hms(ms: int | None) -> str | None:
    if ms is None:
        return None
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


@dataclass
class Part:
    """One segment of this run's partition, in ms on the hour's timeline."""

    start_ms: int
    end_ms: int
    fields: dict[str, Any]
    open: bool = False
    seq: int = 0


@dataclass
class RunResult:
    """What one ``decide_run`` decided."""

    hour: dict[str, Any]
    actions: list[dict[str, Any]] = field(default_factory=list)
    settled_now: list[int] = field(default_factory=list)
    merged: list[dict[str, int]] = field(default_factory=list)
    retracted: list[int] = field(default_factory=list)
    split: list[int] = field(default_factory=list)
    #: Voiceprints to store this run, in the shape ``store-embeddings`` keys itself.
    vectors: list[dict[str, Any]] = field(default_factory=list)
    #: ``{speaker_merges, merges_refused, hint_accepted, hint_refused, bound, unresolved,
    #: revoked, tagged, proposed, conflicts, stored}`` for the run's output and metrics.
    voice: dict[str, Any] = field(default_factory=dict)
    #: 1.2.0: the interview lane's range ``[lane_from_ms, lane_to_ms)`` and its rows; the
    #: bounds are ``None`` when the run writes no lane (shadow).
    lane_from_ms: int | None = None
    lane_to_ms: int | None = None
    lane_items: list[dict[str, Any]] = field(default_factory=list)
    #: 1.5.0: the run's story assignment (``stories.StoryRun``), ``None`` when the run
    #: assigns no story (shadow, ``liveStories`` off, no stories document wired).
    stories: Any = None
    fusion: dict[str, Any] = field(default_factory=dict)


def _voice_before(
    state: dict[str, Any], parts: list[Part], policy: dict[str, Any], voice_input: dict[str, Any]
) -> dict[str, Any]:
    """Speaker ids before the segments are built: merges, and the prompt's hint map."""
    summary: dict[str, Any] = {"speaker_merges": [], "merges_refused": [], "hint_accepted": {},
                               "hint_refused": []}  # fmt: skip
    merges = v.apply_merges(state, voice_input.get("merges"), summary["merges_refused"])
    summary["speaker_merges"] = [{"from": a, "into": b} for a, b in sorted(merges.items())]
    for part in parts:
        v.rename_participants(part.fields, merges)
    if policy["speakers"] == "model_hint":
        accepted, refused = v.accept_hint(
            voice_input.get("partition_speaker_map"), state.get("speakers") or {}
        )
        for part in parts:
            v.rename_participants(part.fields, accepted)
        summary["hint_accepted"], summary["hint_refused"] = accepted, refused
    return summary


def _voice_after(
    state: dict[str, Any],
    outbox: _Outbox,  # noqa: ARG001 - unused since 1.6.0; callers still pass it
    policy: dict[str, Any],
    voice_input: dict[str, Any],
    summary: dict[str, Any],
    finalize: bool,
) -> list[dict[str, Any]]:
    """Locals, card bindings, tags and proposals; at finalize, the unsafe card unbinds.

    1.6.0: the voiceprints to store are picked by :func:`_voice_store`, after fusion has
    decided the speakers, so a reviewer's decision is honoured before anything is attached.

    Voiceprints are stored only when the hour finalizes, once every card of the hour has
    been read: a card binding made mid-hour can still turn out to be someone else's (a
    programme listing read as a name card names every speaker it is on screen for), and a
    stored, attached voiceprint has no path back. Within the hour, matching runs on the
    step state's centroids; the next hour matches against what this one stored.
    """
    if policy["speakers"] == "voiceprint":
        v.record_locals(state, dict(voice_input.get("speaker_map") or {}))
    elif policy["speakers"] == "model_hint":
        v.record_locals(state, summary.get("hint_accepted") or {})
    summary.update({"bound": [], "unresolved": [], "revoked": [], "tagged": [], "proposed": [],
                    "conflicts": 0, "stored": [], "unbound": []})  # fmt: skip
    if policy["voice_persistence"] != "persistent" or policy["speakers"] != "voiceprint":
        return []
    cfg = {**v.DEFAULTS, **(voice_input.get("config") or {})}
    people = voice_input.get("people") or {}
    cards = v.bind_cards(state, people)
    tags = v.tag_voices(state, voice_input.get("matches"), people, cfg)
    unbound: dict[str, Any] = {"unbound": [], "conflicts": 0}
    if finalize:
        unbound = v.unbind_unsafe_cards(state)
    summary.update(
        {
            "bound": cards["bound"],
            "unresolved": cards["unresolved"],
            "revoked": cards["revoked"],
            "tagged": tags["tagged"],
            "proposed": tags["proposed"],
            "conflicts": cards["conflicts"] + tags["conflicts"] + unbound["conflicts"],
            "unbound": unbound["unbound"],
        }
    )
    return []


def _human_overrides(state: dict[str, Any]) -> set[str]:
    """Speakers whose stored decision is a reviewer's (row 1) naming someone other than
    their voice tag: no voiceprint of theirs may be attached to the tag's person."""
    tags = v.voice_of(state)["tags"]
    out: set[str] = set()
    for speaker, record in (state.get("speakers") or {}).items():
        decided = record.get("decided") if isinstance(record, dict) else None
        if not (isinstance(decided, dict) and decided.get("row") == 1):
            continue
        tag = tags.get(speaker) if isinstance(tags.get(speaker), dict) else {}
        if tag.get("entity_id") and str(decided.get("person_id") or "") != str(tag["entity_id"]):
            out.add(str(speaker))
    return out


def _voice_store(
    state: dict[str, Any],
    outbox: _Outbox,
    policy: dict[str, Any],
    voice_input: dict[str, Any],
    summary: dict[str, Any],
    finalize: bool,
) -> list[dict[str, Any]]:
    """At finalize, the voiceprints to store and their attaches, after fusion (1.6.0).

    A speaker a reviewer named as someone other than its voice tag stores nothing
    (:func:`_human_overrides`); the name-evidence requirement of
    :func:`voice.select_store` is unchanged.
    """
    summary.setdefault("stored", [])
    if not finalize:
        return []
    if policy["voice_persistence"] != "persistent" or policy["speakers"] != "voiceprint":
        return []
    cfg = {**v.DEFAULTS, **(voice_input.get("config") or {})}
    vectors, attaches = v.select_store(
        state,
        voice_input.get("candidates"),
        cfg,
        tenant_id=str(voice_input.get("tenant_id") or ""),
        skip=_human_overrides(state),
    )
    for attach in attaches:
        outbox.add("attach_voice_evidence", **attach)
    summary["stored"] = [a["speaker"] for a in attaches]
    return vectors


# ---------------------------------------------------------------- fusion (1.6.0)

#: Most raised conflict and agreement keys the hour remembers (the newest win); the
#: entities side is idempotent on each, so a forgotten key only costs a repeated call.
MAX_RAISED_KEYS = 400
#: ``assign-hour-faces``' face basis, also accepting its nameSource words.
_FACE_BASES = {
    "human": "human",
    "card_pair": "card_pair",
    "name_card": "card_pair",
    "identify": "identify",
    "cluster_card": "cluster_card",
    "cluster_confirmed": "cluster_confirmed",
    "collection_match": "cluster_card",
    "cluster_voice": "cluster_voice",
    "voice_face_match": "cluster_voice",
}


def _alive(person: Any, persons: dict[str, Any]) -> str:
    """The person to use, merges followed; ``""`` when deleted, erased or unknown."""
    person = str(person or "")
    if not person:
        return ""
    info = persons.get(person)
    if not isinstance(info, dict):
        return person
    if str(info.get("status") or "active") != "active":
        return ""
    return str(info.get("resolvedId") or person)


def _card_person(state: dict[str, Any], speaker: str, record: dict[str, Any], name: str) -> str:
    """The person the speaker's current name resolves to.

    The hour's resolved names first; otherwise the speaker's cached ``entity_id`` only
    while it belongs to the same name (the voice tag that set it carries that name), so a
    new card never inherits the person of the speaker's previous name.
    """
    resolved = lv.resolved_id(state, "person", name)
    if resolved:
        return resolved
    cached = str(record.get("entity_id") or "")
    tag = v.voice_of(state)["tags"].get(speaker)
    if (
        cached
        and name
        and isinstance(tag, dict)
        and str(tag.get("entity_id") or "") == cached
        and str(tag.get("name") or "").casefold() == name.casefold()
    ):
        return cached
    return ""


def _speaker_subject(speaker: str) -> str:
    """Hour speaker ``H3`` as the review subject ``S3`` (the voice registry's numbering)."""
    return f"S{speaker[1:]}" if speaker.startswith("H") and speaker[1:].isdigit() else speaker


def _person_name(person: str, persons: dict[str, Any]) -> str:
    info = persons.get(person) if person else None
    return str(info.get("name") or "") if isinstance(info, dict) else ""


def apply_fusion(
    state: dict[str, Any], fusion: dict[str, Any] | None, *, queue: bool = False
) -> dict[str, Any]:
    """Decide every hour speaker and every on-screen face; store the decisions on the hour.

    ``fusion`` is what the handler read: ``voice_assignment_id``, ``face_assignment_id``,
    ``voice_labels`` (``{H: {personId, personName, boundVia}}``, the labels read),
    ``persons`` (``{id: {status, resolvedId, name}}``), ``humans`` (``{subject: personId}``
    under the current assignment ids), and the faces branch's ``speaker_faces``,
    ``face_people`` and ``card_pairs``. ``None`` (nothing was wired) leaves the hour as
    1.5.0 would; ``degraded`` (a read failed) keeps the decisions the hour already holds.

    Returns ``{status, decided, conflicts, agreements, carded}``: the evidence.conflict
    pairs and the agreements not raised before (the hour's ``fusion.raised`` and
    ``fusion.agreed``). With ``queue`` (``decide`` mode) they are also added to
    ``hour.fusion.pending``, committed with the decision that found them; the handler sends
    the pending writes only from a committed hour (:func:`pending_writes`), so a run that
    loses its revision check never sends evidence the hour did not keep.
    """
    out: dict[str, Any] = {"status": "skipped", "decided": {}, "conflicts": [], "agreements": [],
                           "carded": []}  # fmt: skip
    if not isinstance(fusion, dict):
        return out
    if fusion.get("degraded"):
        out["status"] = "degraded"
        out["reason"] = str(fusion.get("degraded"))
        return out
    persons = fusion.get("persons") or {}
    humans = fusion.get("humans") or {}
    labels = fusion.get("voice_labels") or {}
    face_people = fusion.get("face_people") or {}
    speaker_faces = fusion.get("speaker_faces") or {}
    voice_aid = str(fusion.get("voice_assignment_id") or "")
    face_aid = str(fusion.get("face_assignment_id") or "")

    # On screen first: a speaker's face evidence is the face's decided person.
    card_face: dict[str, str] = {}
    for pair in fusion.get("card_pairs") or []:
        if isinstance(pair, dict) and pair.get("faceId") and pair.get("name"):
            person = lv.resolved_id(state, "person", pair["name"])
            if person:
                card_face.setdefault(str(pair["faceId"]), person)
    verdicts: dict[str, pr.FaceVerdict] = {}
    for face in sorted(set(face_people) | set(card_face)):
        verdicts[face] = pr.decide_onscreen(
            face,
            face_people.get(face),
            human=_alive(humans.get(face), persons),
            card_person=_alive(card_face.get(face), persons),
        )

    speakers = dict(state.get("speakers") or {})
    evidence: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, Any]] = []
    agreements: list[dict[str, Any]] = []
    carded: set[str] = {p for p in card_face.values() if p}
    for speaker, record in sorted(speakers.items()):
        if not isinstance(record, dict):
            continue
        subject = _speaker_subject(speaker)
        ev = pr.PersonEvidence(speaker=speaker)
        source, name = record.get("name_source"), str(record.get("name") or "").strip()
        raw = _card_person(state, speaker, record, name)
        known = _alive(raw, persons)
        # A card whose person was deleted or erased is no name evidence at all: keeping its
        # name would let fusion name an erased person by name alone. A card that resolves to
        # no one yet keeps its name.
        erased = bool(raw) and not known
        human = _alive(humans.get(subject) or humans.get(speaker), persons)
        if human:
            ev.human = human
        elif source == "confirmed" and name and not erased:
            ev.human, ev.human_name = known, name
        if source == "own_turn" and name and not erased:
            ev.card_name, ev.card_person = name, known
            if known:
                carded.add(known)
        if source == "transcript" and name:
            ev.spoken_name = name
        stores = v.stores(state, speaker, labels.get(speaker))
        ev.voice_cluster_person = _alive(stores["cluster_person"], persons)
        ev.voice_cluster_name = stores["cluster_name"] or _person_name(
            ev.voice_cluster_person, persons
        )
        ev.voice_cluster_via = stores["cluster_via"]
        ev.voice_tag_person = _alive(stores["tag_person"], persons)
        ev.voice_tag_name = stores["tag_name"]
        found = speaker_faces.get(speaker) if isinstance(speaker_faces.get(speaker), dict) else {}
        if found.get("faceId"):
            face = str(found["faceId"])
            verdict = verdicts.get(face)
            ev.face_id = face
            ev.face_person = _alive(
                verdict.person_id if verdict else found.get("personId"), persons
            )
            basis = verdict.basis if verdict and verdict.basis else str(found.get("basis") or "")
            ev.face_basis = _FACE_BASES.get(basis, basis)
            ev.face_name = _person_name(ev.face_person, persons)
        decision = pr.decide_person(ev)
        speakers[speaker] = {**record, "decided": decision.as_record()}
        evidence[speaker] = ev.as_record()
        out["decided"][speaker] = decision.as_record()
        if voice_aid:
            for a, b in decision.conflicts:
                conflicts.append(
                    {"scopeAssignmentId": voice_aid, "subject": subject, "personIds": [a, b],
                     "basis": {a: f"row{decision.row}", b: "lower_row"}}
                )  # fmt: skip
        for card_person, other, basis in decision.agreements:
            agreements.append(
                {"cardPersonId": card_person, "biometricPersonId": other, "basis": basis,
                 "subject": subject}
            )  # fmt: skip
    if face_aid:
        for face, verdict in sorted(verdicts.items()):
            if verdict.overrides and verdict.person_id:
                conflicts.append(
                    {"scopeAssignmentId": face_aid, "subject": face,
                     "personIds": [verdict.person_id, verdict.overrides],
                     "basis": {verdict.person_id: verdict.name_source}}
                )  # fmt: skip
    state["speakers"] = speakers
    kept = dict(state.get("fusion") or {})
    raised = [str(k) for k in kept.get("raised") or []]
    agreed = [str(k) for k in kept.get("agreed") or []]
    kept.update(
        {
            "voice_assignment_id": voice_aid or kept.get("voice_assignment_id"),
            "face_assignment_id": face_aid or kept.get("face_assignment_id"),
            "evidence": evidence,
            "faces": {f: verdict.as_record() for f, verdict in sorted(verdicts.items())},
            "raised": raised,
            "agreed": agreed,
            # Deleted or erased persons the labels read reported: no participant fallback
            # may name them (live.participant_id).
            "gone": sorted(
                str(p)
                for p, info in persons.items()
                if isinstance(info, dict) and str(info.get("status") or "active") != "active"
            ),
        }
    )
    state["fusion"] = kept
    out["conflicts"] = [c for c in conflicts if conflict_key(c) not in set(raised)]
    out["agreements"] = [a for a in agreements if agreement_key(a) not in set(agreed)]
    out["carded"] = sorted(carded)
    out["status"] = "done"
    if queue:
        pending = dict(kept.get("pending") or {})
        waiting, over_c = _enqueue(pending.get("conflicts"), out["conflicts"], conflict_key)
        agreeing, over_a = _enqueue(pending.get("agreements"), out["agreements"], agreement_key)
        kept["pending"] = {"conflicts": waiting, "agreements": agreeing, "carded": out["carded"]}
        if over_c or over_a:
            # Committed writes are never evicted: what does not fit is not queued this run,
            # and a later run derives it again while its evidence stands (it is not in
            # raised/agreed). The count is kept so the backlog is visible.
            kept["pending_overflow"] = int(kept.get("pending_overflow") or 0) + over_c + over_a
            out["pending_overflow"] = over_c + over_a
        state["fusion"] = kept
    return out


#: Identity writes the hour keeps waiting for a send. A full queue keeps what it holds.
MAX_PENDING = 100


def _enqueue(held: Any, new: list[dict[str, Any]], key: Any) -> tuple[list[dict[str, Any]], int]:
    """``held`` (oldest first, all kept) plus the ``new`` writes not held yet, while room
    remains; returns the queue and how many new writes did not fit."""
    queue = [w for w in held or [] if isinstance(w, dict)]
    seen = {key(w) for w in queue}
    overflow = 0
    for write in new:
        k = key(write)
        if k in seen:
            continue
        if len(queue) >= MAX_PENDING:
            overflow += 1
            continue
        queue.append(write)
        seen.add(k)
    return queue, overflow


def pending_writes(hour: dict[str, Any]) -> dict[str, Any]:
    """The committed hour's identity writes still to send: ``{conflicts, agreements, carded}``."""
    pending = (hour.get("fusion") or {}).get("pending") or {}
    return {
        "conflicts": [c for c in pending.get("conflicts") or [] if isinstance(c, dict)],
        "agreements": [a for a in pending.get("agreements") or [] if isinstance(a, dict)],
        "carded": [str(p) for p in pending.get("carded") or []],
    }


def conflict_key(conflict: dict[str, Any]) -> str:
    persons = "~".join(sorted(str(p) for p in conflict.get("personIds") or []))
    return f"{conflict.get('scopeAssignmentId')}|{conflict.get('subject')}|{persons}"


def agreement_key(agreement: dict[str, Any]) -> str:
    return "~".join(sorted((str(agreement["cardPersonId"]), str(agreement["biometricPersonId"]))))


def remember_raised(hour: dict[str, Any], conflicts: list[str], agreements: list[str]) -> None:
    """Record the conflict and agreement keys the handler sent (the newest kept), and take
    them off ``fusion.pending``."""
    fusion = dict(hour.get("fusion") or {})
    for name, new in (("raised", conflicts), ("agreed", agreements)):
        keys = [k for k in fusion.get(name) or [] if k not in new] + list(new)
        fusion[name] = keys[-MAX_RAISED_KEYS:]
    pending = dict(fusion.get("pending") or {})
    if pending:
        sent_c, sent_a = set(conflicts), set(agreements)
        pending["conflicts"] = [
            c for c in pending.get("conflicts") or [] if conflict_key(c) not in sent_c
        ]
        pending["agreements"] = [
            a for a in pending.get("agreements") or [] if agreement_key(a) not in sent_a
        ]
        fusion["pending"] = pending
    hour["fusion"] = fusion


def parse_cues(transcript: Any) -> list[dict[str, Any]] | None:
    """The cues the partition prompt saw (``assign-hour-speakers``' ``transcript``, a JSON
    list of ``{start_time, end_time, speaker_id, text}``) as ``{start_ms, end_ms,
    speaker_id, text}`` in time order; ``None`` when the value is not such a list.

    A cue whose start does not parse is skipped; the speaker ids are the partition's own.
    """
    if isinstance(transcript, str):
        text = transcript.strip()
        if not text:
            return None
        try:
            transcript = json.loads(text)
        except ValueError:
            return None
    if not isinstance(transcript, list):
        return None
    cues: list[dict[str, Any]] = []
    for cue in transcript:
        if not isinstance(cue, dict):
            return None
        start = parse_ms(cue.get("start_time"))
        if start is None:
            continue
        end = parse_ms(cue.get("end_time"))
        cues.append(
            {
                "start_ms": start,
                "end_ms": end if end is not None else start,
                "speaker_id": str(cue.get("speaker_id") or ""),
                "text": str(cue.get("text") or ""),
            }
        )
    cues.sort(key=lambda c: (c["start_ms"], c["end_ms"]))
    return cues


def _guest_start(
    start_ms: int,
    end_ms: int,
    participants: Any,
    cues: list[dict[str, Any]],
    breaks: list[tuple[int, int]],
) -> int | None:
    """The guest's first turn in ``[start_ms, end_ms)``.

    The start of the first cue of a participant whose ``side`` is ``guest`` (a missing
    side counts as guest here, never as host) that starts inside the interview and
    outside every ad break of the partition, kept only when it is at least 2 s after the
    interview's start: a guest who speaks first leaves the start where it is.
    """
    guests = {
        str(p.get("speaker_id"))
        for p in participants or []
        if isinstance(p, dict) and p.get("speaker_id") and p.get("side") != "host"
    }
    if not guests:
        return None
    for cue in cues:
        at = int(cue["start_ms"])
        if at < start_ms or at >= end_ms or cue.get("speaker_id") not in guests:
            continue
        if any(b_start <= at < b_end for b_start, b_end in breaks):
            continue
        return at if at >= start_ms + lv.GUEST_START_MIN_MS else None
    return None


def parse_partition(items: Any, cues: list[dict[str, Any]] | None = None) -> list[Part]:
    """Partition segments (``normalize-partition`` items) as :class:`Part`, in time order.

    A segment whose times do not parse, or that ends at or before its start, is dropped:
    the guard step refuses a partition made of them, so one is a model slip, not a
    subject.

    1.5.0: with ``cues`` (the transcript the prompt saw), each interview records
    ``guest_start_ms`` (:func:`_guest_start`); without them nothing new is computed.
    """
    parts: list[Part] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        start, end = parse_ms(item.get("start_time")), parse_ms(item.get("end_time"))
        if start is None or end is None or end <= start:
            continue
        kept = {k: copy.deepcopy(item[k]) for k in KEPT_FIELDS if k in item}
        kept.pop("guest_start_ms", None)
        kept.setdefault("kind", "untyped")
        parts.append(Part(start, end, kept, open=item.get("open") is True))
    parts.sort(key=lambda p: (p.start_ms, p.end_ms))
    if cues is not None:
        breaks = [(p.start_ms, p.end_ms) for p in parts if p.fields.get("kind") == AD_BREAK]
        for part in parts:
            if part.fields.get("kind") != INTERVIEW:
                continue
            guest = _guest_start(
                part.start_ms, part.end_ms, part.fields.get("participants"), cues, breaks
            )
            # Recorded even when None: this run looked, so an earlier value is not kept.
            part.fields["guest_start_ms"] = guest
    return parts


def _speaker_ids(fields: dict[str, Any]) -> set[str]:
    return {
        str(p.get("speaker_id"))
        for p in fields.get("participants") or []
        if isinstance(p, dict) and p.get("speaker_id")
    }


def _union(first: list[Any], second: list[Any], key: Any) -> list[Any]:
    out, seen = list(first or []), {key(x) for x in first or [] if isinstance(x, dict)}
    for item in second or []:
        if isinstance(item, dict) and key(item) not in seen:
            seen.add(key(item))
            out.append(copy.deepcopy(item))
    return out


def _participant_key(p: dict[str, Any]) -> str:
    """One participant across the parts of a joined interview: a named one by name (window
    speaker ids differ between the parts when hour speakers are off, and an offline replay
    of the 09:00Z hour listed the guest three times), else by speaker id."""
    name = str(p.get("name") or "").strip().casefold()
    return f"name:{name}" if name else f"speaker:{p.get('speaker_id') or ''}"


def _resumes(before: Part, after: Part) -> bool:
    """The interview after a break continues the one before it: the prompt
    says so, or the same speakers converse on both sides (hour speakers are one id per
    voice, so the same interviewer and guest keep their ids across the break).

    1.8.3: or part of the same panel converses: every speaker after the break is one of
    the interview's, a named guest is one of its named guests, and a host is one of its
    hosts. On a test deployment a three-guest panel went to a break, its moderator then questioned
    one of the panellists alone, and the whole panel came back: the panel was minted as
    two interviews with the same people, either side of a third.
    """
    if after.fields.get("kind") != INTERVIEW or before.fields.get("kind") != INTERVIEW:
        return False
    if after.fields.get("resumes_interview") is True:
        return True
    ids = _speaker_ids(after.fields)
    before_ids = _speaker_ids(before.fields)
    if len(ids) >= 2 and ids == before_ids:
        return True
    if len(ids) < 2 or not ids < before_ids:
        return False
    named = _guest_ids(after.fields, named=True)
    if not named or not named <= _guest_ids(before.fields, named=True):
        return False
    hosts_before = before_ids - _guest_ids(before.fields)
    return bool((ids - _guest_ids(after.fields)) & hosts_before)


def _guest_ids(fields: dict[str, Any], *, named: bool = False) -> set[str]:
    """The speaker ids of an interview's participants other than its hosts (only the
    named ones with ``named``)."""
    return {
        str(p.get("speaker_id"))
        for p in fields.get("participants") or []
        if isinstance(p, dict)
        and p.get("speaker_id")
        and p.get("side") != "host"
        and (not named or str(p.get("name") or "").strip())
    }


def _continues(before: Part, after: Part) -> bool:
    """1.7.5: an interview straight after ``before`` is the same conversation: the prompt
    says it resumes, or the same speakers converse and a named person other than a host is
    in both (a guest seen on both sides, so unnamed window speakers never join).

    1.8.1 (the same interviewer and guest): the guests' speaker ids are the
    same on both sides and at least one host is, while a host may be missing on one side.
    The opening minute of a continuation does not always have every host speaking: on
    a test deployment one conversation with a reporter, 70 ms after its first part, settled as a
    second interview because the second host had not yet spoken in it. A different guest
    voice, or no host in common, is still a different interview.
    """
    if after.fields.get("kind") != INTERVIEW or before.fields.get("kind") != INTERVIEW:
        return False
    if after.fields.get("resumes_interview") is True:
        return True
    names = {n.casefold() for n in _named(before.fields)}
    if not any(n.casefold() in names for n in _named(after.fields)):
        return False
    if _resumes(before, after):
        return True
    guests = _guest_ids(before.fields)
    if not guests or guests != _guest_ids(after.fields):
        return False
    hosts = _speaker_ids(before.fields) - guests
    return bool(hosts & (_speaker_ids(after.fields) - guests))


def _named(fields: dict[str, Any]) -> list[str]:
    """The named people of an interview other than its hosts (``side: host``)."""
    return [
        " ".join(str(p.get("name") or "").split())
        for p in fields.get("participants") or []
        if isinstance(p, dict) and str(p.get("name") or "").strip() and p.get("side") != "host"
    ]


def _about_guest(interview: dict[str, Any], segment: dict[str, Any]) -> bool:
    """1.7.4: the segment names one of the interview's named people: among its mentioned
    people, or by surname in its subject ("Porat profile and AI's effect on jobs")."""
    names = _named(interview)
    if not names:
        return False
    mentioned = {
        " ".join(str(m.get("name") or "").split()).casefold()
        for m in segment.get("mentioned_people") or []
        if isinstance(m, dict)
    }
    words = set(re.findall(r"[\w'-]+", str(segment.get("subject") or "").casefold()))
    for name in names:
        if name.casefold() in mentioned:
            return True
        surname = name.split()[-1].casefold()
        if len(surname) >= 3 and surname in words:
            return True
    return False


def bridges(interview: dict[str, Any], segment: dict[str, Any], start_ms: int, end_ms: int) -> bool:
    """1.7.4: ``segment`` may sit between two parts of ``interview``.

    An ad break or promo block always may. So may a monologue of at most
    :data:`MAX_BRIDGE_MONOLOGUE_MS` that the story claim does not start a new story with,
    when one of the interview's own speakers talks in it alone, or it names one of the
    interview's named people (a presenter's piece about the guest between two parts of the interview).
    1.8.3: so may such a monologue with no speaker listed whose story claim continues the
    interview's own story (``story_key``): a voice-over between two parts of a panel.
    Anything else ends the interview.
    """
    kind = segment.get("kind")
    if kind == AD_BREAK:
        return True
    if kind != MONOLOGUE or end_ms - start_ms > MAX_BRIDGE_MONOLOGUE_MS:
        return False
    story = segment.get("story") if isinstance(segment.get("story"), dict) else {}
    if story.get("decision") == "new":
        return False
    ids = _speaker_ids(segment)
    if len(ids) == 1 and ids <= _speaker_ids(interview):
        return True
    # 1.8.3: a voice-over the story claim puts in the interview's own story.
    own = interview.get("story") if isinstance(interview.get("story"), dict) else {}
    key = str(story.get("story_key") or "")
    if not ids and key and story.get("decision") == "continues" and key == own.get("story_key"):
        return True
    return _about_guest(interview, segment)


def join_across_breaks(parts: list[Part], max_gap_ms: int = MAX_JOIN_BREAK_MS) -> list[Part]:
    """Join an interview, the ad break(s) inside it and its continuation into one part.

    an ad break or promo block inside an interview does not end it. The
    joined part spans the first part's start to the last part's end and records its
    ``parts`` (the interview with the breaks cut out) and ``breaks``; its fields are the
    first part's, with the participants, mentions, topics, places and on-screen speakers
    of every part. The break segments themselves are absorbed: the lane writes them as
    ``ad_break`` rows from ``breaks``. A break longer than :data:`MAX_JOIN_BREAK_MS`, or
    an interview after it with other people, joins nothing.

    1.7.4: the stretch between the parts may also hold a short monologue (:func:`bridges`):
    the same interviewer and guest on both sides is one interview even with the
    presenter's piece about the guest between them. The monologue is absorbed into the
    interview's speaking time: drawn in the part before it when it follows that part
    directly, else a part of its own. ``max_gap_ms`` (the smaller of
    :data:`MAX_JOIN_BREAK_MS` and the story gap) bounds the whole stretch.

    1.7.5: an interview that starts within :data:`BRIDGE_CONTIGUOUS_MS` of the end of the
    one before it, with nothing between them, joins it when it continues it (the same
    speakers and a named guest on both sides, :func:`_continues`). The partition sometimes splits one conversation at a
    change of topic: on a test deployment the same host and guest were minted as two interviews
    0.25 s apart. The joined part is one continuous span.
    """
    out: list[Part] = []
    index = 0
    while index < len(parts):
        part = parts[index]
        if part.fields.get("kind") != INTERVIEW:
            out.append(part)
            index += 1
            continue
        fields = copy.deepcopy(part.fields)
        spans = list(
            fields.pop("parts", None) or [{"start_ms": part.start_ms, "end_ms": part.end_ms}]
        )
        breaks = list(fields.pop("breaks", None) or [])
        current = Part(part.start_ms, part.end_ms, fields, part.open)
        index += 1
        while index < len(parts):
            run = index
            while run < len(parts) and bridges(
                current.fields, parts[run].fields, parts[run].start_ms, parts[run].end_ms
            ):
                run += 1
            if run >= len(parts):
                break
            if run == index:
                # 1.7.5: nothing between them. An interview that starts where this one
                # ends, with the same speakers, is this interview carrying on after the
                # partition split it at a change of topic.
                if parts[run].start_ms - current.end_ms > BRIDGE_CONTIGUOUS_MS or not _continues(
                    current, parts[run]
                ):
                    break
                nxt = parts[run]
                last = spans[-1]
                if breaks and int(breaks[-1]["end_ms"]) > int(last["end_ms"]):
                    spans.append({"start_ms": nxt.start_ms, "end_ms": nxt.end_ms})
                else:
                    last["end_ms"] = nxt.end_ms
                f = current.fields
                f["participants"] = _union(
                    f.get("participants"), nxt.fields.get("participants"), _participant_key
                )
                for key, ident in (
                    ("mentioned_people", lambda x: x.get("name")),
                    ("topics", lambda x: x.get("category")),
                    ("locations", lambda x: x.get("name")),
                    ("on_screen_speakers", lambda x: (x.get("name"), x.get("speaker_id"))),
                ):
                    if key in f or key in nxt.fields:
                        f[key] = _union(f.get(key), nxt.fields.get(key), ident)
                if f.get("guest_start_ms") is None and nxt.fields.get("guest_start_ms") is not None:
                    f["guest_start_ms"] = nxt.fields["guest_start_ms"]
                current = Part(current.start_ms, nxt.end_ms, f, nxt.open)
                index = run + 1
                continue
            gap = parts[run].start_ms - parts[index].start_ms
            if gap > min(max_gap_ms, MAX_JOIN_BREAK_MS) or not _resumes(current, parts[run]):
                break
            nxt = parts[run]
            f = current.fields
            for between in parts[index:run]:
                if between.fields.get("kind") == AD_BREAK:
                    breaks.append({"start_ms": between.start_ms, "end_ms": between.end_ms})
                    continue
                # 1.7.4: a bridged monologue is the interview's speaking time.
                last = spans[-1]
                if not breaks or int(breaks[-1]["end_ms"]) <= int(last["end_ms"]):
                    contiguous = between.start_ms - int(last["end_ms"]) <= BRIDGE_CONTIGUOUS_MS
                else:
                    contiguous = False
                if contiguous:
                    last["end_ms"] = between.end_ms
                else:
                    spans.append({"start_ms": between.start_ms, "end_ms": between.end_ms})
                for key, ident in (
                    ("mentioned_people", lambda x: x.get("name")),
                    ("topics", lambda x: x.get("category")),
                    ("locations", lambda x: x.get("name")),
                ):
                    if key in f or key in between.fields:
                        f[key] = _union(f.get(key), between.fields.get(key), ident)
            spans.append({"start_ms": nxt.start_ms, "end_ms": nxt.end_ms})
            f["participants"] = _union(
                f.get("participants"),
                nxt.fields.get("participants"),
                _participant_key,
            )
            for key, ident in (
                ("mentioned_people", lambda x: x.get("name")),
                ("topics", lambda x: x.get("category")),
                ("locations", lambda x: x.get("name")),
                ("on_screen_speakers", lambda x: (x.get("name"), x.get("speaker_id"))),
            ):
                if key in f or key in nxt.fields:
                    f[key] = _union(f.get(key), nxt.fields.get(key), ident)
            if f.get("guest_start_ms") is None and nxt.fields.get("guest_start_ms") is not None:
                # 1.5.0: the first part's guest start, else the first later part's.
                f["guest_start_ms"] = nxt.fields["guest_start_ms"]
            current = Part(current.start_ms, nxt.end_ms, f, nxt.open)
            index = run + 1
        if breaks:
            current.fields["parts"] = spans
            current.fields["breaks"] = breaks
        out.append(current)
    return out


def _merge_participants(first: list[Any], second: list[Any]) -> list[Any]:
    """``first``'s participants, each filled in from the one of ``second`` with its speaker
    id or name (a field ``first`` leaves empty takes ``second``'s), then the rest of
    ``second``'s, in order."""
    out = [copy.deepcopy(p) for p in first or [] if isinstance(p, dict)]
    for p in second or []:
        if not isinstance(p, dict):
            continue
        key, speaker = _participant_key(p), str(p.get("speaker_id") or "")
        same = next(
            (
                q
                for q in out
                if _participant_key(q) == key
                or (speaker and str(q.get("speaker_id") or "") == speaker)
            ),
            None,
        )
        if same is None:
            out.append(copy.deepcopy(p))
            continue
        for name, value in p.items():
            if same.get(name) in (None, "", []) and value not in (None, "", []):
                same[name] = copy.deepcopy(value)
    return out


def _spans_before(segment: dict[str, Any], key: str, cut_ms: int) -> list[dict[str, int]]:
    out = []
    for span in segment.get(key) or []:
        if not isinstance(span, dict) or int(span["start_ms"]) >= cut_ms:
            continue
        out.append({"start_ms": int(span["start_ms"]), "end_ms": min(int(span["end_ms"]), cut_ms)})
    return out


def anchor_cut(
    parts: list[Part], open_segs: list[dict[str, Any]], cut_ms: int | None
) -> list[Part]:
    """1.7.3: join a bounded tail's first part back to the open segment it cut.

    ``live-hour-advance-prepare`` 1.6.0 cuts a long tail inside the oldest open segment at
    ``cut_ms`` and gives the prompt the part before the cut as a settled segment, so this
    run's partition starts at the cut. When its first part is the same kind as that
    segment, the part is the segment carrying on: it starts at the segment's start again
    and keeps its participants, mentions, topics, places and on-screen speakers, its guest
    start (the cut tail no longer shows the guest's first turn) and its break spans before
    the cut. Otherwise the segment ends at the first part's start, with its stored fields.
    Without ``cut_ms``, or when no open segment starts before it, nothing changes.
    """
    if not cut_ms or not parts or not open_segs:
        return parts
    anchor = min(open_segs, key=lambda s: int(s["start_ms"]))
    a_start = int(anchor["start_ms"])
    if a_start >= cut_ms:
        return parts
    stored = {k: copy.deepcopy(anchor[k]) for k in KEPT_FIELDS if k in anchor}
    stored.setdefault("kind", "untyped")
    first = parts[0]
    a_spans = _spans_before(anchor, "parts", cut_ms)
    a_breaks = _spans_before(anchor, "breaks", cut_ms)
    if first.fields.get("kind") != stored["kind"] or first.start_ms > cut_ms + HOLD_TOLERANCE_MS:
        if a_breaks:
            stored["parts"] = a_spans or [{"start_ms": a_start, "end_ms": first.start_ms}]
            stored["breaks"] = a_breaks
        return [Part(a_start, first.start_ms, stored, open=False), *parts]
    fields = copy.deepcopy(first.fields)
    fields["participants"] = _merge_participants(
        fields.get("participants"), stored.get("participants")
    )
    for key, ident in (
        ("mentioned_people", lambda x: x.get("name")),
        ("topics", lambda x: x.get("category")),
        ("locations", lambda x: x.get("name")),
        ("on_screen_speakers", lambda x: (x.get("name"), x.get("speaker_id"))),
    ):
        if key in fields or key in stored:
            fields[key] = _union(fields.get(key), stored.get(key), ident)
    if "guest_start_ms" in stored or "guest_start_ms" in fields:
        fields["guest_start_ms"] = stored.get("guest_start_ms")
    n_spans = list(fields.pop("parts", None) or [])
    n_breaks = list(fields.pop("breaks", None) or [])
    if a_breaks or n_breaks:
        before = a_spans or [{"start_ms": a_start, "end_ms": cut_ms}]
        after = n_spans or [{"start_ms": first.start_ms, "end_ms": first.end_ms}]
        if int(after[0]["start_ms"]) - int(before[-1]["end_ms"]) <= HOLD_TOLERANCE_MS:
            # The cut is not a break: the span before it and the one after are one.
            before[-1] = {"start_ms": before[-1]["start_ms"], "end_ms": after[0]["end_ms"]}
            after = after[1:]
        fields["parts"] = [*before, *after]
        fields["breaks"] = [*a_breaks, *n_breaks]
    return [Part(a_start, first.end_ms, fields, first.open), *parts[1:]]


def interview_ms(segment: dict[str, Any]) -> int:
    """An interview's speaking time: its span with its ad breaks cut out."""
    start, end = int(segment["start_ms"]), int(segment.get("end_ms") or segment["start_ms"])
    cut = sum(
        max(0, min(end, int(b["end_ms"])) - max(start, int(b["start_ms"])))
        for b in segment.get("breaks") or []
        if isinstance(b, dict)
    )
    return end - start - cut


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def clip(parts: list[Part], settled_until_ms: int) -> list[Part]:
    """Drop and clip at the settled point; fold a short remnant forward."""
    out: list[Part] = []
    pending_start: int | None = None
    for part in parts:
        if part.end_ms <= settled_until_ms:
            continue
        clipped = part.start_ms < settled_until_ms
        if clipped:
            part = Part(settled_until_ms, part.end_ms, part.fields, part.open)
        if pending_start is not None:
            part = Part(pending_start, part.end_ms, part.fields, part.open)
            pending_start = None
        if clipped and part.end_ms - part.start_ms < SLIVER_MS:
            pending_start = part.start_ms
            continue
        out.append(part)
    if pending_start is not None:
        # The remnant was the last segment: keep it, there is nothing to fold it into.
        last = next(p for p in reversed(parts) if p.end_ms > settled_until_ms)
        out.append(Part(pending_start, last.end_ms, last.fields, last.open))
    return out


def _speaker_count(fields: dict[str, Any]) -> int:
    ids = {
        str(p.get("speaker_id") or "")
        for p in fields.get("participants") or []
        if isinstance(p, dict) and p.get("speaker_id")
    }
    return len(ids)


def meets_minimum(segment: dict[str, Any], policy: dict[str, Any]) -> bool:
    """An interview worth an entity: enough speakers, long enough."""
    if segment.get("kind") != INTERVIEW:
        return False
    end = segment.get("end_ms")
    if end is None:
        return False
    if interview_ms(segment) < int(policy["min_interview_ms"]):
        return False
    return _speaker_count(segment) >= int(policy["min_interview_speakers"])


def opens_live(segment: dict[str, Any], policy: dict[str, Any]) -> bool:
    """An open interview ``on_open`` mints ``live``: two or more speakers, any length so far.

    The duration half of the minimum is judged when the interview settles.
    """
    if segment.get("kind") != INTERVIEW:
        return False
    return _speaker_count(segment) >= int(policy["min_interview_speakers"])


def mint_key(hour_asset_id: str, seq: int) -> str:
    """``live-interview:{hourAssetId}:{seq}``."""
    return f"live-interview:{hour_asset_id}:{seq}"


def policy_of(hour: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    policy = {**DEFAULT_POLICY, **(hour.get("policy") or {})}
    for key, value in (overrides or {}).items():
        if value is not None:
            policy[key] = value
    return policy


def _hosted_before(segments: list[dict[str, Any]], speaker_id: str, start_ms: int) -> int:
    """The interviews that start before ``start_ms`` in which ``speaker_id`` is a host."""
    return sum(
        1
        for segment in segments
        if segment.get("kind") == INTERVIEW
        and int(segment.get("start_ms") or 0) < start_ms
        and any(
            isinstance(p, dict)
            and str(p.get("speaker_id") or "") == speaker_id
            and p.get("side") == "host"
            for p in segment.get("participants") or []
        )
    )


def _refuse_host_card(segment: dict[str, Any], participant: dict[str, Any]) -> None:
    """Take a refused host card's name off the participant and list it as a mention."""
    name = str(participant.get("name") or "").strip()
    mentions = segment.get("mentioned_people")
    if not isinstance(mentions, list):
        mentions = []
        segment["mentioned_people"] = mentions
    if name and not any(
        isinstance(m, dict) and lv._fold(m.get("name")) == lv._fold(name) for m in mentions
    ):
        mentions.append(
            {
                "name": name,
                "role": participant.get("on_screen_role") or participant.get("role"),
                "affiliation": participant.get("affiliation"),
                "moved_from": "participants",
                "reason": "host_card",
            }
        )
    if participant.get("affiliation_source") == "lower_third":
        participant.pop("affiliation", None)
        participant.pop("affiliation_source", None)
    for key in _CARD_FIELDS:
        participant.pop(key, None)
    participant["name"] = None


def _update_speakers(
    hour: dict[str, Any],
    segments: list[dict[str, Any]],
    earlier: list[dict[str, Any]] | None = None,
) -> None:
    """Remember the newest name, role and affiliation found for each speaker id.

    1.8.3: a card read on the turn of a host voice that has hosted
    :data:`HOST_CARD_AFTER_INTERVIEWS` earlier interviews of the hour (``earlier`` and
    ``segments``) names that voice only when the participant also has a spoken name
    (``name_as_spoken`` or ``name_evidence_sentence_id``). A presenter's own card comes
    with their introduction or early in the hour; a card that first appears on the
    interviewer's turn forty minutes in is the person they are talking about. On a test deployment
    a regulator's card, shown while the narrator spoke about the regulator, named the
    narrator's voice after him, made him the host of four interviews and stored his name
    on the narrator's voiceprint. The refused card's name is taken off the participant
    and listed among the segment's mentions (``reason: host_card``); a card that already
    named the voice keeps it.
    """
    speakers = dict(hour.get("speakers") or {})
    seen = [s for s in (earlier or []) + list(segments) if isinstance(s, dict)]
    for segment in segments:
        for participant in segment.get("participants") or []:
            if not isinstance(participant, dict):
                continue
            speaker_id = str(participant.get("speaker_id") or "")
            if not speaker_id:
                continue
            record = dict(speakers.get(speaker_id) or {})
            if (
                participant.get("name")
                and participant.get("name_on_screen_origin") == "own_turn"
                and participant.get("side") == "host"
                and not participant.get("name_as_spoken")
                and participant.get("name_evidence_sentence_id") is None
                and not (
                    record.get("name_source") in v.CARD_SOURCES
                    and lv._fold(record.get("name")) == lv._fold(participant.get("name"))
                )
                and _hosted_before(seen, speaker_id, int(segment.get("start_ms") or 0))
                >= HOST_CARD_AFTER_INTERVIEWS
            ):
                _refuse_host_card(segment, participant)
            record.setdefault("first_ms", int(segment["start_ms"]))
            record["last_ms"] = max(int(record.get("last_ms") or 0), int(segment["end_ms"] or 0))
            name = participant.get("name")
            if name:
                origin = participant.get("name_on_screen_origin")
                # A card is name evidence for the name it printed. A card kept beside a
                # different spoken name (merge-onscreen-names' additive case: "Alex
                # Kokcharov" on screen, "Alex Rodriguez" spoken) is not evidence for the
                # spoken one, so that name stays a transcript name.
                card = str(participant.get("name_on_screen") or "").casefold()
                if origin == "own_turn" and card and card != str(name).casefold():
                    origin = None
                source = "own_turn" if origin == "own_turn" else origin or "transcript"
                # The same name repeated without its card (the prompt reuses the hour's
                # names) keeps the name evidence it was first found with.
                same = str(record.get("name") or "").casefold() == str(name).casefold()
                if not (same and record.get("name_source") in v.CARD_SOURCES):
                    record["name_source"] = source
                record["name"] = name
                for key in ("role", "affiliation"):
                    if participant.get(key):
                        record[key] = participant[key]
            speakers[speaker_id] = record
    hour["speakers"] = speakers


def _waits_for_break(segments: list[dict[str, Any]], index: int, settle_k: int) -> bool:
    """A break alone never settles an interview.

    An interview followed by ad break segments stays open until a segment other than a
    break follows them and has held ``settle_k`` runs (then it either resumed, and the
    next run joins it, or it did not). The breaks after it wait with it, so the settled
    part of the hour stays contiguous.

    1.7.4: a short monologue the interview may join across (:func:`bridges`) waits like
    a break, so the presenter's piece about the guest between two parts does not settle
    the first part before the second is seen.
    """

    def bridging(interview: dict[str, Any], at: int) -> bool:
        seg = segments[at]
        return bridges(interview, seg, int(seg["start_ms"]), int(seg["end_ms"]))

    if segments[index].get("kind") != INTERVIEW:
        back = index
        while back >= 0 and segments[back].get("kind") in (AD_BREAK, MONOLOGUE):
            back -= 1
        if back < 0 or segments[back].get("kind") != INTERVIEW:
            return False
        if not all(bridging(segments[back], at) for at in range(back + 1, index + 1)):
            return False
        index = back
    interview = segments[index]
    after = index + 1
    while after < len(segments) and bridging(interview, after):
        after += 1
    if after == index + 1:
        return False
    if after >= len(segments):
        return True
    # The segment after the breaks did not join (it is not this interview resumed, or
    # the join would have absorbed the breaks); wait until it has held, so a later run
    # that finds the resumption still can.
    return int(segments[after].get("held") or 0) < settle_k


def _waits_for_continuation(segments: list[dict[str, Any]], index: int, settle_k: int) -> bool:
    """1.8.1: an interview does not settle while the interview straight after
    it, with the same guest voice, is still too new to tell whether it continues it.

    :func:`join_across_breaks` joins only parts that have not settled. On a test deployment the
    second part of one conversation (70 ms after the first, same reporter) settled the
    first one run after it appeared, before the run that could see it was the same
    conversation, and the two were minted as two interviews. The first part waits until
    the next has held ``2 * settle_k`` runs; a later run that finds the continuation joins
    them, otherwise it settles as before.
    """
    segment = segments[index]
    if segment.get("kind") != INTERVIEW or index + 1 >= len(segments):
        return False
    after = segments[index + 1]
    if after.get("kind") != INTERVIEW:
        return False
    if int(after["start_ms"]) - int(segment["end_ms"]) > BRIDGE_CONTIGUOUS_MS:
        return False
    if not _guest_ids(segment, named=True) & _guest_ids(after):
        return False
    return int(after.get("held") or 0) < 2 * settle_k


def _segment(part: Part, old: dict[str, Any] | None, is_last: bool) -> dict[str, Any]:
    held = 1
    ended = False
    entity = {"minted": False, "mint_key": None, "status": None}
    if old is not None:
        if abs(part.start_ms - int(old["start_ms"])) <= HOLD_TOLERANCE_MS:
            held = int(old.get("held") or 0) + 1
        ended = bool(old.get("ended_flag"))
        entity = dict(old.get("entity") or entity)
    if is_last:
        ended = not part.open
    kept: dict[str, Any] = {}
    if (
        old is not None
        and "guest_start_ms" not in part.fields
        and old.get("guest_start_ms") is not None
    ):
        # 1.5.0: a run without the transcript computes no guest start; the one an
        # earlier run found stays.
        kept["guest_start_ms"] = old["guest_start_ms"]
    if old is not None and old.get("head_cues"):
        # 1.7.3: the opening a run that still saw it kept (decide_run refreshes it).
        kept["head_cues"] = old["head_cues"]
    return {
        "seq": part.seq,
        "start_ms": part.start_ms,
        "end_ms": part.end_ms,
        **part.fields,
        **kept,
        "status": "open",
        "held": held,
        "ended_flag": ended,
        "entity": entity,
    }


def _keep_heads(segments: list[dict[str, Any]], cues: list[dict[str, Any]] | None) -> None:
    """1.7.3: an open interview of :data:`live.HEAD_CUES_MIN_MS` or more whose start this
    run's cues reach keeps its opening as ``head_cues``; one they no longer reach keeps
    what an earlier run kept."""
    if not cues:
        return
    first = int(cues[0]["start_ms"])
    for segment in segments:
        start, end = int(segment["start_ms"]), int(segment["end_ms"])
        if segment.get("kind") != INTERVIEW or end - start < lv.HEAD_CUES_MIN_MS:
            segment.pop("head_cues", None)
            continue
        if first <= start + HOLD_TOLERANCE_MS:
            head = lv.head_cues(cues, start, end)
            if head:
                segment["head_cues"] = head


def _drop_heads(segments: list[Any]) -> None:
    """1.7.3: a settled segment needs no opening: its summary is already asked for."""
    for segment in segments:
        if isinstance(segment, dict) and segment.get("status") != "open":
            segment.pop("head_cues", None)


class _Outbox:
    def __init__(self, hour: dict[str, Any]) -> None:
        box = hour.get("outbox") or {}
        self.seq = int(box.get("seq") or 0)
        self.pending = list(box.get("pending") or [])
        self.failed = list(box.get("failed") or [])
        # 1.7.0: what this run's ``pending`` step claimed outlives decide's rewrite, so
        # decide's ``pending_actions`` can leave it out; ``acknowledge`` drops it.
        self.claimed = box.get("claimed")
        self.new: list[dict[str, Any]] = []

    def add(self, kind: str, **body: Any) -> str:
        self.seq += 1
        action = {"id": f"a{self.seq}", "kind": kind, "attempts": 0, "last_error": None, **body}
        self.new.append(action)
        return action["id"]

    def dump(self) -> dict[str, Any]:
        box = {"seq": self.seq, "pending": self.pending + self.new, "failed": self.failed}
        if self.claimed:
            box["claimed"] = self.claimed
        return box


#: 1.4.0 ``(summaryStatus, summaryReason)`` of a final interview.
SUMMARY_PENDING = ("pending", None)
SUMMARY_DISABLED = ("skipped", "disabled")
SUMMARY_NOT_RUN = ("not_run", "closed_without_model")


def _interview_entity(
    hour: dict[str, Any],
    segment: dict[str, Any],
    status: str,
    closed_reason: str | None,
    now: str | None = None,
    summary: tuple[str, str | None] | None = None,
) -> dict[str, Any]:
    """The interview entity of a segment (``interview-entity-type`` 2.0.0's fields).

    1.2.0: absent values are left out rather than sent as ``null`` (a typed field such as
    ``endTime`` refuses ``null``), and ``lastAnalysedAt`` records the decision's time.

    1.4.0: ``summary`` is the final interview's ``(summaryStatus, summaryReason)``:
    ``pending`` until ``summarize-live-interview`` writes the description, or why no
    summary is written. ``description`` stays the boundary reason here.
    """
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    metadata = {
        "analysisStatus": status,
        "closedReason": closed_reason if status == "final" else None,
        "startTime": fmt_hms(segment["start_ms"]),
        "endTime": fmt_hms(segment["end_ms"]) if status == "final" else None,
        "lastAnalysedAt": now,
        "hourAssetId": hour_asset_id,
        "sourceAssetId": str(hour.get("source_asset_id") or ""),
        "description": segment.get("boundary_reason"),
    }
    if summary is not None and status == "final":
        metadata["summaryStatus"], metadata["summaryReason"] = summary
    if status == "final":
        # 1.5.0: the guest's first turn, where the interview's links open.
        metadata["guestStartTime"] = lv.guest_start_time(segment)
    if segment.get("breaks") and status == "final":
        # the interview's parts with its ad breaks cut out, and the breaks.
        metadata["parts"] = [
            {"startTime": fmt_hms(p["start_ms"]), "endTime": fmt_hms(p["end_ms"])}
            for p in segment.get("parts") or []
        ]
        metadata["breaks"] = [
            {"startTime": fmt_hms(b["start_ms"]), "endTime": fmt_hms(b["end_ms"])}
            for b in segment["breaks"]
        ]
    return {
        "mintKey": mint_key(hour_asset_id, int(segment["seq"])),
        "entityTypeId": INTERVIEW,
        # 1.7.0: participants named by their resolved person's own spelling.
        "name": lv.canonical_text(
            hour,
            segment,
            # 1.7.4: the summary's title from the whole interview, once it has one.
            segment.get("title") or segment.get("subject") or segment.get("boundary_reason"),
        )
        or "Interview",
        "externalIds": {"medialake:interview": f"{hour_asset_id}:{segment['seq']}"},
        "metadata": {k: v_ for k, v_ in metadata.items() if v_ not in (None, "")},
    }


def _closing_metadata(
    hour: dict[str, Any], segment: dict[str, Any], closed_reason: str, now: str | None
) -> dict[str, Any]:
    """The final metadata an archived live interview is closed with before it is archived.

    Archiving leaves ``analysisStatus`` alone, so an ``on_open`` interview that was
    retracted or merged away read live on a final hour (found on a test deployment).
    """
    return _interview_entity(hour, segment, "final", closed_reason, now)["metadata"]


def _mint_settled_backstop(
    hour: dict[str, Any],
    outbox: _Outbox,
    settled: list[dict[str, Any]],
    policy: dict[str, Any],
    now: str | None,
    summary: tuple[str, str | None] = SUMMARY_PENDING,
) -> list[int]:
    """Mint every settled interview that meets the minimum and was never minted; return
    their seqs. Runs in every ``decide`` run and in a close.

    A segment is minted in the run that settles it, and a settled segment is never
    revisited. One that settled while the pipeline ran in ``shadow`` (which emits no
    action) and the pipeline then went live kept no entity at all: two interviews of over
    five minutes each on a test deployment (08:00Z hour, seq 3 and 6). The next decide run mints it,
    and finalize or a close is the last point anything can. The interview ended where it
    settled, so it closes ``complete`` whatever closes the hour.
    """
    missed = [
        s for s in settled if meets_minimum(s, policy) and not (s.get("entity") or {}).get("minted")
    ]
    if missed:
        _emit_actions(
            hour,
            outbox,
            missed,
            {int(s["seq"]) for s in missed},
            [],
            [],
            {},
            policy,
            "complete",
            now,
            summary,
        )
    return [int(s["seq"]) for s in missed]


def _link_actions(
    hour: dict[str, Any],
    outbox: _Outbox,
    segment: dict[str, Any],
    mint: str,
    depends_on: list[str],
) -> None:
    """``set_participants``, ``upsert_mention`` and ``retract_mention`` of a settled interview."""
    seq = int(segment["seq"])
    participants, mentions, people = lv.interview_links(hour, segment, mint)
    retract = lv.retract_links(hour, people)
    if retract:
        outbox.add("retract_mention", seq=seq, links=retract)
    after = {"dependsOn": depends_on} if depends_on else {}
    outbox.add("set_participants", seq=seq, links=participants, **after)
    if mentions:
        outbox.add("upsert_mention", seq=seq, links=mentions, **after)
    lv.record_links(hour, mint, mentions, people)
    lv.record_participants(hour, segment)


def _reclassify_hostless(
    hour: dict[str, Any],
    segments: list[dict[str, Any]],
    settled_now: set[int],
    stories: dict[str, Any] | None,
) -> list[int]:
    """1.7.0 (decision 9): an interview that settles with no non-host participant is a
    monologue, never an interview: no interview is minted and no interview lane row is
    written; it can join a story as a monologue. is untouched. Returns the
    seqs changed (``no_guest`` on the segment records why).

    1.8.1: an interview minted ``live`` under ``on_open`` is reclassified too (the
    settle then archives it, :func:`_emit_actions`), and a participant counts as a guest
    only when something identifies them (:func:`live.has_guest`). On a test deployment the closing
    hand-over between two anchor desks was minted as an interview with one host and two
    unnamed speakers labelled ``guest``.
    """
    host_ids, host_names = lv.hour_hosts(hour, (stories or {}).get("hosts"))
    changed: list[int] = []
    for segment in segments:
        seq = int(segment["seq"])
        if seq not in settled_now or segment.get("kind") != INTERVIEW:
            continue
        entity = segment.get("entity") or {}
        if entity.get("minted") and entity.get("status") != "live":
            continue
        if lv.has_guest(hour, segment, host_ids, host_names):
            continue
        segment["kind"] = "monologue"
        segment["no_guest"] = True
        changed.append(seq)
    return changed


def _emit_actions(
    hour: dict[str, Any],
    outbox: _Outbox,
    segments: list[dict[str, Any]],
    settled_now: set[int],
    merged: list[dict[str, int]],
    retracted: list[int],
    old_by_seq: dict[int, dict[str, Any]],
    policy: dict[str, Any],
    closed_reason: str,
    now: str | None = None,
    summary: tuple[str, str | None] = SUMMARY_PENDING,
    cues: list[dict[str, Any]] | None = None,
) -> None:
    """The actions of one run's segments.

    1.7.0: ``cues`` (the transcript the prompt saw) are embedded in each
    ``summarize_interview`` as ``cues``, trimmed (:func:`live.summary_cues`), because the
    summary is now written one run later, when that run's transcript may no longer hold
    the interview.

    1.4.0: ``summary`` is what an interview that becomes final here records about its
    description. ``SUMMARY_PENDING`` (a run that read the model) also emits one
    ``summarize_interview`` per final interview, after its links; the other values (a
    forced close, or summaries switched off) emit none and keep the boundary reason.
    """
    by_seq = {int(s["seq"]): s for s in segments}
    for segment in segments:
        seq = int(segment["seq"])
        entity = segment["entity"]
        if not meets_minimum(segment, policy):
            # An interview minted live under ``on_open`` that settles as something else
            # (a monologue, or below the minimum) is archived: nothing else would ever
            # close it, so it stayed ``live`` on a final hour (found on a test deployment).
            if seq in settled_now and entity.get("minted") and entity.get("status") == "live":
                outbox.add(
                    "archive_interview",
                    seq=seq,
                    entityRef={"mintKey": entity["mint_key"]},
                    reason="The live analysis no longer finds an interview here.",
                    metadata=_closing_metadata(hour, segment, closed_reason, now),
                )
                entity["status"] = "archived"
            elif (
                seq not in settled_now
                and policy["provisional"] == "on_open"
                and not entity.get("minted")
                and opens_live(segment, policy)
            ):
                # ``on_open`` mints at the first sight of a two-speaker interview rather
                # than once 60 s of it are transcribed: waiting for the minimum put the
                # live entity 176-411 s after the start on a test deployment against the 180 s
                # target. One that settles below the minimum is archived (above).
                body = _interview_entity(hour, segment, "live", None, now)
                outbox.add("upsert_interview", seq=seq, entity=body)
                entity.update({"minted": True, "mint_key": body["mintKey"], "status": "live"})
            continue
        if seq in settled_now:
            depends: list[str] = []
            final = _interview_entity(hour, segment, "final", closed_reason, now, summary)
            if entity.get("minted") and entity.get("status") == "live":
                outbox.add(
                    "close_interview",
                    seq=seq,
                    entityRef={"mintKey": entity["mint_key"]},
                    metadata=final["metadata"],
                )
            elif not entity.get("minted"):
                depends = [outbox.add("upsert_interview", seq=seq, entity=final)]
                entity.update({"minted": True, "mint_key": final["mintKey"]})
            entity["status"] = "final"
            # 1.2.0: the links, written once and closed, now that start and end are known. Under on_open too: the live interview carried none until here.
            _link_actions(hour, outbox, segment, str(entity["mint_key"]), depends)
            if summary == SUMMARY_PENDING:
                # 1.4.0: one summary per interview, when it becomes final,
                # never during the tail. ``summarize-live-interview`` fills it in and
                # rewrites this seq's upsert or close with the description.
                request = lv.summary_request(hour, segment)
                # 1.7.3: with the opening a bounded tail no longer shows.
                seg_cues = lv.with_head([segment], cues)
                embedded = lv.summary_cues(seg_cues, request) if seg_cues else []
                outbox.add(
                    "summarize_interview",
                    seq=seq,
                    entityRef={"mintKey": str(entity["mint_key"])},
                    metadata=dict(final["metadata"]),
                    request=request,
                    **({"cues": embedded} if embedded else {}),
                    **({"dependsOn": depends} if depends else {}),
                )
        elif policy["provisional"] == "on_open" and not entity.get("minted"):
            body = _interview_entity(hour, segment, "live", None, now)
            outbox.add("upsert_interview", seq=seq, entity=body)
            entity.update({"minted": True, "mint_key": body["mintKey"], "status": "live"})
    for merge in merged:
        loser = old_by_seq.get(merge["seq"]) or {}
        survivor = by_seq.get(merge["into"]) or {}
        lost_entity = loser.get("entity") or {}
        if not lost_entity.get("minted"):
            continue
        kept_entity = survivor.get("entity") or {}
        if kept_entity.get("minted"):
            closing = (
                {"metadata": _closing_metadata(hour, loser, closed_reason, now)}
                if lost_entity.get("status") == "live" and loser.get("start_ms") is not None
                else {}
            )
            outbox.add(
                "merge_interview",
                seq=merge["seq"],
                entityRef={"mintKey": lost_entity["mint_key"]},
                into={"mintKey": kept_entity["mint_key"]},
                **closing,
            )
        else:
            # The survivor has no entity yet: it takes the loser's over, so the entity a
            # reader may already have seen keeps its id.
            kept_entity.update({k: lost_entity.get(k) for k in ("minted", "mint_key", "status")})
            if survivor:
                survivor["entity"] = kept_entity
    for seq in retracted:
        lost = old_by_seq.get(seq) or {}
        lost_entity = lost.get("entity") or {}
        if lost_entity.get("minted"):
            closing = (
                {"metadata": _closing_metadata(hour, lost, closed_reason, now)}
                if lost_entity.get("status") == "live" and lost.get("start_ms") is not None
                else {}
            )
            outbox.add(
                "archive_interview",
                seq=seq,
                entityRef={"mintKey": lost_entity["mint_key"]},
                reason="The live analysis no longer finds this interview.",
                **closing,
            )


def decide_run(
    hour: dict[str, Any],
    items: Any,
    *,
    head_ms: int,
    finalize: bool,
    mode: str,
    policy_overrides: dict[str, Any] | None = None,
    voice_input: dict[str, Any] | None = None,
    lookup: Any = None,
    now: str | None = None,
    tenant_id: str = "",
    summarize: bool = True,
    live_stories: bool = False,
    stories: dict[str, Any] | None = None,
    story_policy: dict[str, Any] | None = None,
    cues: list[dict[str, Any]] | None = None,
    fusion: dict[str, Any] | None = None,
    tail_cut_ms: int | None = None,
) -> RunResult:
    """One run's reconciliation of the tail partition ``items`` into ``hour``.

    1.7.3: ``tail_cut_ms`` (``tailCutMs``, ``live-hour-advance-prepare`` 1.6.0's
    ``tail_cut_ms``) is where a bounded tail starts inside the oldest open segment; the
    partition's first part is joined back to that segment (:func:`anchor_cut`). An open
    interview of at least :data:`live.HEAD_CUES_MIN_MS` keeps its opening cues while a
    run still sees them (``head_cues``), for its summary and story excerpt once a later
    run's tail is cut; a segment drops them when it settles.

    1.6.0: ``fusion`` (:func:`apply_fusion`) decides every hour speaker after the voice tags
    and before the actions are emitted, so the participant links name the decided person;
    in ``decide`` mode the new conflicts and agreements are queued on
    ``hour.fusion.pending`` and sent only after the hour commits.

    1.5.0: ``cues`` (the transcript the prompt saw) give each interview its guest start. With ``live_stories`` in ``mode: decide``, the segments this run
    settles are assigned to the source's stories (``stories``, the stored
    ``live-source-stories/1`` document or ``None``; :func:`stories.assign`) and the result
    carries the new document and its actions in ``stories``. Shadow assigns nothing.
    With ``live_stories`` off in ``decide`` mode and a stored document, nothing is
    assigned but the hour is still recorded and the idle close runs
    (:func:`stories.record_hour`), so the source's stories still go final.

    1.4.0: ``summarize`` (``summarizeInterviews``) emits a ``summarize_interview`` for
    each interview that becomes final; off, the final metadata records
    ``summaryStatus: skipped`` with ``summaryReason: disabled``.

    1.2.0: ``lookup`` is ``collect-entities``' lookup (folded into ``hour.resolved``),
    ``now`` stamps ``lastAnalysedAt``, and ``tenant_id`` derives the lane rows' entity ids.
    ``mode: decide`` also returns the interview lane's rows for the range the run changed.

    ``voice_input`` carries the speaker step's results (``speaker_map``, ``merges``,
    ``candidates``), the cross-hour ``matches``, the prompt's ``partition_speaker_map``,
    the run's resolved ``people`` (case-folded name -> ``{entity_id}``), the
    ``tenant_id`` and the voice ``config`` thresholds; absent, speakers are window ids.
    """
    state = copy.deepcopy(hour)
    voice_input = voice_input or {}
    policy = policy_of(state, policy_overrides)
    # A finalize rewrites the whole hour's rows, as a close does: a run that committed
    # ``hour`` and then lost its lane write left rows ``live`` before the next tail, and
    # no later run's range reaches them.
    lane_from = 0 if finalize else lv.tail_start_ms(hour)
    lv.remember(state, lookup)
    k = int(policy["settle_k"])
    settled_until = int(state.get("settled_until_ms") or 0)
    next_seq = int(state.get("next_seq") or 1)

    # 1.7.4: the stretch between two parts of one interview stays inside the story gap.
    join_gap_ms = 1000 * st.policy_of(story_policy)["max_gap_seconds"]
    parts = join_across_breaks(clip(parse_partition(items, cues), settled_until), join_gap_ms)
    # Merged hour speakers fold into the stored segments too, so read them after.
    voice_summary = _voice_before(state, parts, policy, voice_input)
    segments = [s for s in state.get("segments") or [] if isinstance(s, dict)]
    settled = [s for s in segments if s.get("status") == "settled"]
    open_segs = sorted(
        (s for s in segments if s.get("status") == "open"), key=lambda s: int(s["start_ms"])
    )
    old_by_seq = {int(s["seq"]): s for s in open_segs}
    parts = anchor_cut(parts, open_segs, tail_cut_ms)

    # Steps 2-3: open segments in seq order take the earliest unclaimed part they
    # overlap, so of two parts on one segment the earlier keeps the seq (a split), and
    # of two segments on one part the lower seq survives (a merge).
    owner: dict[int, int] = {}  # part index -> the old seq it keeps
    merged: list[dict[str, int]] = []
    retracted: list[int] = []
    for old in sorted(open_segs, key=lambda s: int(s["seq"])):
        seq, o_start, o_end = int(old["seq"]), int(old["start_ms"]), int(old["end_ms"])
        overlapping = [
            (index, _overlap(part.start_ms, part.end_ms, o_start, o_end))
            for index, part in enumerate(parts)
        ]
        overlapping = [(index, size) for index, size in overlapping if size > 0]
        free = [index for index, _ in overlapping if index not in owner]
        if free:
            owner[min(free, key=lambda i: (parts[i].start_ms, i))] = seq
        elif overlapping:
            into = max(overlapping, key=lambda item: (item[1], -item[0]))[0]
            merged.append({"seq": seq, "into_part": into})
        else:
            retracted.append(seq)
    split: list[int] = []
    claimed_ranges = [(int(s["seq"]), int(s["start_ms"]), int(s["end_ms"])) for s in open_segs]
    for index, part in enumerate(parts):
        if index in owner:
            part.seq = owner[index]
            continue
        part.seq = next_seq
        next_seq += 1
        if any(
            _overlap(part.start_ms, part.end_ms, start, end) > 0 for _, start, end in claimed_ranges
        ):
            split.append(part.seq)
    for merge in merged:
        merge["into"] = parts[merge.pop("into_part")].seq

    new_open = [
        _segment(part, old_by_seq.get(part.seq), index == len(parts) - 1)
        for index, part in enumerate(parts)
    ]
    _keep_heads(new_open, cues)

    # Settle a prefix.
    settled_now: list[int] = []
    end_ms = state.get("hour_end_ms")
    if finalize:
        for segment in new_open:
            segment["status"] = "settled"
            settled_now.append(int(segment["seq"]))
        if new_open and end_ms is not None:
            new_open[-1]["end_ms"] = max(int(new_open[-1]["end_ms"]), int(end_ms))
    else:
        for index in range(len(new_open) - 1):
            segment, after = new_open[index], new_open[index + 1]
            if _waits_for_break(new_open, index, k) or _waits_for_continuation(new_open, index, k):
                break
            if after["held"] >= k or (segment["ended_flag"] and after["held"] >= k - 1):
                segment["status"] = "settled"
                settled_now.append(int(segment["seq"]))
            else:
                break
    for segment in new_open:
        if segment["status"] == "settled":
            settled_until = max(settled_until, int(segment["end_ms"]))

    segments_out = sorted(settled + new_open, key=lambda s: int(s["start_ms"]))
    _update_speakers(state, new_open, settled)

    outbox = _Outbox(state)
    closed_reason = "complete"
    summary = SUMMARY_PENDING if summarize else SUMMARY_DISABLED
    # 1.6.0: the voice tags this run makes (or revokes) come first, so the one fusion pass
    # below sees them and the links, the summaries and the committed decision all name the
    # same person. 1.5.0 tagged after the actions; only the outbox order of the
    # attach_voice_evidence actions changes (they depend on nothing).
    _voice_after(state, outbox, policy, voice_input, voice_summary, finalize)
    fused = apply_fusion(state, fusion, queue=mode == "decide")
    vectors = _voice_store(state, outbox, policy, voice_input, voice_summary, finalize)
    if mode == "decide":
        # 1.8.1: before the actions, so the titles and summaries name the card's person.
        for kind, body in lv.card_renames(state, tenant_id=tenant_id, card_sources=v.CARD_SOURCES):
            outbox.add(kind, **body)
        _reclassify_hostless(state, new_open, set(settled_now), stories)
        _emit_actions(
            state,
            outbox,
            new_open,
            set(settled_now),
            merged,
            retracted,
            old_by_seq,
            policy,
            closed_reason,
            now,
            summary,
            cues,
        )
    if mode == "decide":
        # Every decide run, not only finalize: the first live run after a shadow stretch
        # mints what the shadow settled, and finalize is the last chance.
        _mint_settled_backstop(state, outbox, settled, policy, now, summary)
    if mode == "decide":
        # Step 6, ``rename_participant``: a card that names a speaker of an interview
        # whose links are written (lv.late_card_changes).
        for kind, body in lv.late_card_changes(
            state, settled + new_open, tenant_id=tenant_id, card_sources=v.CARD_SOURCES
        ):
            outbox.add(kind, **body)

    state.update(
        {
            "segments": segments_out,
            "next_seq": next_seq,
            "settled_until_ms": settled_until,
            "processed_until_ms": max(int(state.get("processed_until_ms") or 0), int(head_ms)),
            "window_ordinal": int(state.get("window_ordinal") or 0) + 1,
            "outbox": outbox.dump(),
            "policy": {
                k_: policy[k_]
                for k_ in ("settle_k", "provisional", "speakers", "voice_persistence")
            },
        }
    )
    if finalize:
        state["status"] = "finalizing"
        state["closed_reason"] = closed_reason
        state["closed_via"] = "finalize"
    story_run = None
    if mode == "decide" and live_stories:
        settled_set = set(settled_now)
        story_run = st.assign(
            stories,
            state,
            [s for s in new_open if int(s["seq"]) in settled_set],
            story_policy,
            now or "",
            tenant_id=tenant_id,
            cues=lv.with_head([s for s in new_open if int(s["seq"]) in settled_set], cues),
            hour_status="final" if finalize else "open",
            interview_mints=_interview_mints(outbox.new),
            removed_seqs=[*retracted, *(int(m["seq"]) for m in merged)],
        )
    elif mode == "decide":
        # liveStories off on a source that has stories (review B1): assign nothing, but
        # record the hour (a finalize moves it to final) and close what went idle.
        story_run = st.record_hour(
            stories, state, story_policy, now or "", hour_status="final" if finalize else "open"
        )
    _drop_heads(state.get("segments") or [])
    result = RunResult(
        hour=state,
        actions=outbox.new,
        settled_now=settled_now,
        merged=merged,
        retracted=retracted,
        split=split,
        vectors=vectors,
        voice=voice_summary,
        stories=story_run,
        fusion=fused,
    )
    if mode == "decide":
        to_ms = int(state["processed_until_ms"])
        if finalize and end_ms is not None:
            to_ms = max(to_ms, int(end_ms))
        _lane(result, policy, lane_from, to_ms, tenant_id)
    return result


def _interview_mints(actions: list[dict[str, Any]]) -> dict[int, str]:
    """seq -> the id of this run's ``upsert_interview`` for it (the story links wait)."""
    return {
        int(a["seq"]): str(a["id"])
        for a in actions
        if a.get("kind") == "upsert_interview" and a.get("seq") is not None
    }


def _lane(result: RunResult, policy: dict[str, Any], from_ms: int, to_ms: int, tenant: str):
    if to_ms <= from_ms:
        return
    result.lane_from_ms, result.lane_to_ms = from_ms, to_ms
    result.lane_items = lv.lane_items(
        result.hour,
        from_ms,
        to_ms,
        tenant_id=tenant,
        meets_minimum=lambda segment: meets_minimum(segment, policy),
    )


def lane_of(hour: dict[str, Any], *, from_ms: int, to_ms: int, tenant_id: str) -> RunResult:
    """A run that changes nothing but re-emits the lane and the pending actions.

    For a ``finalizing`` hour (a finalize or close whose acknowledgement did not run):
    its pending actions are applied again and its lane rows rewritten as they stand.
    """
    result = RunResult(hour=copy.deepcopy(hour))
    _lane(result, policy_of(hour), from_ms, to_ms, tenant_id)
    return result


def close_run(
    hour: dict[str, Any],
    *,
    reason: str,
    mode: str,
    policy_overrides: dict[str, Any] | None = None,
    now: str | None = None,
    tenant_id: str = "",
    live_stories: bool = False,
    stories: dict[str, Any] | None = None,
    story_policy: dict[str, Any] | None = None,
    fusion: dict[str, Any] | None = None,
) -> RunResult:
    """The model-free close of an hour (``close_only``).

    1.6.0: ``fusion`` decides the hour's speakers once more before the closing links are
    written (the close reads ``speakerFaces``/``facePeople`` from the ``hour-faces``
    document, where the last ``assign`` run left them).

    1.5.0: with ``live_stories`` in ``decide`` mode the segments it settles are assigned
    to stories from their stored claims (``KEPT_FIELDS`` keeps ``story``), the checks
    unchanged, and the idle close runs. With ``live_stories``
    off and a stored document, the hour is still recorded final (:func:`stories.record_hour`).

    Settles every open segment at ``min(hour_end_ms, processed_until_ms)`` (the last
    processed point when the hour has no end, as a stalled hour has not); a segment that
    starts at or past that point is dropped (archived when it was minted under
    ``on_open``). In ``decide`` mode each interview that meets the minimum is minted
    ``final`` with ``closedReason`` and its links (an ``on_open`` one is closed); in
    ``shadow`` mode none is. ``outbox.pending`` is kept, so what an earlier run left is
    applied again. No voiceprint is selected: no audio is read. The hour is committed
    ``finalizing`` with ``closed_reason`` and ``closed_via: close_only``; the lane rows of
    the whole hour up to the close point are returned.
    """
    state = copy.deepcopy(hour)
    policy = policy_of(state, policy_overrides)
    processed = int(state.get("processed_until_ms") or 0)
    end_ms = state.get("hour_end_ms")
    close_at = processed if end_ms is None else min(int(end_ms), processed)
    segments = [s for s in state.get("segments") or [] if isinstance(s, dict)]
    settled = [s for s in segments if s.get("status") == "settled"]
    open_segs = sorted(
        (s for s in segments if s.get("status") == "open"), key=lambda s: int(s["start_ms"])
    )
    kept = [s for s in open_segs if int(s["start_ms"]) < close_at]
    dropped = [s for s in open_segs if int(s["start_ms"]) >= close_at]
    for segment in kept:
        segment["end_ms"] = min(int(segment.get("end_ms") or close_at), close_at)
    if kept:
        kept[-1]["end_ms"] = close_at
    settled_now = [int(s["seq"]) for s in kept]
    for segment in kept:
        segment["status"] = "settled"
    fused = apply_fusion(state, fusion, queue=mode == "decide")
    outbox = _Outbox(state)
    if mode == "decide":
        for kind, body in lv.card_renames(state, tenant_id=tenant_id, card_sources=v.CARD_SOURCES):
            outbox.add(kind, **body)
        _reclassify_hostless(state, kept, set(settled_now), stories)
        _emit_actions(
            state,
            outbox,
            kept,
            set(settled_now),
            [],
            [int(s["seq"]) for s in dropped],
            {int(s["seq"]): s for s in dropped},
            policy,
            reason,
            now,
            SUMMARY_NOT_RUN,
        )
        # 1.4.0: a close reads no model, so no summary is asked for; the interview keeps
        # the boundary reason and records why.
        _mint_settled_backstop(state, outbox, settled, policy, now, SUMMARY_NOT_RUN)
        # 1.6.0: a reviewer's decision (or a late card) re-points the links of interviews
        # already minted, as in decide_run, even when no segment was open.
        for kind, body in lv.late_card_changes(
            state, settled + kept, tenant_id=tenant_id, card_sources=v.CARD_SOURCES
        ):
            outbox.add(kind, **body)
    settled_until = int(state.get("settled_until_ms") or 0)
    for segment in kept:
        settled_until = max(settled_until, int(segment["end_ms"]))
    state.update(
        {
            "segments": sorted(settled + kept, key=lambda s: int(s["start_ms"])),
            "settled_until_ms": settled_until,
            "outbox": outbox.dump(),
            "status": "finalizing",
            "closed_reason": reason,
            "closed_via": "close_only",
            "closing": None,
        }
    )
    story_run = None
    if mode == "decide" and live_stories:
        story_run = st.assign(
            stories,
            state,
            kept,
            story_policy,
            now or "",
            tenant_id=tenant_id,
            hour_status="final",
            interview_mints=_interview_mints(outbox.new),
        )
    elif mode == "decide":
        # liveStories off (review B1): the close still records the hour final.
        story_run = st.record_hour(stories, state, story_policy, now or "", hour_status="final")
    _drop_heads(state.get("segments") or [])
    result = RunResult(
        hour=state,
        actions=outbox.new,
        settled_now=settled_now,
        retracted=[int(s["seq"]) for s in dropped],
        stories=story_run,
        fusion=fused,
    )
    if mode == "decide":
        # A close is rare and may follow a run that stopped before its lane write, so it
        # rewrites the whole hour's rows from state, not only the tail.
        _lane(result, policy, 0, max(close_at, processed), tenant_id)
    return result


# ---------------------------------------------------------------- readings


def reading_entries(frames: Any) -> dict[str, dict[str, Any]]:
    """Frame readings keyed ``{t_ms}:{speaker}`` for the ``readings`` document."""
    out: dict[str, dict[str, Any]] = {}
    for frame in frames if isinstance(frames, list) else []:
        if not isinstance(frame, dict):
            continue
        t_ms = parse_ms(frame.get("time"))
        speaker = str(frame.get("speaker_id") or "")
        analysis = frame.get("analysis")
        if t_ms is None or not speaker or not isinstance(analysis, dict):
            continue
        window = speaker.split("_", 1)[0] if speaker.startswith("w") else ""
        out[f"{t_ms}:{speaker}"] = {
            "t_ms": t_ms,
            "window": window,
            "local_speaker": speaker,
            "analysis": {
                key: analysis.get(key)
                for key in ("nameCard", "name", "role", "organization", "verbatimText")
                if key in analysis
            },
        }
    return out


def merge_readings(current: dict[str, Any] | None, entries: dict[str, Any], no_change: Any):
    """The ``update`` result adding ``entries`` by key: same key, same value is no change."""
    body = dict(current or {"schema": "live-hour-readings/1", "entries": {}})
    stored = dict(body.get("entries") or {})
    changed = False
    for key, value in entries.items():
        if stored.get(key) != value:
            stored[key] = value
            changed = True
    if not changed and current is not None:
        return no_change
    body["schema"] = "live-hour-readings/1"
    body["entries"] = stored
    return body


# ---------------------------------------------------------------- acknowledge


#: 1.7.4: the longest summary title an hour segment records.
MAX_TITLE_CHARS = 200


def record_titles(
    hour: dict[str, Any], actions: Any, applied_ids: list[str]
) -> tuple[dict[str, Any], list[int]]:
    """1.7.4: the titles ``summarize-live-interview`` 1.3.0 wrote, on the hour's segments.

    ``actions`` are the summarize step's actions (``pending_actions``): every applied
    ``summarize_interview`` whose result is summarized with a ``title`` sets that seq's
    ``title``, so the interview lane's rows (rewritten by the finalize) and any later
    entity write carry the title made from the whole interview. Returns the hour and the
    seqs whose title changed.
    """
    if not isinstance(actions, list):
        return hour, []
    applied = {str(a) for a in applied_ids}
    titles: dict[int, str] = {}
    for action in actions:
        if not isinstance(action, dict) or action.get("kind") != "summarize_interview":
            continue
        if str(action.get("id")) not in applied:
            continue
        result = action.get("result") if isinstance(action.get("result"), dict) else {}
        title = " ".join(str(result.get("title") or "").split())[:MAX_TITLE_CHARS]
        if result.get("status") != "summarized" or not title:
            continue
        try:
            titles[int(action.get("seq"))] = title
        except (TypeError, ValueError):
            continue
    if not titles:
        return hour, []
    out = copy.deepcopy(hour)
    changed: list[int] = []
    for segment in out.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        seq = int(segment.get("seq") or 0)
        if seq in titles and segment.get("title") != titles[seq]:
            segment["title"] = titles[seq]
            changed.append(seq)
    return out, changed


def acknowledge(
    hour: dict[str, Any],
    applied: list[str],
    failed: list[dict[str, Any]],
    *,
    now: str,
    dead_letter_after: int = 3,
    defer_final: bool = False,
    other_pending: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """Apply the apply steps' report to the outbox.

    1.7.0: with ``defer_final`` a ``finalizing`` hour that still has pending actions (or
    ``other_pending`` stories actions for it) stays ``finalizing`` and nothing moves to
    ``failed`` for being pending at final; ``finalized`` is then ``False``. The outbox's
    ``claimed`` record is dropped (the claiming run is done).

    Returns ``(hour, dead_lettered, finalized)``. Applied ids leave ``pending``; a failed
    one counts an attempt and records its error (status and code, never a payload); at
    ``dead_letter_after`` attempts it moves to ``failed`` with every pending action that
    depends on it. An hour that was ``finalizing`` is committed ``final``; an action
    still pending then cannot run again (later runs of a final hour skip), so it is
    moved to ``failed`` too.
    """
    state = copy.deepcopy(hour)
    box = state.get("outbox") or {}
    pending = [a for a in box.get("pending") or [] if isinstance(a, dict)]
    dead = list(box.get("failed") or [])
    done = {str(x) for x in applied}
    errors = {str(f.get("id")): f for f in failed if isinstance(f, dict) and f.get("id")}
    keep: list[dict[str, Any]] = []
    moved: list[dict[str, Any]] = []
    applied_actions: list[dict[str, Any]] = []
    for action in pending:
        action_id = str(action.get("id") or "")
        if action_id in done:
            applied_actions.append(action)
            continue
        error = errors.get(action_id)
        if error is not None:
            action = {
                **action,
                "attempts": int(action.get("attempts") or 0) + 1,
                "last_error": f"{error.get('status') or ''} {error.get('code') or ''}".strip(),
            }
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
    finalized = state.get("status") == "finalizing"
    if finalized and defer_final and (keep or other_pending):
        finalized = False
    if finalized:
        for action in keep:
            moved.append({**action, "last_error": action.get("last_error") or "pending_at_final",
                          "failed_at": now})  # fmt: skip
        keep = []
        state["status"] = "final"
    # 1.7.0: a dead-lettered summary keeps no embedded transcript (it never runs again,
    # and the failed list lives as long as the hour document).
    moved = [{k: x for k, x in a.items() if k != "cues"} for a in moved]
    state["outbox"] = {"seq": int(box.get("seq") or 0), "pending": keep, "failed": dead + moved}
    # Stored voiceprints that will never be bound go to hour.voice.discard, which the
    # handler deletes from the index.
    if state.get("voice") or any(a.get("kind") == "attach_voice_evidence" for a in pending):
        v.acknowledge_voice(state, applied_actions, moved, finalized=finalized)
    return state, moved, finalized


def acknowledge_stories(
    stories: dict[str, Any] | None,
    applied: list[str],
    failed: list[dict[str, Any]],
    *,
    now: str,
    dead_letter_after: int = 3,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """1.5.0: the same report applied to the stories document's outbox (``s…`` ids).

    :func:`acknowledge` reads only the hour's ``a…`` ids (any other id is not in its
    outbox); this reads only ``s…`` ids, with the same attempt and dead-letter rules, and
    closes a story whose entity was merged or removed (:func:`stories.acknowledge`).
    ``p-`` ids (best-effort proposals of ``summarize-live-interview``) are in neither.
    """
    return st.acknowledge(stories, applied, failed, now=now, dead_letter_after=dead_letter_after)
