"""``assign-hour-faces`` — who is on screen in a live hour, and faces as speaker evidence.

Person-faces (decisions U2–U6). Three steps, one node type, each
instance of ``live-hour-interviews-incremental`` 1.7.0 mapping the pipeline slot ``faces``
to the document ``hour-faces`` (written first by ``face-window-detect``):

* **``assign``** (``n_faces``, between ``n_read_lower_thirds —frames→`` and
  ``n_partition``). Passes the inbound ``frames`` data through unchanged plus
  ``faces_assign``, so ``n_partition`` reads what it read before. It retires the old
  assignment's registry share first when the document says ``retire_pending``; builds the
  hour's speaker turns from the speakers step's relabelled tail (merges applied); runs the
  co-occurrence rule per hour speaker over the whole hour; finds card + face pairs from
  the hour's name-card readings; and, under ``persistent`` only, identifies faces whose
  best crop changed, resolves qualifying faces in the face-cluster registry under the
  document's ``assignment_id``, binds via card (pairs) and via voice (faces that are
  evidence for a speaker whose voice cluster is bound), raises ``face.match`` proposals
  for identify 85–99 and records celebrity evidence. It writes ``turns``,
  ``speaker_faces``, ``face_people`` and ``card_pairs`` into the document, so a close run
  that skips this step still has them.
* **``appearances``** (``n_faces_appearances``, after the turns lane). Reads the document
  and builds the ``appearances.people`` rows for the range whose labels changed:
  ``route: write`` with the items and the slice, or ``route: skip`` with no items and no
  slice, which the following ``update-asset-metadata`` step (``skipIfEmpty: true``)
  records as a no-op. Passes its input through.
* **``seal``** (``n_faces_seal``, on the close path, before ``n_seal``). A final resolve
  of every qualifying face, then ``DELETE /entities/faces/transient-collections/{id}``,
  which deletes the hour collection and **deregisters** it (a failed delete is reaped by
  the sweeper's hour rule), then redacts the document: ``faces``, ``frame_faces``, crop
  keys and boxes go; ``assignment_id``, ``turns``, ``speaker_faces``, ``face_people``,
  ``card_pairs`` and ``sealed: true`` stay.

**Not outcome-routed.** Every step has the one output ``output`` and returns no routing
key, so the node is not in ``EXCLUSIVE_OUTPUTS``. A router there would stop the sequential
compiler from ordering ``read_lower_thirds``' fan-out (``faces``, ``names``, ``decide``):
a region holding a router is refused (PIPE_032). The ``appearances`` step's skip is an
empty item list instead, which the lane step skips (``skipIfEmpty``).

Failures: identify or registry 5xx, 429 or timeout marks that face ``degraded`` (no write,
no proposal), retried next run; an identify 4xx (422 ``FACE_CROP_UNUSABLE``) tries the
face's next usable crop and, when every crop is refused, records a scoreless answer for
that crop revision so the face still resolves; 409 ``FACES_NOT_PERSISTENT`` downgrades the
run to ``hour_only``; 503 ``FACE_CLUSTER_BUSY`` is retried 3 times, then the face is
deferred. None of these fails the window run.

**1.0.1: the same calls, made concurrently.** The identify calls and the ``face.match``
proposals run on a pool and are applied in face order; celebrity evidence and the human
decisions read start in the background once identify has answered, off the resolve, labels
and bind calls' critical path, and are collected before anything reads them. The calls,
their inputs and every result are 1.0.0's.

**1.0.3: the final resolve in batches.** The seal step's final resolve sent every
qualifying face (up to 30) in one request, which ran past the entities API's 35 s limit
(HTTP 504) on a test deployment. It now sends at most five resolving faces per request
(``seal.final_resolve_batches``), one after another inside a 180 s budget; a failed batch
is logged and the others still resolve. The output's ``faces_seal.resolve_batches`` counts
them. The window steps are 1.0.2's.

**Leaving persistent.** The cached registry view (global face ids, numbers, bound persons),
the identify answers and the celebrity votes are applied only while the run is
``persistent``. A run that is not drops them from the document, so after a tenant leaves
``persistent`` (and the registry is purged, U1) the hour publishes no purged global face
id and no face-derived person.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import appearances  # noqa: E402
import cards  # noqa: E402
import celebrity  # noqa: E402
import cooccurrence  # noqa: E402
import seal as seal_rules  # noqa: E402
from entities_client import EntitiesClient, EntitiesError, FacesRefused  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

STEPS = ("assign", "appearances", "seal")
SLOT = "faces"
NAMESPACE = "appearances.people"
DEFAULT_POLICY_REF = "live-hour-interviews"
DEFAULT_INTERVAL_MS = 2000
IDENTIFY_ACCEPT = 99.0
IDENTIFY_REVIEW = 85.0
MIN_USABLE_CROPS = 3
MIN_RESOLVE_SCREEN_MS = 4000
MAX_RESOLVE = 30
MAX_FACES_PER_CALL = 200
MAX_FRAMES_PER_FACE = 2000
MAX_COOCCURRING = 2000
#: Turns within this gap of the same speaker are one turn.
TURN_JOIN_MS = 1500
#: 1.0.2: hour speaker name sources whose person a name card of the same name resolves to.
CARD_PERSON_SOURCES = ("own_turn", "confirmed", "voice_match")
#: 1.0.1: identify and face.match calls in flight at once.
ENTITIES_CONCURRENCY = 6
#: 1.0.1: RecognizeCelebrities calls in flight at once.
CELEBRITY_CONCURRENCY = 8

STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"


# ---------------------------------------------------------------- small helpers


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return "" if "{{" in text else text


def _json(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text or "{{" in text or text == "null":
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None
    return value


def _int(value: Any) -> int | None:
    value = _json(value)
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _seconds(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    total = 0.0
    try:
        for part in str(value).split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return None
    return total


def _fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def _usable(crop: dict[str, Any]) -> bool:
    quality = crop.get("quality") or {}
    if quality.get("heightPx") is not None and float(quality["heightPx"]) < 80.0:
        return False
    if quality.get("yaw") is not None and abs(float(quality["yaw"])) > 35.0:
        return False
    return not (quality.get("sharpness") is not None and float(quality["sharpness"]) < 40.0)


def _interval_ms(config: dict[str, Any]) -> int:
    try:
        return int(round(float(config.get("intervalSeconds") or 2) * 1000)) or DEFAULT_INTERVAL_MS
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_MS


def _hour_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    hour = _text(config.get("hourAssetId")) or _text(data.get("hour_asset_id"))
    if not hour:
        raise NodePermanentError("assign-hour-faces: hourAssetId is required")
    return hour


# ---------------------------------------------------------------- turns


def tail_turns(transcript: Any) -> tuple[int | None, dict[str, list[list[int]]]]:
    """``(tail start ms, {H: [[start, end]…]})`` from the speakers step's relabelled tail."""
    rows = _json(transcript)
    if isinstance(rows, dict):
        rows = rows.get("cues") or rows.get("items")
    if not isinstance(rows, list):
        return None, {}
    segments: list[tuple[int, int, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        start = _seconds(row.get("start_time", row.get("start")))
        end = _seconds(row.get("end_time", row.get("end")))
        speaker = _text(row.get("speaker_id") or row.get("speaker"))
        if start is None or end is None or not speaker or end <= start:
            continue
        segments.append((int(start * 1000), int(end * 1000), speaker))
    if not segments:
        return None, {}
    segments.sort()
    out: dict[str, list[list[int]]] = {}
    last: tuple[str, list[int]] | None = None
    for start, end, speaker in segments:
        if last is not None and last[0] == speaker and start - last[1][1] <= TURN_JOIN_MS:
            last[1][1] = max(last[1][1], end)
            continue
        span = [start, end]
        out.setdefault(speaker, []).append(span)
        last = (speaker, span)
    return segments[0][0], out


def merge_turns(
    stored: dict[str, list[list[int]]],
    tail_start: int | None,
    tail: dict[str, list[list[int]]],
    merges: Any,
) -> dict[str, list[list[int]]]:
    """The hour's turns: stored turns before the tail, the tail, the speakers' merges applied."""
    renames: dict[str, str] = {}
    for merge in _json(merges) or []:
        if isinstance(merge, dict) and merge.get("from") and merge.get("into"):
            renames[str(merge["from"])] = str(merge["into"])

    def final(speaker: str) -> str:
        seen = set()
        while speaker in renames and speaker not in seen:
            seen.add(speaker)
            speaker = renames[speaker]
        return speaker

    out: dict[str, list[list[int]]] = {}
    for speaker, spans in (stored or {}).items():
        for start, end in spans:
            if tail_start is not None and int(start) >= tail_start:
                continue
            out.setdefault(final(speaker), []).append([int(start), int(end)])
    for speaker, spans in (tail or {}).items():
        for start, end in spans:
            out.setdefault(final(speaker), []).append([int(start), int(end)])
    return {k: sorted(v) for k, v in sorted(out.items())}


def turn_list(turns: dict[str, list[list[int]]]) -> list[cooccurrence.Turn]:
    return sorted(
        (
            cooccurrence.Turn(speaker, int(a), int(b))
            for speaker, spans in turns.items()
            for a, b in spans
        ),
        key=lambda t: (t.start_ms, t.speaker),
    )


def sampled_frames(frame_faces: dict[str, dict[str, float]]) -> list[tuple[int, dict[str, float]]]:
    return sorted(
        (int(t), {f: float(a) for f, a in (faces or {}).items()})
        for t, faces in frame_faces.items()
    )


def _cooccurring(frame_faces: dict[str, dict[str, float]], known: set[str]) -> list[list[str]]:
    pairs: set[tuple[str, str]] = set()
    for faces in frame_faces.values():
        names = sorted(f for f in faces if f in known)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                pairs.add((a, b))
    return [list(p) for p in sorted(pairs)][:MAX_COOCCURRING]


def _grid_indexes(frames: list[list[int]], interval_ms: int) -> list[int]:
    out: list[int] = []
    for first, last in frames or []:
        out.extend(range(int(first) // interval_ms, int(last) // interval_ms + 1))
        if len(out) >= MAX_FRAMES_PER_FACE:
            break
    return sorted(set(out))[:MAX_FRAMES_PER_FACE]


def _hour_names(hour: dict[str, Any]) -> tuple[dict[str, str], set[str]]:
    """``({folded card/confirmed/voice-matched name: personId}, {folded card and spoken names})``.

    1.0.2: a speaker the hour named by voice match (``voice_match``: its voice cluster is
    bound to the person) counts too. The map is read by card name only, so a voice-matched
    record is used only where a name card printed that same name: the card is the
    evidence, the record is how the hour resolved the name to a person. 1.0.0 took only
    ``own_turn`` and ``confirmed``, so a returning guest whose voice the hour recognised
    was never card-enrolled again (a test deployment: a guest's face removed, then carded again in a
    later hour, stayed unenrolled).
    """
    persons: dict[str, str] = {}
    names: set[str] = set()
    for record in (hour.get("speakers") or {}).values():
        if not isinstance(record, dict):
            continue
        name = _fold(record.get("name"))
        if not name:
            continue
        names.add(name)
        if record.get("entity_id") and record.get("name_source") in CARD_PERSON_SOURCES:
            persons.setdefault(name, str(record["entity_id"]))
    return persons, names


def _output(data: dict[str, Any], key: str, value: dict[str, Any]) -> NodeOutput:
    return NodeOutput(data={**data, key: value})


# ---------------------------------------------------------------- assign


def _blank_assign(mode: str | None = None) -> dict[str, Any]:
    return {
        "status": STATUS_SKIPPED,
        "reason": None,
        "mode": mode,
        "registry": False,
        "assignment_id": None,
        "speaker_faces": {},
        "face_people": {},
        "card_pairs": [],
        "cooccurrence": {},
        "cooccurrence_constants": dict(cooccurrence.CONSTANTS),
        "degraded": [],
        "proposals": [],
        "calls": {},
    }


def _assign(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any) -> NodeOutput:  # noqa: C901, PLR0912, PLR0915
    started = time.monotonic()
    hour_id = _hour_id(config, data)
    interval_ms = _interval_ms(config)
    policy = _text(config.get("policyRef")) or DEFAULT_POLICY_REF
    client = EntitiesClient(ctx, f"faces/{policy}@v1")
    out = _blank_assign()

    def done(status: str, reason: str | None = None) -> NodeOutput:
        out["status"], out["reason"] = status, reason
        out["calls"] = {
            **client.calls,
            **out.get("calls", {}),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
        return _output(data, "faces_assign", out)

    try:
        mode = client.face_mode()
    except (EntitiesError, FacesRefused):
        log.warning("assign-hour-faces: the face switch could not be read; passing through")
        return done(STATUS_SKIPPED, "settings_unavailable")
    out["mode"] = mode
    if mode == "off":
        return done(STATUS_SKIPPED, "faces_off")
    scope = ctx.state.pipeline()
    stored = scope.get(SLOT)
    doc = dict(stored.value) if stored is not None and stored.value else {}
    if not doc.get("assignment_id"):
        return done(STATUS_SKIPPED, "no_faces")
    if doc.get("sealed"):
        return done(STATUS_SKIPPED, "sealed")
    assignment_id = str(doc["assignment_id"])
    out["assignment_id"] = assignment_id
    persistent = mode == "persistent"
    hour_doc = scope.get("hour")
    hour = dict(hour_doc.value) if hour_doc is not None and hour_doc.value else {}

    # 1. Retire the old assignment's share first.
    registry = persistent
    retire_cleared = False
    if persistent and doc.get("retire_pending"):
        try:
            client.retire(hour_id, assignment_id)
            retire_cleared = True
        except FacesRefused:
            persistent = registry = False
        except EntitiesError as exc:
            log.warning(
                "assign-hour-faces: retire failed; the registry waits for the next run",
                extra={"status": exc.status},
            )
            registry = False
            out["reason"] = "retire_failed"

    # 2. Turns, the co-occurrence rule, card pairs.
    tail_start, tail = tail_turns(config.get("transcript"))
    turns = merge_turns(doc.get("turns") or {}, tail_start, tail, config.get("speakerMerges"))
    turn_objs = turn_list(turns)
    frame_faces = doc.get("frame_faces") or {}
    frames = sampled_frames(frame_faces)
    rule = cooccurrence.evidence(turn_objs, frames)
    readings = cards.merge_readings(
        doc.get("card_readings") or [], cards.readings(data.get("frames") or [])
    )
    pairs = cards.pairs(readings, turn_objs, frame_faces, interval_ms)
    faces = doc.get("faces") or {}
    card_persons, hour_names = _hour_names(hour)
    hour_names |= {_fold(r["name"]) for r in readings}

    decisions = {f: appearances.FaceDecision(face=f, persistent=persistent) for f in faces}
    for pair in pairs:
        decision = decisions.get(pair.face)
        if decision is not None:
            decision.card_name = pair.name
            decision.card_person = card_persons.get(_fold(pair.name), "")
    identify_state = dict(doc.get("identify") or {})
    registry_state = dict(doc.get("registry") or {})
    celebrity_state = dict(doc.get("celebrity") or {})
    #: 1.0.1: each asked crop's RecognizeCelebrities matches, by crop key (until the seal).
    celebrity_crops = dict(doc.get("celebrity_crops") or {})
    degraded: list[str] = []
    proposals: list[str] = []
    calls = {"identify": 0, "recognize_celebrities": 0}

    # 3. persistent: identify, resolve, bind, face.match, celebrity evidence.
    # 1.0.1: the identify calls run on a pool and are applied in face order, as before.
    if persistent:
        todo: list[tuple[str, list[dict[str, Any]], int]] = []
        for face, entry in sorted(faces.items()):
            crops = [c for c in entry.get("best_crops") or [] if _usable(c)]
            rev = int(entry.get("crop_rev") or 0)
            known = identify_state.get(face) or {}
            if len(crops) < MIN_USABLE_CROPS or int(known.get("rev", -1)) == rev:
                continue
            todo.append((face, crops, rev))

        def identify_one(item: tuple[str, list[dict[str, Any]], int]) -> tuple[Any, bool, bool]:
            _face, crops, _rev = item
            for crop in crops[:MIN_USABLE_CROPS]:
                try:
                    return client.identify(crop["key"]), False, False
                except FacesRefused:
                    return None, True, False
                except EntitiesError as exc:
                    if exc.transient:
                        return None, False, True
                    # A 4xx (422 FACE_CROP_UNUSABLE: no face, or two, in a padded
                    # two-shot crop) is final for that crop; try the next one.
                    continue
            return None, False, False

        with ThreadPoolExecutor(max_workers=ENTITIES_CONCURRENCY) as pool:
            answers = list(pool.map(identify_one, todo))
        calls["identify"] += len(todo)
        for (face, _crops, rev), (candidates, refused, transient) in zip(
            todo, answers, strict=True
        ):
            if refused:
                persistent = registry = False
                break
            if transient:
                degraded.append(face)
                continue
            # Every crop refused with a 4xx: record a scoreless answer for this crop
            # revision so the face is not re-identified each run and still resolves.
            top = max(candidates or [], key=lambda c: float(c.get("similarity") or 0), default=None)
            found = {"rev": rev, "personId": "", "name": "", "score": 0.0, "candidate": ""}
            if top is not None:
                score = float(top.get("similarity") or 0)
                found["score"] = round(score, 2)
                if score >= IDENTIFY_ACCEPT:
                    found["personId"] = str(top.get("entityId") or "")
                    found["name"] = str(top.get("name") or "")
                elif score >= IDENTIFY_REVIEW:
                    found["candidate"] = str(top.get("entityId") or "")
                    found["propose"] = True
            identify_state[face] = found
        for face, found in identify_state.items():
            decision = decisions.get(face)
            if decision is not None and found.get("personId"):
                decision.identify_person = str(found["personId"])
                decision.identify_name = str(found.get("name") or "")
                decision.identify_score = float(found.get("score") or 0)

    # Celebrity evidence (never names, only marks a face corroborated) needs only the
    # identify answers, so 1.0.1 starts it here, off the registry calls' critical path,
    # and collects it before the face.match proposals that read it.
    bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    background = ThreadPoolExecutor(max_workers=2)
    celebrity_job = None
    if persistent and celebrity.enabled(config.get("celebrityEvidence")) and bucket:
        celebrity_todo: list[tuple[str, int, list[dict[str, Any]]]] = []
        budget = celebrity.MAX_FACES_PER_RUN
        for face, entry in sorted(faces.items(), key=lambda kv: -int(kv[1].get("screen_ms") or 0)):
            decision = decisions.get(face)
            if budget <= 0 or decision is None or decision.card_name or decision.identify_person:
                continue
            rev = int(entry.get("crop_rev") or 0)
            if int((celebrity_state.get(face) or {}).get("rev", -1)) == rev or not entry.get(
                "best_crops"
            ):
                continue
            budget -= 1
            celebrity_todo.append((face, rev, list(entry["best_crops"])))
        if celebrity_todo:
            celebrity_job = background.submit(
                _recognize_all, _rekognition(ctx), bucket, celebrity_todo, dict(celebrity_crops)
            )
    # Human decisions under this hour's faces assignment: a read nothing below changes.
    humans_job = (
        background.submit(client.human_decisions, hour_id, [assignment_id]) if persistent else None
    )

    def collect_celebrity() -> None:
        nonlocal celebrity_job
        if celebrity_job is None:
            return
        votes, fresh, made = celebrity_job.result()
        calls["recognize_celebrities"] += made
        celebrity_crops.update(fresh)
        for face, rev, vote in votes:
            celebrity_state[face] = {**vote, "rev": rev}
        celebrity_job = None

    if persistent and registry and faces:
        ranked = sorted(faces.items(), key=lambda kv: -int(kv[1].get("screen_ms") or 0))[
            :MAX_FACES_PER_CALL
        ]
        body_faces: list[dict[str, Any]] = []
        resolving = 0
        for face, entry in ranked:
            frames_idx = _grid_indexes(entry.get("frames") or [], interval_ms)
            if not frames_idx:
                continue
            item: dict[str, Any] = {"faceId": face, "frames": frames_idx}
            crops = [c for c in entry.get("best_crops") or [] if _usable(c)]
            rev = int(entry.get("crop_rev") or 0)
            prior = registry_state.get(face) or {}
            qualifies = (
                len(crops) >= MIN_USABLE_CROPS
                and int(entry.get("screen_ms") or 0) >= MIN_RESOLVE_SCREEN_MS
                and face not in degraded
                and (int(prior.get("rev", -1)) != rev or prior.get("status") == "deferred")
            )
            if qualifies and resolving < MAX_RESOLVE:
                resolving += 1
                item.update(
                    resolve=True,
                    crops=[
                        {k: c[k] for k in ("key", "frameTimeMs", "box", "quality") if k in c}
                        for c in crops[:3]
                    ],
                    screenMs=min(int(entry.get("screen_ms") or 0), 7_200_000),
                )
                decision = decisions.get(face)
                if decision is not None and decision.card_name:
                    item["identity"] = {
                        "name": decision.card_name[:256],
                        "nameSource": "card",
                        **({"personId": decision.card_person} if decision.card_person else {}),
                    }
            body_faces.append(item)
        if resolving:
            try:
                resolved = client.resolve(
                    {
                        "scopeAssetId": hour_id,
                        "sourceAssetId": _text(config.get("sourceAssetId")) or hour_id,
                        "assignmentId": assignment_id,
                        "faces": body_faces,
                        "cooccurring": _cooccurring(frame_faces, {f["faceId"] for f in body_faces}),
                    }
                )
                for result in resolved.get("faces") or []:
                    face = str(result.get("faceId") or "")
                    if face not in faces:
                        continue
                    registry_state[face] = {
                        "rev": int(faces[face].get("crop_rev") or 0),
                        "status": str(result.get("status") or ""),
                        "globalFaceId": str(result.get("globalFaceId") or ""),
                        "number": int(result.get("number") or 0),
                        "personId": str(result.get("personId") or ""),
                        "personName": str(result.get("personName") or ""),
                        "boundVia": str(result.get("boundVia") or ""),
                    }
                    proposals.extend(str(p) for p in result.get("proposalIds") or [])
            except FacesRefused:
                persistent = registry = False
            except EntitiesError as exc:
                log.warning(
                    "assign-hour-faces: registry resolve failed", extra={"status": exc.status}
                )
                degraded.extend(f["faceId"] for f in body_faces if f.get("resolve"))
        if persistent and registry:
            # Labels: the registry's current view (merges, reviewer binds) for this hour.
            try:
                labels = client.face_labels(hour_id, [])
                for key, label in (labels.get("faces") or {}).items():
                    assignment, _, face = str(key).partition("/")
                    if (
                        assignment != assignment_id
                        or face not in faces
                        or not isinstance(label, dict)
                    ):
                        continue
                    state = registry_state.setdefault(face, {"rev": -1})
                    for name in ("globalFaceId", "number", "personId", "personName", "boundVia"):
                        if label.get(name) is not None:
                            state[name] = label[name]
            except (EntitiesError, FacesRefused):
                log.warning(
                    "assign-hour-faces: face labels not read; the registry view is last run's"
                )
            bindings: list[dict[str, Any]] = []
            for pair in pairs:
                decision = decisions.get(pair.face)
                bound = registry_state.get(pair.face) or {}
                if decision is None or not decision.card_person or not bound.get("globalFaceId"):
                    continue
                if pair.face in degraded or bound.get("personId") == decision.card_person:
                    continue
                bindings.append(
                    {"faceId": pair.face, "personId": decision.card_person, "via": "card",
                     "evidence": {"scopeAssetId": hour_id, "cardFrames": pair.frames, "speaker": pair.speaker}}
                )  # fmt: skip
            voice_persons = {
                str(h): str((v or {}).get("personId") or "")
                for h, v in (_json(config.get("globalSpeakers")) or {}).items()
                if isinstance(v, dict) and v.get("personId")
            }
            carded = {b["faceId"] for b in bindings}
            for speaker, found in rule.items():
                person = voice_persons.get(speaker)
                bound = registry_state.get(found.face) or {}
                if not person or not found.face or found.face in carded or found.face in degraded:
                    continue
                if not bound.get("globalFaceId") or bound.get("personId"):
                    continue
                bindings.append(
                    {"faceId": found.face, "personId": person, "via": "voice",
                     "evidence": {"scopeAssetId": hour_id, "speaker": speaker, "turns": found.dominant_turns}}
                )  # fmt: skip
            if bindings:
                try:
                    bound = client.bind(hour_id, assignment_id, bindings[:50])
                    proposals.extend(str(p) for p in bound.get("proposalIds") or [])
                    for row in bound.get("bound") or []:
                        face = str(row.get("faceId") or "")
                        if face in registry_state:
                            registry_state[face]["personId"] = str(row.get("personId") or "")
                            registry_state[face]["boundVia"] = str(
                                row.get("via") or row.get("boundVia") or ""
                            )
                except FacesRefused:
                    persistent = registry = False
                except EntitiesError:
                    degraded.extend(b["faceId"] for b in bindings)
            collect_celebrity()
            proposing = [
                (face, found)
                for face, found in identify_state.items()
                if found.get("propose") and found.get("candidate") and face not in degraded
            ]

            def propose(item: tuple[str, dict[str, Any]]) -> tuple[str, str]:
                face, found = item
                try:
                    pid = client.face_match(
                        {
                            "scopeAssetId": hour_id,
                            "assignmentId": assignment_id,
                            "faceId": face,
                            "candidatePersonId": found["candidate"],
                            "similarity": float(found["score"]),
                            "crops": [
                                {
                                    k: c[k]
                                    for k in ("key", "frameTimeMs", "box", "quality")
                                    if k in c
                                }
                                for c in (faces.get(face) or {}).get("best_crops") or []
                            ][:3],
                            "corroborated": celebrity.corroborated(
                                celebrity_state.get(face), hour_names
                            ),
                        }
                    )
                except FacesRefused:
                    return "refused", ""
                except EntitiesError:
                    return "error", ""
                return "ok", pid

            # 1.0.1: the proposals are independent writes, raised on a pool; applied in
            # the same order, a refusal still stops the proposals after it.
            with ThreadPoolExecutor(max_workers=ENTITIES_CONCURRENCY) as pool:
                raised_now = list(pool.map(propose, proposing))
            for (face, found), (result, pid) in zip(proposing, raised_now, strict=True):
                if result == "refused":
                    break
                if result == "error":
                    degraded.append(face)
                    continue
                found["propose"] = False
                if pid:
                    proposals.append(pid)

    collect_celebrity()
    if not persistent:
        # Not persistent (or downgraded by a 409 this run): the registry, identify and
        # celebrity caches belong to a mode the tenant has left; none of them may name
        # or number a face, and ``write`` drops them from the document.
        registry_state, identify_state, celebrity_state = {}, {}, {}
        celebrity_crops = {}
        for decision in decisions.values():
            decision.persistent = False
            decision.identify_person = decision.identify_name = ""
            decision.identify_score = 0.0
    for face, state in registry_state.items():
        decision = decisions.get(face)
        if decision is None:
            continue
        decision.global_face_id = str(state.get("globalFaceId") or "")
        decision.number = int(state.get("number") or 0)
        decision.bound_person = str(state.get("personId") or "")
        decision.bound_name = str(state.get("personName") or "")
        decision.bound_via = str(state.get("boundVia") or "")

    # Human decisions under this hour's faces assignment (read in the background above).
    humans: dict[str, str] = {}
    if persistent and humans_job is not None:
        try:
            humans = humans_job.result()
        except (EntitiesError, FacesRefused):
            log.warning("assign-hour-faces: human decisions not read")
    background.shutdown(wait=True)
    for decision in decisions.values():
        decision.human = humans.get(f"{assignment_id}/{decision.face}", "")

    # 4. The decided people and the speaker evidence.
    face_people: dict[str, dict[str, Any]] = {}
    raised = dict(doc.get("conflicts_raised") or {})
    for face, decision in sorted(decisions.items()):
        person, name, source = decision.decide()
        entry: dict[str, Any] = {
            "globalFaceId": decision.global_face_id or None,
            "personId": person or None,
            "nameSource": source,
            "label": None if person else name,
            "confidence": decision.confidence(source) or None,
            "basis": decision.basis,
            "number": decision.number or None,
            "celebrity": celebrity_state.get(face),
            "corroborated": celebrity.corroborated(celebrity_state.get(face), hour_names),
            "degraded": face in degraded,
        }
        face_people[face] = entry
        if persistent and person and decision.conflicts:
            key = ",".join([person, *decision.conflicts])
            if raised.get(face) == key:
                continue
            try:
                pid = client.conflict(
                    {
                        "scopeAssetId": hour_id,
                        "assignmentId": assignment_id,
                        "subject": face,
                        "personIds": [person, *decision.conflicts][:4],
                        "basis": {person: "on_screen_precedence"},
                    }
                )
                raised[face] = key
                if pid:
                    proposals.append(pid)
            except (EntitiesError, FacesRefused):
                degraded.append(face)

    speaker_faces: dict[str, dict[str, Any]] = {}
    for speaker, found in sorted(rule.items()):
        if not found.face:
            continue
        person = face_people.get(found.face) or {}
        speaker_faces[speaker] = {
            "faceId": found.face,
            "globalFaceId": person.get("globalFaceId"),
            "personId": person.get("personId"),
            "basis": person.get("basis"),
            "ratio": round(found.dominant_turns / found.counting_turns, 4)
            if found.counting_turns
            else 0.0,
            "turns": found.dominant_turns,
        }
    card_pairs = [
        {"speaker": p.speaker, "name": p.name, "faceId": p.face, "frames": p.frames} for p in pairs
    ]

    # The cache keeps only crops that are still some face's best crops, so it stays bounded.
    live_keys = {
        str(c.get("key")) for entry in faces.values() for c in entry.get("best_crops") or []
    }
    kept_crops = {k: v for k, v in celebrity_crops.items() if k in live_keys}

    def write(current: dict[str, Any] | None) -> dict[str, Any]:
        base = dict(current or {})
        if base.get("assignment_id") != assignment_id:
            # The detector reset the hour meanwhile: this run's conclusions are void.
            return base
        base.update(
            {
                "turns": turns,
                "speaker_faces": speaker_faces,
                "face_people": face_people,
                "card_pairs": card_pairs,
                "card_readings": readings,
                "conflicts_raised": raised,
            }
        )
        if persistent:
            base.update(
                {
                    "identify": identify_state,
                    "registry": registry_state,
                    "celebrity": celebrity_state,
                    "celebrity_crops": kept_crops,
                }
            )
        else:
            for key in ("identify", "registry", "celebrity", "celebrity_crops"):
                base.pop(key, None)
        if retire_cleared:
            base["retire_pending"] = False
        return base

    scope.update(SLOT, write)
    out.update(
        {
            "mode": mode,
            "registry": bool(persistent and registry),
            "speaker_faces": speaker_faces,
            "face_people": face_people,
            "card_pairs": card_pairs,
            "cooccurrence": {s: e.as_row() for s, e in sorted(rule.items())},
            "degraded": sorted(set(degraded)),
            "proposals": proposals,
            "calls": calls,
        }
    )
    log.info(
        "assign-hour-faces: assigned",
        extra={"faces": len(faces), "speaker_faces": len(speaker_faces), "pairs": len(card_pairs)},
    )
    return done(STATUS_DONE, out.get("reason"))


def _rekognition(ctx: NodeContext) -> Any:
    injected = getattr(ctx, "rekognition", None)
    if injected is not None:
        return injected
    import boto3  # noqa: PLC0415
    from botocore.config import Config  # noqa: PLC0415

    # 1.0.1: one connection per concurrent RecognizeCelebrities call.
    return boto3.client("rekognition", config=Config(max_pool_connections=CELEBRITY_CONCURRENCY))


def _recognize_all(
    rekognition: Any,
    bucket: str,
    todo: list[tuple[str, int, list[dict[str, Any]]]],
    cache: dict[str, list[list[Any]]],
) -> tuple[list[tuple[str, int, dict[str, Any]]], dict[str, list[list[Any]]], int]:
    """``([(face, rev, vote)], new cache entries, calls)``, in ``todo`` order (1.0.1).

    A crop already asked in this hour is not asked again: ``RecognizeCelebrities`` answers
    the same image the same way, so a face whose best crops changed by one crop costs one
    call rather than one per crop. Every new crop's call runs on one pool.
    """
    keys = list(
        dict.fromkeys(
            str(crop["key"])
            for _f, _r, crops in todo
            for crop in crops[: celebrity.MAX_CROPS_PER_FACE]
            if str(crop["key"]) not in cache
        )
    )
    with ThreadPoolExecutor(max_workers=CELEBRITY_CONCURRENCY) as pool:
        answers = list(
            pool.map(lambda key: celebrity.recognize_one(rekognition, bucket, {"key": key}), keys)
        )
    fresh = {
        key: matches for key, matches in zip(keys, answers, strict=True) if matches is not None
    }
    known = {**cache, **fresh}
    out = [
        (
            face,
            rev,
            celebrity.vote_of(
                [known.get(str(c["key"])) for c in crops[: celebrity.MAX_CROPS_PER_FACE]]
            ),
        )
        for face, rev, crops in todo
    ]
    return out, fresh, len(keys)


# ---------------------------------------------------------------- appearances


def _appearances(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any
) -> NodeOutput:
    hour_id = _hour_id(config, data)
    interval_ms = _interval_ms(config)
    out: dict[str, Any] = {
        "step": "appearances",
        "route": "skip",
        "reason": None,
        "hour_asset_id": hour_id,
        "items": [],
        "rows": 0,
        "slice_start_seconds": None,
        "slice_end_seconds": None,
    }

    def skip(reason: str) -> NodeOutput:
        out["reason"] = reason
        return NodeOutput(data={**data, **out})

    if _json(config.get("shadow")) in (True, "true", "True"):
        return skip("shadow")
    stored = ctx.state.pipeline().get(SLOT)
    doc = dict(stored.value) if stored is not None and stored.value else {}
    if not doc.get("assignment_id"):
        return skip("no_faces")
    to_ms = _int(config.get("headMs"))
    if to_ms is None:
        to_ms = _int(config.get("closeHeadMs"))
    if to_ms is None:
        to_ms = int(doc.get("covered_until_ms") or 0)
    to_ms = (
        min(to_ms, int(doc.get("covered_until_ms") or to_ms))
        if doc.get("covered_until_ms")
        else to_ms
    )
    if to_ms <= 0:
        return skip("no_range")
    # The hour's on-screen decisions, made by reconcile-live-partition
    # 1.6.0's decide after this run's assign step, name the rows first.
    hour_doc = ctx.state.pipeline().get("hour")
    hour = hour_doc.value if hour_doc is not None and isinstance(hour_doc.value, dict) else {}
    desired = appearances.desired_rows(
        doc.get("faces") or {},
        doc.get("face_people") or {},
        assignment_id=str(doc["assignment_id"]),
        interval_ms=interval_ms,
        to_ms=to_ms,
        decided=((hour.get("fusion") or {}).get("faces") or {}),
    )
    existing = appearances.existing_rows(
        ctx.assets.list_segments(hour_id, NAMESPACE, from_ms=0, to_ms=max(to_ms, 1))
    )
    route, result = appearances.diff_slice(desired, existing)
    out["rows"] = len(desired)
    if route == "skip":
        return skip(result["reason"])
    out.update(
        {
            "route": "write",
            "reason": "changed",
            "items": [appearances.lane_item(r) for r in result["items"]],
            "slice_start_seconds": round(result["from_ms"] / 1000.0, 3),
            "slice_end_seconds": round(result["to_ms"] / 1000.0, 3),
        }
    )
    log.info("assign-hour-faces: appearance rows to write", extra={"items": len(out["items"])})
    return NodeOutput(data={**data, **out})


# ---------------------------------------------------------------- seal

#: 1.0.3: how long the final resolve's batches may run (the step's Lambda limit is 300 s).
FINAL_RESOLVE_BUDGET_SECONDS = 180


def _seal(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any) -> NodeOutput:
    hour_id = _hour_id(config, data)
    interval_ms = _interval_ms(config)
    policy = _text(config.get("policyRef")) or DEFAULT_POLICY_REF
    client = EntitiesClient(ctx, f"faces/{policy}@v1")
    result: dict[str, Any] = {
        "status": STATUS_SKIPPED,
        "reason": None,
        "resolved": 0,
        "collection_deleted": False,
    }
    scope = ctx.state.pipeline()
    stored = scope.get(SLOT)
    doc = dict(stored.value) if stored is not None and stored.value else {}

    def done(status: str, reason: str | None = None) -> NodeOutput:
        result["status"], result["reason"] = status, reason
        result["calls"] = dict(client.calls)
        return NodeOutput(data={**data, "faces_seal": result})

    if not doc.get("assignment_id"):
        return done(STATUS_SKIPPED, "no_faces")
    if doc.get("sealed"):
        return done(STATUS_SKIPPED, "sealed")
    try:
        mode = client.face_mode()
    except (EntitiesError, FacesRefused):
        mode = "unknown"
    faces = doc.get("faces") or {}
    assignment_id = str(doc["assignment_id"])
    if mode == "persistent" and faces and not doc.get("retire_pending"):
        body = seal_rules.final_resolve_body(
            faces,
            doc.get("frame_faces") or {},
            hour_id=hour_id,
            source_asset_id=_text(config.get("sourceAssetId")) or hour_id,
            assignment_id=assignment_id,
            interval_ms=interval_ms,
            card_pairs=doc.get("card_pairs") or [],
        )
        # 1.0.3: in batches, so no request runs past the entities API's limit; a failed
        # batch is logged and the rest still resolve, inside the step's budget.
        batches = seal_rules.final_resolve_batches(body)
        deadline = time.monotonic() + FINAL_RESOLVE_BUDGET_SECONDS
        failed = skipped = 0
        for index, batch in enumerate(batches):
            if time.monotonic() >= deadline:
                skipped = len(batches) - index
                log.warning(
                    "assign-hour-faces: the final resolve ran out of time",
                    extra={"batches_left": skipped, "batches": len(batches)},
                )
                break
            try:
                resolved = client.resolve(batch)
                result["resolved"] += len(resolved.get("faces") or [])
            except FacesRefused as exc:
                log.warning(
                    "assign-hour-faces: the final resolve failed", extra={"error": str(exc)}
                )
                failed += len(batches) - index
                break
            except EntitiesError as exc:
                failed += 1
                log.warning(
                    "assign-hour-faces: a final resolve batch failed",
                    extra={"error": str(exc), "batch": index + 1, "batches": len(batches)},
                )
        if batches:
            result["resolve_batches"] = {
                "total": len(batches),
                "failed": failed,
                "skipped": skipped,
            }
    collection_id = str(doc.get("collection_id") or "")
    if collection_id:
        try:
            client.delete_transient(collection_id)
            result["collection_deleted"] = True
        except (EntitiesError, FacesRefused) as exc:
            log.warning(
                "assign-hour-faces: the hour collection was not deleted; the sweeper's hour rule reaps it",
                extra={"collection_id": collection_id, "error": str(exc)},
            )

    def redact(current: dict[str, Any] | None) -> dict[str, Any]:
        if not current or current.get("assignment_id") != assignment_id:
            return dict(current or {})
        return seal_rules.redacted(current)

    scope.update(SLOT, redact)
    return done(STATUS_DONE)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """``assign`` hour faces, write the ``appearances`` lane, or ``seal`` the hour's faces."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    step = _text(config.get("step")) or "assign"
    if step not in STEPS:
        raise NodePermanentError(f"step must be one of {list(STEPS)}; got {step!r}")
    if step == "assign":
        return _assign(ctx, config, data, log)
    if step == "appearances":
        return _appearances(ctx, config, data, log)
    return _seal(ctx, config, data, log)
