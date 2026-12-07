/**
 * Tests for the inline wait on POST /models/generate/image.
 *
 * Generation stays asynchronous; this only lets a caller spend its own request
 * time waiting for the result. It exists because a caller that cannot sleep — an
 * LLM agent — otherwise has to submit and then collect, and collecting is a
 * second call it has no way to delay. Live, that cost the agent the whole turn:
 * it read the job 257 times and still finished before the image existed.
 *
 * It also routes around a live defect: the agent gateway can dispatch
 * generate_image but fails every get_model_job call, so an inline result is
 * currently the ONLY way an agent can obtain a generated image.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { RequestContext } from '../../api/router.js';

const mockEnqueueJob = vi.fn();
const mockGetJob = vi.fn();

vi.mock('../../application/enqueue-job.js', () => ({
    enqueueJob: (...args: unknown[]) => mockEnqueueJob(...args),
}));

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

const { generateImage } = await import('../../api/routes/generate-image.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as RequestContext;

function request(extra: Record<string, unknown> = {}) {
    return {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        body: JSON.stringify({
            model: { providerId: 'bedrock', providerModelId: 'amazon.nova-canvas-v1:0' },
            input: { prompt: 'a red apple on a white background' },
            ...extra,
        }),
        headers: {},
        queryStringParameters: null,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
    } as any;
}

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

const succeededWithImage = job('succeeded', {
    mediaOutputs: [
        {
            index: 0,
            s3Bucket: 'out',
            s3Key: 'tenants/t-1/sessions/s-1/turns/u-1/media/image-0.png',
            contentType: 'image/png',
            sizeBytes: 1510360,
        },
    ],
});

function body(response: { body?: string }): Record<string, unknown> {
    const parsed = JSON.parse(response.body ?? '{}');
    return (parsed.data ?? parsed) as Record<string, unknown>;
}

describe('POST /models/generate/image inline wait', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        mockEnqueueJob.mockReset();
        mockGetJob.mockReset();
        mockEnqueueJob.mockResolvedValue({
            jobId: 'j-1',
            status: 'queued',
            statusUrl: '/v1/models/jobs/j-1',
            estimatedCompletionSeconds: 30,
        });
    });

    it('answers 202 with a job id when no wait was requested', async () => {
        const response = await generateImage(request(), ctx, {});

        expect(response.statusCode).toBe(202);
        expect(body(response).jobId).toBe('j-1');
        // Not read back at all: a caller that did not ask to wait is not made to.
        expect(mockGetJob).not.toHaveBeenCalled();
    });

    it('returns the finished image inline when asked to wait', async () => {
        mockGetJob
            .mockResolvedValueOnce(job('processing'))
            .mockResolvedValue(succeededWithImage);

        const pending = generateImage(request({ waitSeconds: 25 }), ctx, {});
        await vi.advanceTimersByTimeAsync(5_000);
        const response = await pending;

        expect(response.statusCode).toBe(200);
        const payload = body(response);
        expect(payload.status).toBe('succeeded');
        // The whole point: the image is reachable from this one response.
        const outputs = payload.mediaOutputs as Record<string, unknown>[];
        expect(outputs[0].url).toBe('https://example.invalid/signed');
    });

    it('still returns 202 when the model outruns the wait', async () => {
        // A slow model must leave the caller a job id to collect later rather than
        // an error: the work is running and has been paid for.
        mockGetJob.mockResolvedValue(job('processing'));

        const pending = generateImage(request({ waitSeconds: 3 }), ctx, {});
        await vi.advanceTimersByTimeAsync(10_000);
        const response = await pending;

        expect(response.statusCode).toBe(202);
        expect(body(response).jobId).toBe('j-1');
    });

    it('returns a failed job inline rather than pretending it is still running', async () => {
        mockGetJob.mockResolvedValue(job('failed', { result: { error: { code: 'BOOM' } } }));

        const response = await generateImage(request({ waitSeconds: 25 }), ctx, {});

        expect(response.statusCode).toBe(200);
        expect(body(response).status).toBe('failed');
    });

    it('rejects a wait longer than the request can survive', async () => {
        // Bounded by the schema rather than clamped here, because a body field is
        // validated up front and a caller sending 300 has misread the contract.
        const response = await generateImage(request({ waitSeconds: 300 }), ctx, {});

        expect(response.statusCode).toBe(422);
    });

    it('does not leak waitSeconds into the worker payload', async () => {
        mockGetJob.mockResolvedValue(succeededWithImage);

        await generateImage(request({ waitSeconds: 25 }), ctx, {});

        const payload = mockEnqueueJob.mock.calls[0][0].requestPayload;
        expect(payload).not.toHaveProperty('waitSeconds');
        expect(payload.prompt).toBe('a red apple on a white background');
    });
});
