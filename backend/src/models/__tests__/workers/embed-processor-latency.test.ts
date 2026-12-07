/**
 * Async embedding reports how long the job took, not zero.
 *
 * The embedding processor returned no `latencyMs`, so the runner's `?? 0` wrote a
 * zero onto the invocation ledger row and the ModelInvoked event for every async
 * embed, including video embeds that span many pickups. It is measured from the
 * job's queue time, with this pickup's own duration as the fallback.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const processEmbedding = vi.hoisted(() => vi.fn());
const priceJob = vi.hoisted(() => vi.fn());

vi.mock('../../workers/async-job-worker/embed-processor.js', () => ({ processEmbedding }));
vi.mock('../../workers/async-job-worker/price-job.js', () => ({ priceJob }));

const { PROCESSORS } = await import('../../workers/async-job-worker/processors/index.js');

const payload = {
    jobId: 'job-1',
    tenantId: 't-1',
    provider: 'bedrock',
    providerModelId: 'twelvelabs.marengo-embed-2-7-v1:0',
    invocationType: 'embedding',
    requestPayload: {},
} as unknown as HydratedJobPayload;

function ctx(queuedAt: string | null) {
    return { remainingMs: 60_000, providerInvocations: [], pollAttempts: 3, queuedAt };
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-11-04T18:10:00Z'));
    priceJob.mockResolvedValue({ totalCost: 0.02, currency: 'USD' });
    processEmbedding.mockResolvedValue({
        outcome: 'completed',
        result: { embeddings: [] },
        providerInvocations: [],
        usage: { videoSeconds: 60 },
        expected: ['videoSeconds'],
        incomplete: [],
    });
});

afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
});

describe('embedding processor latency', () => {
    it('measures a completed embed from when the job was queued', async () => {
        const result = await PROCESSORS.embedding!.run(payload, ctx('2026-11-04T18:02:00Z'));

        expect(result.outcome).toBe('done');
        expect(result.outcome === 'done' && result.latencyMs).toBe(8 * 60_000);
    });

    it("falls back to the pickup's own duration when the queue time is missing", async () => {
        processEmbedding.mockImplementation(async () => {
            vi.advanceTimersByTime(1_500);
            return {
                outcome: 'completed',
                result: {},
                providerInvocations: [],
                usage: {},
                expected: [],
                incomplete: [],
            };
        });

        const result = await PROCESSORS.embedding!.run(payload, ctx(null));

        expect(result.outcome === 'done' && result.latencyMs).toBe(1_500);
    });
});
