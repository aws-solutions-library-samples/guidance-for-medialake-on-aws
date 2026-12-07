/**
 * playbackCoverageModel — Unit Tests (render states).
 */

import { describe, it, expect } from 'vitest';
import {
  COVERAGE_RECONCILE_WINDOW_MS,
  coverageRenderState,
  isRunTerminal,
} from '../playbackCoverageModel';

describe('coverageRenderState', () => {
  it('renders a verified complete verdict as complete', () => {
    expect(coverageRenderState({ coverage: 'complete' }, true)).toBe('complete');
    // A "complete" verdict is the reconciler's word even mid-run (live-tail).
    expect(coverageRenderState({ coverage: 'complete' }, false)).toBe('complete');
  });

  it('renders a partial verdict as partial regardless of phase', () => {
    expect(coverageRenderState({ coverage: 'partial' }, true)).toBe('partial');
    expect(coverageRenderState({ coverage: 'partial' }, false)).toBe('partial');
  });

  describe('the repair-sweep window', () => {
    const ENDED = '2026-08-10T12:00:00Z';
    const endedMs = Date.parse(ENDED);

    it('reports a just-finished partial run as verifying, not as a defect', () => {
      // The fast path verifies on the terminal event; late-arriving ownership is
      // filled by the scheduled sweep, so a run that ended seconds ago reads
      // partial for a few minutes. Calling that "Partial recording" reports a
      // defect the user cannot act on.
      expect(
        coverageRenderState({ coverage: 'partial' }, true, {
          endedAt: ENDED,
          now: endedMs + 30_000,
        })
      ).toBe('verifying');
    });

    it('lets the partial verdict stand once the sweep has had its chance', () => {
      expect(
        coverageRenderState({ coverage: 'partial' }, true, {
          endedAt: ENDED,
          now: endedMs + COVERAGE_RECONCILE_WINDOW_MS + 1,
        })
      ).toBe('partial');
    });

    it('treats the window boundary as expired', () => {
      expect(
        coverageRenderState({ coverage: 'partial' }, true, {
          endedAt: ENDED,
          now: endedMs + COVERAGE_RECONCILE_WINDOW_MS,
        })
      ).toBe('partial');
    });

    it('never softens a COMPLETE or absent verdict', () => {
      const opts = { endedAt: ENDED, now: endedMs + 1_000 };
      expect(coverageRenderState({ coverage: 'complete' }, true, opts)).toBe('complete');
      expect(coverageRenderState(undefined, true, opts)).toBe('unverified');
    });

    it('ignores an unusable or absent end time', () => {
      expect(coverageRenderState({ coverage: 'partial' }, true, { endedAt: null })).toBe('partial');
      expect(coverageRenderState({ coverage: 'partial' }, true, { endedAt: 'not-a-date' })).toBe(
        'partial'
      );
    });

    it('tolerates clock skew (a future end time is "just ended")', () => {
      expect(
        coverageRenderState({ coverage: 'partial' }, true, {
          endedAt: ENDED,
          now: endedMs - 5_000,
        })
      ).toBe('verifying');
    });
  });

  it('absent verdict on an active run is pending — a normal state', () => {
    expect(coverageRenderState(undefined, false)).toBe('pending');
    expect(coverageRenderState(null, false)).toBe('pending');
    expect(coverageRenderState({}, false)).toBe('pending');
  });

  it('absent verdict on a TERMINAL run is unverified, never complete', () => {
    // These are two different truths that must not collapse.
    expect(coverageRenderState(undefined, true)).toBe('unverified');
    expect(coverageRenderState({}, true)).toBe('unverified');
  });

  it('an unknown verdict value degrades by phase, not by guessing', () => {
    expect(coverageRenderState({ coverage: 'garbled' }, true)).toBe('unverified');
    expect(coverageRenderState({ coverage: 'garbled' }, false)).toBe('pending');
  });
});

describe('isRunTerminal', () => {
  it('prefers the projection statusCategory when present', () => {
    expect(isRunTerminal({ statusCategory: 'terminal_success', status: 'running' })).toBe(true);
    expect(isRunTerminal({ statusCategory: 'terminal_failure' })).toBe(true);
    expect(isRunTerminal({ statusCategory: 'terminal_neutral' })).toBe(true);
    expect(isRunTerminal({ statusCategory: 'active', status: 'succeeded' })).toBe(false);
    expect(isRunTerminal({ statusCategory: 'queued' })).toBe(false);
  });

  it('falls back to the status enum for payloads without a category', () => {
    for (const status of ['succeeded', 'failed', 'timed_out', 'aborted', 'cached']) {
      expect(isRunTerminal({ status })).toBe(true);
    }
    expect(isRunTerminal({ status: 'running' })).toBe(false);
    expect(isRunTerminal({ status: 'queued' })).toBe(false);
    expect(isRunTerminal({})).toBe(false);
  });
});
