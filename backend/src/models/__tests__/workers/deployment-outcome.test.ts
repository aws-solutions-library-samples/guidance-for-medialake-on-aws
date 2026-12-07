import { describe, expect, it, vi } from 'vitest';
import { recordDeploymentOutcome } from '../../workers/async-job-worker/deployment-outcome.js';
import type { JobRouting } from '../../domain/job-routing.js';

const routing = (over: Partial<JobRouting> = {}): JobRouting => ({
    deploymentId: 'dep-1',
    locationId: 'loc-a',
    driverId: 'sagemaker-async',
    driverVersion: '1.0.0',
    routingDecisionId: 'rd-1',
    installationId: 'iid-1',
    attempt: 0,
    acceptance: 'accepted',
    decidedAt: '2026-11-17T00:00:00Z',
    ...over,
});

describe('recordDeploymentOutcome', () => {
    it('counts an accepted job against its Deployment', async () => {
        const emit = vi.fn();
        await recordDeploymentOutcome('t', 'j', 'failed', { readRouting: async () => routing(), emit });
        expect(emit).toHaveBeenCalledWith('dep-1', 'loc-a', 'failed');
    });

    it.each([
        ['an unrouted job', null],
        ['a not-accepted submit', routing({ acceptance: 'not_accepted' })],
        ['a pending pin', routing({ acceptance: 'pending' })],
    ])('records nothing for %s', async (_name, r) => {
        const emit = vi.fn();
        await recordDeploymentOutcome('t', 'j', 'succeeded', { readRouting: async () => r, emit });
        expect(emit).not.toHaveBeenCalled();
    });

    it('never fails the job when the read fails', async () => {
        const emit = vi.fn();
        await expect(
            recordDeploymentOutcome('t', 'j', 'failed', {
                readRouting: async () => {
                    throw new Error('ddb down');
                },
                emit,
            }),
        ).resolves.toBeUndefined();
        expect(emit).not.toHaveBeenCalled();
    });
});
