/**
 * fanOutModel — Unit Tests.
 *
 * The shapes here are copied from a REAL recorded run
 * (`manual-6f2fb399…`, pipeline `Playback-Map-Test`): a map node aliased
 * `fan_out` compiles to `fan_out` / `fan_out__map` / `fan_out__chunk` /
 * `fan_out__finalize`, the prepare step carries `chunkCount: 5`, and the Map
 * state emits one `map.chunk.started` + one `map.chunk.completed` per iteration.
 */

import { describe, expect, it } from 'vitest';
import {
  parseMapStepName,
  fanOutSummaries,
  fanOutTotal,
  fanOutFinished,
  fanOutChipLabel,
  fanOutChipTitle,
} from '../utils/fanOutModel';
import type { TimelineEntry } from '@/features/pipelines/types';
import type { PlaybackEvent } from '@/features/pipelines/api/playback';

const T0 = Date.parse('2026-08-11T00:28:27.860Z');

const step = (stepName: string, extra: Partial<TimelineEntry> = {}): TimelineEntry =>
  ({ stepName, status: 'succeeded', ...extra }) as TimelineEntry;

const chunkEvent = (
  type: 'started' | 'completed' | 'failed',
  index: number,
  offsetMs: number,
  stepName = 'fan_out__map'
): PlaybackEvent =>
  ({
    eventType: `map.chunk.${type}`,
    stepName,
    mapIterationIndex: index,
    mapExecutionMode: 'inline',
    '@timestamp': new Date(T0 + offsetMs).toISOString(),
  }) as unknown as PlaybackEvent;

/** The real run's timeline, trimmed to the fields this model reads. */
const TIMELINE: TimelineEntry[] = [
  step('generate_items'),
  step('fan_out', { chunkCount: 5, mapRunId: 'mr-1' }),
  step('fan_out__map'),
  step('fan_out__chunk', { nodeInstanceId: 'n_proc1' }),
  step('fan_out__finalize'),
  step('settle'),
];

const t = (key: string, vars?: Record<string, unknown>) =>
  vars ? `${key}(${Object.entries(vars).map(([k, v]) => `${k}=${v}`)})` : key;

describe('parseMapStepName', () => {
  it('splits each compiled phase back to the authored alias', () => {
    expect(parseMapStepName('fan_out__map')).toEqual({ alias: 'fan_out', phase: 'map' });
    expect(parseMapStepName('fan_out__chunk')).toEqual({ alias: 'fan_out', phase: 'chunk' });
    expect(parseMapStepName('fan_out__finalize')).toEqual({ alias: 'fan_out', phase: 'finalize' });
  });

  it('treats a bare step name as the prepare phase', () => {
    expect(parseMapStepName('settle')).toEqual({ alias: 'settle', phase: 'prepare' });
  });
});

describe('fanOutSummaries', () => {
  it('finds map nodes by their compiled phase steps, not by node type', () => {
    const summaries = fanOutSummaries(TIMELINE);
    expect([...summaries.keys()]).toEqual(['fan_out']);
  });

  it('reads the chunk total and map-run identity off the prepare step', () => {
    const summary = fanOutSummaries(TIMELINE).get('fan_out')!;
    expect(summary.chunkCount).toBe(5);
    expect(summary.mapRunId).toBe('mr-1');
  });

  it('counts chunk lifecycle events, recovering the alias from the Map state name', () => {
    const events = [
      ...[0, 1, 2, 3, 4].map((i) => chunkEvent('started', i, i * 10)),
      ...[0, 1, 2, 3, 4].map((i) => chunkEvent('completed', i, 100 + i * 10)),
    ];
    const summary = fanOutSummaries(TIMELINE, events).get('fan_out')!;
    expect(summary.started).toBe(5);
    expect(summary.completed).toBe(5);
    expect(summary.failed).toBe(0);
    expect(summary.executionMode).toBe('inline');
  });

  it('reports the fan-out AS OF the clock instant, not the final tally', () => {
    const events = [
      chunkEvent('started', 0, 0),
      chunkEvent('started', 1, 10),
      chunkEvent('completed', 0, 50),
      chunkEvent('completed', 1, 5000),
    ];
    const mid = fanOutSummaries(TIMELINE, events, T0 + 100).get('fan_out')!;
    expect(fanOutFinished(mid)).toBe(1);
    expect(fanOutTotal(mid)).toBe(5);

    const end = fanOutSummaries(TIMELINE, events, T0 + 10_000).get('fan_out')!;
    expect(fanOutFinished(end)).toBe(2);
  });

  it('ignores chunk events for a step that is not a known map node', () => {
    const summaries = fanOutSummaries(TIMELINE, [chunkEvent('started', 0, 0, 'other__map')]);
    expect(summaries.get('fan_out')!.started).toBe(0);
    expect(summaries.has('other')).toBe(false);
  });

  it('falls back to observed counts when the prepare step recorded no total', () => {
    const timeline = [step('fan_out'), step('fan_out__map'), step('fan_out__chunk')];
    const events = [chunkEvent('started', 0, 0), chunkEvent('started', 1, 5)];
    expect(fanOutTotal(fanOutSummaries(timeline, events).get('fan_out')!)).toBe(2);
  });

  it('counts a failed chunk as finished', () => {
    const events = [chunkEvent('completed', 0, 0), chunkEvent('failed', 1, 5)];
    const summary = fanOutSummaries(TIMELINE, events).get('fan_out')!;
    expect(summary.failed).toBe(1);
    expect(fanOutFinished(summary)).toBe(2);
  });
});

describe('fanOutChipLabel', () => {
  const summary = (over: Record<string, number>) => ({
    alias: 'fan_out',
    started: 0,
    completed: 0,
    failed: 0,
    ...over,
  });
  const withStream = { hasEventStream: true };

  it('reports a plain total once every chunk has finished', () => {
    expect(fanOutChipLabel(summary({ chunkCount: 5, completed: 5 }), t, withStream)).toBe(
      'CANVAS.MAP.CHUNKS(count=5)'
    );
  });

  /**
   * The per-chunk event stream is fetched only in Playback mode, so a plain
   * Replay view has a chunk total and no stream. Reporting "0 / 5 chunks" there
   * claims nothing finished on a run that completed — a statement made from
   * missing data. Regression: shipped exactly that.
   */
  it('reports the plain total when no event stream is loaded', () => {
    expect(fanOutChipLabel(summary({ chunkCount: 5 }), t)).toBe('CANVAS.MAP.CHUNKS(count=5)');
    expect(fanOutChipTitle(summary({ chunkCount: 5 }), t)).toBe(
      'CANVAS.MAP.FAN_OUT_HINT_TOTAL(total=5)'
    );
  });

  /**
   * The mirror case: WITH the stream loaded, zero finished at this instant is
   * evidence, so the start of a scrub must read "0 / 5" rather than claiming
   * the final tally.
   */
  it('reports zero progress at the start of a scrub, where zero is evidence', () => {
    expect(fanOutChipLabel(summary({ chunkCount: 5 }), t, withStream)).toBe(
      'CANVAS.MAP.CHUNKS_PROGRESS(done=0,total=5)'
    );
  });

  it('reports progress while chunks are outstanding, so mid-scrub is not mistaken for final', () => {
    expect(fanOutChipLabel(summary({ chunkCount: 5, completed: 2 }), t, withStream)).toBe(
      'CANVAS.MAP.CHUNKS_PROGRESS(done=2,total=5)'
    );
  });

  it('appends the failure count rather than hiding it behind a total', () => {
    expect(
      fanOutChipLabel(summary({ chunkCount: 5, completed: 4, failed: 1 }), t, withStream)
    ).toBe('CANVAS.MAP.CHUNKS(count=5) · CANVAS.MAP.CHUNKS_FAILED(failed=1)');
  });

  it('renders nothing when the run recorded no chunk evidence at all', () => {
    expect(fanOutChipLabel(summary({}), t, withStream)).toBe('');
    expect(fanOutChipTitle(summary({}), t, withStream)).toBe('');
  });
});
