/**
 * fanOutModel — making a map node's fan-out visible.
 *
 * A `map-items` node compiles into FOUR recorded steps, not one:
 *
 * ```
 *   fan_out            prepare  — chunks the items; carries chunkCount + mapRunId
 *   fan_out__map       map      — the Map state itself; emits map.chunk.* events
 *   fan_out__chunk     chunk    — the processor, ONE row aggregating every chunk
 *   fan_out__finalize  finalize — the reduce
 * ```
 *
 * Two consequences the canvas got wrong, both found live:
 *
 * 1. The processor node's step is named `<alias>__chunk`, so a lookup keyed on
 *    the node's own alias (`process_chunk`) missed it entirely — the node that
 *    actually ran 5 times rendered with no status and no duration, while every
 *    ordinary sibling showed both.
 * 2. The per-chunk fan-out was recorded in full (one `map.chunk.started` and
 *    one `map.chunk.completed` per iteration, plus `chunkCount` on the prepare
 *    step) and displayed NOWHERE. `deriveMapProgressAt` existed and was tested,
 *    but no component ever called it.
 *
 * This module is the missing translation layer: it maps the compiled step names
 * back to the authored node, and rolls the recorded evidence up into one
 * summary per map node.
 */

import type { TimelineEntry } from '@/features/pipelines/types';
import type { PlaybackEvent } from '@/features/pipelines/api/playback';
import { eventTimeMs } from './playbackClockModel';

/** The compiled phases of one authored map node. */
export type MapPhase = 'prepare' | 'map' | 'chunk' | 'finalize';

const PHASE_SUFFIX: Record<string, MapPhase> = {
  __map: 'map',
  __chunk: 'chunk',
  __finalize: 'finalize',
};

/**
 * Split a recorded step name into the authored alias and its map phase.
 *
 * Returns `phase: 'prepare'` for a bare alias — a non-map step is
 * indistinguishable from a map node's prepare step by name alone, so callers
 * must confirm against the graph rather than trusting this to classify.
 */
export function parseMapStepName(stepName: string): { alias: string; phase: MapPhase } {
  for (const [suffix, phase] of Object.entries(PHASE_SUFFIX)) {
    if (stepName.endsWith(suffix)) {
      return { alias: stepName.slice(0, -suffix.length), phase };
    }
  }
  return { alias: stepName, phase: 'prepare' };
}

/** Recorded fan-out for one map node. */
export interface FanOutSummary {
  /** Authored alias of the map node. */
  alias: string;
  /** Chunks the prepare step reported producing; undefined when not recorded. */
  chunkCount?: number;
  /** Items fed in, when the run recorded it. */
  itemCount?: number;
  /** Chunk lifecycle counts from the recorded events. */
  started: number;
  completed: number;
  failed: number;
  /** Step Functions map-run identity, for cross-referencing the console. */
  mapRunId?: string;
  /** How the map ran (only `inline` today). */
  executionMode?: string;
}

/**
 * Roll the recorded evidence up into one summary per map node.
 *
 * `atMs` bounds the event scan so a scrubbing clock reports the fan-out AS OF
 * that instant — 2 of 5 chunks done at 00:03 is the truth at 00:03, and
 * reporting the final 5 of 5 there would be a lie about a run in progress.
 * Chunk counts come from the events actually seen, never from the manifest's
 * promise; `chunkCount` is reported separately as the prepare step's claim.
 */
export function fanOutSummaries(
  timeline: TimelineEntry[],
  events: PlaybackEvent[] = [],
  atMs?: number
): Map<string, FanOutSummary> {
  const summaries = new Map<string, FanOutSummary>();
  const ensure = (alias: string): FanOutSummary => {
    let s = summaries.get(alias);
    if (!s) {
      s = { alias, started: 0, completed: 0, failed: 0 };
      summaries.set(alias, s);
    }
    return s;
  };

  // A map node is identified by having a compiled phase step — the suffixes are
  // emitted by the compiler and cannot be produced by an authored alias.
  for (const step of timeline) {
    const name = step.stepName;
    if (!name) continue;
    const { alias, phase } = parseMapStepName(name);
    if (phase === 'prepare') continue;
    ensure(alias);
  }

  // Fill counts/identity from the prepare step of each known map node.
  for (const step of timeline) {
    const name = step.stepName;
    if (!name) continue;
    const summary = summaries.get(name);
    if (!summary) continue; // not a map node's prepare step
    if (step.chunkCount !== undefined && step.chunkCount !== null) {
      summary.chunkCount = step.chunkCount;
    }
    if (step.itemCount !== undefined && step.itemCount !== null) {
      summary.itemCount = step.itemCount;
    }
    if (step.mapRunId) summary.mapRunId = step.mapRunId;
  }

  for (const event of events) {
    if (atMs !== undefined && eventTimeMs(event) > atMs) break;
    const type = String(event.eventType ?? '');
    if (!type.startsWith('map.chunk.')) continue;
    const stepName = event.stepName;
    if (!stepName) continue;
    // Chunk events are emitted by the Map state (`<alias>__map`), so the alias
    // has to be recovered from the compiled name.
    const { alias } = parseMapStepName(stepName);
    const summary = summaries.get(alias);
    if (!summary) continue;
    if (type === 'map.chunk.started') summary.started += 1;
    else if (type === 'map.chunk.completed') summary.completed += 1;
    else if (type === 'map.chunk.failed') summary.failed += 1;
    if (event.mapExecutionMode) summary.executionMode = String(event.mapExecutionMode);
    if (event.mapRunId && !summary.mapRunId) summary.mapRunId = String(event.mapRunId);
  }

  return summaries;
}

/**
 * The chunk total worth showing: the prepare step's count when recorded, else
 * the highest lifecycle count observed. Never invents a total from nothing.
 */
export function fanOutTotal(summary: FanOutSummary): number | undefined {
  if (summary.chunkCount !== undefined) return summary.chunkCount;
  const observed = Math.max(summary.started, summary.completed + summary.failed);
  return observed > 0 ? observed : undefined;
}

/**
 * Chunks finished (succeeded or failed) — what "3 of 5" counts.
 */
export function fanOutFinished(summary: FanOutSummary): number {
  return summary.completed + summary.failed;
}

/** Minimal translator shape, so this module stays free of the i18n runtime. */
type Translate = (key: string, vars?: Record<string, unknown>) => string;

export interface FanOutLabelOptions {
  /**
   * Whether the per-chunk event stream is loaded for this view.
   *
   * This is the difference between two readings that look identical from the
   * counts alone. Scrubbing at 00:00 with the stream loaded, zero finished is
   * EVIDENCE — "0 / 5 chunks" is the truth at that instant. Outside Playback the
   * stream is never fetched, so the same zero means "unknown", and reporting
   * "0 / 5 chunks" on a run that completed would be a claim from missing data.
   */
  hasEventStream?: boolean;
}

/**
 * Short chip label for a map node's fan-out.
 *
 * Reports "5 chunks" once every chunk has finished (or when there is no event
 * stream to be progressive about) and "2 / 5 chunks" while some are outstanding,
 * so a mid-scrub reading is never mistaken for the final tally. Returns `''`
 * when the run recorded no chunk evidence at all — an absent count must render
 * nothing rather than a confident "0 chunks".
 */
export function fanOutChipLabel(
  summary: FanOutSummary,
  t: Translate,
  options: FanOutLabelOptions = {}
): string {
  const total = fanOutTotal(summary);
  if (total === undefined) return '';
  const finished = fanOutFinished(summary);
  const label =
    !options.hasEventStream || finished >= total
      ? t('CANVAS.MAP.CHUNKS', { count: total })
      : t('CANVAS.MAP.CHUNKS_PROGRESS', { done: finished, total });
  return summary.failed > 0
    ? `${label} · ${t('CANVAS.MAP.CHUNKS_FAILED', { failed: summary.failed })}`
    : label;
}

/** Long-form title explaining why one canvas node carries a chunk count. */
export function fanOutChipTitle(
  summary: FanOutSummary,
  t: Translate,
  options: FanOutLabelOptions = {}
): string {
  const total = fanOutTotal(summary);
  if (total === undefined) return '';
  // Without the event stream there is no per-chunk progress to describe, only
  // the shape of the fan-out.
  if (!options.hasEventStream) {
    return t('CANVAS.MAP.FAN_OUT_HINT_TOTAL', { total });
  }
  return t('CANVAS.MAP.FAN_OUT_HINT', {
    done: fanOutFinished(summary),
    total,
    failed: summary.failed,
  });
}
