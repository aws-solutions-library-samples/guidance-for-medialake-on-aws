"""``assign-asset-faces`` — faces of a VoD asset: who is on screen, and speaker evidence.

Person-faces (decisions U2–U6, U12). The VoD
counterpart of ``assign-hour-faces``, in one step, after ``face-cluster`` 1.2.0 and
``face-name`` 1.4.0 in ``news-person-faces-pipeline``:

1. **The tenant face switch.** ``off`` → skipped, an empty lane artifact. A failed read →
   ``status: skipped, reason: settings_unavailable`` with ``face-name``'s rows passed
   through (celebrity labels removed).
2. **What the routed run committed.** The ``editorial.interviews`` lane's ``participants``
   (``speaker_id``, ``name``, ``name_on_screen``, ``name_on_screen_origin``; routed 4.7.0),
   the asset's ``has-participant`` and ``contains-interview`` relations, and the transcript
   turns (``load-output``'s segments with their speaker). A lane row without
   ``participants`` gives no card pairs for that interview (``lane_without_cards``).
3. **The co-occurrence rule** per speaker (``cooccurrence.py``) from the clusters'
   ``frame_intervals``.
4. **Card + face pairs** (``cards.py``) at the routed pipeline's card sampling times.
5. **Under ``persistent``:** the faces assignment id
   ``sha256(assetId:executionId)[:24]``; ``POST /entities/faces/clusters/retire`` so a
   re-run replaces the previous run's share; identify per face; the registry resolve
   (the scope is the asset); bind via card; ``face.match`` proposals for identify 85–99.
   ``hour_only`` does none of these (I4).
6. **Appearance rows** for the whole asset (``appearances.py``; no voice rows).
7. **Speaker evidence**: a face-named participant is linked only where the routed
   run named nobody; every disagreement becomes a review item; nothing the routed run
   wrote is rewritten. Human decisions are read for the faces and the speaker assignment
   ids.

Every 409 ``FACES_*`` is a skip. An entities 5xx or timeout marks the faces it concerned
``degraded`` in the output, writes nothing for them, and the run continues. A celebrity
vote is evidence only: it marks a face ``corroborated`` when it folds equal to a card or
spoken name of the asset, and never names anyone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import statistics
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "..", "layers", "node-middleware-python", "python"
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import appearances  # noqa: E402
import cards  # noqa: E402
import cooccurrence  # noqa: E402
from entities_client import EntitiesClient, EntitiesError, FacesRefused  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)
_sleep = time.sleep

#: Faces sent to the registry for resolution per call (the route's ceiling).
MAX_RESOLVE = 30
#: Resolving faces sent per registry call. Each resolving face costs the route up to
#: three searches, three index calls and its registry writes, about 2.5–3 s measured on
#: a test deployment, so a call with the route's ceiling of 30 ran past the API's 29 s limit (504)
#: and every face of the asset was marked degraded.
RESOLVE_PER_CALL = 5
#: Faces per registry call (the route's ceiling, resolving or not).
MAX_FACES_PER_CALL = 200
#: Extra registry calls for faces the route deferred with ``mint_budget``. The route mints
#: under a tenant-wide lease with a 10 s section budget, so a call that waits behind
#: other assets' runs defers its faces "to the next run"; a VoD asset has no next run.
#: Nothing is written for a deferred face, so sending it again is safe.
DEFER_RETRIES = 3
#: Seconds before retry n (times n), so concurrent runs stop meeting on the lease.
DEFER_BACKOFF_SECONDS = 3.0
#: Frames listed per face (the route's ceiling).
MAX_FRAMES = 2000
#: Crops published per face.
CROPS_PER_FACE = 3
#: Identify bands: at or above ACCEPT names, at or above REVIEW proposes.
IDENTIFY_ACCEPT = 99.0
IDENTIFY_REVIEW = 85.0
#: Usable crops a face needs before identify or the registry is asked.
MIN_USABLE_CROPS = 3
#: Crop padding, the same as face-suggest's published crops.
CROP_PADDING = 0.25
#: Quality bounds of a usable crop (step 2).
MIN_BOX_HEIGHT_PX = 80.0
MAX_YAW = 35.0

STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"


def _fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def _resolve_reference(value: Any) -> ArtifactReference | None:
    if not value:
        return None
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError("an artifact reference is required (the {uri, sha256, ...} block)")


def _seconds(value: Any) -> float | None:
    """Seconds from a number or an ``HH:MM:SS(.fff)`` string."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    parts = str(value).split(":")
    try:
        total = 0.0
        for part in parts:
            total = total * 60 + float(part)
        return total
    except ValueError:
        return None


def _subject_number(speaker: str, index: int) -> str:
    """``S{n}`` for a transcript speaker id (``spk_3`` → ``S3``), else its order."""
    digits = "".join(c for c in speaker if c.isdigit())
    return f"S{int(digits)}" if digits and len(digits) <= 5 else f"S{index}"


def _turns(transcript: Any) -> list[cooccurrence.Turn]:
    """Consecutive same-speaker segments of the transcript, merged into turns.

    Accepts what load-output emits: ``transcript`` is a JSON *string* of
    ``[{start_time, end_time, speaker_id, text}]`` whose times follow the
    pipeline's ``timeFormat`` (``HH:MM:SS`` under ``hms``), and ``segments`` is
    a list of OTIO rows (``timeRange`` + ``payload.speaker``). Both are read.
    """
    rows: Any = transcript
    if isinstance(rows, str):
        try:
            rows = json.loads(rows) if rows.strip() else []
        except ValueError:
            logger.warning("assign-asset-faces: transcript is not JSON; no turns read")
            rows = []
    if isinstance(rows, dict):
        rows = rows.get("segments") or rows.get("sentences") or rows.get("items")
    if not isinstance(rows, list):
        rows = []
    segments: list[tuple[int, int, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        time_range = row.get("timeRange") or {}
        payload = row.get("payload") or {}
        start: float | None
        end: float | None
        if isinstance(time_range, dict) and time_range.get("start_time"):
            start = _seconds((time_range.get("start_time") or {}).get("value"))
            duration = _seconds((time_range.get("duration") or {}).get("value")) or 0.0
            end = None if start is None else start + duration
        else:
            start = _seconds(row.get("start_time", row.get("start")))
            end = _seconds(row.get("end_time", row.get("end")))
        speaker = str(
            (payload.get("speaker") if isinstance(payload, dict) else None)
            or row.get("speaker_id")
            or row.get("speaker")
            or ""
        )
        if start is None or end is None or not speaker:
            continue
        segments.append((int(start * 1000), int(end * 1000), speaker))
    segments.sort()
    turns: list[cooccurrence.Turn] = []
    for start, end, speaker in segments:
        if turns and turns[-1].speaker == speaker and start - turns[-1].end_ms <= 1500:
            last = turns[-1]
            turns[-1] = cooccurrence.Turn(speaker, last.start_ms, max(last.end_ms, end))
        else:
            turns.append(cooccurrence.Turn(speaker, start, end))
    return turns


def _frames_artifact(ctx: NodeContext, reference: ArtifactReference | None) -> tuple[dict[int, str], dict[int, int]]:
    keys: dict[int, str] = {}
    times: dict[int, int] = {}
    if reference is None:
        return keys, times
    for row in read_artifact(ctx.s3.client, reference):
        if "frame_index" not in row:
            continue
        index = int(row["frame_index"])
        if row.get("key"):
            keys[index] = str(row["key"])
        stamp = row.get("timestamp_ms")
        if isinstance(stamp, (int, float)) and stamp >= 0:
            times[index] = int(stamp)
    return keys, times


def _area(box: dict[str, Any]) -> float:
    try:
        return float(box.get("Width") or 0) * float(box.get("Height") or 0)
    except (TypeError, ValueError):
        return 0.0


def _faces_of(clusters: list[dict[str, Any]], times: dict[int, int]) -> list[dict[str, Any]]:
    """One face ``F{n}`` per cluster, numbered by cluster id (stable within the run)."""
    faces: list[dict[str, Any]] = []
    for number, cluster in enumerate(sorted(clusters, key=lambda c: str(c["cluster_id"])), 1):
        areas = [_area(f.get("box") or {}) for f in cluster.get("best_frames") or []]
        intervals = cluster.get("frame_intervals") or [
            [cluster.get("frame_start", 0), cluster.get("frame_end", 0)]
        ]
        frames = sorted(
            {i for a, b in intervals for i in range(int(a), int(b) + 1) if not times or i in times}
        )
        faces.append(
            {
                "face": f"F{number}",
                "cluster_id": str(cluster["cluster_id"]),
                "intervals": intervals,
                "frames": frames[:MAX_FRAMES] or [int(cluster.get("frame_start") or 0)],
                "area": statistics.median([a for a in areas if a > 0]) if any(a > 0 for a in areas) else 0.0,
                "screen_ms": int(cluster.get("total_screen_time_ms") or 0),
                "best_frames": list(cluster.get("best_frames") or []),
            }
        )
    return faces


def _cooccurring(frames: list[tuple[int, dict[str, float]]]) -> list[list[str]]:
    pairs: set[tuple[str, str]] = set()
    for _time, faces in frames:
        names = sorted(faces)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                pairs.add((a, b))
    # Uncapped: each registry call keeps only its own faces' pairs (_pairs_within).
    return [list(p) for p in sorted(pairs)]


def _publish_crops(
    ctx: NodeContext,
    face: dict[str, Any],
    frame_keys: dict[int, str],
    times: dict[int, int],
    *,
    frames_bucket: str,
    derived_bucket: str,
    log: Any,
) -> list[dict[str, Any]]:
    """Cut and publish up to 3 crops of the face's best frames to the Derived bucket.

    Under ``tenants/{tenant}/faces/candidates/{run}/…``, the prefix face-suggest publishes
    to, so the registry and identify can read them and they outlive the run prefix.
    """
    if not derived_bucket:
        return []
    import imaging  # noqa: PLC0415 - sibling module; needs the imaging layer

    ranked = sorted(face["best_frames"], key=lambda f: int(f.get("quality_rank") or 99))
    crops: list[dict[str, Any]] = []
    for ordinal, frame in enumerate(ranked[: CROPS_PER_FACE * 2]):
        if len(crops) >= CROPS_PER_FACE:
            break
        key = frame_keys.get(int(frame.get("frame_index") or 0))
        if not key:
            continue
        try:
            body = ctx.s3.client.get_object(Bucket=frames_bucket, Key=key)["Body"].read()
            image = imaging.decode(body)
            height = float(getattr(image, "height", 0) or image.size[1])
            crop = imaging.encode_jpeg(
                imaging.crop(image, frame.get("box") or {}, padding=CROP_PADDING),
                quality=imaging.CROP_JPEG_QUALITY,
            )
            destination = (
                f"s3://{derived_bucket}/tenants/{ctx.tenant_id}/faces/candidates/"
                f"{ctx.node_run_id}/{face['cluster_id']}/crop-{ordinal}.jpg"
            )
            ctx.s3.publish_managed_bytes(
                instance_id=ctx.instance_id,
                name=f"{face['cluster_id']}-crop-{ordinal}.jpg",
                body=crop,
                content_type="image/jpeg",
                destination_uri=destination,
            )
        except Exception:  # noqa: BLE001 - one unusable crop is not the run
            log.warning("assign-asset-faces: crop not published", extra={"frame_key": key})
            continue
        quality: dict[str, float] = {}
        box_height = float((frame.get("box") or {}).get("Height") or 0)
        if box_height and height:
            quality["heightPx"] = round(box_height * height, 1)
        if frame.get("yaw") is not None:
            quality["yaw"] = float(frame["yaw"])
        crops.append(
            {
                "key": destination.split("/", 3)[3],
                "frameTimeMs": int(times.get(int(frame.get("frame_index") or 0), 0)),
                "box": frame.get("box") or {},
                **({"quality": quality} if quality else {}),
            }
        )
    return crops


def _resolve_chunks(body_faces: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Registry calls of at most :data:`RESOLVE_PER_CALL` resolving faces each.

    Resolving faces go card-named first, then longest on screen. The faces sent only for
    their frames and card identity fill the calls up to the route's
    :data:`MAX_FACES_PER_CALL`, with further calls for any left over. Every face is sent
    once, under the same assignment, so the registry sees the whole scope across the
    calls; only a face the registry deferred is sent again (:data:`DEFER_RETRIES`).
    """
    resolving = sorted(
        (e for e in body_faces if e.get("resolve")),
        # Card-named faces first: the registry's mint budget defers the tail of a busy
        # call, and these are the faces a card binds and enrolls.
        key=lambda e: (not e.get("identity"), -int(e.get("screenMs") or 0)),
    )
    rest = [e for e in body_faces if not e.get("resolve")]
    chunks = [resolving[i : i + RESOLVE_PER_CALL] for i in range(0, len(resolving), RESOLVE_PER_CALL)]
    for chunk in chunks:
        room = MAX_FACES_PER_CALL - len(chunk)
        chunk.extend(rest[:room])
        rest = rest[room:]
    chunks.extend(rest[i : i + MAX_FACES_PER_CALL] for i in range(0, len(rest), MAX_FACES_PER_CALL))
    return chunks


def _pairs_within(pairs: list[list[str]], chunk: list[dict[str, Any]]) -> list[list[str]]:
    """The co-occurring pairs whose two faces are both in this call (the route's rule)."""
    ids = {str(e["faceId"]) for e in chunk}
    return [p for p in pairs if p[0] in ids and p[1] in ids][:2000]


def _usable(crop: dict[str, Any]) -> bool:
    """Box height and yaw only, as ``face-window-detect`` 1.0.1 cuts live crops.

    The sharpness ``face-detect`` reports comes from DetectFaces on the sampled proxy
    frame; measured on News Test Content assets it peaks near 26 for well-lit studio
    faces, so the registry's floor of 40 refused every crop and nothing was identified
    or resolved. A crop's quality therefore carries no sharpness either, and the
    registry's ``usable_crop`` treats it as unmeasured.
    """
    quality = crop.get("quality") or {}
    if quality.get("heightPx") is not None and float(quality["heightPx"]) < MIN_BOX_HEIGHT_PX:
        return False
    return not (quality.get("yaw") is not None and abs(float(quality["yaw"])) > MAX_YAW)


def _celebrity_by_cluster(rows: list[dict[str, Any]]) -> dict[str, str]:
    found: dict[str, str] = {}
    for row in rows:
        payload = row.get("payload") or {}
        vote = payload.get("celebrityVote") or {}
        if payload.get("clusterId") and vote.get("name"):
            found[str(payload["clusterId"])] = str(vote["name"])
    return found


def _write_rows(ctx: NodeContext, asset_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="segments",
        items=rows,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )
    return reference.to_payload()["artifact"]


def _participants(lane: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Every participant of every interview row, and how many rows carried none."""
    found: list[dict[str, Any]] = []
    without = 0
    for row in lane:
        payload = row.get("payload") or {}
        people = payload.get("participants")
        if not isinstance(people, list):
            without += 1
            continue
        found.extend(p for p in people if isinstance(p, dict))
    return found, without


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Assign the asset's faces; returns the ``appearances.people`` rows artifact.

    A 409 ``FACES_*`` at any step after the switch was read (the tenant changed it during
    the run) stops every later write and returns the skip, with an empty lane artifact.
    """
    try:
        return _assign(ctx, inputs)
    except FacesRefused as refused:
        asset_id = str((ctx.config or {}).get("assetId") or (inputs.data or {}).get("asset_id") or "")
        (ctx.logger or logger).info(
            "assign-asset-faces: the face switch refused a call; skipping", extra={"code": refused.code}
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "segments_namespace": "appearances.people",
                "cooccurrence_constants": cooccurrence.CONSTANTS,
                "status": STATUS_SKIPPED,
                "reason": "faces_off" if refused.code == "FACES_OFF" else "faces_not_persistent",
                "segments": _write_rows(ctx, asset_id, []),
                "row_count": 0,
            }
        )


def participant_link_action(
    subject: str, interview_id: str, person_id: str, speaker: str
) -> dict[str, Any]:
    """The batch operation that links ``person_id`` to the interview they were seen in.

    The metadata keys are ``has-participant`` fields (``evidenceModality`` is a platform
    key, ``speakerId`` and ``nameSource`` are declared); the Entity Service refuses any
    other, so a test pins them against the shipped relationship type.
    """
    return {
        "ref": f"face-{subject}",
        "type": "addRelationship",
        "payload": {
            "entityId": interview_id,
            "relationshipType": "has-participant",
            "targetEntityId": person_id,
            "metadata": {
                "evidenceModality": "face",
                "speakerId": speaker,
                "nameSource": "face_match",
            },
        },
    }


def _assign(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: C901, PLR0912, PLR0915
    log = ctx.logger or logger
    config = ctx.config or {}
    data = inputs.data or {}
    asset_id = str(config.get("assetId") or data.get("asset_id") or "")
    if not asset_id:
        raise ValueError("assetId is required")
    appearances_ref = _resolve_reference(config.get("appearancesArtifact") or data.get("appearances"))
    clusters_ref = _resolve_reference(config.get("clustersArtifact") or data.get("clusters"))
    frames_ref = _resolve_reference(config.get("framesArtifact") or data.get("frames"))
    offsets = tuple(float(x) for x in (config.get("cardOffsetsSeconds") or cards.DEFAULT_OFFSETS_SECONDS))
    base_rows = list(read_artifact(ctx.s3.client, appearances_ref)) if appearances_ref else []
    client = EntitiesClient(ctx)
    output: dict[str, Any] = {
        "asset_id": asset_id,
        "segments_namespace": "appearances.people",
        "cooccurrence_constants": cooccurrence.CONSTANTS,
    }

    # 1. The tenant face switch.
    try:
        mode = client.face_mode()
    except Exception:  # noqa: BLE001 - a failed read is a skip, the data passes through
        log.warning("assign-asset-faces: the face switch could not be read; passing through")
        rows = appearances.rows(base_rows, {}, assignment_id="")
        return NodeOutput(
            data={
                **output,
                "status": STATUS_SKIPPED,
                "reason": "settings_unavailable",
                "segments": _write_rows(ctx, asset_id, rows),
                "row_count": len(rows),
            }
        )
    if mode == "off":
        return NodeOutput(
            data={
                **output,
                "status": STATUS_SKIPPED,
                "reason": "faces_off",
                "mode": mode,
                "segments": _write_rows(ctx, asset_id, []),
                "row_count": 0,
            }
        )
    persistent = mode == "persistent"

    # 2. What the routed run committed, and the transcript turns.
    clusters = list(read_artifact(ctx.s3.client, clusters_ref)) if clusters_ref else []
    frame_keys, times = _frames_artifact(ctx, frames_ref)
    faces = _faces_of(clusters, times)
    by_face = {f["face"]: f for f in faces}
    frames = cooccurrence.frames_from_clusters(faces, times)
    turns = _turns(config.get("transcript") or data.get("transcript"))
    lane = ctx.assets.list_segments(asset_id, str(config.get("interviewLane") or "editorial.interviews"))
    participants, rows_without_cards = _participants(lane)
    links = client.asset_relationships(asset_id)
    person_links = [l for l in links if l["relationship_type"] == "has-participant"]
    interviews = [l for l in links if l["relationship_type"] == "contains-interview"]
    persons_by_speaker: dict[str, list[dict[str, Any]]] = {}
    for link in person_links:
        speaker = str((link.get("attributes") or {}).get("speakerId") or "")
        if speaker and link.get("entity_id"):
            persons_by_speaker.setdefault(speaker, []).append(link)

    # 3. and 4. The co-occurrence rule and the card pairs.
    rule = cooccurrence.evidence(turns, frames)
    pairs = cards.pairs(participants, turns, frames, offsets)

    face_assignment = hashlib.sha256(f"{asset_id}:{ctx.execution_id}".encode()).hexdigest()[:24]
    diarization = str(config.get("diarizationVersion") or "") or hashlib.sha256(
        repr([(t.speaker, t.start_ms) for t in turns]).encode()
    ).hexdigest()
    speaker_assignment = hashlib.sha256(f"{asset_id}:{diarization}".encode()).hexdigest()[:24]

    decisions: dict[str, appearances.FaceDecision] = {
        f["cluster_id"]: appearances.FaceDecision(face=f["face"], cluster_id=f["cluster_id"], persistent=persistent)
        for f in faces
    }
    by_face_decision = {d.face: d for d in decisions.values()}

    def person_for_card(speaker: str, name: str) -> tuple[str, str]:
        for link in persons_by_speaker.get(speaker) or []:
            if _fold(link.get("name")) == _fold(name):
                return str(link["entity_id"]), str(link.get("name") or name)
        return "", name

    card_people: dict[str, tuple[str, str]] = {}
    for pair in pairs:
        person, name = person_for_card(pair.speaker, pair.name)
        decision = by_face_decision.get(pair.face)
        if decision is None:
            continue
        decision.card_person, decision.card_name = person, name
        card_people[pair.face] = (person, name)

    try:
        humans = client.human_decisions(asset_id, [face_assignment, speaker_assignment])
    except Exception:  # noqa: BLE001 - the decision point still works without them
        log.warning("assign-asset-faces: human decisions not read")
        humans = {}
    for decision in decisions.values():
        decision.human = humans.get(f"{face_assignment}/{decision.face}", "")

    spoken = {_fold(p.get("name")) for p in participants if p.get("name")}
    spoken |= {_fold(p.get("name_on_screen")) for p in participants if p.get("name_on_screen")}
    celebrity = _celebrity_by_cluster(base_rows)
    corroborated = {
        cluster for cluster, name in celebrity.items() if _fold(name) and _fold(name) in spoken
    }
    degraded: list[str] = []
    proposals: list[str] = []
    retire_reason = ""
    face_summary: list[dict[str, Any]] = []

    # 5. persistent: retire, identify, resolve, bind, face.match.
    if persistent:
        frames_bucket = str(config.get("framesBucket") or data.get("bucket") or ctx.data_bucket)
        derived_bucket = str(config.get("derivedBucket") or os.environ.get("DERIVED_BUCKET", ""))
        crops = {
            f["face"]: _publish_crops(
                ctx, f, frame_keys, times, frames_bucket=frames_bucket, derived_bucket=derived_bucket, log=log
            )
            for f in sorted(faces, key=lambda f: -f["screen_ms"])[:MAX_RESOLVE]
        }
        registry = True
        try:
            # Always, even with no faces: a re-run that finds nobody must still drop the
            # previous run's share of this asset.
            client.retire(asset_id, face_assignment)
        except EntitiesError as exc:
            # A failure leaves the old share in place; adding a second share would be
            # worse than skipping the registry for this run.
            log.warning("assign-asset-faces: retire failed; registry skipped", extra={"status": exc.status})
            registry, retire_reason = False, "retire_failed"
        review_band: dict[str, dict[str, Any]] = {}
        usable_crops = {
            face_id: [c for c in face_crops if _usable(c)] for face_id, face_crops in crops.items()
        }
        for face_id, usable in usable_crops.items():
            if len(usable) < MIN_USABLE_CROPS:
                continue
            try:
                candidates = client.identify(usable[0]["key"])
            except EntitiesError:
                degraded.append(face_id)
                continue
            top = max(candidates, key=lambda c: float(c.get("similarity") or 0), default=None)
            if top is None:
                continue
            score = float(top.get("similarity") or 0)
            decision = by_face_decision[face_id]
            if score >= IDENTIFY_ACCEPT:
                decision.identify_person = str(top.get("entityId") or "")
                decision.identify_name = str(top.get("name") or "")
                decision.identify_score = score
            elif score >= IDENTIFY_REVIEW:
                review_band[face_id] = {"candidate": str(top.get("entityId") or ""), "score": score}
        if registry and faces:
            body_faces = []
            for f in faces:
                usable = usable_crops.get(f["face"]) or []
                entry: dict[str, Any] = {"faceId": f["face"], "frames": f["frames"]}
                # Resolve only with three usable crops, and never a face an entities
                # failure already marked degraded this run: nothing is written for it.
                if len(usable) >= MIN_USABLE_CROPS and f["face"] not in degraded:
                    entry.update(resolve=True, crops=usable[:CROPS_PER_FACE], screenMs=min(f["screen_ms"], 7_200_000))
                person, name = card_people.get(f["face"], ("", ""))
                if name:
                    entry["identity"] = {"name": name[:256], "nameSource": "card", **({"personId": person} if person else {})}
                body_faces.append(entry)
            pairs_seen = _cooccurring(frames)
            resolved_by_face: dict[str, dict[str, Any]] = {}

            def resolve_all(entries: list[dict[str, Any]]) -> None:
                for chunk in _resolve_chunks(entries):
                    try:
                        resolved = client.resolve(
                            {
                                "scopeAssetId": asset_id,
                                "sourceAssetId": asset_id,
                                "assignmentId": face_assignment,
                                "faces": chunk,
                                "cooccurring": _pairs_within(pairs_seen, chunk),
                            }
                        )
                    except EntitiesError as exc:
                        log.warning("assign-asset-faces: registry resolve failed", extra={"status": exc.status})
                        resolved = {}
                        degraded.extend(str(e["faceId"]) for e in chunk if e.get("resolve"))
                    for result in resolved.get("faces") or []:
                        resolved_by_face[str(result.get("faceId") or "")] = result

            resolve_all(body_faces)
            entry_by_face = {str(e["faceId"]): e for e in body_faces}
            for attempt in range(1, DEFER_RETRIES + 1):
                again = [
                    entry_by_face[face_id]
                    for face_id, result in resolved_by_face.items()
                    if result.get("status") == "deferred"
                    and result.get("reason") == "mint_budget"
                    and face_id in entry_by_face
                    and face_id not in degraded
                ]
                if not again:
                    break
                log.info("assign-asset-faces: resending deferred faces", extra={"faces": len(again), "attempt": attempt})
                _sleep(DEFER_BACKOFF_SECONDS * attempt)
                resolve_all(again)
            resolved_faces = list(resolved_by_face.values())
            for result in resolved_faces:
                decision = by_face_decision.get(str(result.get("faceId") or ""))
                if decision is None:
                    continue
                decision.global_face_id = str(result.get("globalFaceId") or "")
                decision.number = int(result.get("number") or 0)
                decision.bound_person = str(result.get("personId") or "")
                decision.bound_name = str(result.get("personName") or "")
                decision.bound_via = str(result.get("boundVia") or "")
                face_summary.append({**result, "corroborated": decision.cluster_id in corroborated})
                proposals.extend(str(p) for p in result.get("proposalIds") or [])
            bindings = [
                {"faceId": face, "personId": person, "via": "card", "evidence": {"scopeAssetId": asset_id}}
                for face, (person, _name) in card_people.items()
                if person and by_face_decision[face].global_face_id and face not in degraded
            ]
            if bindings:
                try:
                    bound = client.bind(asset_id, face_assignment, bindings)
                    proposals.extend(str(p) for p in bound.get("proposalIds") or [])
                    for row in bound.get("bound") or []:
                        decision = by_face_decision.get(str(row.get("faceId") or ""))
                        if decision is not None:
                            decision.bound_person = str(row.get("personId") or "")
                            decision.bound_via = "card"
                except EntitiesError:
                    degraded.extend(b["faceId"] for b in bindings)
            labels: dict[str, Any] = {}
            try:
                labels = client.labels(asset_id, [])
            except Exception:  # noqa: BLE001 - labels only refine bound_via
                labels = {}
            for key, label in (labels.get("faces") or {}).items():
                assignment, _, face_id = str(key).partition("/")
                decision = by_face_decision.get(face_id)
                if assignment == face_assignment and decision is not None and label.get("personId"):
                    decision.bound_person = str(label["personId"])
                    decision.bound_name = str(label.get("personName") or decision.bound_name)
                    decision.bound_via = str(label.get("boundVia") or decision.bound_via)
            for face_id, band in review_band.items():
                if not band["candidate"] or face_id in degraded:
                    continue
                try:
                    pid = client.face_match(
                        {
                            "scopeAssetId": asset_id,
                            "assignmentId": face_assignment,
                            "faceId": face_id,
                            "candidatePersonId": band["candidate"],
                            "similarity": round(band["score"], 2),
                            "crops": crops.get(face_id) or [],
                            "corroborated": by_face_decision[face_id].cluster_id in corroborated,
                        }
                    )
                    if pid:
                        proposals.append(pid)
                except EntitiesError:
                    degraded.append(face_id)

    # 6. Appearance rows.
    names: dict[str, str] = {}
    human_ids = sorted({d.human for d in decisions.values() if d.human})
    if human_ids:
        try:
            persons = client.labels(asset_id, human_ids).get("persons") or {}
            names = {p: str((v or {}).get("name") or "") for p, v in persons.items()}
        except Exception:  # noqa: BLE001 - a row without a label still names the person
            names = {}
    rows = appearances.rows(base_rows, decisions, assignment_id=face_assignment, names=names)
    for decision in decisions.values():
        person, _label, _source = decision.decide()
        if decision.conflicts and persistent and person:
            try:
                pid = client.conflict(
                    {
                        "scopeAssetId": asset_id,
                        "assignmentId": face_assignment,
                        "subject": decision.face,
                        "personIds": [person, *decision.conflicts][:4],
                        "basis": {person: "on_screen_precedence"},
                    }
                )
                if pid:
                    proposals.append(pid)
            except EntitiesError:
                degraded.append(decision.face)

    # 7. Speaker evidence: human, card, face, spoken name.
    speaker_evidence: list[dict[str, Any]] = []
    links_to_add: list[dict[str, Any]] = []
    speakers = sorted({t.speaker for t in turns})
    origin_by_speaker = {
        str(p.get("speaker_id") or ""): str(p.get("name_on_screen_origin") or "") for p in participants
    }
    for index, speaker in enumerate(speakers):
        found = rule.get(speaker)
        if found is None or not found.face:
            continue
        decision = by_face_decision.get(found.face)
        if decision is None:
            continue
        subject = _subject_number(speaker, index)
        face_person, basis = "", ""
        if decision.human:
            face_person, basis = decision.human, "human"
        elif decision.identify_person and decision.identify_score >= IDENTIFY_ACCEPT:
            face_person, basis = decision.identify_person, "identify"
        elif decision.bound_person and decision.bound_via in ("card", "confirmed"):
            face_person, basis = decision.bound_person, f"cluster_{decision.bound_via}"
        entry: dict[str, Any] = {
            "speakerId": speaker,
            "subject": subject,
            "face": found.face,
            "personId": face_person or None,
            "basis": basis or None,
            "dominantTurns": found.dominant_turns,
            "countingTurns": found.counting_turns,
        }
        if not face_person:
            speaker_evidence.append({**entry, "outcome": "no_face_person"})
            continue
        if humans.get(f"{speaker_assignment}/{subject}"):
            speaker_evidence.append({**entry, "outcome": "human_decided"})
            continue
        named = [str(l["entity_id"]) for l in persons_by_speaker.get(speaker) or []]
        if not named:
            interview = next(
                (
                    i
                    for i in interviews
                    if _within(i, [t for t in turns if t.speaker == speaker])
                ),
                None,
            )
            if interview is not None and persistent:
                links_to_add.append(
                    participant_link_action(subject, interview["entity_id"], face_person, speaker)
                )
            # A link is written only under persistent; hour_only reports what it held back.
            outcome = ("linked" if persistent else "not_persistent") if interview else "no_interview"
            speaker_evidence.append({**entry, "outcome": outcome})
            continue
        others = sorted({p for p in named if p != face_person})
        if not others:
            speaker_evidence.append({**entry, "agrees": True, "outcome": "agrees"})
            continue
        # Every routed person the face disagrees with is a review item; nothing is
        # rewritten (I2).
        from_card = origin_by_speaker.get(speaker) == "own_turn"
        for other in others:
            try:
                pid = client.conflict(
                    {
                        "kind": "evidence.conflict" if from_card else "name.variant",
                        "scopeAssetId": asset_id,
                        "assignmentId": speaker_assignment,
                        "subject": subject,
                        "personIds": [other, face_person],
                        "basis": {
                            other: "name_card" if from_card else "transcript",
                            face_person: f"face_{basis}",
                        },
                    }
                )
                if pid:
                    proposals.append(pid)
            except EntitiesError:
                degraded.append(found.face)
        speaker_evidence.append(
            {
                **entry,
                "agrees": False,
                "routedPersonIds": others,
                "outcome": "conflict" if from_card else "name_variant",
            }
        )
    if links_to_add:
        from medialake_node_core.entity_batch import EntityBatchClient  # noqa: PLC0415
        from node_middleware.provenance import produced_by  # noqa: PLC0415

        batch = EntityBatchClient(
            ctx.http,
            os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL") or "",
            run=produced_by(ctx, inputs, data),
            step=str(getattr(ctx, "step_name", "") or getattr(ctx, "instance_id", "") or ""),
        )
        batch.submit(links_to_add)

    log.info(
        "assign-asset-faces: faces assigned",
        extra={
            "asset_id": asset_id,
            "mode": mode,
            "faces": len(faces),
            "card_pairs": len(pairs),
            "proposals": len(proposals),
            "degraded": len(degraded),
        },
    )
    return NodeOutput(
        data={
            **output,
            "status": STATUS_DONE,
            "reason": retire_reason or ("lane_without_cards" if rows_without_cards else ""),
            "mode": mode,
            "registry": persistent and not retire_reason,
            "segments": _write_rows(ctx, asset_id, rows),
            "row_count": len(rows),
            "face_assignment_id": face_assignment,
            "speaker_assignment_id": speaker_assignment,
            "faces": face_summary or [{"faceId": f["face"], "clusterId": f["cluster_id"]} for f in faces],
            "card_pairs": [p.__dict__ for p in pairs],
            "cooccurrence": [e.as_row() for e in rule.values()],
            "speaker_evidence": speaker_evidence,
            "participants_linked": len(links_to_add),
            "proposal_ids": sorted(set(proposals)),
            "degraded": sorted(set(degraded)),
            "corroborated": sorted(corroborated),
            "calls": dict(client.calls),
        }
    )


def _within(interview: dict[str, Any], turns: list[cooccurrence.Turn]) -> bool:
    """Whether one of the speaker's turns starts inside the interview's window."""
    attributes = interview.get("attributes") or {}
    start, end = _seconds(attributes.get("startTime")), _seconds(attributes.get("endTime"))
    if start is None or end is None:
        return False
    return any(start * 1000 <= t.start_ms < end * 1000 for t in turns)
