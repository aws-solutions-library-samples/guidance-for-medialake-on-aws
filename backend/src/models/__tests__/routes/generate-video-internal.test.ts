/**
 * POST /generate/video for a self-hosted (`internal`) model: the route queues a
 * `video_generation` job whose payload is exactly the request's `input`, which the runtime
 * video path (`runtime-video.ts`) reads and validates at execution.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const enqueueJob = vi.hoisted(() => vi.fn());

vi.mock('../../application/enqueue-job.js', () => ({ enqueueJob }));
vi.mock('../../infra/invocation-repository.js', () => ({ getJob: vi.fn() }));

const { generateVideo } = await import('../../api/routes/generate-video.js');

const MODEL = {
    providerId: 'internal',
    providerModelId: 'huggingface/Wan-AI/Wan2.2-TI2V-5B-Diffusers#default',
};

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as never;

function call(body: unknown) {
    return generateVideo({ body: JSON.stringify(body), headers: {} } as never, ctx, {});
}

beforeEach(() => {
    enqueueJob.mockReset();
    enqueueJob.mockResolvedValue({
        jobId: 'job-1',
        status: 'queued',
        statusUrl: '/models/jobs/job-1',
        estimatedCompletionSeconds: 120,
    });
});

describe('POST /generate/video for an internal model', () => {
    it('queues a video_generation job carrying the request input', async () => {
        const input = {
            prompt: 'a lighthouse at dusk',
            durationSeconds: 5,
            options: { size: '1280x704', fps: 24, steps: 40, seed: 3 },
        };
        const response = (await call({ model: MODEL, input })) as { statusCode: number; body: string };
        expect(response.statusCode).toBe(202);
        expect(JSON.parse(response.body).data).toMatchObject({ jobId: 'job-1', status: 'queued' });
        expect(enqueueJob).toHaveBeenCalledWith(
            expect.objectContaining({
                invocationType: 'video_generation',
                model: MODEL,
                requestPayload: input,
            }),
        );
    });

    it('queues an image-to-video request with a library asset as the first frame', async () => {
        const input = { prompt: 'pan left', image: { kind: 'asset', assetId: 'a-1' } };
        await call({ model: MODEL, input });
        expect(enqueueJob.mock.calls[0]![0].requestPayload).toEqual(input);
    });

    it('refuses a body with neither prompt nor first frame before queueing', async () => {
        const response = (await call({ model: MODEL, input: { options: { fps: 24 } } })) as {
            statusCode: number;
        };
        expect(response.statusCode).toBe(422);
        expect(enqueueJob).not.toHaveBeenCalled();
    });
});
