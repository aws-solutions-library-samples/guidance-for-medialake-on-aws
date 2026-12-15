import { describe, expect, it } from 'vitest';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import {
    PROVISIONING_WAIT_MAX_MS,
    provisioningBackoffSeconds,
    provisioningWaitSeconds,
} from '../../workers/async-job-worker/provisioning-wait.js';

const NOW = Date.parse('2026-12-11T06:00:00Z');
const err = (status: string, retryable = true) =>
    new ModelUnavailableError('x', { blockingStatus: status }, { retryable });
const queued = (agoMs: number) => new Date(NOW - agoMs).toISOString();

describe('provisioningBackoffSeconds', () => {
    it('doubles from 15 s to a 5 minute ceiling', () => {
        expect([0, 1, 2, 3, 4, 5, 9].map(provisioningBackoffSeconds)).toEqual([
            15, 30, 60, 120, 240, 300, 300,
        ]);
    });
});

describe('provisioningWaitSeconds', () => {
    it.each(['provisioning', 'queued', 'waiting_for_artifacts', 'updating'])('waits for %s', (s) => {
        expect(provisioningWaitSeconds(err(s), { queuedAt: queued(1000), pollAttempts: 0 }, NOW)).toBe(15);
    });

    it.each(['failed', 'removed', 'waiting_for_capacity', 'not_installed'])('does not wait for %s', (s) => {
        expect(provisioningWaitSeconds(err(s), { queuedAt: queued(1000) }, NOW)).toBeNull();
    });

    it('does not wait for a non-retryable error or another error type', () => {
        expect(provisioningWaitSeconds(err('provisioning', false), { queuedAt: queued(1) }, NOW)).toBeNull();
        expect(provisioningWaitSeconds(new Error('boom'), { queuedAt: queued(1) }, NOW)).toBeNull();
    });

    it('stops at the bound and without a submission time', () => {
        expect(
            provisioningWaitSeconds(err('provisioning'), { queuedAt: queued(PROVISIONING_WAIT_MAX_MS) }, NOW),
        ).toBeNull();
        expect(provisioningWaitSeconds(err('provisioning'), {}, NOW)).toBeNull();
    });
});
