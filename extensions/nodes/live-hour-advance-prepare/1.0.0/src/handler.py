"""Live Hour Advance Prepare node handler (1.7.0).

**What 1.7.0 adds: a window route.** With ``windowRoute`` set (for example ``window``),
classify routes a window run (``case: window``, coverage target 0) to that output instead
of ``go``. A window run has nothing to wait for, so the template wires that output
straight to ``prepare`` and skips the coverage step that only an hour's completion needs
(about a second of every window run). ``route`` in the output is that outcome. Blank,
the default, routes ``go`` as 1.6.0 does.

**What 1.6.0 adds: a bounded partition tail.** The tail starts at the oldest open
segment, so one long open interview made every window re-partition all of it: on a
55-minute interview the partition wait rose from about 9 s to 28 s (43 s at most) and
the window run passed 60 s. With ``maxTailSeconds`` set (0, the default, keeps 1.5.0's
tail), a tail longer than that whose oldest open segment is itself long is cut at
``tail_cut_ms``: the first cue at or after ``head - maxTailSeconds``, never later than
the analysed range's start or :data:`ANCHOR_VISIBLE_MS` before the open segment's stored
end, so the prompt still sees that segment carry on. The cut-off part of the segment is
given to the prompt as the last ``settled_segments`` entry (its start, the cut, kind,
subject and participants), and ``tail_cut_ms`` tells ``reconcile-live-partition`` 1.7.3
to join the first part of the partition back to the open segment's start. Every other
output is cut the same way (``transcript``, ``segments``, ``cue_count``, the chunk times).
``tail_start_ms`` is still the oldest open segment's start; ``tail_cut_ms`` is ``null``
when nothing is cut.

**What 1.5.0 adds: the apply sweep and the apply run.** A schedule start whose params
carry ``sweep: apply`` (the live hour template's per-minute ``apply_sweep``) lists only
the open hours whose own outbox, or whose source's stories outbox, holds pending
actions, as ``{assetId, apply: true, source_asset_id, group: "{hour}#apply"}`` items,
and routes ``sweep`` (``requeue-self`` starts them). A spawned start whose params carry
``apply: true`` routes new outcome ``apply`` with ``hour_asset_id`` and
``source_asset_id``. Every re-drive item now names its state ``group``: the hour for a
stale hour and a post-close run, the source for a stories-only run, ``{hour}#apply``
for an apply run. The template groups spawned starts by ``{{trigger.params.group}}``,
so an apply run never shares the hour's single-flight group and never delays a window.

The first and the third step of ``live-hour-interviews-incremental``. One live hour is analysed once per transcript commit; this node
decides whether a run has anything to do (``mode: classify``) and then cuts the stretch it
analyses and builds the partition request for it (``mode: prepare``).

**What 1.3.0 adds: live stories** (live stories spec).

- *classify* records ``origin_ns`` (the hour's start on the source's timeline:
  ``derivation.range.start``, else ``mediaTimeline.start``) on a new hour document. An
  explicit start whose subject is not a derived live hour (the sweep re-drove a source)
  routes ``stories`` when the run's ``stories`` document (the run's group is the source)
  holds an open story or a pending story action, with ``stories_close: true``,
  ``source_asset_id`` and ``hour_asset_id: null``; otherwise it skips
  ``not_a_live_hour`` as before.
- *prepare* outputs ``open_stories`` for the partition prompt: up to 8 open stories of the
  source (``stories``, group = the source asset id) whose nearest part is within
  ``storyMaxGapSeconds`` of the tail's start, newest first; ``"[]"`` when there is no
  document, ``liveStories`` is false or the hour has no ``origin_ns``. Each settled
  context segment carries its ``story_key``.
- *The sweep* reads the eight ``open-story-sources`` buckets after the open-hours ones
  and re-drives a source no open hour names when it has an open story idle for
  ``storyIdleSeconds`` of wall time or pending story actions untouched for 900 s, under
  the shared re-drive cap (hours first). An entry whose stories document is gone is
  removed. The selection ignores ``liveStories``, so stories still close when it is off.

With ``liveStories`` false and no stories document the node behaves as 1.2.0, except that
a new hour records ``origin_ns``.

**What 1.2.0 adds: failure injection** (``faults.py``). The
``faultInjection`` setting, off unless an entry names an hour asset or a source, hosts three of the
pipeline's injection points: ``drop_hour_complete`` (classify drops the hour's completion
event, so only the sweep can finalize it), ``kill_after_index`` (classify dies between
the ``open-hours`` index write and the ``hour`` create, once per ``times``, counted in the
hour group's ``faults`` document) and ``fail_finalize`` (every finalize run of the hour
fails in prepare until the third counted attempt closes it with ``finalize_failed``).
Nothing else changes; with the setting empty the node behaves exactly as 1.1.0.

**What 1.1.0 adds: the finalize backstop**.

- *Sweep.* A schedule start (the hourly ``finalize_sweep``, groupless) reads the eight
  ``open-hours`` index buckets, never every hour group. An entry older than 5,700 s is a
  candidate; for those only it reads ``hour`` (``group=`` the hour) and the asset, and
  selects the hours not ``final`` whose liveness is ``complete`` with ``hour`` last
  written more than 2,100 s ago, or ``stalled`` with ``hour`` last written more than
  ``stallCloseSeconds`` ago. It routes ``sweep`` with them in ``stale`` (oldest first, at
  most 500, a WARNING when more qualify) for ``requeue-self``, or ``skip`` when none
  qualifies. An entry whose ``hour`` is final or gone, or whose asset answers 404, is
  removed (the only state the sweep writes). An hour at 6 ``finalize_attempts`` is not
  selected again: it is counted ``LiveHourFinalizeAbandoned`` with an ERROR log.
  ``LiveHourFinalizeRedriven`` counts the hours re-driven.
- *Finalize attempts.* Every ``go`` or ``close`` routed for an hour completion, or for an
  explicit start on a ``complete`` or ``stalled`` hour, increments
  ``hour.finalize_attempts`` in the same ``update``, before any work. At 3 or more the
  run routes ``close`` with ``closed_reason: finalize_failed`` instead of ``go``.
- *Stalled hours.* An explicit start on a ``stalled`` hour whose ``hour`` was last
  written more than ``stallCloseSeconds`` ago (default 7,200) routes ``close`` with
  ``closed_reason: stalled``; a younger one routes ``skip`` (the source may resume).
- *The close request* is recorded as ``hour.closing`` in the same ``update``, so the
  reconcile step on the ``close`` route runs its model-free close (``close_only``). A
  ``go`` clears it.
- *A silent hour* (no speech at all at its finalize) is no longer committed ``final``
  here: ``prepare`` records ``closing: complete`` and routes ``close``, so the hour is
  finalized through the same reconcile, acknowledge and seal steps as any other.
- ``LiveHourLateWindow`` (a window commit for a ``final`` hour) is an EMF metric now,
  not only a log line.

The three backstop metrics carry the dimension ``Deployment`` (``{prefix}-{env}``), on
which the pipelines service stack's alarms are defined.

**classify.** The chain is linear and the compiled machine starts at this step whichever
trigger fired, so the run's origin is the only way to tell the cases apart:
``origin.kind`` first, then, for a service event, the detail-type at the end of
``origin.triggeredBy`` (table). An explicit start (spawned, manual, run
group, re-run) is a window commit, or the hour's completion when the hour's liveness is
already ``complete``. The node then reads the hour asset (``GET /assets/{id}?fields=core``)
and the ``hour`` state document:

- not a derived live hour, the asset gone (404), the hour already ``final``, or a window
  commit whose contiguous lane head is not past ``processed_until_ms``: route ``skip``;
- the hour's completion: ``complete_seen`` and ``hour_end_ms`` are set, and the run goes on
  with ``target_ms`` at the hour's end so ``await-lane-coverage`` waits for the last
  window's transcript;
- a window commit with something new: route ``go`` with ``target_ms`` 0.

``classify`` is the only step that creates ``hour``. On first sight it adds the hour to its
source's ``open-hours`` index bucket (``_index-0`` … ``_index-7``) with ``update`` **before**
it creates ``hour`` with ``expected_revision=0`` and ``indexed: true``, so the index never
misses an hour that exists (rules 1-2). A conflict on the create means another
run created it, and the stored document is used. An ``hour`` read without ``indexed`` is
repaired (rule 3). A schedule start is the finalize sweep (above).

**The head.** Windows of one source commit concurrently, so window N+1 can commit before
window N, and the lane's own head moves past N at once. Both modes use the **contiguous**
head instead: the end of the gap-free committed prefix of the lane's history (appends and
edits; a window committing behind the head is recorded as an edit), with gaps up to
``gapToleranceMs`` joined. A commit past a gap skips; N's own commit then carries both.
The rows read stop at that head, so window labels are numbered over a prefix and never
shift when a late window arrives. Only the finalize run, decided on the latest head, reads
the whole lane.

**prepare.** Reads ``hour`` again (it may have moved while the coverage step waited), the
lane head, and the hour's transcript lane by range from the hour's start, so the window
labels (``w03_spk_1``) are numbered exactly as the whole-hour export numbers them. It
outputs the analysed range ``[processed_until_ms, head_ms)``, the tail from the start of
the oldest open segment (else of the last settled one), the partition request's slots
(cues with an ``id`` each, the settled segments, the hour's named speakers), the tail as
flat rows for the frame step, the stored frame readings older than the range, the pending
outbox actions, and whether this run finalizes the hour. A stretch with no new cue routes
``skip`` (silence; the next commit picks it up). An hour with no speech at all at its
finalize routes ``close`` (above).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.parse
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
import hour as h  # noqa: E402
from medialake_node_core.state import NO_CHANGE, StateRevisionConflict  # noqa: E402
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

MODES = ("classify", "prepare")
#: Slots of the manifest's ``state.pipeline`` block.
HOUR_SLOT = "hour"
INDEX_SLOT = "open_hours"
READINGS_SLOT = "readings"
#: 1.3.0: the source's stories (read) and the index of sources with open stories.
STORIES_SLOT = "stories"
STORY_INDEX_SLOT = "open_story_sources"
DEFAULT_NAMESPACE = "audio.transcript"
DEFAULT_FINALIZE_TOLERANCE_MS = 1000
DEFAULT_SETTLED_CONTEXT = 2
#: 1.6.0: the longest tail the partition reads (0: no bound, 1.5.0's tail).
DEFAULT_MAX_TAIL_SECONDS = 0
#: 1.7.0: the output a window run takes with ``windowRoute`` set.
WINDOW_ROUTE = "window"
MAX_MAX_TAIL_SECONDS = 3600
#: 1.6.0: how much of the cut open segment the cut tail still shows at least.
ANCHOR_VISIBLE_MS = 120_000
#: The programme length the prompt is told while an open hour has no end yet.
DEFAULT_HOUR_MS = 3_600_000
#: The largest gap between two committed windows that still counts as contiguous, and how
#: near the hour's start the first one must begin (rounding at window boundaries).
DEFAULT_GAP_TOLERANCE_MS = 2000
#: A stalled hour quiet this long is force-closed. Two hours, so a short
#: outage does not close an interview that will continue; far below the 7-day state TTL.
DEFAULT_STALL_CLOSE_SECONDS = 7200
MAX_STALL_CLOSE_SECONDS = 6 * 86400
#: The CloudWatch namespace node Lambdas publish EMF to (the middleware's default).
DEFAULT_METRICS_NAMESPACE = "MediaLake/Nodes"


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _int_setting(config: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise NodePermanentError(f"{name} must be an integer; got {raw!r}")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be an integer; got {raw!r}") from None
    if not low <= value <= high:
        raise NodePermanentError(f"{name} must be from {low} to {high}; got {raw!r}")
    return value


def _bool_setting(config: dict[str, Any], name: str) -> bool:
    """A boolean setting; blank is false, anything but a boolean is permanent."""
    raw = config.get(name)
    if raw is None or raw == "":
        return False
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise NodePermanentError(f"{name} must be true or false; got {raw!r}")


def _story_settings(config: dict[str, Any]) -> tuple[bool, int, int]:
    """``(liveStories, storyMaxGapSeconds, storyIdleSeconds)`` with the bounds."""
    live = _bool_setting(config, "liveStories")
    max_gap = _int_setting(
        config, "storyMaxGapSeconds", h.DEFAULT_STORY_MAX_GAP_SECONDS, *h.STORY_MAX_GAP_BOUNDS
    )
    idle = _int_setting(
        config, "storyIdleSeconds", h.DEFAULT_STORY_IDLE_SECONDS, *h.STORY_IDLE_BOUNDS
    )
    if idle < max_gap:
        raise NodePermanentError(
            f"storyIdleSeconds ({idle}) must not be below storyMaxGapSeconds ({max_gap})"
        )
    return live, max_gap, idle


def _emf(ctx: NodeContext, metrics: dict[str, int], *, alarmed: bool = False, **properties: Any):
    """One CloudWatch embedded-metric document on stdout.

    EMF is read from the function's stdout, so this writes there directly instead of
    through the logger. Alarmed metrics (the finalize backstop's) are published with the
    ``Deployment`` dimension (``{RESOURCE_PREFIX}-{ENVIRONMENT}``), the one the pipelines
    service stack's alarms name; the others with ``NodeId``.
    """
    if not metrics:
        return
    namespace = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", DEFAULT_METRICS_NAMESPACE)
    deployment = f"{os.environ.get('RESOURCE_PREFIX', '')}-{os.environ.get('ENVIRONMENT', '')}"
    dimensions = [["Deployment"]] if alarmed else [["NodeId"]]
    document = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": dimensions,
                    "Metrics": [{"Name": name, "Unit": "Count"} for name in sorted(metrics)],
                }
            ],
        },
        "NodeId": ctx.node_id or "live-hour-advance-prepare",
        "Deployment": deployment,
        "pipeline_id": ctx.pipeline_id,
        **properties,
        **metrics,
    }
    sys.stdout.write(json.dumps(document, default=str) + "\n")


def _assets_base() -> str:
    base = os.environ.get("ASSET_SERVICE_URL", "").rstrip("/")
    if not base:
        raise NodePermanentError("live-hour-advance-prepare needs ASSET_SERVICE_URL")
    return base


def read_asset_core(ctx: NodeContext, asset_id: str) -> dict[str, Any] | None:
    """``GET /assets/{id}?fields=core`` (one item, never the tree); ``None`` on 404."""
    if ctx.http is None:
        raise RuntimeError("live-hour-advance-prepare: ctx.http is required")
    quoted = urllib.parse.quote(asset_id, safe="")
    response = ctx.http.get(f"{_assets_base()}/v1/assets/{quoted}?fields=core")
    status = getattr(response, "status_code", None)
    if status == 404:
        return None
    if status != 200:
        raise NodeTransientError(f"the Asset Service answered {status} for asset {asset_id}")
    data = (response.json() or {}).get("data") or {}
    if not isinstance(data, dict):
        raise NodeTransientError(f"the Asset Service answered no asset for {asset_id}")
    return data


def lane_heads_ms(
    ctx: NodeContext, asset_id: str, namespace: str, tolerance_ms: int
) -> tuple[int, int | None]:
    """``(contiguous, latest)``: the gap-free committed prefix's end and the largest
    committed ``range.toMs`` (``None`` when nothing is committed) of the lane's history.

    Appends and edits both count: a window that commits behind the lane's head (window N
    after N+1) is recorded as an edit of that range, not an append.
    """
    try:
        appended = ctx.assets.list_segment_versions(asset_id, namespace, appends=True)
        edited = ctx.assets.list_segment_versions(asset_id, namespace, appends=False)
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc
    items = [*appended, *edited]
    return h.contiguous_head_ms(items, tolerance_ms), h.max_head_ms(items)


# ---------------------------------------------------------------- outputs


def _blank() -> dict[str, Any]:
    """Every key either route emits, so both outputs carry one shape."""
    return {
        "mode": "",
        "route": "",
        "reason": "",
        "case": "",
        "hour_asset_id": "",
        "source_asset_id": "",
        "liveness": "",
        "target_ms": 0,
        "head_ms": None,
        "hour_end_ms": None,
        "hour_revision": 0,
        "created": False,
        "finalize": False,
        "from_ms": 0,
        "to_ms": 0,
        "tail_start_ms": 0,
        "tail_cut_ms": None,
        "cue_count": 0,
        "new_cue_count": 0,
        "transcript": "[]",
        "chunk_start_time": "",
        "chunk_end_time": "",
        "total_duration": "",
        "transcript_duration": "",
        "settled_segments": "[]",
        "hour_speakers": "[]",
        "segments": [],
        "prior_readings": [],
        "pending_actions": [],
        "closed_reason": "",
        "finalize_attempts": 0,
        "stale": [],
        "stale_count": 0,
        "abandoned": [],
        "removed_count": 0,
        "candidate_count": 0,
        "open_stories": "[]",
        "stories_close": False,
    }


def _skip(log: Any, mode: str, reason: str, **fields: Any) -> NodeOutput:
    data = {**_blank(), **fields, "mode": mode, "route": "skip", "reason": reason}
    log.info("live-hour-advance-prepare: skip", extra={"mode": mode, "reason": reason})
    return NodeOutput(data=data, routing_key="skip")


# ---------------------------------------------------------------- classify


def _ensure_indexed(ctx: NodeContext, hour_asset_id: str, source_asset_id: str) -> None:
    group = h.index_group(source_asset_id)
    ctx.state.pipeline(group=group).update(
        INDEX_SLOT, h.add_index_entry(hour_asset_id, source_asset_id, _now(), NO_CHANGE)
    )


def _create_or_read(
    ctx: NodeContext,
    *,
    hour_asset_id: str,
    source_asset_id: str,
    end_ms: int | None,
    complete_seen: bool,
    faults: list[dict[str, Any]],
    log: Any,
    origin_ns: int | None = None,
) -> tuple[dict[str, Any], int, bool]:
    """Index first, then ``hour`` with ``expected_revision=0`` (rules 1-2)."""
    scope = ctx.state.pipeline()
    _ensure_indexed(ctx, hour_asset_id, source_asset_id)
    # A run that dies here leaves an index entry and no hour: the next run creates it.
    f.fire_kill(ctx, faults, "kill_after_index", hour_asset_id, log, source_asset_id)
    body = h.new_hour(
        hour_asset_id=hour_asset_id,
        source_asset_id=source_asset_id,
        end_ms=end_ms,
        complete_seen=complete_seen,
        now=_now(),
        origin_ns=origin_ns,
    )
    try:
        written = scope.put(HOUR_SLOT, body, expected_revision=0)
        return written.value, written.revision, True
    except StateRevisionConflict:
        existing = scope.get(HOUR_SLOT)
        if existing is None:
            raise NodeTransientError(
                "live-hour-advance-prepare: the hour document changed while it was created"
            ) from None
        return existing.value, existing.revision, False


def _counted(case: str, explicit: bool, liveness: str) -> bool:
    """Whether this start counts as a finalize attempt.

    An hour completion, and an explicit start on a ``complete`` or ``stalled`` hour.
    Window commits never count, so late windows queued behind a finalize cannot push
    an hour into a forced close.
    """
    return case == "complete" or (explicit and liveness in ("complete", "stalled"))


def _close_or_go(
    ctx: NodeContext,
    *,
    case: str,
    counted: bool,
    end_ms: int | None,
    closed_reason: str | None,
    log: Any,
) -> tuple[dict[str, Any], int, str | None]:
    """One ``update`` of ``hour``: the index flag, completion, attempts and the close request.

    Returns ``(hour, revision, closed_reason)``. The attempt is counted before any work,
    so a run that fails later still counts; at :data:`hour.FORCE_CLOSE_AFTER` counted
    attempts already made, the run closes with ``finalize_failed`` instead of going on.
    """
    scope = ctx.state.pipeline()
    decided: dict[str, Any] = {}

    def apply(value: dict[str, Any] | None) -> Any:
        if value is None:
            raise NodeTransientError("live-hour-advance-prepare: the hour document is gone")
        out = dict(value)
        out["indexed"] = True
        if case == "complete":
            out["complete_seen"] = True
            if end_ms is not None:
                out["hour_end_ms"] = end_ms
        reason = closed_reason
        if counted:
            attempts = int(out.get("finalize_attempts") or 0)
            if reason is None and attempts >= h.FORCE_CLOSE_AFTER:
                reason = "finalize_failed"
            out["finalize_attempts"] = attempts + 1
        out["closing"] = reason
        decided["reason"] = reason
        return out if out != value else NO_CHANGE

    written = scope.update(HOUR_SLOT, apply)
    if written is None:
        raise NodeTransientError("live-hour-advance-prepare: the hour document is gone")
    reason = decided.get("reason")
    if reason is not None:
        log.warning(
            "live-hour-advance-prepare: closing the hour without a model",
            extra={
                "closed_reason": reason,
                "finalize_attempts": written.value.get("finalize_attempts"),
            },
        )
    return written.value, written.revision, reason


def _classify(
    ctx: NodeContext,
    data: dict[str, Any],
    config: dict[str, Any],
    log: Any,
    faults: list[dict[str, Any]],
):
    origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
    case = h.start_case(origin)
    if case is None:
        log.warning(
            "live-hour-advance-prepare: a start this pipeline does not handle",
            extra={"origin_kind": origin.get("kind"), "triggered_by": origin.get("triggeredBy")},
        )
        return _skip(log, "classify", "unhandled_origin")
    stall_close = _int_setting(
        config, "stallCloseSeconds", DEFAULT_STALL_CLOSE_SECONDS, 600, MAX_STALL_CLOSE_SECONDS
    )
    _live_stories, _max_gap, story_idle = _story_settings(config)
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    if case == "sweep":
        if params.get("sweep") == "apply":
            return _apply_sweep(ctx, log)
        return _sweep(ctx, log, stall_close, story_idle)
    if case == "explicit" and params.get("post_close") is True:
        return _post_close_route(ctx, data, params, config, log)
    if case == "explicit" and params.get("apply") is True:
        return _apply_route(ctx, data, params, config, log)
    asset_id = _text(config.get("assetId")) or h.subject_asset_id(data)
    if not asset_id or "{{" in asset_id:
        return _skip(log, "classify", "no_subject", case=case)
    asset = read_asset_core(ctx, asset_id)
    if asset is None:
        return _skip(log, "classify", "asset_gone", case=case, hour_asset_id=asset_id)
    if not h.is_derived_live_hour(asset):
        if case == "explicit":
            routed = _stories_route(ctx, asset_id, log)
            if routed is not None:
                return routed
        return _skip(log, "classify", "not_a_live_hour", case=case, hour_asset_id=asset_id)
    source_asset_id = str(asset["sourceAssetId"])
    if case == "complete" and f.matching(faults, "drop_hour_complete", asset_id, source_asset_id):
        # Only the completion event is dropped (origin service-event): the sweep's
        # re-drive is an explicit start, so it finalizes the hour as designed.
        log.warning(
            "LiveHourFaultInjected",
            extra={"point": "drop_hour_complete", "hour_asset_id": asset_id},
        )
        return _skip(log, "classify", "fault_drop_hour_complete", case=case, hour_asset_id=asset_id)
    liveness = h.liveness(asset)
    explicit = case == "explicit"
    if explicit:
        case = {"complete": "complete", "stalled": "stalled"}.get(liveness, "window")
    common = {
        "case": case,
        "hour_asset_id": asset_id,
        "source_asset_id": source_asset_id,
        "liveness": liveness,
    }

    scope = ctx.state.pipeline()
    current = scope.get(HOUR_SLOT)
    hour = current.value if current else None
    revision = current.revision if current else 0
    if hour is not None and hour.get("status") == "final":
        if case == "window":
            log.info("LiveHourLateWindow", extra={"hour_asset_id": asset_id})
            _emf(ctx, {"LiveHourLateWindow": 1}, hour_asset_id=asset_id)
        return _skip(log, "classify", "hour_final", **common, hour_revision=revision)

    closed_reason: str | None = None
    if case == "stalled":
        # Only an explicit start (in practice the sweep's re-drive) reaches here. A
        # stalled hour is closed only once it has been quiet for stall_close_seconds:
        # a short outage must not close an interview that will continue.
        if hour is None:
            return _skip(log, "classify", "stalled_no_hour", **common)
        age = h.age_seconds(current.updated_at, time.time())
        if age <= stall_close:
            return _skip(log, "classify", "stalled_recent", **common, hour_revision=revision)
        closed_reason = "stalled"

    namespace = _text(config.get("namespace")) or DEFAULT_NAMESPACE
    end_ms = h.hour_end_ms(asset)
    head = None
    if case == "complete":
        target = end_ms if end_ms is not None else (h.nominal_hour_ms(asset) or 0)
    elif case == "stalled":
        target = 0
    else:
        target = 0
        tolerance = _int_setting(config, "gapToleranceMs", DEFAULT_GAP_TOLERANCE_MS, 0, 60_000)
        head, latest = lane_heads_ms(ctx, asset_id, namespace, tolerance)
        processed = int((hour or {}).get("processed_until_ms") or 0)
        if latest is None or head <= processed:
            # Nothing past processed_until_ms, or only past a gap: a window behind this
            # one has not committed yet, and its own commit brings this run's time in.
            return _skip(
                log, "classify", "nothing_new", **common, head_ms=head, hour_revision=revision
            )

    created = False
    if hour is None:
        hour, revision, created = _create_or_read(
            ctx,
            hour_asset_id=asset_id,
            source_asset_id=source_asset_id,
            end_ms=end_ms if case == "complete" else None,
            complete_seen=case == "complete",
            faults=faults,
            log=log,
            origin_ns=h.origin_ns(asset),
        )
    if not hour.get("indexed"):
        # Rule 3: an hour without its index entry is repaired, entry first.
        _ensure_indexed(ctx, asset_id, source_asset_id)
    counted = _counted(case, explicit, liveness)
    needs_complete = case == "complete" and (
        not hour.get("complete_seen") or (end_ms is not None and hour.get("hour_end_ms") != end_ms)
    )
    if counted or needs_complete or not hour.get("indexed") or hour.get("closing"):
        hour, revision, closed_reason = _close_or_go(
            ctx,
            case=case,
            counted=counted,
            end_ms=end_ms,
            closed_reason=closed_reason,
            log=log,
        )

    route = "close" if closed_reason else "go"
    data_out = {
        **_blank(),
        **common,
        "mode": "classify",
        "route": route,
        "reason": closed_reason or ("complete" if case == "complete" else "new_transcript"),
        "target_ms": int(target or 0),
        "head_ms": head,
        "hour_end_ms": hour.get("hour_end_ms"),
        "hour_revision": revision,
        "created": created,
        "closed_reason": closed_reason or "",
        "finalize_attempts": int(hour.get("finalize_attempts") or 0),
    }
    log.info(
        f"live-hour-advance-prepare: {route}",
        # "created" is a LogRecord attribute; logging refuses it as an extra key.
        extra={
            **{
                k: data_out[k]
                for k in ("case", "hour_asset_id", "target_ms", "head_ms", "closed_reason")
            },
            "hour_created": created,
        },
    )
    if closed_reason:
        return NodeOutput(data=data_out, routing_key="close")
    window_route = _window_route(config)
    if window_route and case == "window" and not target:
        # 1.7.0: nothing to wait for; the template wires this outcome past the coverage step.
        data_out["route"] = WINDOW_ROUTE
        # A literal, so the exclusive-outputs registry test sees this outcome.
        return NodeOutput(data=data_out, routing_key="window")
    return NodeOutput(data=data_out, routing_key="go")


def _window_route(config: dict[str, Any]) -> str:
    """1.7.0: ``windowRoute``, blank for none; only ``window`` is an output of this node."""
    value = _text(config.get("windowRoute"))
    if value and value != WINDOW_ROUTE:
        raise NodePermanentError(
            f"live-hour-advance-prepare: windowRoute must be blank or {WINDOW_ROUTE!r}, got {value!r}"
        )
    return value


def _post_close_route(
    ctx: NodeContext, data: dict[str, Any], params: dict[str, Any], config: dict[str, Any], log: Any
) -> NodeOutput:
    """1.4.0: the sweep's spawned post-close run of a closed hour (route ``post_close``).

    The faces seal and, after a normal finalize, validate-hour run here, one sweep after
    the close, instead of on the hour-complete run.
    """
    hour_asset_id = _text(config.get("assetId")) or h.subject_asset_id(data)
    source = _text(params.get("source_asset_id"))
    if not source and hour_asset_id:
        asset = read_asset_core(ctx, hour_asset_id)
        source = str((asset or {}).get("sourceAssetId") or "")
    if not hour_asset_id or not source:
        return _skip(log, "classify", "post_close_unknown_hour", hour_asset_id=hour_asset_id)
    data_out = {
        **_blank(),
        "mode": "classify",
        "route": "post_close",
        "reason": "post_close",
        "case": "explicit",
        "hour_asset_id": hour_asset_id,
        "source_asset_id": source,
    }
    log.info(
        "live-hour-advance-prepare: post-close",
        extra={"hour_asset_id": hour_asset_id, "source_asset_id": source},
    )
    return NodeOutput(data=data_out, routing_key="post_close")


def _apply_route(
    ctx: NodeContext, data: dict[str, Any], params: dict[str, Any], config: dict[str, Any], log: Any
) -> NodeOutput:
    """1.5.0: the apply sweep's spawned run of an hour (route ``apply``).

    The run's group is ``{hour}#apply``, never the hour's, so the summaries, the
    materialize and the ack it runs never hold a window run of the hour back. The steps
    after this route address the hour's own document with ``hourAssetId``.
    """
    hour_asset_id = _text(config.get("assetId")) or h.subject_asset_id(data)
    source = _text(params.get("source_asset_id"))
    if hour_asset_id and not source:
        current = ctx.state.pipeline(group=hour_asset_id).get(HOUR_SLOT)
        source = str(((current.value if current else None) or {}).get("source_asset_id") or "")
    if not hour_asset_id or not source:
        return _skip(log, "classify", "apply_unknown_hour", hour_asset_id=hour_asset_id)
    data_out = {
        **_blank(),
        "mode": "classify",
        "route": "apply",
        "reason": "apply",
        "case": "explicit",
        "hour_asset_id": hour_asset_id,
        "source_asset_id": source,
    }
    log.info(
        "live-hour-advance-prepare: apply",
        extra={"hour_asset_id": hour_asset_id, "source_asset_id": source},
    )
    return NodeOutput(data=data_out, routing_key="apply")


def _stories_route(ctx: NodeContext, source_asset_id: str, log: Any) -> NodeOutput | None:
    """1.3.0: the stories-only run of a source.

    The run's group is the subject, so ``stories`` is read from it. ``None`` when it holds
    no open story and no pending story action (the caller skips ``not_a_live_hour``).
    """
    document = ctx.state.pipeline().get(STORIES_SLOT)
    if not h.has_story_work(document.value if document else None):
        return None
    data_out = {
        **_blank(),
        "mode": "classify",
        "route": "stories",
        "reason": "stories_close",
        "case": "explicit",
        "hour_asset_id": None,
        "source_asset_id": source_asset_id,
        "stories_close": True,
    }
    log.info("live-hour-advance-prepare: stories", extra={"source_asset_id": source_asset_id})
    return NodeOutput(data=data_out, routing_key="stories")


# ---------------------------------------------------------------- sweep

#: 1.4.0: a post-close entry older than this is dropped (the hour's face collection is
#: reaped by then, so the seal has nothing left to do).
POST_CLOSE_MAX_AGE_SECONDS = 6 * 3600


def _story_sources(
    ctx: NodeContext, now: float, idle_seconds: int, hour_sources: set[str], log: Any
) -> tuple[list[dict[str, Any]], int]:
    """The sources the sweep re-drives for their stories, and how many index
    entries it removed (their stories document is gone)."""
    selected: list[dict[str, Any]] = []
    removed = 0
    for bucket in range(h.INDEX_BUCKETS):
        index_scope = ctx.state.pipeline(group=f"_index-{bucket}")
        document = index_scope.get(STORY_INDEX_SLOT)
        entries = ((document.value if document else None) or {}).get("sources") or {}
        gone: list[str] = []
        for source, entry in sorted(entries.items()):
            if source in hour_sources or not h.story_source_due(entry, now, idle_seconds):
                continue
            if ctx.state.pipeline(group=source).get(STORIES_SLOT) is None:
                gone.append(source)
                continue
            entry = entry if isinstance(entry, dict) else {}
            selected.append(
                {
                    "assetId": source,
                    "opened_at": str(
                        entry.get("last_activity_at") or entry.get("updated_at") or ""
                    ),
                }
            )
        if gone:
            index_scope.update(STORY_INDEX_SLOT, h.remove_story_sources(gone, NO_CHANGE))
            removed += len(gone)
    selected.sort(key=lambda item: (item["opened_at"], item["assetId"]))
    if selected:
        log.info("live-hour-advance-prepare: story sources due", extra={"sources": len(selected)})
    return selected, removed


def _sweep(ctx: NodeContext, log: Any, stall_close: int, story_idle: int):
    """The finalize sweep: which open hours need a re-drive.

    Reads the eight index buckets, then ``hour`` and the asset of the entries older than
    :data:`hour.SWEEP_MIN_OPEN_SECONDS` only. Writes nothing but the removal of stale
    entries, one ``update`` per bucket.

    1.3.0: then the eight ``open-story-sources`` buckets (:func:`_story_sources`); the
    sources selected follow the hours in ``stale``, under the same cap.
    """
    now = time.time()
    selected: list[dict[str, Any]] = []
    abandoned: list[dict[str, Any]] = []
    removed = 0
    candidates = 0
    hour_sources: set[str] = set()
    post_close: list[dict[str, Any]] = []
    for bucket in range(h.INDEX_BUCKETS):
        group = f"_index-{bucket}"
        index_scope = ctx.state.pipeline(group=group)
        document = index_scope.get(INDEX_SLOT)
        entries = ((document.value if document else None) or {}).get("open") or {}
        stale: list[str] = []
        for hour_asset_id, entry in sorted(entries.items()):
            entry = entry if isinstance(entry, dict) else {}
            entry_source = str(entry.get("source_asset_id") or "")
            if h.age_seconds(entry.get("opened_at"), now) < h.SWEEP_MIN_OPEN_SECONDS:
                if entry_source:
                    hour_sources.add(entry_source)
                continue
            candidates += 1
            current = ctx.state.pipeline(group=hour_asset_id).get(HOUR_SLOT)
            hour_doc = current.value if current else None
            asset = None
            if hour_doc is not None and hour_doc.get("status") != "final":
                asset = read_asset_core(ctx, hour_asset_id)
            verdict = h.sweep_verdict(
                hour=hour_doc,
                asset=asset,
                hour_age_seconds=h.age_seconds(current.updated_at if current else None, now),
                stall_close_seconds=stall_close,
            )
            if entry_source and verdict not in ("remove", "abandoned"):
                # An hour that is gone or abandoned is never re-driven, so it must not
                # keep its source's stories from the stories-only run (review B1).
                hour_sources.add(entry_source)
            if verdict == "remove":
                stale.append(hour_asset_id)
            elif verdict == "abandoned":
                record = {
                    "assetId": hour_asset_id,
                    "source_asset_id": entry.get("source_asset_id"),
                    "finalize_attempts": int(hour_doc.get("finalize_attempts") or 0),
                }
                abandoned.append(record)
                log.error(
                    "LiveHourFinalizeAbandoned: the hour failed every finalize the sweep "
                    "allows and is no longer re-driven",
                    extra=record,
                )
            elif verdict == "select":
                selected.append(
                    {
                        "assetId": hour_asset_id,
                        "opened_at": str(entry.get("opened_at") or ""),
                        "liveness": h.liveness(asset or {}),
                    }
                )
        if stale:
            index_scope.update(INDEX_SLOT, h.remove_index_entries(stale, NO_CHANGE))
            removed += len(stale)
        # 1.4.0: closed hours whose faces seal (and validation) are still due.
        later = ((document.value if document else None) or {}).get("post_close") or {}
        expired: list[str] = []
        for hour_asset_id, entry in sorted(later.items()):
            entry = entry if isinstance(entry, dict) else {}
            if h.age_seconds(entry.get("at"), now) > POST_CLOSE_MAX_AGE_SECONDS:
                expired.append(hour_asset_id)
                log.warning(
                    "live-hour-advance-prepare: a post-close entry outlived its window; "
                    "dropped without the faces seal",
                    extra={"hour_asset_id": hour_asset_id, "at": entry.get("at")},
                )
                continue
            post_close.append(
                {
                    "assetId": hour_asset_id,
                    "post_close": True,
                    "source_asset_id": str(entry.get("source_asset_id") or ""),
                    "opened_at": str(entry.get("at") or ""),
                }
            )
        if expired:
            index_scope.update(INDEX_SLOT, h.remove_post_close_entries(expired, NO_CHANGE))
            removed += len(expired)
    selected.sort(key=lambda item: (item["opened_at"], item["assetId"]))
    post_close.sort(key=lambda item: (item["opened_at"], item["assetId"]))
    selected = selected + post_close
    story_selected, story_removed = _story_sources(ctx, now, story_idle, hour_sources, log)
    removed += story_removed
    # Hours first: the cap is shared, and a source's stories wait at most one more sweep.
    selected = selected + story_selected
    if len(selected) > h.MAX_REDRIVE:
        log.warning(
            "live-hour-advance-prepare: more stale hours than one sweep re-drives; the "
            "rest are picked up by the next sweep",
            extra={"stale": len(selected), "redriven": h.MAX_REDRIVE},
        )
        selected = selected[: h.MAX_REDRIVE]
    story_ids = {item["assetId"] for item in story_selected}
    hours_redriven = sum(
        1 for item in selected if item["assetId"] not in story_ids and not item.get("post_close")
    )
    _emf(
        ctx,
        {"LiveHourFinalizeRedriven": hours_redriven, "LiveHourFinalizeAbandoned": len(abandoned)},
        alarmed=True,
    )
    stories_redriven = sum(1 for item in selected if item["assetId"] in story_ids)
    if stories_redriven:
        _emf(ctx, {"LiveStorySourcesRedriven": stories_redriven})
    post_closed = sum(1 for item in selected if item.get("post_close"))
    if post_closed:
        _emf(ctx, {"LiveHourPostCloseRedriven": post_closed})
    fields = {
        "case": "sweep",
        # 1.5.0: every item names its state group (the hour, or the source of a
        # stories-only run), which the template's spawned group key reads.
        "stale": [
            {"assetId": item["assetId"], "group": item["assetId"]}
            if not item.get("post_close")
            else {
                "assetId": item["assetId"],
                "post_close": True,
                "source_asset_id": item["source_asset_id"],
                "group": item["assetId"],
            }
            for item in selected
        ],
        "stale_count": len(selected),
        "abandoned": abandoned,
        "removed_count": removed,
        "candidate_count": candidates,
    }
    if not selected:
        return _skip(log, "classify", "no_stale_hour", **fields)
    log.info(
        "live-hour-advance-prepare: sweep",
        extra={k: fields[k] for k in ("stale_count", "removed_count", "candidate_count")},
    )
    data_out = {**_blank(), **fields, "mode": "classify", "route": "sweep", "reason": "stale_hours"}
    return NodeOutput(data=data_out, routing_key="sweep")


def _apply_sweep(ctx: NodeContext, log: Any) -> NodeOutput:
    """1.5.0: the per-minute apply sweep: which open hours have actions to apply.

    Reads the eight ``open-hours`` buckets and, for each open entry, ``hour``; an hour
    that is ``open`` with pending actions in its own outbox, or whose source's ``stories``
    outbox holds pending actions, is listed for one apply run in group ``{hour}#apply``.
    Writes nothing. A finalizing hour is left to its close run, which applies what remains
    before it commits ``final``.
    """
    items: list[dict[str, Any]] = []
    stories_pending: dict[str, bool] = {}
    for bucket in range(h.INDEX_BUCKETS):
        document = ctx.state.pipeline(group=f"_index-{bucket}").get(INDEX_SLOT)
        entries = ((document.value if document else None) or {}).get("open") or {}
        for hour_asset_id, entry in sorted(entries.items()):
            current = ctx.state.pipeline(group=hour_asset_id).get(HOUR_SLOT)
            hour_doc = (current.value if current else None) or {}
            if hour_doc.get("status") != "open":
                continue
            source = str(
                hour_doc.get("source_asset_id")
                or (entry if isinstance(entry, dict) else {}).get("source_asset_id")
                or ""
            )
            own = bool(((hour_doc.get("outbox") or {}).get("pending")) or [])
            if source and source not in stories_pending:
                stories = ctx.state.pipeline(group=source).get(STORIES_SLOT)
                value = (stories.value if stories else None) or {}
                stories_pending[source] = bool((value.get("outbox") or {}).get("pending"))
            if own or stories_pending.get(source):
                items.append(
                    {
                        "assetId": hour_asset_id,
                        "apply": True,
                        "source_asset_id": source,
                        "group": f"{hour_asset_id}#apply",
                    }
                )
    items = items[: h.MAX_REDRIVE]
    fields = {"case": "sweep", "stale": items, "stale_count": len(items), "abandoned": [],
              "removed_count": 0, "candidate_count": len(items)}  # fmt: skip
    if not items:
        return _skip(log, "classify", "no_actions_to_apply", **fields)
    _emf(ctx, {"LiveHourApplyRedriven": len(items)})
    log.info("live-hour-advance-prepare: apply sweep", extra={"stale_count": len(items)})
    data_out = {**_blank(), **fields, "mode": "classify", "route": "sweep", "reason": "apply"}
    return NodeOutput(data=data_out, routing_key="sweep")


# ---------------------------------------------------------------- prepare


def _finalize_now(hour: dict[str, Any], head: int, tolerance: int, coverage_ready: Any) -> bool:
    """``complete_seen`` and the head at the hour's end, or the coverage wait timed out."""
    if not hour.get("complete_seen"):
        return False
    end = hour.get("hour_end_ms")
    if end is not None and head >= int(end) - tolerance:
        return True
    return coverage_ready is False or _text(coverage_ready).lower() == "false"


def _request_silent_close(ctx: NodeContext) -> tuple[dict[str, Any], int]:
    """Record ``closing: complete`` for an hour with no speech at all at its finalize.

    1.0.0 committed such an hour ``final`` here; 1.1.0 hands it to the reconcile step's
    close (no segment to settle), so it is acknowledged, leaves the index and is sealed
    through the same steps as every other hour.
    """

    def close(value: dict[str, Any] | None) -> Any:
        if value is None:
            raise NodeTransientError("live-hour-advance-prepare: the hour document is gone")
        if value.get("closing") == "complete":
            return NO_CHANGE
        return {**value, "closing": "complete"}

    written = ctx.state.pipeline().update(HOUR_SLOT, close)
    if written is None:
        raise NodeTransientError("live-hour-advance-prepare: the hour document is gone")
    return written.value, written.revision


def _open_stories(
    ctx: NodeContext, config: dict[str, Any], hour: dict[str, Any], tail_start_ms: int
) -> str:
    """The ``open_stories`` slot (JSON): ``"[]"`` with ``liveStories`` off, no
    ``origin_ns`` (an hour created before 1.3.0) or no stories document."""
    live, max_gap, _idle = _story_settings(config)
    source = str(hour.get("source_asset_id") or "")
    origin = hour.get("origin_ns")
    if not live or not source or origin is None:
        return "[]"
    document = ctx.state.pipeline(group=source).get(STORIES_SLOT)
    if document is None:
        return "[]"
    at_ns = int(origin) + int(tail_start_ms) * h.NS_PER_MS
    return h.as_json(h.open_stories(document.value, at_ns, max_gap, hour_start_ns=int(origin)))


def _prepare(ctx: NodeContext, config: dict[str, Any], log: Any, faults: list[dict[str, Any]]):
    scope = ctx.state.pipeline()
    current = scope.get(HOUR_SLOT)
    if current is None:
        raise NodePermanentError(
            "live-hour-advance-prepare: no hour document; classify creates it before prepare"
        )
    hour, revision = current.value, current.revision
    hour_asset_id = str(hour.get("hour_asset_id") or "")
    common = {
        "hour_asset_id": hour_asset_id,
        "source_asset_id": str(hour.get("source_asset_id") or ""),
        "hour_revision": revision,
        "hour_end_ms": hour.get("hour_end_ms"),
    }
    if hour.get("status") == "final":
        return _skip(log, "prepare", "hour_final", **common)
    namespace = _text(config.get("namespace")) or DEFAULT_NAMESPACE
    tolerance = _int_setting(
        config, "finalizeToleranceMs", DEFAULT_FINALIZE_TOLERANCE_MS, 0, 600_000
    )
    context_count = _int_setting(config, "settledContext", DEFAULT_SETTLED_CONTEXT, 0, 10)
    gap_tolerance = _int_setting(config, "gapToleranceMs", DEFAULT_GAP_TOLERANCE_MS, 0, 60_000)
    contiguous, latest = lane_heads_ms(ctx, hour_asset_id, namespace, gap_tolerance)
    processed = int(hour.get("processed_until_ms") or 0)
    # The hour's end is decided on the latest head: a gap still open when the hour is
    # complete belongs to a window that is either silent or later than the hour, and the
    # finalize run reads the whole lane. Before that, the run stops at the contiguous head.
    finalize = _finalize_now(hour, latest or 0, tolerance, config.get("coverageReady"))
    source = common["source_asset_id"]
    if finalize and f.matching(faults, "fail_finalize", hour_asset_id, source):
        # classify counted this attempt before routing here; at the third the hour is
        # routed close (finalize_failed) and never reaches this step.
        log.warning(
            "LiveHourFaultInjected",
            extra={
                "point": "fail_finalize",
                "hour_asset_id": hour_asset_id,
                "finalize_attempts": hour.get("finalize_attempts"),
            },
        )
        raise f.InjectedFault(
            f"injected fault fail_finalize on hour {hour_asset_id} (faultInjection)"
        )
    head = max(contiguous, latest or 0) if finalize else contiguous
    end = hour.get("hour_end_ms")
    read_to = max(head, processed, int(end or 0), 1) if finalize else max(head, processed, 1)
    try:
        rows = ctx.assets.list_segments(hour_asset_id, namespace, from_ms=0, to_ms=read_to)
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc
    cues = h.build_cues(rows)
    if not cues and finalize:
        _, common["hour_revision"] = _request_silent_close(ctx)
        data_out = {
            **_blank(),
            **common,
            "mode": "prepare",
            "route": "close",
            "reason": "silent_hour",
            "head_ms": head,
            "finalize": True,
            "closed_reason": "complete",
            "finalize_attempts": int(hour.get("finalize_attempts") or 0),
        }
        log.info("live-hour-advance-prepare: silent hour, close", extra=common)
        return NodeOutput(data=data_out, routing_key="close")
    tail_start = h.tail_start_ms(hour)
    tail = [c for c in cues if c["start_ms"] >= tail_start]
    new = [c for c in tail if c["start_ms"] >= processed]
    if not new and not finalize:
        return _skip(log, "prepare", "no_new_cues", **common, head_ms=head, from_ms=processed)
    if not tail:
        return _skip(log, "prepare", "empty_tail", **common, head_ms=head, from_ms=processed)
    max_tail_ms = 1000 * _int_setting(
        config, "maxTailSeconds", DEFAULT_MAX_TAIL_SECONDS, 0, MAX_MAX_TAIL_SECONDS
    )
    cut = h.tail_cut_ms(hour, tail, head, processed, max_tail_ms, ANCHOR_VISIBLE_MS)
    settled_slot = h.settled_context(hour, tail_start, context_count)
    if cut is not None:
        tail = [c for c in tail if c["start_ms"] >= cut]
        settled_slot = [*settled_slot, h.anchor_context(hour, cut)]

    total_ms = int(end or DEFAULT_HOUR_MS)
    readings_doc = ctx.state.pipeline().get(READINGS_SLOT)
    stories_slot = _open_stories(ctx, config, hour, tail_start)
    data_out = {
        **_blank(),
        **common,
        "mode": "prepare",
        "route": "go",
        "reason": "finalize" if finalize else "advance",
        "head_ms": head,
        "finalize": finalize,
        "from_ms": processed,
        "to_ms": max(head, processed),
        "tail_start_ms": tail_start,
        "tail_cut_ms": cut,
        "cue_count": len(tail),
        "new_cue_count": len(new),
        "transcript": h.as_json(h.prompt_cues(tail)),
        "chunk_start_time": h.fmt_hms(tail[0]["start_ms"]),
        "chunk_end_time": h.fmt_hms(tail[-1]["end_ms"]),
        "total_duration": h.fmt_hms(total_ms),
        "transcript_duration": h.fmt_hms(tail[-1]["end_ms"] - tail[0]["start_ms"]),
        "settled_segments": h.as_json(settled_slot),
        "hour_speakers": h.as_json(h.hour_speakers(hour)),
        "segments": h.frame_rows(tail),
        "prior_readings": h.prior_readings(readings_doc.value if readings_doc else None, processed),
        "pending_actions": list((hour.get("outbox") or {}).get("pending") or []),
        "open_stories": stories_slot,
    }
    log.info(
        "live-hour-advance-prepare: prepared",
        extra={
            k: data_out[k]
            for k in (
                "hour_asset_id",
                "from_ms",
                "to_ms",
                "tail_start_ms",
                "tail_cut_ms",
                "cue_count",
                "finalize",
            )
        },
    )
    return NodeOutput(data=data_out, routing_key="go")


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """``classify``: does this run have work, and for which hour; ``prepare``: cut it."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    mode = _text(config.get("mode")) or "classify"
    if mode not in MODES:
        raise NodePermanentError(f"mode must be one of {list(MODES)}; got {mode!r}")
    if ctx.assets is None:
        raise RuntimeError("live-hour-advance-prepare: ctx.assets is required")
    faults = f.parse(config.get("faultInjection"))
    # 1.3.0: every mode checks the story settings, so a bad bound fails the first step.
    _story_settings(config)
    if mode == "classify":
        return _classify(ctx, data, config, log, faults)
    return _prepare(ctx, config, log, faults)
