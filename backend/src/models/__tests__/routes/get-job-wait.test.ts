/**
 * Tests for the bounded server-side wait on GET /models/jobs/{jobId}.
 *
 * The wait exists because an LLM agent has no timer. Told to wait for a job, it
 * re-reads the endpoint as fast as the network allows: observed live, one image
 * generation produced 257 status reads in a single turn and the turn still ended
 * before the image existed, because the agent exhausted its step budget faster
 * than the model could finish. Prompt wording cannot fix that — the ability to
 * wait has to be reachable by the caller, so it lives in the route.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { RequestContext } from '@medialake/utilities';

const mockGetJob = vi.fn();

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...args: unknown[]) => mockGetJob(...args),
}));

vi.mock('../../infra/job-payload-store.js', () => ({
    presignPayload: vi.fn(async () => ({
        url: 'https://example.invalid/signed',
        expiresAt: new Date(Date.now() + 900_000).toISOString(),
        sizeBytes: 10,
    })),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { getJob: route } = await import('../../api/routes/get-job.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as RequestContext;

function job(status: string, extra: Record<string, unknown> = {}) {
    return {
        tenantId: 't-1',
        jobId: 'j-1',
        status,
        invocationType: 'image_generation',
        logicalModelId: 'm',
        provider: 'bedrock',
        providerModelId: 'amazon.nova-canvas-v1:0',
        timing: {},
        result: null,
        resultRef: null,
        mediaOutputs: null,
        cost: null,
        ...extra,
    };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const event = (query?: Record<string, string>): any => ({ queryStringParameters: query ?? null });

/** Responses are wrapped in a `data` envelope by jsonResponse. */
function body(response: { body?: string }): Record<string, unknown> {
    const parsed = JSON.parse(response.body ?? '{}');
    return (parsed.data ?? parsed) as Record<string, unknown>;
}

describe('GET /models/jobs/{jobId} bounded wait', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        mockGetJob.mockReset();
    });

    it('returns immediately with no waitSeconds, however unfinished the job', async () => {
        mockGetJob.mockResolvedValue(job('processing'));

        const response = await route(event(), ctx, { jobId: 'j-1' });

        expect(body(response).status).toBe('processing');
        // The read is not repeated: a caller that did not ask to wait is not made
        // to wait.
        expect(mockGetJob).toHaveBeenCalledTimes(1);
    });

    it('re-reads until the job finishes, then answers with the result', async () => {
        mockGetJob
            .mockResolvedValueOnce(job('processing'))
            .mockResolvedValueOnce(job('processing'))
            .mockResolvedValue(
                job('succeeded', {
                    mediaOutputs: [
                        { index: 0, s3Bucket: 'b', s3Key: 'k', sizeBytes: 10, contentType: 'image/png' },
                    ],
                }),
            );

        const pending = route(event({ waitSeconds: '25' }), ctx, { jobId: 'j-1' });
        await vi.advanceTimersByTimeAsync(5_000);
        const response = await pending;

        expect(body(response).status).toBe('succeeded');
        expect(mockGetJob.mock.calls.length).toBeGreaterThan(1);
    });

    it('does not wait on a job that is already finished', async () => {
        mockGetJob.mockResolvedValue(job('succeeded'));

        const response = await route(event({ waitSeconds: '25' }), ctx, { jobId: 'j-1' });

        expect(body(response).status).toBe('succeeded');
        expect(mockGetJob).toHaveBeenCalledTimes(1);
    });

    it('answers with the still-running status when the budget runs out', async () => {
        // Better than a timeout error: the caller asked to wait and has learned
        // the job is genuinely still going, which is what it needs to tell the user.
        mockGetJob.mockResolvedValue(job('processing'));

        const pending = route(event({ waitSeconds: '3' }), ctx, { jobId: 'j-1' });
        await vi.advanceTimersByTimeAsync(10_000);
        const response = await pending;

        expect(body(response).status).toBe('processing');
    });

    it('clamps a wait longer than API Gateway would allow rather than rejecting it', async () => {
        // 29s is the hard integration cap; a caller asking for 300 wants as long as
        // possible, and an error would only make it retry.
        mockGetJob.mockResolvedValue(job('processing'));

        const pending = route(event({ waitSeconds: '300' }), ctx, { jobId: 'j-1' });
        await vi.advanceTimersByTimeAsync(26_000);
        const response = await pending;

        expect(body(response).status).toBe('processing');
    });

    it('ignores a nonsense waitSeconds instead of failing the read', async () => {
        mockGetJob.mockResolvedValue(job('processing'));

        for (const raw of ['abc', '-5', '0']) {
            mockGetJob.mockClear();
            const response = await route(event({ waitSeconds: raw }), ctx, { jobId: 'j-1' });
            expect(body(response).status).toBe('processing');
            expect(mockGetJob).toHaveBeenCalledTimes(1);
        }
    });

    it('still 404s an unknown job', async () => {
        mockGetJob.mockResolvedValue(null);

        const response = await route(event({ waitSeconds: '25' }), ctx, { jobId: 'nope' });

        expect(response.statusCode).toBe(404);
    });
});
