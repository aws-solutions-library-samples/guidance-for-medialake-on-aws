/**
 * playbackClockModel — pure derivation logic for recorded-time Playback on
 * the canvas.
 *
 * The clock renders ONLY what was recorded: node states at any instant are
 * derived from the canonical event timeline at-or-before that instant.
 * Nothing here invents a transition — an interval with no recorded event
 * simply holds the previous state (spec: "never invent transition
 * animation").
 *
 * Scrub/play is enabled for every finished run with recorded events, and for
 * verified-complete recordings; a run that is still executing gets live-tail
 * rendering. The coverage status stays visible either way, so a partial or
 * unverified recording is labeled as such rather than presented as complete.
 */

import type { PlaybackEvent, PlaybackStateDoc } from '@/features/pipelines/api/playback';
import { coverageRenderState, isRunTerminal } from '@/features/pipelines';

/** The AINode overlay vocabulary (matches ExecutionReplayCanvas). */
export type ClockNodeStatus =
  'idle' | 'running' | 'success' | 'error' | 'aborted' | 'timed_out' | 'skipped';

/** What the recorded timeline entitles the user to do. */
export type PlaybackGate =
  | 'scrub' // the run has ended, or is verified complete — deterministic scrub/play
  | 'live_tail' // the run is still recording — tail only, labeled
  | 'unavailable'; // nothing to play (or not known yet)

/** Epoch ms from an event's recorded timestamp; NaN-safe. */
export function eventTimeMs(event: PlaybackEvent): number {
  const ms = Date.parse(String(event['@timestamp'] ?? ''));
  return Number.isNaN(ms) ? 0 : ms;
}

export interface PlaybackGateInput {
  state: PlaybackStateDoc | null | undefined;
  /** Recorded events loaded so far. */
  eventCount: number;
  /**
   * The first events page has not arrived yet. Nothing is decided until it
   * has: a finished run must not flash "recording catching up" while its
   * recording is merely still downloading.
   */
  eventsLoading?: boolean;
  /**
   * The events read failed. Nothing honest can be played: a verified-complete
   * state alone would still bound a clock whose every frame is empty.
   */
  eventsError?: boolean;
  /**
   * The execution record's view of whether the run has ended. Decides the
   * phase when there is no state document (events-without-state).
   */
  runTerminal?: boolean;
}

/**
 * Decide the playback affordance (coverage and transport).
 *
 * Live-tail is for a run that is still RECORDING: its events are still
 * arriving, so there is no settled interval to scrub. A run that has ended has
 * nothing left to catch up on — its recorded events are the whole of what will
 * ever be played — so it gets the scrub transport whatever its coverage
 * verdict. The coverage badge on the transport still reads `partial` /
 * `unverified`, and the clock still derives node states only from recorded
 * events, so an incomplete recording is labeled, never faked.
 *
 * Gating a finished run on `coverage === 'complete'` left every run whose
 * reconciler verdict was not `complete` on a "Live — recording catching up"
 * overlay that could never resolve, because nothing was left to catch up.
 *
 * With nothing recorded: an active run is catching up (live-tail); a finished
 * run has nothing to play, except that a verified-complete state still bounds
 * the clock (trigger → end) and keeps the transport it always had.
 */
export function playbackGate({
  state,
  eventCount,
  eventsLoading = false,
  eventsError = false,
  runTerminal,
}: PlaybackGateInput): PlaybackGate {
  if (eventsLoading || eventsError) return 'unavailable';
  const terminal = state ? isRunTerminal(state) : runTerminal === true;
  if (eventCount === 0) {
    if (!state) return 'unavailable';
    if (!terminal) return 'live_tail';
    return coverageRenderState(state.playback, true) === 'complete' ? 'scrub' : 'unavailable';
  }
  return terminal ? 'scrub' : 'live_tail';
}

export interface ClockBounds {
  startMs: number;
  endMs: number;
}

/**
 * The scrubbable recorded interval. Start = trigger acceptance (or the first
 * recorded event); end = the verified-through moment for complete coverage,
 * else the last recorded event. Null when nothing is recorded yet.
 */
export function clockBounds(
  state: PlaybackStateDoc | null | undefined,
  events: PlaybackEvent[]
): ClockBounds | null {
  const eventTimes = events.map(eventTimeMs).filter((ms) => ms > 0);
  const startCandidates = [
    Date.parse(state?.triggerRecordedAt ?? ''),
    Date.parse(state?.startTime ?? ''),
    eventTimes[0] ?? Number.NaN,
  ].filter((ms) => !Number.isNaN(ms));
  const endCandidates = [
    Date.parse(state?.playback?.verifiedThroughAt ?? ''),
    Date.parse(state?.endTime ?? ''),
    eventTimes[eventTimes.length - 1] ?? Number.NaN,
  ].filter((ms) => !Number.isNaN(ms));
  if (startCandidates.length === 0 || endCandidates.length === 0) return null;
  const startMs = Math.min(...startCandidates);
  const endMs = Math.max(startMs, Math.max(...endCandidates));
  return { startMs, endMs };
}

/** step.* / map.chunk.* verb → node overlay status. */
const STATUS_BY_VERB: Record<string, ClockNodeStatus> = {
  started: 'running',
  completed: 'success',
  reused: 'success',
  failed: 'error',
  skipped: 'skipped',
};

/** Statuses a same-instant `step.completed` must not overwrite (see the tie rule). */
const FAILURE_STATUSES: ReadonlySet<ClockNodeStatus> = new Set(['error', 'aborted', 'timed_out']);

/**
 * The overlay status for a `step.failed` event.
 *
 * The recording has ONE failure verb for three different endings: the ingest
 * writes a failed, a timed-out and an aborted step all as `step.failed` and
 * carries the specific one in the event's `status` field. Reading only the verb
 * showed a branch that was merely stopped (its sibling failed) as failed, so
 * Playback disagreed with the step list about which step went wrong.
 */
function failedEventStatus(event: PlaybackEvent): ClockNodeStatus {
  if (event.status === 'aborted') return 'aborted';
  if (event.status === 'timed_out') return 'timed_out';
  return 'error';
}

/**
 * Derive each step's overlay status at recorded instant `atMs`.
 *
 * Events are consumed in the pinned order the server returned; for each
 * step the LAST recorded event at-or-before the clock wins. A redrive
 * boundary (`execution.redrive_started`) clears prior step states — the new
 * epoch re-executes, and pre-redrive terminal states would misrepresent the
 * attempt being watched.
 *
 * One tie rule: a `step.failed` recorded at the SAME instant as a
 * `step.completed` for the same step wins whichever the server listed last.
 * A Task whose failure is caught and routed onward leaves its state through a
 * named `TaskStateExited` that the live ingest can only read as a completion;
 * the terminal history fill later records the failure as a `step.failed` at
 * that same recorded moment. The two share a timestamp and sequence, so their
 * order is otherwise decided by an id hash — and a run must never read as a
 * success or a failure depending on a hash.
 */
export function deriveStatusesAt(
  events: PlaybackEvent[],
  atMs: number
): Map<string, ClockNodeStatus> {
  const statuses = new Map<string, ClockNodeStatus>();
  const settledAt = new Map<string, number>();
  for (const event of events) {
    const timeMs = eventTimeMs(event);
    if (timeMs > atMs) break; // pinned order — nothing later applies
    const type = String(event.eventType ?? '');
    if (type === 'execution.redrive_started') {
      statuses.clear();
      settledAt.clear();
      continue;
    }
    if (!type.startsWith('step.')) continue;
    const step = event.stepName;
    if (!step) continue;
    const verbStatus = STATUS_BY_VERB[type.slice('step.'.length)];
    if (verbStatus === undefined) continue;
    const status = verbStatus === 'error' ? failedEventStatus(event) : verbStatus;
    const current = statuses.get(step);
    if (
      status === 'success' &&
      current !== undefined &&
      FAILURE_STATUSES.has(current) &&
      settledAt.get(step) === timeMs
    ) {
      continue; // the failure at this instant is the verdict
    }
    statuses.set(step, status);
    settledAt.set(step, timeMs);
  }
  return statuses;
}

/**
 * Map-chunk progress at instant `atMs` (canvas rollup).
 *
 * Superseded by `fanOutModel.fanOutSummaries`, which keys on the AUTHORED node
 * alias. The version that lived here keyed on the raw recorded `stepName`, which
 * for chunk events is the compiled Map state (`fan_out__map`) and therefore
 * matched no node on canvas — it was tested, never consumed, and reading it as
 * "fan-out is handled" is how the fan-out ended up invisible in the UI.
 */
export interface MapChunkProgress {
  started: number;
  completed: number;
  failed: number;
}

/** Recorded-seconds-per-wall-second choices the transport offers. */
export const PLAYBACK_SPEEDS = [1, 2, 5, 10, 60] as const;
export type PlaybackSpeed = (typeof PLAYBACK_SPEEDS)[number];

/** The shortest wall-clock a full play should take when a speed is auto-picked. */
export const MIN_PLAY_WALL_MS = 5_000;

/**
 * The default speed for a recording of `durationMs`: the fastest offered speed
 * that still lets a full play last at least `MIN_PLAY_WALL_MS` of wall time,
 * never below 1×. A fixed 5× default played a two-second run in 400 ms, which
 * is faster than the eye follows: Play appeared to do nothing and the slider
 * was back at the end before the first frame registered (found on a deployed
 * environment). A ten-minute run still gets 60×.
 */
export function defaultPlaybackSpeed(durationMs: number): PlaybackSpeed {
  if (!Number.isFinite(durationMs) || durationMs <= 0) return 1;
  let chosen: PlaybackSpeed = 1;
  for (const speed of PLAYBACK_SPEEDS) {
    if (durationMs / speed >= MIN_PLAY_WALL_MS) chosen = speed;
  }
  return chosen;
}

/** Compact recorded-clock label: "00:42 / 03:10" (m:ss, hours when needed). */
export function clockLabel(positionMs: number, bounds: ClockBounds): string {
  const fmt = (ms: number) => {
    const total = Math.max(0, Math.round(ms / 1000));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const mm = `${m}`.padStart(2, '0');
    const ss = `${s}`.padStart(2, '0');
    return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  };
  return `${fmt(positionMs - bounds.startMs)} / ${fmt(bounds.endMs - bounds.startMs)}`;
}
