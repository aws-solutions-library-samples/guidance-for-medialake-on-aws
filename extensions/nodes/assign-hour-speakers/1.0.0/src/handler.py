"""Assign Hour Speakers node handler (1.3.0: steps that sit inside a parallel branch).

**New in 1.3.0.** ``assign`` and ``match`` return their data on the ``output`` handle
with no routing key (``route`` / ``reason`` stay in the data for logs), so the live
hour template can run them inside ``Parallel`` branches (``settings.parallelBranches``).
``match`` with no probes returns at once, and issues its index queries, evidence
lookups and person reads concurrently (8 at a time), keeping probe order and the vote.
A new ``relabel`` step maps frame readings' window speaker ids to hour speakers, so the
frame reads can run beside the voiceprint chain instead of after it.

The speaker steps of ``live-hour-interviews-incremental``. A live hour is transcribed window by window and each window numbers
its own speakers, so the hour needs one id per voice across windows (an *hour speaker*,
``H1``, ``H2``, …) before its tail is partitioned. One node, four steps (``turns`` and the
registry resolve from 1.1.0, decision D17–), so the speaker rules live in one place
(:mod:`speakers`, :mod:`turns`):

**step: plan** reads the tenant's voiceprint switch (``GET /entities/settings/voiceprints``,
its ``effective`` mode: the stored switch narrowed by the deployment flag) and picks the
mode: ``off`` gives ``model_hint``, ``hour_only`` and ``persistent`` give ``voiceprint``
(``speakers`` may pin a mode, never above the switch). In ``voiceprint`` mode with new
speech it lists the new stretch's cues as utterances, timed from the stretch's start, and
routes ``voice`` (stage the stretch's audio, voiceprint it); otherwise ``direct``.

**step: assign** maps every local speaker of the tail to an hour speaker and relabels the
tail (the prompt's transcript, the frame rows, the earlier frame readings).
``voiceprint``: the centroids live in this step's state (sensitive, 2-day TTL, present only
while the switch is not ``off``), with each speaker's three longest clean voiceprints; a
switch turned ``off`` deletes it. ``model_hint``: the hour's recorded locals relabel the
older windows and the prompt gets the hour speakers' names and recent lines.
``window``: the transcript as it is. With the switch ``persistent`` it also hands the
reconcile step each speaker's best voiceprints (what it may store), and routes ``match``
when an untagged speaker has three to match across hours; otherwise ``done``. Under
``persistent`` it also resolves the hour's speakers against the tenant voice registry
(``POST /entities/voices/resolve``) when there is something new to tell it,
and always outputs the full ``global_speakers`` and ``assignment_id``. A registry failure
never blocks the run: it is retried once, then logged (``LiveHourVoiceRegistryDegraded``)
and the previous answer stands.

**step: match** asks the speaker voiceprint index who those speakers are: each probe
sentence is a query through the ``audio-speaker-segment`` route (tenant-scoped by the
route), this hour's own vectors and hits under ``minScore`` are dropped, and each hit's key
is resolved to the person whose ``voice`` evidence holds it (``GET /entities/by-evidence``,
once per key). Only bound vectors vote, and they vote per person, not per vector. The
result is candidates; the reconcile step applies the safeguards and decides tags and
proposals. ``voice-index-match`` is not used here: it votes per indexed (asset, speaker)
and returns no keys, so it cannot count per person.

**step: turns** (1.1.0, decision D17–) writes the hour's ``audio.speaker-turns``
lane by range: it builds one row per speaker turn of ``[0, head)`` from the hour's
transcript, the hour document, ``assign``'s output and the lane itself, names each row by
the precedence of :mod:`turns`, and routes ``write`` with the slice that changed (items for
``update-asset-metadata``), or ``skip`` with a reason. Under ``persistent`` it first binds
the hour speakers' clusters to the persons their cards name (``POST
/entities/voices/bind``); it reads who each speaker is now once per run (``GET
/entities/voices/labels``). It never writes ``audio.transcript``.

Routes: ``voice`` / ``direct`` (plan), ``write`` / ``skip`` (turns). ``assign``,
``match`` and ``relabel`` return on ``output`` (1.3.0).
"""

from __future__ import annotations

import json
import logging
import os
import random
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

import speakers as sp  # noqa: E402
import turns as tn  # noqa: E402
from medialake_node_core.service_urls import get_base_url  # noqa: E402
from medialake_node_core.state import DELETE, NO_CHANGE  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

STEPS = ("plan", "assign", "match", "relabel", "turns")
#: Concurrent HTTP calls the match step makes (index queries, evidence lookups, reads).
MATCH_CONCURRENCY = 8
HOUR_SLOT = "hour"
#: The step-state document of the ``assign`` step.
STATE_DOC = "speakers"
ROUTE_ALIAS = "audio-speaker-segment"
VECTOR_INDEX_ID = "vidx-audio-speaker-segment"
DEFAULT_K = 25
DEFAULT_MIN_SCORE = 0.8
MAX_UTTERANCES = 200
#: The ``policyRef`` the registry calls are authorized by (``materialize``'s, 1.5.0).
POLICY_REF = "live-hour-interviews"
#: Persons one labels read may name.
MAX_LABEL_PERSONS = 50
#: Module attribute so a test can skip the retry pause.
_sleep = time.sleep


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _unresolved(value: Any) -> bool:
    return isinstance(value, str) and "{{" in value


def _json_value(value: Any, name: str) -> Any:
    if _unresolved(value):
        raise NodePermanentError(f"{name} {value[:80]!r} did not resolve")
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError as exc:
            raise NodePermanentError(f"{name} is not valid JSON") from exc
    return value


def _int(value: Any, name: str, *, default: int | None = None) -> int:
    value = _json_value(value, name)
    if value is None or value == "":
        if default is None:
            raise NodePermanentError(f"{name} is required")
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {value!r}") from None


def _float(value: Any, name: str, default: float, low: float, high: float) -> float:
    value = _json_value(value, name)
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {value!r}") from None
    if not low <= number <= high:
        raise NodePermanentError(f"{name} must be from {low} to {high}; got {value!r}")
    return number


def _hour_asset(config: dict[str, Any], data: dict[str, Any]) -> str:
    hour = _text(_json_value(config.get("hourAssetId"), "hourAssetId")) or _text(
        data.get("hour_asset_id")
    )
    if not hour:
        raise NodePermanentError("hourAssetId is required (the derived hour asset)")
    return hour


def _cues(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = config.get("transcript")
    if raw in (None, ""):
        raw = data.get("transcript")
    if _unresolved(raw):
        raise NodePermanentError("transcript did not resolve")
    try:
        return sp.load_cues(raw)
    except ValueError as exc:
        raise NodePermanentError("transcript is not a JSON list of cues") from exc


def _check(response: Any, what: str) -> dict[str, Any]:
    status = int(getattr(response, "status_code", 0) or 0)
    if status == 429 or status >= 500 or status == 0:
        raise NodeTransientError(f"{what} answered {status}; the step will retry")
    if status != 200:
        raise NodePermanentError(f"{what} answered {status}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise NodeTransientError(f"{what} answered a body that is not JSON") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, dict) else (payload if isinstance(payload, dict) else {})


def _switch(ctx: NodeContext) -> str:
    """The tenant's effective voiceprint mode. A failed read fails the step, never 'off'."""
    data = _check(
        ctx.http.get(f"{get_base_url()}/entities/settings/voiceprints"),
        "the voiceprint settings read",
    )
    effective = _text(data.get("effective"))
    if effective not in sp.SWITCH_VALUES:
        raise NodePermanentError(f"the voiceprint settings named an unknown mode {effective!r}")
    return effective


def _blank() -> dict[str, Any]:
    return {
        "step": "",
        "route": "",
        "reason": "",
        "mode": "",
        "voice_persistence": "",
        "hour_asset_id": "",
        "from_ms": 0,
        "to_ms": 0,
        "range_seconds": None,
        "sentences": [],
        "utterances": [],
        "utterance_count": 0,
        "overlap_regions": [],
        "transcript": "[]",
        "segments": [],
        "prior_readings": [],
        "hour_speakers": "[]",
        "speaker_map": {},
        "merges": [],
        "refused_merges": [],
        "new_speakers": [],
        "unvoiced": [],
        "voice_candidates": {},
        "probes": [],
        "matches": [],
        "queries": 0,
        "global_speakers": {},
        "assignment_id": "",
        "global_degraded": False,
        "frames": [],
        "items": [],
        "slice_start_seconds": None,
        "slice_end_seconds": None,
        "rows": 0,
        "numbering_reset": False,
    }


# ---------------------------------------------------------------- plan


def _plan(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any):
    hour = _hour_asset(config, data)
    switch = _switch(ctx)
    try:
        mode = sp.speaker_mode(_text(config.get("speakers")) or "auto", switch)
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from exc
    from_ms = _int(config.get("fromMs"), "fromMs", default=0)
    to_ms = _int(config.get("toMs"), "toMs", default=from_ms)
    limit = _int(config.get("maxUtterances"), "maxUtterances", default=MAX_UTTERANCES)
    utterances: list[dict[str, Any]] = []
    if mode == "voiceprint" and to_ms > from_ms:
        utterances = [
            u for u in sp.new_utterances(_cues(config, data), from_ms, limit=min(limit, 200))
            if u["end_ms"] <= to_ms
        ]  # fmt: skip
    route = "voice" if utterances else "direct"
    out = {
        **_blank(),
        "step": "plan",
        "route": route,
        "reason": "new_speech"
        if utterances
        else ("no_new_speech" if mode == "voiceprint" else mode),
        "mode": mode,
        "voice_persistence": switch,
        "hour_asset_id": hour,
        "from_ms": from_ms,
        "to_ms": to_ms,
        "range_seconds": (
            {"start": round(from_ms / 1000.0, 3), "end": round(to_ms / 1000.0, 3)}
            if utterances
            else None
        ),
        "sentences": [{"id": u["id"], "start": u["start"], "end": u["end"]} for u in utterances],
        "utterances": [
            {k: u[k] for k in ("id", "speaker_id", "start_ms", "end_ms")} for u in utterances
        ],
        "utterance_count": len(utterances),
    }
    log.info(
        "assign-hour-speakers: planned",
        extra={"mode": mode, "switch": switch, "route": route, "utterances": len(utterances)},
    )
    if route == "voice":
        return NodeOutput(data=out, routing_key="voice")
    return NodeOutput(data=out, routing_key="direct")


# ---------------------------------------------------------------- assign


def _embedded(ctx: NodeContext, config: dict[str, Any]) -> list[dict[str, Any]]:
    reference = _json_value(config.get("embeddings"), "embeddings")
    if reference in (None, ""):
        return []
    if not isinstance(reference, dict):
        raise NodePermanentError("embeddings must be voice-embed's embeddings_artifact")
    meta = {
        str(u.get("id")): u
        for u in _json_value(config.get("utterances"), "utterances") or []
        if isinstance(u, dict)
    }
    rows: list[dict[str, Any]] = []
    for item in read_artifact(ctx.s3.client, reference):
        known = meta.get(str(item.get("id")))
        if known is None:
            # A vector for an utterance this run did not list means the two are
            # misaligned; attributing it would give a voice to the wrong speaker.
            raise NodePermanentError(f"voiceprint {item.get('id')!r} names no planned utterance")
        rows.append(
            {
                "id": str(item["id"]),
                "speaker_id": str(known["speaker_id"]),
                "start_ms": int(known["start_ms"]),
                "end_ms": int(known["end_ms"]),
                "embedding": item.get("embedding"),
                "retained_sec": item.get("retained_sec"),
                "quality": item.get("quality") or "high",
            }
        )
    return rows


def _hour(ctx: NodeContext) -> dict[str, Any]:
    document = ctx.state.pipeline().get(HOUR_SLOT)
    if document is None:
        raise NodePermanentError("assign-hour-speakers: no hour document; classify creates it")
    return document.value


def _assign(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any):
    hour_id = _hour_asset(config, data)
    mode = _text(_json_value(config.get("mode"), "mode")) or "window"
    if mode not in sp.MODES:
        raise NodePermanentError(f"mode must be one of {list(sp.MODES)}; got {mode!r}")
    switch = _text(_json_value(config.get("voicePersistence"), "voicePersistence")) or "off"
    if switch not in sp.SWITCH_VALUES:
        raise NodePermanentError(f"voicePersistence must be one of {list(sp.SWITCH_VALUES)}")
    cues = _cues(config, data)
    segments = _json_value(config.get("segments"), "segments") or []
    prior = _json_value(config.get("priorReadings"), "priorReadings") or []
    slot = config.get("hourSpeakers")
    slot = slot if isinstance(slot, str) and not _unresolved(slot) else json.dumps(slot or [])
    hour = _hour(ctx)
    out = {**_blank(), "step": "assign", "mode": mode, "voice_persistence": switch,
           "hour_asset_id": hour_id}  # fmt: skip

    if mode == "window":
        mapping: dict[str, str] = {}
        out["hour_speakers"] = slot
    elif mode == "model_hint":
        if switch == "off":
            # "off" keeps nothing: the centroids of an hour that ran in voiceprint mode
            # before the switch was turned off go now, not at their TTL.
            ctx.state.step().update(
                STATE_DOC, lambda current: NO_CHANGE if current is None else DELETE
            )
        mapping = sp.hint_map(hour.get("speakers") or {})
        out["hour_speakers"] = json.dumps(
            sp.hint_slot(hour.get("speakers") or {}, sp.relabel_cues(cues, mapping)),
            ensure_ascii=False,
            separators=(",", ":"),
        )
    else:
        scope = ctx.state.step()
        current = scope.get(STATE_DOC)
        locals_seen = sorted({str(c.get("speaker_id")) for c in cues if c.get("speaker_id")})
        result = sp.assign(
            sp.migrate(current.value) if current is not None else None,
            _embedded(ctx, config),
            locals_seen,
            similarity=_float(config.get("similarityThreshold"), "similarityThreshold",
                              sp.DEFAULT_SIMILARITY, 0.0, 1.0),
            merge_similarity=_float(config.get("mergeThreshold"), "mergeThreshold",
                                    sp.DEFAULT_MERGE_SIMILARITY, 0.0, 1.0),
            store_min_seconds=_float(config.get("storeMinSeconds"), "storeMinSeconds",
                                     sp.DEFAULT_STORE_MIN_SECONDS, 0.0, 30.0),
            identities=sp.identities(hour),
            first_number=sp.first_number(hour.get("speakers")),
        )  # fmt: skip
        if switch == "persistent":
            out["global_degraded"] = _resolve_globally(
                ctx, config, result.state, hour, hour_id, log
            )
        scope.put(STATE_DOC, result.state, expected_revision=current.revision if current else 0)
        out["global_speakers"] = sp.global_speakers(result.state)
        out["assignment_id"] = str(result.state.get("assignment_id") or "")
        mapping = result.speaker_map
        out.update(
            {
                "merges": result.merges,
                "refused_merges": result.refused_merges,
                "new_speakers": result.new_speakers,
                "unvoiced": result.unvoiced,
                "hour_speakers": slot,
            }
        )
        if switch == "persistent":
            tagged = set(((hour.get("voice") or {}).get("tags") or {}).keys())
            out["voice_candidates"] = sp.candidates(result.state, hour_id)
            out["probes"] = sp.probes(result.state, tagged)
        for merge in result.merges:
            mapping.setdefault(merge["from"], merge["into"])

    out.update(
        {
            "speaker_map": mapping,
            "transcript": json.dumps(
                sp.relabel_cues(cues, mapping), ensure_ascii=False, separators=(",", ":")
            ),
            "segments": sp.relabel_rows(segments, mapping),
            "prior_readings": sp.relabel_rows(prior, mapping),
        }
    )
    # 1.3.0: no routing. The value 1.2.0 routed stays in the data for logs; the
    # match step runs either way and returns at once with no probes.
    route = "match" if out["probes"] else "done"
    out["route"] = route
    out["reason"] = "probes" if out["probes"] else mode
    log.info(
        "assign-hour-speakers: assigned",
        extra={
            "mode": mode,
            "locals": len(mapping),
            "merges": len(out["merges"]),
            "refused_merges": len(out["refused_merges"]),
            "new_speakers": len(out["new_speakers"]),
            "probes": len(out["probes"]),
        },
    )
    return NodeOutput(data=out)


def _registry_call(
    ctx: NodeContext, path: str, body: dict[str, Any], log: Any, metric: str
) -> tuple[str, dict[str, Any]]:
    """POST to the voice registry: ``("ok", data)``, ``("not_persistent", {})`` or
    ``("degraded", {"reason"})``. One retry after 1–2 s on 5xx, 429 or a timeout; a
    failure never fails the step (interviews are never blocked by the registry)."""
    url = f"{get_base_url()}{path}"
    reason = ""
    for attempt in (1, 2):
        try:
            response = ctx.http.post(url, json=body)
        except Exception as exc:  # noqa: BLE001 - a timeout or a dropped connection
            status, reason = 0, f"transport:{type(exc).__name__}"
        else:
            status = int(getattr(response, "status_code", 0) or 0)
            if status == 200:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                data = payload.get("data") if isinstance(payload, dict) else None
                return "ok", data if isinstance(data, dict) else (payload or {})
            text = str(getattr(response, "text", "") or "")
            if status == 409 and "VOICEPRINTS_NOT_PERSISTENT" in text:
                log.info("assign-hour-speakers: the switch left persistent; no registry call")
                return "not_persistent", {}
            reason = "server_error" if status >= 500 or status == 429 else "client_error"
        if attempt == 1 and (status == 0 or status == 429 or status >= 500):
            _sleep(random.uniform(1.0, 2.0))  # noqa: S311 - jitter
            continue
        break
    level = log.error if reason == "client_error" else log.warning
    level(
        "assign-hour-speakers: the voice registry call degraded",
        extra={"metric": metric, "reason": reason, "path": path},
    )
    return "degraded", {"reason": reason}


def _resolve_globally(
    ctx: NodeContext,
    config: dict[str, Any],
    state: dict[str, Any],
    hour: dict[str, Any],
    hour_id: str,
    log: Any,
) -> bool:
    """Resolve the hour's speakers against the registry when there is news (record).

    Updates ``state`` in place with the answer; returns whether the call degraded.
    """
    finalize = _json_value(config.get("finalize"), "finalize") in (True, "true", "True")
    should, request = sp.resolve_request(state, hour, finalize=finalize)
    if not should:
        return False
    source = _text(_json_value(config.get("sourceAssetId"), "sourceAssetId")) or _text(
        hour.get("source_asset_id")
    )
    if not source:
        log.warning("assign-hour-speakers: no source asset id; the registry is not called")
        return True
    body = {
        "hourAssetId": hour_id,
        "sourceAssetId": source,
        "assignmentId": str(state.get("assignment_id") or ""),
        "authorization": {
            "policyRef": _text(config.get("policyRef")) or POLICY_REF,
            "runId": str(ctx.node_run_id or ""),
        },
        **request,
    }
    outcome, data = _registry_call(
        ctx, "/entities/voices/resolve", body, log, "LiveHourVoiceRegistryDegraded"
    )
    if outcome != "ok":
        return outcome == "degraded"
    sp.apply_resolve(state, request, data)
    log.info(
        "assign-hour-speakers: resolved against the voice registry",
        extra={
            "speakers": len(request["speakers"]),
            "resolved": sum(1 for s in request["speakers"] if s.get("resolve")),
            "merged": len(data.get("merged") or []),
        },
    )
    return False


# ---------------------------------------------------------------- match


def _query(ctx: NodeContext, alias: str, vector: list[float], k: int) -> list[dict[str, Any]]:
    data = _check(
        ctx.http.post(
            f"{get_base_url()}/indexes/vector-routes/{alias}/query",
            json={"vector": vector, "k": k},
        ),
        f"the voiceprint route {alias!r} query",
    )
    hits = data.get("hits")
    return [h for h in hits if isinstance(h, dict)] if isinstance(hits, list) else []


def _holder(ctx: NodeContext, index_id: str, key: str) -> str:
    response = ctx.http.get(
        f"{get_base_url()}/entities/by-evidence",
        params={"modality": "voice", "vector_index_id": index_id, "vector_key": key},
    )
    if int(getattr(response, "status_code", 0) or 0) == 404:
        return ""
    data = _check(response, "the voice evidence lookup")
    return _text(data.get("entityId") or data.get("entity_id"))


def _person_name(ctx: NodeContext, entity_id: str) -> str:
    response = ctx.http.get(f"{get_base_url()}/entities/{entity_id}")
    if int(getattr(response, "status_code", 0) or 0) == 404:
        return ""
    return _text(_check(response, "the person read").get("name"))


def _match(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any):
    hour = _hour_asset(config, data)
    probes = _json_value(config.get("probes"), "probes") or []
    if not isinstance(probes, list):
        raise NodePermanentError("probes must be the assign step's probes")
    alias = _text(config.get("routeAlias")) or ROUTE_ALIAS
    index_id = _text(config.get("vectorIndexId")) or VECTOR_INDEX_ID
    k = _int(config.get("k"), "k", default=DEFAULT_K)
    min_score = _float(config.get("minScore"), "minScore", DEFAULT_MIN_SCORE, 0.0, 1.0)

    usable = [p for p in probes if isinstance(p, dict) and isinstance(p.get("vector"), list)]
    if not usable:
        return NodeOutput(
            data={
                **_blank(),
                "step": "match",
                "route": "done",
                "reason": "no_probes",
                "hour_asset_id": hour,
                "matches": [],
                "queries": 0,
            }
        )

    # Three concurrent rounds, each in a fixed order so the vote is the serial one's:
    # the probe queries, then each unique key's holder, then each person's name.
    with ThreadPoolExecutor(max_workers=MATCH_CONCURRENCY) as pool:
        all_hits = list(pool.map(lambda p: _query(ctx, alias, p["vector"], k), usable))
    sentence_hits: list[tuple[str, list[dict[str, Any]]]] = [
        (str(probe["speaker_id"]), hits) for probe, hits in zip(usable, all_hits, strict=True)
    ]
    keys: list[str] = []
    for _speaker, hits in sentence_hits:
        for hit in hits:
            key = _text(hit.get("key"))
            if (
                key
                and key not in keys
                and _text(hit.get("assetId")) != hour
                and float(hit.get("score") or 0.0) >= min_score
            ):
                keys.append(key)
    with ThreadPoolExecutor(max_workers=MATCH_CONCURRENCY) as pool:
        holders: dict[str, str] = dict(
            zip(keys, pool.map(lambda key: _holder(ctx, index_id, key), keys), strict=True)
        )
    votes = sp.vote(sentence_hits, holders, asset_id=hour, min_score=min_score)
    names: dict[str, str] = {}
    matches: list[dict[str, Any]] = []
    considered: dict[str, int] = {}
    for speaker, _hits in sentence_hits:
        considered[speaker] = considered.get(speaker, 0) + 1
    persons = sorted({p for speaker in considered for p in (votes.get(speaker) or {})})
    with ThreadPoolExecutor(max_workers=MATCH_CONCURRENCY) as pool:
        names.update(zip(persons, pool.map(lambda p: _person_name(ctx, p), persons), strict=True))
    for speaker in sorted(considered):
        people = []
        for person, entry in (votes.get(speaker) or {}).items():
            scores = entry["scores"]
            people.append(
                {
                    "entity_id": person,
                    "name": names[person],
                    "votes": entry["votes"],
                    "mean_score": round(sum(scores) / len(scores), 6),
                }
            )
        people.sort(key=lambda c: (-c["votes"], -c["mean_score"], c["entity_id"]))
        matches.append(
            {"speaker_id": speaker, "sentences": considered[speaker], "candidates": people}
        )
    out = {
        **_blank(),
        "step": "match",
        "route": "done",
        "reason": "matched",
        "hour_asset_id": hour,
        "matches": matches,
        "queries": len(sentence_hits),
    }
    log.info(
        "assign-hour-speakers: matched",
        extra={
            "speakers": len(matches),
            "queries": len(sentence_hits),
            "bound_keys": sum(1 for v in holders.values() if v),
        },
    )
    return NodeOutput(data=out)


# ---------------------------------------------------------------- relabel


def _relabel(config: dict[str, Any], data: dict[str, Any], log: Any) -> NodeOutput:
    """Map rows' window speaker ids to hour speakers, as ``assign`` relabels the tail.

    1.3.0: the frame reads run beside the voiceprint chain on the window's own ids;
    this applies the assign step's ``speaker_map`` (and its merges, each merged id
    taking the speaker it merged into) afterwards.
    """
    rows = _json_value(config.get("rows"), "rows")
    if rows in (None, ""):
        # Blank: the step's input (read-lower-thirds' output) carries the frames.
        rows = data.get("frames") or []
    if not isinstance(rows, list):
        raise NodePermanentError("rows must be a list of rows (read-lower-thirds' frames)")
    speaker_map = _json_value(config.get("speakerMap"), "speakerMap") or {}
    if not isinstance(speaker_map, dict):
        raise NodePermanentError("speakerMap must be the assign step's speaker_map")
    merges = _json_value(config.get("speakerMerges"), "speakerMerges") or []
    mapping = {str(k): str(v) for k, v in speaker_map.items() if v is not None}
    for merge in merges if isinstance(merges, list) else []:
        if isinstance(merge, dict) and merge.get("from") and merge.get("into"):
            mapping.setdefault(str(merge["from"]), str(merge["into"]))
    frames = sp.relabel_rows(rows, mapping)
    log.info(
        "assign-hour-speakers: relabelled", extra={"rows": len(frames), "locals": len(mapping)}
    )
    return NodeOutput(
        data={
            **_blank(),
            "step": "relabel",
            "hour_asset_id": _text(data.get("hour_asset_id")),
            "speaker_map": mapping,
            "frames": frames,
        }
    )


# ---------------------------------------------------------------- turns


def _maybe_int(value: Any, name: str) -> int | None:
    value = _json_value(value, name)
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {value!r}") from None


def _skip(out: dict[str, Any], reason: str, log: Any, **extra: Any) -> NodeOutput:
    out.update({"route": "skip", "reason": reason})
    log.info("assign-hour-speakers: turns skipped", extra={"reason": reason, **extra})
    return NodeOutput(data=out, routing_key="skip")


def _labels(
    ctx: NodeContext, hour_id: str, person_ids: list[str], log: Any
) -> dict[str, Any] | None:
    """One labels read per run, or ``None`` when it failed (the run then skips)."""
    params = {"assetId": hour_id}
    if person_ids:
        params["personIds"] = ",".join(sorted(person_ids)[:MAX_LABEL_PERSONS])
    try:
        response = ctx.http.get(f"{get_base_url()}/entities/voices/labels", params=params)
        status = int(getattr(response, "status_code", 0) or 0)
    except Exception as exc:  # noqa: BLE001 - a timeout or a dropped connection
        status, response = 0, None
        reason = f"transport:{type(exc).__name__}"
    else:
        reason = "server_error" if status >= 500 or status in (0, 429) else "client_error"
    if status == 200 and response is not None:
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else (payload if isinstance(payload, dict) else {})
    level = log.error if reason == "client_error" else log.warning
    level(
        "assign-hour-speakers: the labels read failed; the turns lane waits for the next run",
        extra={"metric": "LiveHourTurnsDegraded", "reason": reason, "status": status},
    )
    return None


def _hour_people(hour: dict[str, Any]) -> list[str]:
    people: set[str] = set()
    for record in (hour.get("speakers") or {}).values():
        if isinstance(record, dict) and record.get("entity_id"):
            people.add(str(record["entity_id"]))
    for tag in ((hour.get("voice") or {}).get("tags") or {}).values():
        if isinstance(tag, dict) and tag.get("entity_id"):
            people.add(str(tag["entity_id"]))
    for record in (hour.get("speakers") or {}).values():
        decided = record.get("decided") if isinstance(record, dict) else None
        if isinstance(decided, dict) and decided.get("person_id"):
            people.add(str(decided["person_id"]))
    return sorted(people)


def _bind(
    ctx: NodeContext,
    config: dict[str, Any],
    hour: dict[str, Any],
    hour_id: str,
    assignment_id: str,
    global_ids: dict[str, Any],
    log: Any,
) -> None:
    """Bind resolved hour speakers' clusters to the persons their cards name (record)."""
    tags = (hour.get("voice") or {}).get("tags") or {}
    bindings: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for speaker, entry in sorted(global_ids.items()):
        if not isinstance(entry, dict) or not entry.get("globalSpeakerId"):
            continue
        tag = tags.get(speaker) if isinstance(tags.get(speaker), dict) else {}
        record = (hour.get("speakers") or {}).get(speaker)
        record = record if isinstance(record, dict) else {}
        person, via = "", ""
        if record.get("name_source") in ("confirmed", "own_turn") and record.get("entity_id"):
            person = str(record["entity_id"])
            via = "confirmed" if record["name_source"] == "confirmed" else "card"
        elif tag.get("via") in ("card", "confirmed") and tag.get("entity_id"):
            person, via = str(tag["entity_id"]), str(tag["via"])
        if person and person != str(entry.get("personId") or ""):
            bindings.append({"hourSpeakerId": speaker, "personId": person, "via": via})
        if tn.voice_conflict(tag, entry.get("personId")):
            conflicts.append(
                {
                    "hourSpeakerId": speaker,
                    "clusterPersonId": str(entry["personId"]),
                    "tagPersonId": str(tag["entity_id"]),
                }
            )
    if not bindings and not conflicts:
        return
    body = {
        "hourAssetId": hour_id,
        "assignmentId": assignment_id,
        "authorization": {
            "policyRef": _text(config.get("policyRef")) or POLICY_REF,
            "runId": str(ctx.node_run_id or ""),
        },
        "bindings": bindings[:50],
        "conflicts": conflicts[:50],
    }
    _registry_call(ctx, "/entities/voices/bind", body, log, "LiveHourTurnsDegraded")


def _turns(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], log: Any):
    """Write the hour's speaker-turns lane by range (decision D17–)."""
    hour_id = _hour_asset(config, data)
    out = {**_blank(), "step": "turns", "hour_asset_id": hour_id}
    if _json_value(config.get("shadow"), "shadow") in (True, "true", "True"):
        return _skip(out, "shadow", log)
    hour = _hour(ctx)
    to_ms = _maybe_int(config.get("headMs"), "headMs")
    if to_ms is None:
        to_ms = _maybe_int(config.get("closeHeadMs"), "closeHeadMs")
    if to_ms is None:
        to_ms = _maybe_int(hour.get("hour_end_ms"), "hour_end_ms")
    if to_ms is None:
        to_ms = _maybe_int(hour.get("processed_until_ms"), "processed_until_ms")
    if to_ms is None or to_ms <= 0:
        return _skip(out, "no_range", log)

    speaker_map = _json_value(config.get("speakerMap"), "speakerMap")
    mode = _text(_json_value(config.get("mode"), "mode"))
    switch = _text(_json_value(config.get("voicePersistence"), "voicePersistence"))
    assignment_id = _text(_json_value(config.get("assignmentId"), "assignmentId"))
    global_ids = _json_value(config.get("globalSpeakers"), "globalSpeakers") or {}
    if not isinstance(global_ids, dict):
        raise NodePermanentError("globalSpeakers must be the assign step's global_speakers")

    scope = ctx.state.step()
    stored = scope.get(tn.TURNS_DOC)
    state = stored.value if stored is not None else None
    names_only = not isinstance(speaker_map, dict)
    if names_only:
        mode = str((state or {}).get("mode") or "")
        if not mode:
            return _skip(out, "no_speaker_map", log)
    elif mode not in sp.MODES:
        raise NodePermanentError(f"mode must be one of {list(sp.MODES)}; got {mode!r}")
    out["mode"] = mode
    out["voice_persistence"] = switch

    # Every lane read is ranged: a live or stalled hour refuses a whole-lane read.
    existing = tn.existing_rows(
        ctx.assets.list_segments(hour_id, "audio.speaker-turns", from_ms=0, to_ms=to_ms)
    )
    if names_only and not assignment_id:
        # The close route has no assign output: the rows name the assignment they came from.
        seen = [str(r["speakerAssignmentId"]) for r in existing if r.get("speakerAssignmentId")]
        assignment_id = max(set(seen), key=seen.count) if seen else ""
    if switch == "persistent" and not names_only and assignment_id:
        _bind(ctx, config, hour, hour_id, assignment_id, global_ids, log)
    hour_speakers = hour.get("speakers") or {}
    people = _hour_people(hour)
    labels: dict[str, Any] = {"speakers": {}, "persons": {}}
    if people or mode == "voiceprint":
        read = _labels(ctx, hour_id, people, log)
        if read is None:
            return _skip(out, "entity_check_degraded", log)
        labels = read
    persons = labels.get("persons") or {}
    speaker_labels = labels.get("speakers") or {}
    tags = (hour.get("voice") or {}).get("tags") or {}

    def label_of(key: str) -> dict[str, Any]:
        if mode != "voiceprint" or not assignment_id:
            return {}
        entry = speaker_labels.get(f"{assignment_id}/{key}")
        return entry if isinstance(entry, dict) and entry.get("status") == "active" else {}

    absorbed = tn.absorbed_records(hour_speakers, speaker_map if not names_only else None, mode)

    def names_for(keys: set[str]) -> dict[str, dict[str, Any]]:
        out_names: dict[str, dict[str, Any]] = {}
        for key in keys:
            out_names[key] = tn.precedence(
                tn.records_for(key, hour_speakers, absorbed),
                tags.get(key) if isinstance(tags.get(key), dict) else None,
                label_of(key).get("personId"),
                persons,
            )
        return out_names

    if names_only:
        if mode == "voiceprint":
            key_of = {str(r.get("speaker")): str(r.get("speaker")) for r in existing}
        else:
            numbers = (state or {}).get("numbers") or {}
            key_of = {f"H{n}": k for k, n in numbers.items()}
        desired = tn.names_only(existing, key_of=key_of, names=names_for(set(key_of.values())))
    else:
        cues = tn.build_cues(
            ctx.assets.list_segments(hour_id, "audio.transcript", from_ms=0, to_ms=to_ms)
        )
        keys = tn.final_keys(cues, mode, speaker_map, hour_speakers)
        distinct = {k for k in keys if k is not None}
        if mode == "voiceprint":
            speaker_of = {k: k for k in distinct}
            new_state = {"schema": tn.TURNS_SCHEMA, "mode": mode, "numbers": {}, "next": 1}
            reset = bool(state) and (state or {}).get("mode") not in (None, mode)
        else:
            new_state, reset = tn.number(
                cues, keys, state, existing, mode=mode, hour_speakers=hour_speakers
            )
            speaker_of = {k: f"H{new_state['numbers'][k]}" for k in distinct}
        global_of: dict[str, str] = {}
        if mode == "voiceprint":
            for key in distinct:
                gid = label_of(key).get("globalSpeakerId") or (global_ids.get(key) or {}).get(
                    "globalSpeakerId"
                )
                if gid:
                    global_of[key] = str(gid)
        desired = tn.desired_rows(
            cues,
            keys,
            existing,
            head_ms=to_ms,
            speaker_of=speaker_of,
            names=names_for(distinct),
            global_ids=global_of,
            assignment_id=assignment_id if mode == "voiceprint" else None,
        )
        out["numbering_reset"] = reset
        if new_state != state:
            scope.put(tn.TURNS_DOC, new_state, expected_revision=stored.revision if stored else 0)

    route, result = tn.diff_slice(desired, existing)
    out["rows"] = len(desired)
    if route == "skip":
        if result["reason"] == "no_rows":
            log.warning("assign-hour-speakers: no turn rows for the hour; the lane is left alone")
        return _skip(out, result["reason"], log, rows=len(desired))
    if result.get("narrowed"):
        log.warning(
            "assign-hour-speakers: the rewrite exceeded one slice; older rows wait",
            extra={"rows": len(desired)},
        )
    out.update(
        {
            "route": "write",
            "reason": "changed",
            "items": [tn.lane_item(r) for r in result["items"]],
            "slice_start_seconds": round(result["from_ms"] / 1000.0, 3),
            "slice_end_seconds": round(result["to_ms"] / 1000.0, 3),
        }
    )
    log.info(
        "assign-hour-speakers: turns to write",
        extra={
            "mode": mode,
            "items": len(out["items"]),
            "from_ms": result["from_ms"],
            "to_ms": result["to_ms"],
            "names_only": names_only,
        },
    )
    return NodeOutput(data=out, routing_key="write")


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """``plan`` the speaker mode, ``assign`` hour speakers, ``match`` them across hours,
    ``relabel`` frame rows, or write the hour's speaker ``turns``."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    step = _text(config.get("step")) or "assign"
    if step not in STEPS:
        raise NodePermanentError(f"step must be one of {list(STEPS)}; got {step!r}")
    if step == "plan":
        return _plan(ctx, config, data, log)
    if step == "assign":
        return _assign(ctx, config, data, log)
    if step == "turns":
        return _turns(ctx, config, data, log)
    if step == "relabel":
        return _relabel(config, data, log)
    return _match(ctx, config, data, log)
