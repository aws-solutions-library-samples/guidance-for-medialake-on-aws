"""Reconcile Live Partition node handler (1.8.1).

**What 1.8.1 changes: one conversation is one interview and one story, and the card
names the person.** Found by the first live validation of 1.8.0 on a test deployment:

* an interview straight after another with the same guest voice and a
  host in common continues it even when a host has not spoken in it yet
  (``reconcile._continues``), and the first one waits for up to ``2 * settle_k`` runs
  of the next before it settles (``reconcile._waits_for_continuation``), so the run that
  can join them still sees both open.
* At hour close the adjacent-story merge also checks stories still open, when both have
  the same named guest (``stories._merge_adjacent``): a story open when its hour closed
  was never checked, because the run that closed it was in the next hour.
* A person this hour minted for a guest's spoken name takes the speaker's card name
  (``live.card_renames``, ``rename_participant`` with the spoken form as an alias) before
  any title or summary is written.
* Beside a named host, a speaker that nothing identifies is not a guest
  (``live.has_guest``); an interview minted ``live`` that settles without a guest is
  reclassified as a monologue and archived (``reconcile._reclassify_hostless``).

**What 1.8.0 changes: the model's story call is trusted.** A ``continues`` claim is
refused only when the story is not open or lies beyond ``storyMaxGapSeconds``; neither
title wording nor entities refuse it. The hard-conflict test (``stories._hard_conflict``:
both have a named interview guest, the guests differ, and they share no key person or
organization once the guests' own organizations are left out) applies only to joins the
model did not ask for: a ``new`` claim's same-subject join and the hour-close merge of
adjacent stories. The introduction right before an interview joins the interview's story
when it names the guest or the subject (``stories._apply_intro_rule``), and a
``continues`` that met its story closed merges into it at hour close. Rounds 1-7 of the
live validation each needed a new patch to the old title and entity vetoes.

**What 1.7.6 changes: an introduction and its interview are one story.** A ``continues``
claim with ``same_event``, ``same_subject`` or ``same_key_entities`` evidence is accepted
when the part is within 30 s of the story's nearest part, no other story's part is
between them and they share a key person or organization: subject-title similarity no
longer vetoes it (``stories.assign``). On a test deployment an introduction naming only Bridgewater
and the Bridgewater interview 4 s later were minted as two stories. At hour close, and
whenever a run closes a story, two final stories of the source whose parts are adjacent
and that share a key person or organization are merged (``stories._merge_adjacent``):
the parts and their ``part-of-story`` links move to the longer story and the other is
archived naming it. Tombstones keep their parts (up to 16) so a story closed before the
hour ends can still be merged.

**What 1.7.5 changes: the decided person's name, and one interview across a change of
topic.** A participant whose speaker the decision named (a face or voice match) is named
by that person's own name when the hour's name lookup did not find the person
(``live.person_name``): the summary request's participants and cue labels, the canonical
titles, and the variants a summary's echo of the transcript's spelling is replaced from.
On a test deployment the host's face matched person "David Gura" while the transcript said "David
Guerra", and two summaries wrote "Guerra". ``decide`` also joins an interview that starts
where the one before it ends, with the same speakers and nothing between them, into one
continuous part (``reconcile.join_across_breaks``): the partition had split
one conversation at a change of topic and two interviews were minted 0.25 s apart.

**What 1.7.4 adds: one interview across the presenter's piece, and whole-interview
titles.** ``decide`` joins two parts of one interview (the same interviewer and guest)
across a short monologue as well as ad breaks: a monologue of at most three minutes that
does not start a new story, spoken by the interview's own people or naming one of them,
is the interview's speaking time (``reconcile.bridges``). Such a monologue
right after an interview keeps it open, as a break does, until the segment after it has
held. The stretch between the parts stays inside ``storyMaxGapSeconds`` and 600 s. ``ack``
takes ``summarizedActions`` (the summarize step's actions): each applied
``summarize_interview`` whose result carries a title (``summarize-live-interview``
1.3.0) records it on that seq's segment, so the interview lane's rows and any later entity
write carry the title made from the whole interview instead of the partition's subject.

**What 1.7.3 adds: a bounded tail joins back.** ``decide`` takes ``tailCutMs``
(``live-hour-advance-prepare`` 1.6.0's ``tail_cut_ms``): where a bounded partition tail
starts inside the hour's oldest open segment. The partition's first part, when it is the
same kind, is joined back to that segment's start with the segment's participants,
mentions, topics, places, guest start and break spans before the cut; otherwise the
segment ends where the part starts. An open interview of four minutes or more keeps its
opening cues (``head_cues``) while a run still sees them, so its summary and its story
excerpt still read the opening after the tail is cut; a settled segment drops them.
Without ``tailCutMs`` the node behaves as 1.7.2.

**What 1.7.2 adds: the apply runs in its own run.** ``pending`` and ``ack`` take
``hourAssetId``: with it set they read and write that hour's document (its own state
group) instead of the run's group, so a separate apply run (the live hour template's
``apply`` route, grouped apart from the hour so it never holds a window run back) claims,
applies and acknowledges the hour's actions. ``pending`` with ``claim: false`` passes its
input through with no claim and no state read, so a window run can keep it as the fork
of its parallel stages without taking the actions from the apply run.

**What 1.7.1 changes: a segment's own guest label wins.** A ``continues`` claim whose
target story shares this segment's own guest (``side: guest``) is accepted without the
title-similarity check, so a guest's introduction and the interview that follows stay one
story. A participant labelled ``side: guest`` is a guest even when the source's recorded
hosts list them (one ``side: host`` label records a person for good, which turned every
later interview of a mislabelled guest into a monologue), stays a story key entity, and is
taken off the recorded hosts.

**What 1.7.0 adds: the apply moves one run later, and the close hands off** (live
hour speed-up). ``mode: pending`` claims the hour's pending actions (and the source's
stories batch) at the start of a run, so the run's summarize and materialize steps can
apply them beside the speaker steps instead of after ``decide``; its output is its
input (the prepare step's output) plus ``pending_actions``, on ``output``, with no
routing. ``decide`` leaves the actions it adds for the next run, embeds each
``summarize_interview``'s transcript as ``cues``, and in ``shadow`` emits no lane rows.
``ack`` with ``deferFinal`` keeps a ``finalizing`` hour open while unapplied actions
remain and routes ``apply`` (the story summarize, materialize and ack steps apply them
and commit ``final``). A committed close moves the hour's ``open-hours`` entry to
``post_close``; ``mode: post_close`` (the sweep's spawned run, after the faces seal)
removes it and routes ``finalized`` when validate-hour is due, else ``done``. Decide
also keeps a segment in one story, needs subject agreement to continue a story, joins
a same-subject story inside ``storyMaxGapSeconds`` across hours, mints no interview
without a non-host guest, and names participants by their resolved person.

**What 1.6.0 adds: one decision point for who a speaker is** (person-faces, decisions
U3, U4, U9b). ``decide`` (and the model-free close) read, besides the hour, the faces
branch's speaker evidence and on-screen decisions (settings ``speakerFaces`` and
``facePeople`` when the run's ``assign-hour-faces`` step ran, else the ``hour-faces``
pipeline document through the read-only ``faces`` slot), the voice registry's labels for
the hour under ``speakerAssignmentId`` (the cluster person, the hour document
remembering the id for the close paths), and the reviewers' ``HUMANDECISION#`` rows under
the current voice and faces assignment ids. ``reconcile.apply_fusion`` decides each hour
speaker by the precedence of ``precedence.py`` (human, own card, voice and face agreeing,
voice cluster, face, voice tag, spoken name; disagreeing biometrics are evidence for
neither) and stores it on ``hour.speakers[H].decided``, which the participant links, the
turn rows and the appearance rows read. Every lower row naming someone else is raised once
as an ``evidence.conflict`` (``POST /entities/identity/conflicts``), and a card that names
P1 while the voice or face names P2 is sent to ``POST
/entities/identity/evidence-agreements``, where name variants may be merged
automatically. A failed identity read keeps the hour's earlier decisions
(``LiveHourFusionDegraded``); the output's ``fusion`` reports the decisions and what was
sent. With no faces document and no voice registry the decision rests on the hour's own
evidence (a confirmation, the card, the tag, a spoken name).

**What 1.5.0 adds: live stories and the guest start** (live stories spec).

- *Guest start.* ``decide`` takes ``transcript`` (the cues the partition prompt saw); each
  interview records ``guest_start_ms``, the first cue of a ``side: guest`` participant at
  least 2 s in and outside every ad break, and the final interview and its
  ``contains-interview`` link carry ``guestStartTime``. An unparsable transcript computes
  none this run (``LiveGuestStartUnavailable``).
- *Stories.* With ``liveStories`` true, in ``decide`` (never ``shadow``), the segments a
  run settles are assigned to the source's stories (``stories.py``): the prompt's claim is
  checked (1.8.0: the story is open and inside ``storyMaxGapSeconds``), a refused claim
  becomes a separate story and a ``possibly-same-story`` proposal, and a story goes final
  ``storyIdleSeconds`` after its last part in settled media time. The ``stories`` document
  (group = the source asset id) holds the open stories and their own outbox (ids
  ``s{n}``) and is committed **before** the hour: a ``stories`` conflict re-reads stories
  only, an ``hour`` conflict re-reads both, and a re-settled segment reuses its story
  through ``parts_index``. ``pending_actions`` is the hour's pending actions followed by
  the stories outbox's, less a ``part-of-story`` that waits on another hour's interview
  while that hour is open and not stale (that hour's runs apply it). ``story_lane_items`` (with its bounds) is the hour's
  ``editorial.stories`` lane, set when the run added a part and in the ``finalizing``
  re-run. Every stories commit writes the source's ``open-story-sources`` entry, removed
  only when it has no open story and nothing pending.
- *Stories-only run.* ``storiesClose`` true (the sweep re-drove a source): ``decide``
  reads no hour, closes stories idle in wall time when no hour of the source is open, and
  routes ``stories`` with the stories outbox's pending actions; ``ack`` acknowledges only
  the stories document and routes ``done``.
- *Acknowledge.* ``s…`` ids are acknowledged against the stories outbox with the same
  attempt and dead-letter rules (``LiveStoryActionDeadLettered``). A story-entity action
  failing ``ENTITY_MERGED``, ``ENTITY_TRASHED``, ``ENTITY_PURGING`` or ``NOT_FOUND`` closes
  the story ``entity_unavailable``; a link failure never does. ``p-`` ids are ignored.

With ``liveStories`` false (the default) and no transcript the node behaves as 1.4.0.

**What 1.4.0 adds: interview summaries**. In
``decide`` mode an interview that becomes final (it settles, a finalize settles it, or the
backstop mints it) also gets one ``summarize_interview`` action, after its links: its final
metadata with ``summaryStatus: pending`` and a ``request`` (span, parts with the ad breaks
cut out, participants with their person, the hour's speaker names, organizations, topics,
places, mentioned people). ``summarize-live-interview`` fills it in and
``materialize-entity-graph`` 1.7.0 applies it. A model-free close emits none and records
``summaryStatus: not_run`` with ``summaryReason: closed_without_model``; the new setting
``summarizeInterviews`` (default true) switched off emits none and records
``summaryStatus: skipped`` with ``summaryReason: disabled``. A live (``on_open``) interview
keeps the boundary reason until it is final.

**What 1.3.0 adds: failure injection** (``faults.py``). The
``faultInjection`` setting, off unless an entry names an hour asset or a source, hosts two of the
pipeline's injection points in ``shadow`` and ``decide``: ``kill_after_readings`` (the run
dies after the ``readings`` write and before the ``hour`` commit) and
``kill_after_decide`` (the run dies after the ``hour`` commit, before its actions are
applied and acknowledged). Each fires ``times`` times per hour, counted in the hour
group's ``faults`` document before the error, so the next run recovers. With the setting
empty the node behaves exactly as 1.2.0.

**What 1.2.0 adds**:
live entities, the lane, and the model-free close.

- *Live entities.* ``decide`` (the live mode) mints an interview when it settles,
  directly ``final`` (``provisional: on_close``; ``on_open`` is kept), and
  emits its links in the same outbox: ``set_participants`` (``contains-interview`` from
  the hour, ``has-participant`` from the interview and the hour,
  ``features-organization``, ``about-topic``), ``upsert_mention`` and, for a person
  mentioned earlier in the hour who now speaks, ``retract_mention``. Endpoints come from
  ``lookup`` (``collect-entities``' output), folded into ``hour.resolved``. Every link is
  closed: it carries the interview's start and end. A card that
  later names a speaker of a written interview re-points its participant links to the
  card's person (``retract_mention`` then ``set_participants``), or, when the card name
  resolves to no one, renames the person this hour minted for the spoken name
  (``rename_participant``, the spoken form kept as an alias).
- *The lane.* The outputs ``lane_items``, ``lane_from_seconds`` and ``lane_to_seconds``
  are the interview rows of the range the run changed (from the hour's tail start before
  the run to its head; a finalize and a close, from the hour's start, so a row a lost
  lane write left ``live`` ends ``final``), for a range write by
  ``update-asset-metadata``: an open interview
  is ``status: live``, a settled one ``final`` with its ``interviewEntityId``. Shadow runs
  return no bounds, so the lane step writes nothing.
- *Close.* With ``hour.closing`` set (``live-hour-advance-prepare`` records it when it
  routes ``close``), or ``mode: close_only``, the step takes no partition: it settles
  every open segment at ``min(hour_end_ms, processed_until_ms)``, mints what meets the
  minimum as ``final`` with ``closedReason``, keeps ``outbox.pending`` and commits
  ``finalizing`` with ``closed_via: close_only``. A ``finalizing`` hour (a finalize or
  close whose acknowledgement did not run) is not reconciled again: its pending actions
  and lane rows are emitted as they stand.
- *Acknowledge.* ``ack`` routes ``finalized`` after a normal finalize (seal, validate),
  ``closed`` after a close of an hour that is not stalled (seal only), and ``done`` after a
  stalled close (the timeline is still open, so it is not sealed). A forced close
  (``stalled``, ``finalize_failed``) emits ``LiveHourFinalizeForceClosed`` with the
  dimensions ``Deployment`` and ``Deployment, reason``, which the pipelines service stack
  alarms on.
- ``shadow: true`` runs ``decide`` as ``shadow`` (one package variable drives this and
  ``collect-entities``' ``resolveOnly``).

**What 1.1.0 adds**: hour speakers and stored
voiceprints. ``decide`` and ``shadow`` take the speaker step's results
(``assign-hour-speakers``: its mode, the switch, the locals map, merges and each
speaker's best voiceprints), the cross-hour matches and the run's resolved people. They
fold merged speakers, apply the prompt's ``speaker_map`` in ``model_hint`` mode when it is
one-to-one, record each speaker's window-local ids, and with the switch ``persistent``:
bind card-named speakers to their person, tag speakers by voice under the five safeguards
(the rest become ``hour.voice.proposals``; a card that names someone else wins and counts
``LiveHourVoiceConflict``), and select up to three voiceprints of each newly card-bound
speaker to store. The selection is the run's ``vectors`` output (``store-embeddings``
writes them) and an ``attach_voice_evidence`` action, emitted in ``shadow`` too.
``ack`` records applied attaches and moves the keys of an attach that will never apply
(dead-lettered, or still pending when the hour goes final) to ``hour.voice.discard``
(a 409 one also raises a ``pointer_held`` proposal and counts ``LiveHourVoiceConflict``),
then deletes them from the speaker index (``DELETE /indexes/vector-routes/{alias}/vectors``
with ``keys``) and clears them.

The decide and acknowledge steps of ``live-hour-interviews-incremental`` (pipeline-state). A live hour is partitioned again on every transcript commit, but only
its unsettled tail; this node folds that tail partition into the hour's state, settles
what has stopped changing, and records what to write as an outbox of actions.

**mode: shadow** and **mode: decide.** Reads ``hour`` (the run's group is the hour asset),
reconciles the partition (``reconcile.decide_run``: clip at the settled point, match to
the open segments, split, merge, settle a prefix), and commits in this order:

1. this run's frame readings into ``readings`` with ``update``, merged by key, so a
   repeat is a no-op; every reader ignores readings at or past
   ``processed_until_ms``, so a crash before step 2 leaves nothing anyone reads;
2. ``hour`` with ``put`` at the revision read, with ``processed_until_ms`` moved to the
   run's head and the new actions in ``outbox.pending``.

A revision conflict re-reads ``hour`` and re-applies the same partition; when the fresh
state is already at or past this run's head the run is a no-op (another run covered it,
step 8). ``shadow`` (the early rollout stages) emits no action: the state is
the result, and ``validate-hour`` compares it with the whole-hour reference. ``decide``
emits the interview actions. A finalize run settles every open segment at the hour's end
and commits ``status: finalizing``.

**mode: ack.** Removes the actions the apply steps applied from ``outbox.pending``,
counts an attempt on each failed one, and moves an action that reached
``deadLetterAfter`` attempts (with its dependants) to ``outbox.failed``, emitting
``LiveHourActionDeadLettered``. An hour that was ``finalizing`` is committed ``final`` and
removed from its source's ``open-hours`` index bucket.

Routes: ``shadow`` / ``live`` after a reconcile, ``skip`` for a no-op, ``finalized`` /
``done`` after an acknowledgement.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime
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

import faults as f  # noqa: E402
import identity_client as ic  # noqa: E402
import reconcile as r  # noqa: E402
import stories as st  # noqa: E402
import voice as v  # noqa: E402
from medialake_node_core.service_urls import get_base_url  # noqa: E402
from medialake_node_core.state import (  # noqa: E402
    NO_CHANGE,
    StateRevisionConflict,
    StateTooLarge,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

MODES = ("shadow", "decide", "ack", "close_only", "pending", "post_close")
CLOSE_REASONS = ("complete", "stalled", "finalize_failed")
FORCED_REASONS = ("stalled", "finalize_failed")
HOUR_SLOT = "hour"
READINGS_SLOT = "readings"
INDEX_SLOT = "open_hours"
#: 1.5.0: the source's stories (group = the source asset id) and the index of sources with
#: open stories or pending story actions (the open-hours buckets).
STORIES_SLOT = "stories"
#: 1.6.0: the faces branch's pipeline document (``hour-faces``), read only.
FACES_SLOT = "faces"
DEFAULT_POLICY_REF = "live-hour-interviews"
#: An assignment id the human-decisions read accepts.
ASSIGNMENT_ID = re.compile(r"^[a-z0-9]{16,32}$")
#: The agreements route takes at most this many per call.
MAX_AGREEMENTS_PER_CALL = 20
STORY_INDEX_SLOT = "open_story_sources"
#: Re-applications of one partition after a revision conflict before the step retries.
MAX_CONFLICTS = 4
DEFAULT_DEAD_LETTER_AFTER = 3
INDEX_BUCKETS = 8
VOICE_ROUTE_ALIAS = "audio-speaker-segment"
#: The keyed vector delete's limit (indexes ``MAX_DELETE_KEYS``).
DELETE_BATCH = 100


def _execution_id(ctx: NodeContext) -> str:
    """The run's execution id (what a ``pending`` claim records)."""
    return str(getattr(ctx, "execution_id", "") or "")


def _hour_scope(ctx: NodeContext, config: dict[str, Any]) -> Any:
    """1.7.2: the hour's state scope: ``hourAssetId``'s group when set, else the run's."""
    hour = _text(config.get("hourAssetId"))
    if hour and not _unresolved(hour):
        return ctx.state.pipeline(group=hour)
    return ctx.state.pipeline()


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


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


def _bool(value: Any, name: str) -> bool:
    value = _json_value(value, name)
    if value is None or value == "":
        return False
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise NodePermanentError(f"{name} must be true or false; got {value!r}")


def _int(value: Any, name: str, *, default: int | None = None, low: int = 0, high: int = 10**9):
    value = _json_value(value, name)
    if value is None or value == "":
        if default is None:
            raise NodePermanentError(f"{name} is required")
        return default
    if isinstance(value, bool):
        raise NodePermanentError(f"{name} must be an integer; got {value!r}")
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be an integer; got {value!r}") from None
    if not low <= number <= high:
        raise NodePermanentError(f"{name} must be from {low} to {high}; got {value!r}")
    return number


def _walk(data: Any, path: str) -> Any:
    node = data
    for part in [p for p in path.split(".") if p]:
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.isdigit():
            index = int(part)
            node = node[index] if index < len(node) else None
        else:
            return None
    return node


def _from_inputs(inputs: NodeInput, path: str) -> Any:
    """``path`` in the primary input, else in the first secondary input that has it."""
    data = inputs.data if isinstance(inputs.data, dict) else {}
    found = _walk(data, path)
    if found is not None:
        return found
    for secondary in (getattr(inputs, "inputs", None) or {}).values():
        sec = getattr(secondary, "data", None)
        found = _walk(sec if isinstance(sec, dict) else {}, path)
        if found is not None:
            return found
    return None


def _index_group(source_asset_id: str) -> str:
    """``live-hour-advance-prepare``'s bucket rule: SHA-256's first byte, mod 8."""
    digest = hashlib.sha256(source_asset_id.encode("utf-8")).digest()
    return f"_index-{digest[0] % INDEX_BUCKETS}"


def _emf(
    ctx: NodeContext,
    metrics: dict[str, int],
    *,
    dimensions: list[list[str]] | None = None,
    **properties: Any,
) -> None:
    """One CloudWatch embedded-metric document on stdout (dimension ``NodeId`` by default).

    EMF is read from the function's stdout, which is why this writes there directly
    instead of through the logger (the logger wraps every line in its own envelope).
    Alarmed metrics pass ``dimensions`` naming ``Deployment`` (``{prefix}-{env}``).
    """
    if not metrics:
        return
    namespace = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Nodes")
    document = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": dimensions or [["NodeId"]],
                    "Metrics": [{"Name": name, "Unit": "Count"} for name in sorted(metrics)],
                }
            ],
        },
        "NodeId": ctx.node_id or "reconcile-live-partition",
        "Deployment": f"{os.environ.get('RESOURCE_PREFIX', '')}-{os.environ.get('ENVIRONMENT', '')}",
        "pipeline_id": ctx.pipeline_id,
        **properties,
        **metrics,
    }
    sys.stdout.write(json.dumps(document, default=str) + "\n")


# ---------------------------------------------------------------- outputs


def _blank() -> dict[str, Any]:
    return {
        "mode": "",
        "route": "",
        "reason": "",
        "hour_asset_id": "",
        "hour_revision": 0,
        "status": "",
        "finalize": False,
        "processed_until_ms": 0,
        "settled_until_ms": 0,
        "segments_open": 0,
        "segments_settled": 0,
        "interviews": 0,
        "settled_now": [],
        "merged": [],
        "retracted": [],
        "split": [],
        "actions": [],
        "action_count": 0,
        "readings_written": 0,
        "conflicts": 0,
        "partition_attempts": 0,
        "pending_count": 0,
        "failed_count": 0,
        "dead_lettered": [],
        "finalized": False,
        "pending_actions": [],
        "asset_id": "",
        "modality": "audio",
        "model": {"modelId": v.MODEL_ID, "modelVersion": v.MODEL_VERSION},
        "vectors": [],
        "voice": {},
        "discarded": 0,
        "lane_items": [],
        "lane_from_seconds": None,
        "lane_to_seconds": None,
        "closed_reason": "",
        "forced_close": False,
        "story_lane_items": [],
        "story_lane_from_seconds": None,
        "story_lane_to_seconds": None,
        "stories_closed": [],
        "retitled": [],
        "fusion": {},
    }


def _claimed_ids(hour: dict[str, Any], execution_id: str) -> set[str]:
    """1.7.0: the action ids this execution's ``pending`` step claimed."""
    claimed = (hour.get("outbox") or {}).get("claimed") or {}
    if not execution_id or not isinstance(claimed, dict):
        return set()
    if str(claimed.get("execution_id") or "") != execution_id:
        return set()
    return {str(i) for i in claimed.get("ids") or []}


def _summary(hour: dict[str, Any], revision: int, execution_id: str = "") -> dict[str, Any]:
    segments = [s for s in hour.get("segments") or [] if isinstance(s, dict)]
    box = hour.get("outbox") or {}
    claimed = _claimed_ids(hour, execution_id)
    return {
        "hour_asset_id": str(hour.get("hour_asset_id") or ""),
        "hour_revision": revision,
        "status": str(hour.get("status") or ""),
        "processed_until_ms": int(hour.get("processed_until_ms") or 0),
        "settled_until_ms": int(hour.get("settled_until_ms") or 0),
        "segments_open": sum(1 for s in segments if s.get("status") == "open"),
        "segments_settled": sum(1 for s in segments if s.get("status") == "settled"),
        "interviews": sum(1 for s in segments if s.get("kind") == r.INTERVIEW),
        "pending_count": len(box.get("pending") or []),
        "failed_count": len(box.get("failed") or []),
        "pending_actions": [
            a
            for a in box.get("pending") or []
            if not (isinstance(a, dict) and str(a.get("id")) in claimed)
        ],
        "asset_id": str(hour.get("hour_asset_id") or ""),
        "closed_reason": str(hour.get("closed_reason") or ""),
    }


def _lane_fields(result: Any) -> dict[str, Any]:
    if result.lane_from_ms is None or result.lane_to_ms is None:
        return {"lane_items": [], "lane_from_seconds": None, "lane_to_seconds": None}
    return {
        "lane_items": result.lane_items,
        "lane_from_seconds": round(result.lane_from_ms / 1000.0, 3),
        "lane_to_seconds": round(result.lane_to_ms / 1000.0, 3),
    }


# ---------------------------------------------------------------- 1.5.0 stories


def _story_settings(config: dict[str, Any]) -> tuple[bool, dict[str, int], bool]:
    """``(liveStories, {max_gap_seconds, idle_seconds}, storiesClose)`` with bounds."""
    live = _bool(config.get("liveStories"), "liveStories")
    max_gap = _int(
        config.get("storyMaxGapSeconds"), "storyMaxGapSeconds",
        default=st.DEFAULT_MAX_GAP_SECONDS, low=st.MAX_GAP_BOUNDS[0], high=st.MAX_GAP_BOUNDS[1],
    )  # fmt: skip
    idle = _int(
        config.get("storyIdleSeconds"), "storyIdleSeconds",
        default=st.DEFAULT_IDLE_SECONDS, low=st.IDLE_BOUNDS[0], high=st.IDLE_BOUNDS[1],
    )  # fmt: skip
    if idle < max_gap:
        raise NodePermanentError(
            f"storyIdleSeconds ({idle}) must not be below storyMaxGapSeconds ({max_gap})"
        )
    stories_close = _bool(config.get("storiesClose"), "storiesClose")
    return live, {"max_gap_seconds": max_gap, "idle_seconds": idle}, stories_close


def _cues(ctx: NodeContext, config: dict[str, Any], log: Any) -> list[dict[str, Any]] | None:
    """The transcript the prompt saw, as cues; ``None`` when absent or unparsable.

    An unparsable one is not fatal: the run computes no guest start
    (``LiveGuestStartUnavailable``) and an earlier run's value stays.
    """
    raw = config.get("transcript")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    cues = None if _unresolved(raw) else r.parse_cues(raw)
    if cues is None:
        log.warning("LiveGuestStartUnavailable: the transcript is not a list of cues")
        _emf(ctx, {"LiveGuestStartUnavailable": 1})
    return cues


def _load_stories(stored: Any, source_asset_id: str) -> dict[str, Any] | None:
    """The stored stories document's value (``None`` when absent), checked readable."""
    value = stored.value if stored is not None else None
    try:
        st.load(value, source_asset_id)
    except st.StoriesUnreadable as exc:
        raise NodePermanentError(f"reconcile-live-partition: {exc}") from exc
    return value


def _index_stories(ctx: NodeContext, doc: dict[str, Any], now: str) -> None:
    """Write (or remove) the source's ``open-story-sources`` entry."""
    source = str(doc.get("source_asset_id") or "")
    if not source:
        return
    ctx.state.pipeline(group=_index_group(source)).update(
        STORY_INDEX_SLOT, st.index_update(source, st.index_entry(doc, now), NO_CHANGE)
    )


def _commit_stories(
    ctx: NodeContext, scope: Any, run: Any, revision: int, now: str, log: Any
) -> int:
    """Put the stories document at ``revision``; returns the new revision.

    ``StateRevisionConflict`` propagates (the caller re-reads stories and re-runs). On
    ``StateTooLarge`` (the budget pass could not fit the store's limit) the open story with
    the most parts closes ``part_limit``, final stories lose their parts' text and the put
    is retried once; a second ``StateTooLarge`` is permanent (``LiveStoryStateTooLarge``).
    """
    try:
        written = scope.put(STORIES_SLOT, run.doc, expected_revision=revision)
    except StateTooLarge:
        log.error(
            "LiveStoryStateTooLarge: the stories document is over the store's limit; "
            "closing the largest story and retrying once",
            extra={"bytes": run.budget[1]},
        )
        recovered = st.recover_too_large(run.doc, now)
        run.doc = recovered.doc
        run.actions.extend(recovered.actions)
        run.closed.extend(recovered.closed)
        try:
            written = scope.put(STORIES_SLOT, run.doc, expected_revision=revision)
        except StateTooLarge:
            _emf(ctx, {"LiveStoryStateTooLarge": 1})
            raise NodePermanentError(
                "reconcile-live-partition: the stories document is still too large"
            ) from None
    if run.budget[0] > st.BUDGET_BYTES:
        log.info(
            "reconcile-live-partition: stories document trimmed",
            extra={"bytes_before": run.budget[0], "bytes_after": run.budget[1]},
        )
    _index_stories(ctx, run.doc, now)
    return int(written.revision)


def _story_metrics(ctx: NodeContext, run: Any, hour_asset_id: str) -> None:
    if run is None:
        return
    metrics: dict[str, int] = {}
    if run.claim_invalid:
        metrics["LiveStoryClaimInvalid"] = int(run.claim_invalid)
    if run.without_origin:
        metrics["LiveStoryHourWithoutOrigin"] = 1
    if getattr(run, "merged", None):
        metrics["LiveStoryMerged"] = len(run.merged)
        logger.info("reconcile-live-partition: adjacent stories merged %s", run.merged)
    _emf(ctx, metrics, hour_asset_id=hour_asset_id)
    for check, count in sorted((run.refused or {}).items()):
        _emf(
            ctx,
            {"LiveStoryAssignmentRefused": int(count)},
            dimensions=[["NodeId"], ["NodeId", "check"]],
            check=check,
            hour_asset_id=hour_asset_id,
        )


def _story_fields(
    hour: dict[str, Any],
    stories_doc: dict[str, Any] | None,
    lane: bool,
    tenant_id: str,
    idle_seconds: int = st.DEFAULT_IDLE_SECONDS,
    execution_id: str = "",
) -> dict[str, Any]:
    """The 1.5.0 outputs: the stories outbox's pending actions after the hour's
    (:func:`stories.batch_actions`: none waiting on another open hour's interview), the
    story lane (when ``lane``); the stories this run closed are added by the caller.
    1.7.0: less what this execution's ``pending`` step claimed."""
    fields: dict[str, Any] = {}
    if stories_doc is not None:
        claimed = _claimed_ids(hour, execution_id)
        fields["pending_actions"] = [
            a
            for a in _batch(hour, stories_doc, idle_seconds)
            if not (isinstance(a, dict) and str(a.get("id")) in claimed)
        ]
    if lane and hour.get("story_lane"):
        to_ms = max(int(hour.get("processed_until_ms") or 0), int(hour.get("hour_end_ms") or 0))
        fields.update(
            {
                "story_lane_items": st.lane_items(hour, tenant_id),
                "story_lane_from_seconds": 0.0,
                "story_lane_to_seconds": round(to_ms / 1000.0, 3),
            }
        )
    return fields


def _batch(
    hour: dict[str, Any], stories_doc: dict[str, Any] | None, idle_seconds: int
) -> list[dict[str, Any]]:
    """The hour's pending actions followed by the source's stories batch for the hour."""
    pending = [a for a in (hour.get("outbox") or {}).get("pending") or [] if isinstance(a, dict)]
    if stories_doc is None:
        return pending
    return pending + st.batch_actions(
        stories_doc, str(hour.get("hour_asset_id") or ""), _now(), idle_seconds
    )


def _decide_with_stories(
    ctx: NodeContext,
    hour: dict[str, Any],
    read_stories: bool,
    decide: Any,
    log: Any,
) -> tuple[Any, dict[str, Any] | None, int]:
    """Run ``decide(stored stories value)`` and commit its stories document first.

    Design steps 2-3: on a ``stories`` conflict only stories is re-read and the run
    re-applied (with the same hour), up to :data:`MAX_CONFLICTS`, then the step retries.
    Returns ``(result, stories document after the run or None, stories conflicts)``.

    ``read_stories`` is every ``decide``-mode run, ``liveStories`` on or off (review B1):
    with it off, a source that has stories still records the hour and closes idle ones.
    """
    source = str(hour.get("source_asset_id") or "")
    if not (read_stories and source):
        return decide(None), None, 0
    scope = ctx.state.pipeline(group=source)
    conflicts = 0
    while True:
        stored = scope.get(STORIES_SLOT)
        value = _load_stories(stored, source)
        result = decide(value)
        run = result.stories
        if run is None:
            return result, value, conflicts
        if not run.changed:
            return result, run.doc, conflicts
        try:
            _commit_stories(ctx, scope, run, stored.revision if stored else 0, _now(), log)
            return result, run.doc, conflicts
        except StateRevisionConflict:
            conflicts += 1
            if conflicts > MAX_CONFLICTS:
                raise NodeTransientError(
                    "reconcile-live-partition: the stories document kept changing; the step "
                    "will retry"
                ) from None
            log.info("reconcile-live-partition: stories revision conflict, re-applying")


# ---------------------------------------------------------------- reconcile


def _policy_overrides(config: dict[str, Any]) -> dict[str, Any]:
    provisional = _text(config.get("provisional")) or None
    if provisional is not None and provisional not in ("on_close", "on_open"):
        raise NodePermanentError(
            f"provisional must be on_close or on_open; got {config.get('provisional')!r}"
        )
    minimum_seconds = config.get("minInterviewSeconds")
    speakers = _text(_json_value(config.get("speakers"), "speakers")) or None
    if speakers is not None and speakers not in ("voiceprint", "model_hint", "window"):
        raise NodePermanentError(
            f"speakers must be voiceprint, model_hint or window; got {config.get('speakers')!r}"
        )
    persistence = _text(_json_value(config.get("voicePersistence"), "voicePersistence")) or None
    if persistence is not None and persistence not in ("off", "hour_only", "persistent"):
        raise NodePermanentError(
            f"voicePersistence must be off, hour_only or persistent; got {persistence!r}"
        )
    return {
        "speakers": speakers,
        "voice_persistence": persistence,
        "settle_k": (
            _int(config.get("settleK"), "settleK", low=1, high=10)
            if config.get("settleK") not in (None, "")
            else None
        ),
        "provisional": provisional,
        "min_interview_speakers": (
            _int(config.get("minInterviewSpeakers"), "minInterviewSpeakers", low=1, high=20)
            if config.get("minInterviewSpeakers") not in (None, "")
            else None
        ),
        "min_interview_ms": (
            _int(minimum_seconds, "minInterviewSeconds", low=0, high=3600) * 1000
            if minimum_seconds not in (None, "")
            else None
        ),
    }


def _optional(config: dict[str, Any], name: str) -> Any:
    """A wired value that may be absent: ``None`` for blank or null, refused unresolved."""
    value = _json_value(config.get(name), name)
    return None if value in (None, "") else value


def _speaker_map(value: Any) -> list[Any]:
    """The live prompt's ``speaker_map``: the list, or the answer object that carries it."""
    if isinstance(value, dict):
        value = value.get("speaker_map")
    return value if isinstance(value, list) else []


def _voice_input(ctx: NodeContext, config: dict[str, Any], lookup: Any = None) -> dict[str, Any]:
    thresholds = {}
    for key, name, low, high in (
        ("tag_min_score", "tagMinScore", 0.0, 1.0),
        ("lead", "tagLead", 0.0, 1.0),
        ("min_score", "proposalMinScore", 0.0, 1.0),
        ("store_min_seconds", "storeMinSeconds", 0.0, 30.0),
    ):
        raw = _json_value(config.get(name), name)
        if raw in (None, ""):
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise NodePermanentError(f"{name} must be a number; got {raw!r}") from None
        if not low <= number <= high:
            raise NodePermanentError(f"{name} must be from {low} to {high}; got {raw!r}")
        thresholds[key] = number
    if _text(config.get("vectorIndexId")):
        thresholds["vector_index_id"] = _text(config.get("vectorIndexId"))
    return {
        "speaker_map": _optional(config, "speakerMap") or {},
        "merges": _optional(config, "speakerMerges") or [],
        "candidates": _optional(config, "voiceCandidates") or {},
        "matches": _optional(config, "voiceMatches") or [],
        "partition_speaker_map": _speaker_map(_optional(config, "partitionSpeakerMap")),
        # 1.2.0: blank people reads the lookup's person bucket (the live chain wires the
        # whole lookup once instead of each bucket).
        "people": _optional(config, "people")
        or ((lookup or {}).get("person") if isinstance(lookup, dict) else None)
        or {},
        "tenant_id": ctx.tenant_id,
        "config": thresholds,
    }


# ---------------------------------------------------------------- fusion (1.6.0)


def _candidate_persons(hour: dict[str, Any], face_people: dict[str, Any]) -> list[str]:
    people: set[str] = set()
    for record in (hour.get("speakers") or {}).values():
        if isinstance(record, dict) and record.get("entity_id"):
            people.add(str(record["entity_id"]))
    for tag in ((hour.get("voice") or {}).get("tags") or {}).values():
        if isinstance(tag, dict) and tag.get("entity_id"):
            people.add(str(tag["entity_id"]))
    for entry in face_people.values():
        if isinstance(entry, dict) and entry.get("personId"):
            people.add(str(entry["personId"]))
    for person in (hour.get("resolved") or {}).values():
        if person:
            people.add(str(person))
    return sorted(people)


def _fusion_input(
    ctx: NodeContext, config: dict[str, Any], scope: Any, hour: dict[str, Any], log: Any
) -> tuple[dict[str, Any] | None, Any]:
    """What the decision point reads besides the hour (person-faces).

    The faces branch's ``speakerFaces``/``facePeople`` settings when the run's ``assign``
    step ran, else the ``hour-faces`` pipeline document (the close paths, where it did not);
    the voice registry's labels for the hour under the current speaker assignment; and the
    reviewers' decisions under the current voice and faces assignment ids. Returns
    ``(fusion, client)``; ``fusion`` is ``{"degraded": reason}`` when a read failed, so the
    hour keeps its earlier decisions rather than losing the evidence for one run.
    """
    stored = scope.get(FACES_SLOT)
    faces_doc = dict(stored.value) if stored is not None and isinstance(stored.value, dict) else {}
    speaker_faces = _optional(config, "speakerFaces")
    face_people = _optional(config, "facePeople")
    if not isinstance(speaker_faces, dict):
        speaker_faces = faces_doc.get("speaker_faces") or {}
    if not isinstance(face_people, dict):
        face_people = faces_doc.get("face_people") or {}
    previous = hour.get("fusion") or {}
    voice_aid = _text(_json_value(config.get("speakerAssignmentId"), "speakerAssignmentId"))
    voice_aid = voice_aid or str(previous.get("voice_assignment_id") or "")
    face_aid = str(faces_doc.get("assignment_id") or "")
    policy = _text(config.get("policyRef")) or DEFAULT_POLICY_REF
    client = ic.IdentityClient(ctx, f"faces/{policy}@v1")
    fusion: dict[str, Any] = {
        "voice_assignment_id": voice_aid if ASSIGNMENT_ID.match(voice_aid or "") else "",
        "face_assignment_id": face_aid if ASSIGNMENT_ID.match(face_aid or "") else "",
        "speaker_faces": speaker_faces,
        "face_people": face_people,
        "card_pairs": faces_doc.get("card_pairs") or [],
        "voice_labels": {},
        "persons": {},
        "humans": {},
    }
    hour_id = str(hour.get("hour_asset_id") or "")
    if not hour_id:
        return fusion, client
    try:
        labels = client.voice_labels(hour_id, _candidate_persons(hour, face_people))
        prefix = f"{fusion['voice_assignment_id']}/"
        if labels.get("voiceMatching") and fusion["voice_assignment_id"]:
            fusion["voice_labels"] = {
                key[len(prefix):]: entry
                for key, entry in (labels.get("speakers") or {}).items()
                if key.startswith(prefix) and isinstance(entry, dict)
                and entry.get("status") == "active"
            }  # fmt: skip
        fusion["persons"] = labels.get("persons") or {}
        assignments = [
            a for a in (fusion["voice_assignment_id"], fusion["face_assignment_id"]) if a
        ]
        for row in client.human_decisions(hour_id, assignments):
            subject, person = str(row.get("subject") or ""), str(row.get("personId") or "")
            if subject and person:
                fusion["humans"][subject] = person
    except ic.IdentityError as exc:
        log.warning(
            "reconcile-live-partition: the identity reads failed; the hour keeps its decisions",
            extra={"metric": "LiveHourFusionDegraded", "status": exc.status},
        )
        return {"degraded": f"read_{exc.status}"}, client
    return fusion, client


def _send_fusion(
    client: Any, fused: dict[str, Any], hour_id: str, log: Any
) -> tuple[list[str], list[str], dict[str, int]]:
    """Raise the committed hour's pending conflicts and send its agreements; the keys that
    went out.

    Both routes are idempotent. A transient failure keeps the key pending for the next run
    (or the finalizing re-drive, or ack); any other 4xx is the service's final answer and is
    not retried.
    """
    raised: list[str] = []
    agreed: list[str] = []
    counts = {"conflicts": 0, "agreements": 0, "auto_merged": 0}
    if client is None or not hour_id:
        return raised, agreed, counts
    for conflict in fused.get("conflicts") or []:
        body = {
            "kind": "evidence.conflict",
            "scopeAssetId": hour_id,
            "assignmentId": conflict["scopeAssignmentId"],
            "subject": conflict["subject"],
            "personIds": conflict["personIds"],
            "basis": conflict.get("basis") or {},
        }
        try:
            client.conflict(body)
        except ic.IdentityError as exc:
            if exc.transient:
                log.warning("reconcile-live-partition: a conflict was not raised; next run",
                            extra={"status": exc.status})  # fmt: skip
                continue
            log.error("reconcile-live-partition: a conflict was refused",
                      extra={"status": exc.status, "subject": conflict["subject"]})  # fmt: skip
        raised.append(r.conflict_key(conflict))
        counts["conflicts"] += 1
    pending = list(fused.get("agreements") or [])
    for start in range(0, len(pending), MAX_AGREEMENTS_PER_CALL):
        chunk = pending[start : start + MAX_AGREEMENTS_PER_CALL]
        try:
            answer = client.agreements(
                {
                    "scopeAssetId": hour_id,
                    "agreements": chunk,
                    "cardedPersonIds": list(fused.get("carded") or [])[:100],
                }
            )
        except ic.IdentityError as exc:
            if exc.transient:
                log.warning("reconcile-live-partition: agreements not sent; next run",
                            extra={"status": exc.status})  # fmt: skip
                continue
            log.error("reconcile-live-partition: agreements refused", extra={"status": exc.status})
            answer = {}
        agreed.extend(r.agreement_key(a) for a in chunk)
        counts["agreements"] += len(chunk)
        counts["auto_merged"] += sum(
            1 for x in answer.get("results") or [] if isinstance(x, dict)
            and x.get("outcome") == "auto_merged"
        )  # fmt: skip
    return raised, agreed, counts


def _dispatch_pending(client: Any, scope: Any, hour: dict[str, Any], log: Any) -> dict[str, int]:
    """Send the identity writes the committed ``hour`` holds, then record what went out.

    Called only after the hour (with the decision that found the writes) is committed, so
    a run that lost its revision check never sends evidence the hour did not keep. What
    was sent leaves ``fusion.pending`` in a separate update; what failed stays for the next
    run, the finalizing re-drive or ack.
    """
    pending = r.pending_writes(hour)
    hour_id = str(hour.get("hour_asset_id") or "")
    if client is None or not (pending["conflicts"] or pending["agreements"]):
        return {}
    raised, agreed, counts = _send_fusion(client, pending, hour_id, log)
    if raised or agreed:

        def mark(current: dict[str, Any] | None) -> Any:
            if current is None:
                return NO_CHANGE
            updated = copy.deepcopy(current)
            r.remember_raised(updated, raised, agreed)
            return updated

        scope.update(HOUR_SLOT, mark)
    return counts


def _fusion_summary(result: Any, counts: dict[str, int]) -> dict[str, Any]:
    """The run's ``fusion`` output: the decided speakers and what was sent (V-07, V-08)."""
    fused = getattr(result, "fusion", None) or {}
    return {
        "status": fused.get("status") or "skipped",
        "reason": fused.get("reason"),
        "decided": fused.get("decided") or {},
        "conflicts_raised": int(counts.get("conflicts") or 0),
        "agreements_sent": int(counts.get("agreements") or 0),
        "auto_merged": int(counts.get("auto_merged") or 0),
    }


def _metrics(result: Any, attempts: int) -> dict[str, int]:
    metrics = {"LiveHourPartitionRetries": max(0, attempts - 1)} if attempts else {}
    if result.voice.get("conflicts"):
        metrics["LiveHourVoiceConflict"] = int(result.voice["conflicts"])
    if result.voice.get("tagged"):
        metrics["LiveHourVoiceTagged"] = len(result.voice["tagged"])
    if result.voice.get("proposed"):
        metrics["LiveHourVoiceProposed"] = len(result.voice["proposed"])
    return metrics


def _committed(
    mode: str,
    result: Any,
    revision: int,
    log: Any,
    *,
    stories_doc: dict[str, Any] | None = None,
    story_lane: bool = False,
    tenant_id: str = "",
    story_idle_seconds: int = st.DEFAULT_IDLE_SECONDS,
    execution_id: str = "",
    **fields: Any,
) -> NodeOutput:
    """The output of a run that committed (or re-emitted) the hour; route by mode.

    1.7.0: ``pending_actions`` leaves out what this execution's ``pending`` step claimed
    (the run's own summarize and materialize steps apply those).

    1.5.0: with ``stories_doc`` the stories outbox's pending actions follow the hour's in
    ``pending_actions``; ``story_lane`` emits the hour's story lane.
    """
    run = getattr(result, "stories", None)
    data = {
        **_blank(),
        **_summary(result.hour, revision, execution_id),
        **_lane_fields(result),
        "mode": mode,
        "settled_now": result.settled_now,
        "merged": result.merged,
        "retracted": result.retracted,
        "split": result.split,
        "actions": result.actions + (list(run.actions) if run is not None else []),
        "action_count": len(result.actions) + (len(run.actions) if run is not None else 0),
        "vectors": result.vectors,
        "voice": result.voice,
        **_story_fields(
            result.hour, stories_doc, story_lane, tenant_id, story_idle_seconds, execution_id
        ),
        "stories_closed": list(run.closed) if run is not None else [],
        **fields,
    }
    if mode == "shadow":
        # 1.7.0: shadow shares the live tail (the lane steps), so it writes nothing there.
        data.update(
            {
                "lane_items": [],
                "lane_from_seconds": None,
                "lane_to_seconds": None,
                "story_lane_items": [],
                "story_lane_from_seconds": None,
                "story_lane_to_seconds": None,
            }
        )
    log.info(
        "reconcile-live-partition: committed",
        extra={
            k: data[k]
            for k in (
                "mode",
                "reason",
                "hour_asset_id",
                "hour_revision",
                "processed_until_ms",
                "settled_until_ms",
                "segments_open",
                "segments_settled",
                "action_count",
                "finalize",
            )
        },
    )
    if mode == "shadow":
        return NodeOutput(data={**data, "route": "shadow"}, routing_key="shadow")
    return NodeOutput(data={**data, "route": "live"}, routing_key="live")


def _close(
    ctx: NodeContext, scope: Any, mode: str, config: dict[str, Any], reason: str, log: Any
) -> NodeOutput:
    """The model-free close: settle, mint what meets the minimum, finalizing."""
    if reason not in CLOSE_REASONS:
        raise NodePermanentError(
            f"reconcile-live-partition: the close reason must be one of {list(CLOSE_REASONS)}; "
            f"got {reason!r}"
        )
    overrides = _policy_overrides(config)
    live_stories, story_policy, _stories_close = _story_settings(config)
    tenant_id = str(ctx.tenant_id or "")
    conflicts = 0
    story_conflicts = 0
    fusion_in: dict[str, Any] | None = None
    identity: Any = None
    fusion_rev = -1
    while True:
        current = scope.get(HOUR_SLOT)
        if current is None:
            raise NodePermanentError(
                "reconcile-live-partition: no hour document; classify creates it first"
            )
        hour, revision = current.value, current.revision
        if hour.get("status") != "final" and revision != fusion_rev:
            # 1.6.0: the identity reads for the revision being closed.
            fusion_in, identity = _fusion_input(ctx, config, scope, hour, log)
            fusion_rev = revision
        if hour.get("status") == "final":
            data = {
                **_blank(),
                **_summary(hour, revision),
                "mode": mode,
                "route": "skip",
                "reason": "hour_final",
            }
            return NodeOutput(data=data, routing_key="skip")
        if hour.get("status") == "finalizing":
            effective = str(hour.get("closed_reason") or reason)
        else:
            effective = _text(hour.get("closing")) or reason

        def decide(stories_value: Any, hour: dict[str, Any] = hour, effective: str = effective):
            return r.close_run(
                hour,
                reason=effective,
                mode=mode,
                policy_overrides=overrides,
                now=_now(),
                tenant_id=tenant_id,
                live_stories=mode == "decide" and live_stories,
                stories=stories_value,
                story_policy=story_policy,
                fusion=fusion_in,  # noqa: B023 - called within this iteration
            )

        result, stories_doc, more = _decide_with_stories(ctx, hour, mode == "decide", decide, log)
        story_conflicts += more
        try:
            written = scope.put(HOUR_SLOT, result.hour, expected_revision=revision)
            break
        except StateRevisionConflict:
            conflicts += 1
            if conflicts > MAX_CONFLICTS:
                raise NodeTransientError(
                    "reconcile-live-partition: the hour kept changing; the step will retry"
                ) from None
    sent = _dispatch_pending(identity, scope, written.value, log)
    log.warning(
        "reconcile-live-partition: hour closed without a model",
        extra={"closed_reason": result.hour.get("closed_reason"), "settled": result.settled_now},
    )
    _story_metrics(ctx, result.stories, str(result.hour.get("hour_asset_id") or ""))
    return _committed(
        mode,
        result,
        written.revision,
        log,
        stories_doc=stories_doc,
        # A close rewrites the hour's lanes as they stand, the story lane too.
        story_lane=True,
        tenant_id=tenant_id,
        story_idle_seconds=story_policy["idle_seconds"],
        reason=f"close_{result.hour.get('closed_reason')}",
        finalize=True,
        conflicts=conflicts + story_conflicts,
        fusion=_fusion_summary(result, sent),
    )


def _reconcile(ctx: NodeContext, inputs: NodeInput, config: dict[str, Any], mode: str, log: Any):
    if mode == "decide" and _bool(config.get("shadow"), "shadow"):
        mode = "shadow"
    live_stories, story_policy, stories_close = _story_settings(config)
    if stories_close:
        # 1.5.0: the sweep re-drove a source (the run's group), which has no hour.
        return _stories_only(ctx, story_policy, log)
    tenant_id = str(ctx.tenant_id or "")
    use_stories = mode == "decide" and live_stories
    scope = ctx.state.pipeline()
    first = scope.get(HOUR_SLOT)
    if first is None:
        raise NodePermanentError(
            "reconcile-live-partition: no hour document; classify creates it first"
        )
    requested = _text(first.value.get("closing"))
    if requested:
        return _close(ctx, scope, mode, config, requested, log)
    if first.value.get("status") == "finalizing":
        # A finalize or close committed and its acknowledgement never ran: apply what it
        # left again, rewrite its lane as it stands, and let ack commit final.
        hour = first.value
        to_ms = max(int(hour.get("processed_until_ms") or 0), int(hour.get("hour_end_ms") or 0))
        # The whole hour's rows, rebuilt from state: the run that committed finalizing may
        # have stopped before its lane write, and every segment is settled by now.
        result = r.lane_of(
            hour,
            from_ms=0 if mode == "decide" else to_ms,
            to_ms=to_ms,
            tenant_id=tenant_id,
        )
        stories_doc = None
        if mode == "decide":
            # 1.6.0: identity writes a finalize committed but could not send go out now.
            _dispatch_pending(
                ic.IdentityClient(ctx, f"faces/{_text(config.get('policyRef')) or DEFAULT_POLICY_REF}@v1"),
                scope, hour, log,
            )  # fmt: skip
        source = str(hour.get("source_asset_id") or "")
        if mode == "decide" and source:
            stored = ctx.state.pipeline(group=source).get(STORIES_SLOT)
            stories_doc = st.load(_load_stories(stored, source), source)
        return _committed(
            mode, result, first.revision, log, stories_doc=stories_doc,
            story_lane=mode == "decide", tenant_id=tenant_id,
            story_idle_seconds=story_policy["idle_seconds"],
            reason="finalizing_again", finalize=True, execution_id=_execution_id(ctx),
        )  # fmt: skip

    items_path = _text(config.get("itemsPath")) or "items"
    items = _json_value(config.get("partition"), "partition")
    if items in (None, ""):
        items = _from_inputs(inputs, items_path)
    if not isinstance(items, list):
        raise NodePermanentError(
            f"reconcile-live-partition: no partition segments at {items_path!r}; wire the "
            "names step (or normalize-partition) as this step's input"
        )
    head_ms = _int(config.get("headMs"), "headMs")
    finalize = _bool(config.get("finalize"), "finalize")
    frames = _json_value(config.get("frames"), "frames")
    if frames in (None, ""):
        frames = _from_inputs(inputs, _text(config.get("framesPath")) or "frames") or []
    attempts = _int(config.get("partitionAttempts"), "partitionAttempts", default=0, high=100)
    overrides = _policy_overrides(config)
    lookup = _optional(config, "lookup")
    if lookup is not None and not isinstance(lookup, dict):
        raise NodePermanentError("lookup must be collect-entities' lookup object")
    voice_input = _voice_input(ctx, config, lookup)
    # 1.4.0: on unless switched off (the pipeline variable live_interview_summaries).
    summarize = config.get("summarizeInterviews") in (None, "") or _bool(
        config.get("summarizeInterviews"), "summarizeInterviews"
    )
    cues = _cues(ctx, config, log)
    # 1.7.3: where prepare's bounded tail starts inside the oldest open segment.
    tail_cut = _int(config.get("tailCutMs"), "tailCutMs", default=0) or None
    # 1.6.0: the decision point's other evidence (person-faces), read for the hour
    # revision the run decides on.
    fusion_in, identity = _fusion_input(ctx, config, scope, first.value, log)
    fusion_rev = first.revision

    faults = f.parse(config.get("faultInjection"))
    hour_asset_id = str(first.value.get("hour_asset_id") or "")
    source_asset_id = str(first.value.get("source_asset_id") or "")
    readings = r.reading_entries(frames)
    if readings:
        scope.update(READINGS_SLOT, lambda current: r.merge_readings(current, readings, NO_CHANGE))
    # Readings at or past processed_until_ms are ignored by every reader, so a run that
    # dies here leaves nothing anyone reads.
    f.fire_kill(ctx, faults, "kill_after_readings", hour_asset_id, log, source_asset_id)

    conflicts = 0
    story_conflicts = 0
    while True:
        # Design step 1: read the hour (and, in _decide_with_stories, the stories).
        current = scope.get(HOUR_SLOT)
        if current is None:
            raise NodePermanentError(
                "reconcile-live-partition: no hour document; classify creates it first"
            )
        hour, revision = current.value, current.revision
        if revision != fusion_rev:
            # The hour moved since the identity reads (another run committed): read them
            # again for the revision this run decides on.
            fusion_in, identity = _fusion_input(ctx, config, scope, hour, log)
            fusion_rev = revision
        stale = int(hour.get("processed_until_ms") or 0) >= head_ms and not finalize
        if hour.get("status") in ("finalizing", "final") or stale or hour.get("closing"):
            reason = "covered" if stale else f"hour_{hour.get('status')}"
            log.info("reconcile-live-partition: no-op", extra={"reason": reason})
            data = {
                **_blank(),
                **_summary(hour, revision),
                "mode": mode,
                "route": "skip",
                "reason": reason,
                "conflicts": conflicts + story_conflicts,
                "partition_attempts": attempts,
            }
            return NodeOutput(data=data, routing_key="skip")

        def decide(stories_value: Any, hour: dict[str, Any] = hour):
            return r.decide_run(
                hour,
                items,
                head_ms=head_ms,
                finalize=finalize,
                mode=mode,
                policy_overrides=overrides,
                voice_input=voice_input,
                lookup=lookup if mode == "decide" else None,
                now=_now(),
                tenant_id=tenant_id,
                summarize=summarize,
                live_stories=use_stories,
                stories=stories_value,
                story_policy=story_policy,
                cues=cues,
                fusion=fusion_in,  # noqa: B023 - called within this iteration
                tail_cut_ms=tail_cut,
            )

        # Steps 2-3: decide, then commit stories first (its own conflict loop).
        result, stories_doc, more = _decide_with_stories(ctx, hour, mode == "decide", decide, log)
        story_conflicts += more
        try:
            # The hour at the revision read. A conflict goes back to step 1 and
            # re-reads both; the parts already committed are reused through parts_index.
            written = scope.put(HOUR_SLOT, result.hour, expected_revision=revision)
            break
        except StateRevisionConflict:
            conflicts += 1
            if conflicts > MAX_CONFLICTS:
                raise NodeTransientError(
                    "reconcile-live-partition: the hour kept changing; the step will retry"
                ) from None
            log.info("reconcile-live-partition: revision conflict, re-applying")

    hour_id = str(result.hour.get("hour_asset_id") or "")
    # 1.6.0: the identity writes go out only from the committed hour.
    sent = _dispatch_pending(identity, scope, written.value, log)
    _emf(ctx, _metrics(result, attempts), hour_asset_id=hour_id)
    _story_metrics(ctx, result.stories, hour_id)
    # The hour is committed with its actions pending: a run that dies here leaves them for
    # the next run (or, at the hour's end, the sweep's re-drive) to apply and acknowledge.
    f.fire_kill(ctx, faults, "kill_after_decide", hour_asset_id, log, source_asset_id)
    return _committed(
        mode,
        result,
        written.revision,
        log,
        stories_doc=stories_doc,
        story_lane=result.stories is not None and (result.stories.lane_changed or finalize),
        tenant_id=tenant_id,
        story_idle_seconds=story_policy["idle_seconds"],
        execution_id=_execution_id(ctx),
        reason="finalize" if finalize else "advance",
        finalize=finalize,
        readings_written=len(readings),
        conflicts=conflicts + story_conflicts,
        partition_attempts=attempts,
        fusion=_fusion_summary(result, sent),
    )


# ---------------------------------------------------------------- acknowledge


def _stories_only(ctx: NodeContext, story_policy: dict[str, int], log: Any) -> NodeOutput:
    """The stories-only decide: no hour is read.

    The run's group is the source. Stories idle for ``storyIdleSeconds`` of wall time
    close (a no-op while a non-stale hour of the source is open in the document), the
    document is committed, and the stories outbox's pending actions route ``stories`` to the
    run's own summarize, materialize and ack steps. No stories document: nothing to do.
    """
    scope = ctx.state.pipeline()
    conflicts = 0
    while True:
        stored = scope.get(STORIES_SLOT)
        if stored is None:
            log.info("reconcile-live-partition: stories-only run found no stories document")
            data = {**_blank(), "mode": "decide", "route": "stories", "reason": "no_stories"}
            return NodeOutput(data=data, routing_key="stories")
        _load_stories(stored, "")
        now = _now()
        run = st.close_idle_wall(stored.value, now, story_policy["idle_seconds"])
        if not run.changed:
            # Still refresh the source's index entry: one that no longer matches the
            # document (nothing open, nothing pending) is removed, so the sweep stops.
            _index_stories(ctx, run.doc, now)
            break
        try:
            _commit_stories(ctx, scope, run, stored.revision, now, log)
            break
        except StateRevisionConflict:
            conflicts += 1
            if conflicts > MAX_CONFLICTS:
                raise NodeTransientError(
                    "reconcile-live-partition: the stories document kept changing; the step "
                    "will retry"
                ) from None
    box = run.doc.get("outbox") or {}
    pending = st.batch_actions(run.doc, "", now, story_policy["idle_seconds"])
    data = {
        **_blank(),
        "mode": "decide",
        "route": "stories",
        "reason": "stories_close",
        "actions": list(run.actions),
        "action_count": len(run.actions),
        "pending_actions": pending,
        "pending_count": len(pending),
        "failed_count": len(box.get("failed") or []),
        "conflicts": conflicts,
        "stories_closed": list(run.closed),
    }
    log.info(
        "reconcile-live-partition: stories-only run",
        extra={"closed": len(run.closed), "pending": len(pending)},
    )
    return NodeOutput(data=data, routing_key="stories")


def _story_ack_ids(applied_ids: list[str], failed: list[Any]) -> tuple[list[str], list[Any]]:
    """The ``s…`` part of the report (``a…`` are the hour's, ``p-`` are best effort)."""
    return (
        [i for i in applied_ids if i.startswith("s")],
        [x for x in failed if isinstance(x, dict) and str(x.get("id") or "").startswith("s")],
    )


def _ack_stories(
    ctx: NodeContext,
    scope: Any,
    applied: list[str],
    failed: list[Any],
    *,
    now: str,
    limit: int,
    log: Any,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    """Acknowledge the stories outbox; returns ``(document or None, dead, closed)``."""
    outcome: dict[str, Any] = {"doc": None, "dead": [], "closed": []}

    def apply(current: dict[str, Any] | None) -> Any:
        if current is None:
            outcome.update({"doc": None, "dead": [], "closed": []})
            return NO_CHANGE
        try:
            doc, dead, closed = r.acknowledge_stories(
                current, applied, failed, now=now, dead_letter_after=limit
            )
        except st.StoriesUnreadable as exc:
            raise NodePermanentError(f"reconcile-live-partition: {exc}") from exc
        outcome.update({"doc": doc, "dead": dead, "closed": closed})
        return doc if doc != current else NO_CHANGE

    scope.update(STORIES_SLOT, apply)
    doc = outcome["doc"]
    if doc is not None:
        _index_stories(ctx, doc, now)
    for action in outcome["dead"]:
        log.warning(
            "LiveStoryActionDeadLettered",
            extra={
                "action_id": action.get("id"),
                "kind": action.get("kind"),
                "story_key": action.get("storyKey"),
                "last_error": action.get("last_error"),
            },
        )
    for key in outcome["closed"]:
        log.warning(
            "reconcile-live-partition: the story's entity is gone; story closed",
            extra={"story_key": key, "closed_reason": "entity_unavailable"},
        )
    if outcome["dead"]:
        _emf(ctx, {"LiveStoryActionDeadLettered": len(outcome["dead"])})
    return doc, outcome["dead"], outcome["closed"]


def _delete_vectors(ctx: NodeContext, hour_asset_id: str, keys: list[str], alias: str) -> None:
    """Delete stored voiceprints that will never be bound, by key, from the speaker index."""
    for start in range(0, len(keys), DELETE_BATCH):
        chunk = keys[start : start + DELETE_BATCH]
        response = ctx.http.delete(
            f"{get_base_url()}/indexes/vector-routes/{alias}/vectors",
            params={"assetId": hour_asset_id, "keys": ",".join(chunk)},
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if status in (200, 404):
            # 404: no route carries the alias, so nothing was ever stored through it.
            continue
        if status in (0, 409, 429) or status >= 500:
            raise NodeTransientError(
                f"reconcile-live-partition: deleting unbound voiceprints answered {status}"
            )
        raise NodePermanentError(
            f"reconcile-live-partition: deleting unbound voiceprints answered {status}"
        )


def _discard(ctx: NodeContext, scope: Any, hour: dict[str, Any], config: dict[str, Any], log: Any):
    """Delete ``hour.voice.discard`` from the index, then clear what was deleted."""
    keys = [str(k) for k in ((hour.get("voice") or {}).get("discard") or [])]
    if not keys:
        return 0
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    _delete_vectors(
        ctx, hour_asset_id, keys, _text(config.get("voiceRouteAlias")) or VOICE_ROUTE_ALIAS
    )

    def clear(current: dict[str, Any] | None) -> Any:
        if current is None:
            return NO_CHANGE
        voice = dict(current.get("voice") or {})
        left = [k for k in voice.get("discard") or [] if k not in set(keys)]
        if left == list(voice.get("discard") or []):
            return NO_CHANGE
        voice["discard"] = left
        return {**current, "voice": voice}

    scope.update(HOUR_SLOT, clear)
    log.info("reconcile-live-partition: unbound voiceprints deleted", extra={"keys": len(keys)})
    return len(keys)


def _ack(ctx: NodeContext, inputs: NodeInput, config: dict[str, Any], log: Any):
    data = inputs.data if isinstance(inputs.data, dict) else {}
    applied = _json_value(config.get("applied"), "applied")
    failed = _json_value(config.get("failed"), "failed")
    # 1.1.0: blank settings read the apply step's output, the step's direct input.
    if applied in (None, ""):
        applied = data.get("applied") if data.get("mode") == "actions" else []
    if failed in (None, ""):
        failed = data.get("failed") if data.get("mode") == "actions" else []
    applied = applied or []
    failed = failed or []
    if not isinstance(applied, list) or not isinstance(failed, list):
        raise NodePermanentError("applied and failed must be lists")
    applied_ids = [str(a.get("id") if isinstance(a, dict) else a) for a in applied]
    # 1.7.4: the summarize step's actions, for the titles it wrote from whole interviews.
    titled = _json_value(config.get("summarizedActions"), "summarizedActions")
    limit = _int(
        config.get("deadLetterAfter"), "deadLetterAfter", default=DEFAULT_DEAD_LETTER_AFTER,
        low=1, high=10,
    )  # fmt: skip
    scope = _hour_scope(ctx, config)
    now = _now()
    outcome: dict[str, Any] = {}
    story_applied, story_failed = _story_ack_ids(applied_ids, failed)
    if _bool(config.get("storiesClose"), "storiesClose"):
        # 1.5.0: the stories-only run (the group is the source, which has no hour).
        return _ack_stories_only(ctx, scope, story_applied, story_failed, now, limit, log)

    defer_final = _bool(config.get("deferFinal"), "deferFinal")
    story_idle = _story_settings(config)[1]["idle_seconds"]
    stories_batch: list[dict[str, Any]] = []
    if defer_final:
        # 1.7.0: the source's stories batch counts as unapplied work too.
        first = scope.get(HOUR_SLOT)
        source = str(((first.value if first else None) or {}).get("source_asset_id") or "")
        if source:
            stored = ctx.state.pipeline(group=source).get(STORIES_SLOT)
            stories_value = _load_stories(stored, source)
            if stories_value is not None:
                remaining_story = [
                    a
                    for a in st.batch_actions(
                        stories_value,
                        str((first.value or {}).get("hour_asset_id") or ""),
                        now,
                        story_idle,
                    )
                    if str(a.get("id")) not in set(story_applied)
                ]
                stories_batch = remaining_story

    def apply(current: dict[str, Any] | None) -> Any:
        if current is None:
            raise NodePermanentError("reconcile-live-partition: no hour document to acknowledge")
        if current.get("status") == "final":
            outcome.update({"dead": [], "finalized": False, "already_final": True})
            return NO_CHANGE
        titled_hour, retitled = r.record_titles(current, titled, applied_ids)
        outcome["retitled"] = retitled
        hour, dead, finalized = r.acknowledge(
            titled_hour,
            applied_ids,
            failed,
            now=now,
            dead_letter_after=limit,
            defer_final=defer_final,
            other_pending=len(stories_batch),
        )
        outcome["deferred"] = (
            defer_final and current.get("status") == "finalizing" and not finalized
        )
        before = int((current.get("voice") or {}).get("conflicts") or 0)
        after = int((hour.get("voice") or {}).get("conflicts") or 0)
        outcome.update(
            {
                "dead": dead,
                "finalized": finalized,
                "already_final": False,
                "voice_conflicts": max(0, after - before),
            }
        )
        return hour

    written = scope.update(HOUR_SLOT, apply)
    if written is None:
        raise NodePermanentError("reconcile-live-partition: the hour document is gone")
    hour = written.value
    discarded = _discard(ctx, scope, hour, config, log)
    # 1.6.0: identity writes a decide committed and could not send (a transient failure)
    # go out here too, so a finalize's writes are not lost once the hour goes final.
    if r.pending_writes(hour)["conflicts"] or r.pending_writes(hour)["agreements"]:
        _dispatch_pending(
            ic.IdentityClient(ctx, f"faces/{_text(config.get('policyRef')) or DEFAULT_POLICY_REF}@v1"),
            scope, hour, log,
        )  # fmt: skip
    dead = outcome.get("dead") or []
    finalized = bool(outcome.get("finalized"))
    stories_closed: list[str] = []
    source = str(hour.get("source_asset_id") or "")
    if source and (story_applied or story_failed):
        _doc, _dead, stories_closed = _ack_stories(
            ctx, ctx.state.pipeline(group=source), story_applied, story_failed,
            now=now, limit=limit, log=log,
        )  # fmt: skip
    for action in dead:
        log.warning(
            "LiveHourActionDeadLettered",
            extra={
                "action_id": action.get("id"),
                "kind": action.get("kind"),
                "last_error": action.get("last_error"),
            },
        )
    if finalized:
        _hand_off(ctx, hour, _ack_route(hour, finalized), now)
    ack_metrics = {"LiveHourActionDeadLettered": len(dead)} if dead else {}
    voice_conflicts = int(outcome.get("voice_conflicts") or 0)
    if voice_conflicts:
        # A 409 on attach_voice_evidence: the voiceprint is held by another person.
        ack_metrics["LiveHourVoiceConflict"] = voice_conflicts
    _emf(ctx, ack_metrics, hour_asset_id=str(hour.get("hour_asset_id") or ""))
    reason = str(hour.get("closed_reason") or "")
    forced = finalized and reason in FORCED_REASONS
    if forced:
        # Emitted once, by the run that commits the forced close.
        log.warning(
            "LiveHourFinalizeForceClosed",
            extra={"hour_asset_id": hour.get("hour_asset_id"), "reason": reason},
        )
        _emf(
            ctx,
            {"LiveHourFinalizeForceClosed": 1},
            dimensions=[["Deployment"], ["Deployment", "reason"]],
            reason=reason,
            hour_asset_id=str(hour.get("hour_asset_id") or ""),
        )
    data = {
        **_blank(),
        **_summary(hour, written.revision),
        "mode": "ack",
        "reason": "finalized" if finalized else "acknowledged",
        "dead_lettered": [
            {k: a.get(k) for k in ("id", "kind", "attempts", "last_error")} for a in dead
        ],
        "finalized": finalized,
        "discarded": discarded,
        "forced_close": forced,
        "stories_closed": stories_closed,
        "retitled": list(outcome.get("retitled") or []),
    }
    log.info(
        "reconcile-live-partition: acknowledged",
        extra={
            "applied": len(applied_ids),
            "failed": len(failed),
            "finalized": finalized,
            "retitled": len(outcome.get("retitled") or []),
        },
    )
    if outcome.get("deferred"):
        # 1.7.0: a finalizing hour with unapplied actions: the story trio applies them
        # and its ack commits final.
        story_doc = None
        if source:
            story_doc = _load_stories(ctx.state.pipeline(group=source).get(STORIES_SLOT), source)
        data["pending_actions"] = _batch(hour, story_doc, story_idle)
        data["pending_count"] = len(data["pending_actions"])
        data["reason"] = "deferred_final"
        return NodeOutput(data={**data, "route": "apply"}, routing_key="apply")
    route = _ack_route(hour, finalized)
    if route == "finalized":
        return NodeOutput(data={**data, "route": route}, routing_key="finalized")
    if route == "closed":
        return NodeOutput(data={**data, "route": route}, routing_key="closed")
    return NodeOutput(data={**data, "route": route}, routing_key="done")


def _hand_off(ctx: NodeContext, hour: dict[str, Any], route: str, now: str) -> None:
    """Take a final hour off the open-hours index (1.7.0: into ``post_close``).

    An hour whose close is sealed (``finalized`` or ``closed``) is recorded under the
    index's ``post_close`` map, so the finalize sweep starts one run that seals the
    hour's faces and, after a normal finalize, validates it. A stalled close (``done``)
    has neither and is dropped, as before.
    """
    group = _index_group(str(hour.get("source_asset_id") or ""))
    hour_asset_id = str(hour.get("hour_asset_id") or "")

    def move(current: dict[str, Any] | None) -> Any:
        entries = dict((current or {}).get("open") or {})
        later = dict((current or {}).get("post_close") or {})
        changed = hour_asset_id in entries
        entries.pop(hour_asset_id, None)
        if route in ("finalized", "closed") and hour_asset_id not in later:
            later[hour_asset_id] = {
                "route": route,
                "closed_via": str(hour.get("closed_via") or ""),
                "source_asset_id": str(hour.get("source_asset_id") or ""),
                "at": now,
            }
            changed = True
        if not changed:
            return NO_CHANGE
        return {
            **(current or {}),
            "schema": "live-hour-index/1",
            "open": entries,
            "post_close": later,
        }

    ctx.state.pipeline(group=group).update(INDEX_SLOT, move)


def _pending(ctx: NodeContext, inputs: NodeInput, config: dict[str, Any], log: Any) -> NodeOutput:
    """1.7.0: claim the actions this run's summarize and materialize steps apply.

    The hour's pending actions and the source's stories batch, as ``decide`` would hand
    them on (:func:`_batch`), recorded as claimed by this execution in
    ``hour.outbox.claimed`` (a CAS update). The output is the step's input (the prepare
    step's output, unchanged) plus ``pending_actions``, on ``output`` with no routing, so
    the steps after it read what they read from prepare before. An absent or ``final``
    hour claims nothing.
    """
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    claim = config.get("claim")
    if claim not in (None, "") and not _bool(claim, "claim"):
        # 1.7.2: the window run's fork; the apply run claims the actions.
        return NodeOutput(data={**data, "pending_actions": [], "pending_count": 0})
    story_idle = _story_settings(config)[1]["idle_seconds"]
    scope = _hour_scope(ctx, config)
    execution_id = _execution_id(ctx)
    now = _now()
    claimed: dict[str, Any] = {"actions": []}

    def claim(current: dict[str, Any] | None) -> Any:
        if current is None or current.get("status") == "final":
            claimed["actions"] = []
            return NO_CHANGE
        source = str(current.get("source_asset_id") or "")
        stories_value = None
        if source:
            stories_value = _load_stories(
                ctx.state.pipeline(group=source).get(STORIES_SLOT), source
            )
        actions = _batch(current, stories_value, story_idle)
        claimed["actions"] = actions
        box = dict(current.get("outbox") or {})
        ids = [str(a.get("id")) for a in actions]
        if not ids and not box.get("claimed"):
            return NO_CHANGE
        box["claimed"] = {"ids": ids, "execution_id": execution_id, "at": now}
        return {**current, "outbox": box}

    scope.update(HOUR_SLOT, claim)
    actions = claimed["actions"]
    log.info(
        "reconcile-live-partition: pending actions claimed",
        extra={"claimed": len(actions), "execution_id": execution_id},
    )
    return NodeOutput(data={**data, "pending_actions": actions, "pending_count": len(actions)})


def _post_close(ctx: NodeContext, config: dict[str, Any], log: Any) -> NodeOutput:
    """1.7.0: the sweep's post-close run, after the faces seal: drop the hour's entry.

    Reads the hour (the run's group) for its source, removes the hour from the source's
    open-hours ``post_close`` map and routes ``finalized`` when the hour closed by a
    normal finalize (validate-hour is due), else ``done``. No entry: ``done``.
    """
    scope = ctx.state.pipeline()
    stored = scope.get(HOUR_SLOT)
    hour = stored.value if stored is not None else {}
    hour_asset_id = _text(config.get("hourAssetId")) or str(hour.get("hour_asset_id") or "")
    source = _text(config.get("sourceAssetId")) or str(hour.get("source_asset_id") or "")
    found: dict[str, Any] = {}
    if source and hour_asset_id:

        def drop(current: dict[str, Any] | None) -> Any:
            later = dict((current or {}).get("post_close") or {})
            entry = later.pop(hour_asset_id, None)
            if entry is None:
                return NO_CHANGE
            found.update(entry if isinstance(entry, dict) else {})
            return {**(current or {}), "post_close": later}

        ctx.state.pipeline(group=_index_group(source)).update(INDEX_SLOT, drop)
    route = "finalized" if found.get("route") == "finalized" else "done"
    log.info(
        "reconcile-live-partition: post-close entry removed",
        extra={"hour_asset_id": hour_asset_id, "route": route, "had_entry": bool(found)},
    )
    data = {
        **_blank(),
        **(_summary(hour, stored.revision) if stored is not None else {}),
        "mode": "post_close",
        "route": route,
        "reason": "post_close" if found else "no_entry",
        "hour_asset_id": hour_asset_id,
    }
    return NodeOutput(data=data, routing_key=route)


def _ack_stories_only(
    ctx: NodeContext,
    scope: Any,
    applied: list[str],
    failed: list[Any],
    now: str,
    limit: int,
    log: Any,
) -> NodeOutput:
    """1.5.0: acknowledge only the stories document; route ``done``.

    The index entry is updated or removed with the document. An absent document leaves
    nothing to acknowledge (the sweep removes an entry whose document is gone).
    """
    doc, dead, closed = _ack_stories(ctx, scope, applied, failed, now=now, limit=limit, log=log)
    box = (doc or {}).get("outbox") or {}
    data = {
        **_blank(),
        "mode": "ack",
        "route": "done",
        "reason": "acknowledged" if doc is not None else "no_stories",
        "pending_count": len(box.get("pending") or []),
        "failed_count": len(box.get("failed") or []),
        "pending_actions": list(box.get("pending") or []),
        "dead_lettered": [
            {k: a.get(k) for k in ("id", "kind", "attempts", "last_error")} for a in dead
        ],
        "stories_closed": closed,
    }
    log.info(
        "reconcile-live-partition: stories acknowledged",
        extra={"applied": len(applied), "failed": len(failed), "closed": len(closed)},
    )
    return NodeOutput(data=data, routing_key="done")


def _ack_route(hour: dict[str, Any], finalized: bool) -> str:
    """``finalized`` (seal and validate), ``closed`` (seal only) or ``done`` (neither).

    A stalled hour's timeline is still open, so a stalled close is not sealed; a close
    for any other reason (a finalize that kept failing, a silent hour) is sealed without
    the model call of validate-hour.
    """
    if not finalized:
        return "done"
    if hour.get("closed_reason") == "stalled":
        return "done"
    if hour.get("closed_via") == "close_only":
        return "closed"
    return "finalized"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Reconcile a tail partition into the hour (shadow / decide), or acknowledge (ack)."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    mode = _text(config.get("mode")) or "shadow"
    if mode not in MODES:
        raise NodePermanentError(f"mode must be one of {list(MODES)}; got {mode!r}")
    # Every mode checks the setting, so a malformed one fails the first step that sees it.
    f.parse(config.get("faultInjection"))
    _story_settings(config)
    if mode == "ack":
        return _ack(ctx, inputs, config, log)
    if mode == "pending":
        return _pending(ctx, inputs, config, log)
    if mode == "post_close":
        return _post_close(ctx, config, log)
    if mode == "close_only":
        reason = _text(config.get("closedReason")) or "complete"
        if reason not in CLOSE_REASONS:
            raise NodePermanentError(
                f"closedReason must be one of {list(CLOSE_REASONS)}; got {reason!r}"
            )
        live_mode = "shadow" if _bool(config.get("shadow"), "shadow") else "decide"
        return _close(ctx, ctx.state.pipeline(), live_mode, config, reason, log)
    return _reconcile(ctx, inputs, config, mode, log)
