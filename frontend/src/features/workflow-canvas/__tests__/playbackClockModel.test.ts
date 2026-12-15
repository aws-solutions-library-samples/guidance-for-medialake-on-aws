/**
 * playbackClockModel — Unit Tests (recorded-time clock).
 */

import { describe, it, expect } from 'vitest';
import {
  playbackGate,
  clockBounds,
  deriveStatusesAt,
  defaultPlaybackSpeed,
  clockLabel,
  eventTimeMs,
} from '../utils/playbackClockModel';
import type { PlaybackEvent, PlaybackStateDoc } from '@/features/pipelines/api/playback';

const T0 = Date.parse('2026-08-08T10:00:00.000+00:00');

function event(
  offsetSec: number,
  eventType: string,
  stepName?: string,
  extra: Partial<PlaybackEvent> = {}
): PlaybackEvent {
  return {
    schemaVersion: 1,
    eventId: `${eventType}-${offsetSec}`,
    eventType,
    tenantId: 't',
    executionId: 'e',
    redriveEpoch: 0,
    eventProducer: 'sfn_events_ingest',
    factOrigin: 'sfn_history',
    source: 'sfn_history',
    '@timestamp': new Date(T0 + offsetSec * 1000).toISOString().replace('Z', '+00:00'),
    timestampSource: 'sfn_history',
    ...(stepName ? { stepName } : {}),
    ...extra,
  };
}

function state(overrides: Partial<PlaybackStateDoc> = {}): PlaybackStateDoc {
  return {
    tenantId: 't',
    executionId: 'e',
    pipelineId: 'p',
    status: 'succeeded',
    statusCategory: 'terminal_success',
    isTest: false,
    definitionSource: 'published',
    rootExecutionId: 'e',
    rootResolutionStatus: 'resolved',
    projectionRevision: 1,
    calculationVersion: 1,
    projectedAt: new Date(T0).toISOString(),
    ...overrides,
  };
}

describe('playbackGate', () => {
  const gate = (
    s: PlaybackStateDoc | null,
    eventCount: number,
    extra: { eventsLoading?: boolean; eventsError?: boolean; runTerminal?: boolean } = {}
  ) => playbackGate({ state: s, eventCount, ...extra });

  it('verified complete coverage enables scrub', () => {
    expect(gate(state({ playback: { coverage: 'complete' } }), 5)).toBe('scrub');
  });

  it('a finished run plays back whatever its coverage verdict', () => {
    // Regression: a terminal run whose verdict was not `complete` sat on
    // "Live — recording catching up" forever, with nothing left to catch up.
    expect(gate(state({ playback: { coverage: 'partial' } }), 5)).toBe('scrub');
    expect(gate(state(), 5)).toBe('scrub'); // terminal, unverified
    expect(gate(state({ status: 'failed', statusCategory: 'terminal_failure' }), 5)).toBe('scrub');
  });

  it('a run still executing is live-tail, even when verified so far', () => {
    const active = { status: 'running', statusCategory: 'active' };
    expect(gate(state(active), 5)).toBe('live_tail');
    expect(gate(state({ ...active, playback: { coverage: 'complete' } }), 5)).toBe('live_tail');
    expect(gate(state(active), 0)).toBe('live_tail');
  });

  it('an events read failure plays nothing, even for a verified-complete state', () => {
    expect(gate(state({ playback: { coverage: 'complete' } }), 0, { eventsError: true })).toBe(
      'unavailable'
    );
    expect(gate(state(), 5, { eventsError: true })).toBe('unavailable');
  });

  it('decides nothing while the first events page is still loading', () => {
    expect(gate(state(), 0, { eventsLoading: true })).toBe('unavailable');
    expect(gate(state({ playback: { coverage: 'complete' } }), 0, { eventsLoading: true })).toBe(
      'unavailable'
    );
  });

  it('events-without-state follows the execution record; nothing at all is unavailable', () => {
    expect(gate(null, 3)).toBe('live_tail'); // phase unknown
    expect(gate(null, 3, { runTerminal: false })).toBe('live_tail');
    expect(gate(null, 3, { runTerminal: true })).toBe('scrub');
    expect(gate(null, 0)).toBe('unavailable');
    expect(gate(null, 0, { runTerminal: true })).toBe('unavailable');
  });

  it('a finished run with nothing recorded is not "catching up"', () => {
    // A verified-complete state still bounds the clock on its own.
    expect(gate(state({ playback: { coverage: 'complete' } }), 0)).toBe('scrub');
    expect(gate(state({ playback: { coverage: 'partial' } }), 0)).toBe('unavailable');
    expect(gate(state(), 0)).toBe('unavailable');
  });
});

describe('defaultPlaybackSpeed', () => {
  it('keeps a full play of a short run at least five wall-seconds long', () => {
    expect(defaultPlaybackSpeed(2_000)).toBe(1); // a two-second run plays in real time
    expect(defaultPlaybackSpeed(12_000)).toBe(2);
    expect(defaultPlaybackSpeed(30_000)).toBe(5);
    expect(defaultPlaybackSpeed(60_000)).toBe(10);
    expect(defaultPlaybackSpeed(10 * 60_000)).toBe(60);
  });

  it('never drops below 1× and tolerates junk', () => {
    expect(defaultPlaybackSpeed(0)).toBe(1);
    expect(defaultPlaybackSpeed(-5)).toBe(1);
    expect(defaultPlaybackSpeed(Number.NaN)).toBe(1);
  });
});

describe('deriveStatusesAt — a failure at the same instant as a completion wins', () => {
  it('reads a caught, routed Task failure as error in either server order', () => {
    const completed = event(3, 'step.completed', 'boom', { executionSequence: 6 });
    const failed = event(3, 'step.failed', 'boom', { executionSequence: 6 });
    for (const order of [
      [completed, failed],
      [failed, completed],
    ]) {
      const statuses = deriveStatusesAt([event(0, 'step.started', 'boom'), ...order], T0 + 10_000);
      expect(statuses.get('boom')).toBe('error');
    }
  });

  it('a later completion still supersedes an earlier failure (a retry that recovered)', () => {
    const statuses = deriveStatusesAt(
      [
        event(0, 'step.started', 'flaky'),
        event(2, 'step.failed', 'flaky'),
        event(5, 'step.completed', 'flaky'),
      ],
      T0 + 10_000
    );
    expect(statuses.get('flaky')).toBe('success');
  });

  it('the tie rule resets at a redrive boundary', () => {
    const statuses = deriveStatusesAt(
      [
        event(3, 'step.failed', 'boom'),
        event(8, 'execution.redrive_started'),
        event(9, 'step.started', 'boom'),
        event(9, 'step.completed', 'boom'),
      ],
      T0 + 20_000
    );
    expect(statuses.get('boom')).toBe('success');
  });
});

describe('clockBounds', () => {
  it('spans trigger acceptance through the verified-through moment', () => {
    const s = state({
      triggerRecordedAt: new Date(T0 - 2000).toISOString(),
      startTime: new Date(T0).toISOString(),
      endTime: new Date(T0 + 50_000).toISOString(),
      playback: { coverage: 'complete', verifiedThroughAt: new Date(T0 + 60_000).toISOString() },
    });
    const bounds = clockBounds(s, [event(0, 'step.started', 'a')]);
    expect(bounds).toEqual({ startMs: T0 - 2000, endMs: T0 + 60_000 });
  });

  it('falls back to recorded event extents without a state document', () => {
    const events = [event(5, 'step.started', 'a'), event(30, 'step.completed', 'a')];
    expect(clockBounds(null, events)).toEqual({ startMs: T0 + 5000, endMs: T0 + 30_000 });
  });

  it('is null when nothing is recorded', () => {
    expect(clockBounds(null, [])).toBeNull();
  });
});

describe('deriveStatusesAt', () => {
  const events = [
    event(0, 'execution.started'),
    event(1, 'step.started', 'a'),
    event(5, 'step.completed', 'a'),
    event(6, 'step.started', 'b'),
    event(9, 'step.failed', 'b'),
    event(10, 'step.skipped', 'c'),
  ];

  it('renders only what was recorded at-or-before the clock', () => {
    const at3 = deriveStatusesAt(events, T0 + 3000);
    expect(at3.get('a')).toBe('running');
    expect(at3.has('b')).toBe(false);

    const at7 = deriveStatusesAt(events, T0 + 7000);
    expect(at7.get('a')).toBe('success');
    expect(at7.get('b')).toBe('running');

    const atEnd = deriveStatusesAt(events, T0 + 60_000);
    expect(atEnd.get('b')).toBe('error');
    expect(atEnd.get('c')).toBe('skipped');
  });

  it('reads the specific ending off a step.failed event, not just the verb', () => {
    // One failure verb, three endings: the ingest writes failed / timed_out /
    // aborted all as `step.failed` and carries which one in `status`. A branch
    // that was only stopped must not play back as a second failure.
    const parallel = [
      event(1, 'step.started', 'boom'),
      event(1, 'step.started', 'sibling'),
      event(1, 'step.started', 'slow'),
      event(4, 'step.failed', 'boom', { status: 'failed' }),
      event(4, 'step.failed', 'sibling', { status: 'aborted' }),
      event(4, 'step.failed', 'slow', { status: 'timed_out' }),
    ];
    const statuses = deriveStatusesAt(parallel, T0 + 10_000);
    expect(statuses.get('boom')).toBe('error');
    expect(statuses.get('sibling')).toBe('aborted');
    expect(statuses.get('slow')).toBe('timed_out');
  });

  it('a step.failed with no status still reads as a failure', () => {
    const statuses = deriveStatusesAt([event(2, 'step.failed', 'old')], T0 + 10_000);
    expect(statuses.get('old')).toBe('error');
  });

  it('a same-instant completion does not overwrite a stopped or timed-out verdict', () => {
    for (const status of ['aborted', 'timed_out'] as const) {
      const statuses = deriveStatusesAt(
        [
          event(1, 'step.started', 's'),
          event(4, 'step.failed', 's', { status }),
          event(4, 'step.completed', 's'),
        ],
        T0 + 10_000
      );
      expect(statuses.get('s')).toBe(status);
    }
  });

  it('a redrive boundary clears prior step states — the new epoch re-executes', () => {
    const redriven = [
      event(1, 'step.started', 'a'),
      event(2, 'step.failed', 'a'),
      event(10, 'execution.redrive_started'),
      event(11, 'step.started', 'a'),
    ];
    const before = deriveStatusesAt(redriven, T0 + 5000);
    expect(before.get('a')).toBe('error');
    const after = deriveStatusesAt(redriven, T0 + 12_000);
    expect(after.get('a')).toBe('running');
    // At the boundary itself: cleared, nothing re-recorded yet. Asserted AT
    // the redrive instant, not merely after it — the clock is inclusive of
    // events at `atMs`, so the boundary is the case worth pinning.
    expect(deriveStatusesAt(redriven, T0 + 10_000).size).toBe(0);
    expect(deriveStatusesAt(redriven, T0 + 10_500).size).toBe(0);
  });

  it('step.reused renders as success (dotted provenance is edge-level)', () => {
    const reused = [event(1, 'step.reused', 'a')];
    expect(deriveStatusesAt(reused, T0 + 2000).get('a')).toBe('success');
  });
});

describe('clockLabel / eventTimeMs', () => {
  it('formats elapsed / total compactly', () => {
    const bounds = { startMs: T0, endMs: T0 + 190_000 };
    expect(clockLabel(T0 + 42_000, bounds)).toBe('00:42 / 03:10');
    expect(clockLabel(T0 + 3_700_000, { startMs: T0, endMs: T0 + 3_800_000 })).toBe(
      '1:01:40 / 1:03:20'
    );
  });

  it('parses recorded timestamps NaN-safe', () => {
    expect(eventTimeMs(event(1, 'step.started', 'a'))).toBe(T0 + 1000);
    expect(eventTimeMs({ ...event(1, 'x'), '@timestamp': 'garbled' } as PlaybackEvent)).toBe(0);
  });
});
