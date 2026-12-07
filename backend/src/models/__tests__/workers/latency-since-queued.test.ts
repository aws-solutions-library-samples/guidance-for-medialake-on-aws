/**
 * Multi-pickup provider media jobs report latency from queue time, not from the
 * last pickup (the defect Pegasus fixed for video analysis).
 */
import { describe, expect, it, vi, afterEach } from 'vitest';
import { latencySinceQueued } from '../../workers/async-job-worker/processors/index.js';

afterEach(() => vi.useRealTimers());

describe('latencySinceQueued', () => {
    it('measures from queuedAt', () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2026-10-04T20:30:14Z'));
        expect(latencySinceQueued('2026-10-04T20:22:26Z', 1_200)).toBe(468_000);
    });

    it('falls back to the step measurement when queuedAt is missing, bad or in the future', () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2026-10-04T20:00:00Z'));
        expect(latencySinceQueued(null, 900)).toBe(900);
        expect(latencySinceQueued('not a date', 900)).toBe(900);
        expect(latencySinceQueued('2026-10-04T21:00:00Z', 900)).toBe(900);
        expect(latencySinceQueued(undefined)).toBe(0);
    });
});
