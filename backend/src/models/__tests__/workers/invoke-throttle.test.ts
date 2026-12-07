/**
 * A queued invocation the provider throttles waits and tries again instead of failing.
 *
 * Found in the dev news sync: 33 programmes at once made Bedrock answer "Too many tokens",
 * the AI SDK gave up after its own three tries, and each queued job failed its pipeline.
 * Nothing ran, so the job parks (`pending`) with a growing delay, up to a bound.
 */
import { APICallError, RetryError } from 'ai';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { processInvoke } = vi.hoisted(() => ({ processInvoke: vi.fn() }));
vi.mock('../../workers/async-job-worker/processors/invoke.js', () => ({ processInvoke }));

import {
    INVOKE_THROTTLE_MAX_PARKS,
    PROCESSORS,
    throttleDelaySeconds,
} from '../../workers/async-job-worker/processors/index.js';

function throttle(): RetryError {
    const last = new APICallError({
        message: 'Too many tokens, please wait before trying again.',
        url: 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse',
        requestBodyValues: {},
        statusCode: 429,
    });
    return new RetryError({
        message: 'Failed after 3 attempts.',
        reason: 'maxRetriesExceeded',
        errors: [last, last, last],
    });
}

const payload = { jobId: 'job-1', invocationType: 'chat' } as never;
function ctx(pollAttempts: number) {
    return { remainingMs: 60_000, providerInvocations: [], pollAttempts, queuedAt: null } as never;
}

describe('a throttled queued invocation', () => {
    beforeEach(() => {
        processInvoke.mockReset();
    });

    it('parks with a delay instead of failing', async () => {
        processInvoke.mockImplementation(async () => {
            throw throttle();
        });
        const result = await PROCESSORS.chat!.run(payload, ctx(0));
        expect(result.outcome).toBe('pending');
        if (result.outcome === 'pending') {
            expect(result.requeueDelaySeconds).toBeGreaterThanOrEqual(10);
            expect(result.providerInvocations).toEqual([]);
        }
    });

    it('fails once the parks are used up', async () => {
        processInvoke.mockImplementation(async () => {
            throw throttle();
        });
        await expect(PROCESSORS.chat!.run(payload, ctx(INVOKE_THROTTLE_MAX_PARKS))).rejects.toThrow(
            /Failed after 3 attempts/,
        );
    });

    it('still fails a refusal at once', async () => {
        processInvoke.mockImplementation(async () => {
            throw new APICallError({ message: 'bad', url: 'u', requestBodyValues: {}, statusCode: 400 });
        });
        await expect(PROCESSORS.chat!.run(payload, ctx(0))).rejects.toThrow('bad');
    });

    it('waits longer each time, capped, and honours Retry-After', () => {
        const delays = [0, 1, 2, 3, 6].map((a) => throttleDelaySeconds(a));
        expect(delays[0]).toBeGreaterThanOrEqual(10);
        expect(delays[0]).toBeLessThanOrEqual(20);
        expect(delays[4]).toBeLessThanOrEqual(300);
        expect(throttleDelaySeconds(0, 120)).toBe(120);
    });
});
