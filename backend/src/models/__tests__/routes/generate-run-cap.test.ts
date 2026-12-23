/**
 * POST /generate/audio and /generate/video hand the signed caller to `enqueueJob`
 * and render the per-run cap refusals with their own codes.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const enqueueJob = vi.hoisted(() => vi.fn());

vi.mock('../../application/enqueue-job.js', () => ({ enqueueJob }));
vi.mock('../../infra/invocation-repository.js', () => ({ getJob: vi.fn() }));

const { generateAudio } = await import('../../api/routes/generate-audio.js');
const { generateVideo } = await import('../../api/routes/generate-video.js');
const { RunGenerationLimitError, RunIdRequiredError } = await import(
    '../../application/run-generation-cap.js'
);
const { TenantSettingsUnavailableError } = await import('../../infra/tenants-client.js');
const { renderError } = await import('../../api/http/render-error.js');

const MODEL = { providerId: 'fal', providerModelId: 'fal-ai/some-model' };

const ROUTES = [
    { name: 'audio', handler: generateAudio, input: { prompt: 'a bell' } },
    { name: 'video', handler: generateVideo, input: { prompt: 'a lighthouse' } },
] as const;

const pipelineCtx = {
    tenantId: 't-1',
    userId: '',
    correlationId: 'c-1',
    permissions: [],
    rawClaims: {
        principalType: 'service',
        principalId: 'pipeline-node',
        callerPipelineId: 'p-1',
        tenantId: 't-1',
    },
} as never;

const personCtx = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
    permissions: [],
    rawClaims: { principalType: 'user', principalId: 'u-1', tenantId: 't-1' },
} as never;

/** What the router answers for a handler that threw. */
async function routed(promise: Promise<{ statusCode: number; body: string }>) {
    try {
        return await promise;
    } catch (error) {
        return renderError(error, { method: 'POST', path: '/models/generate' });
    }
}

function call(handler: (typeof ROUTES)[number]['handler'], input: unknown, ctx: never) {
    return handler(
        {
            body: JSON.stringify({
                model: MODEL,
                input,
                callerContext: { pipelineId: 'p-1', executionId: 'exec-1' },
            }),
            headers: { 'X-Source-Service': 'pipeline-node', 'Idempotency-Key': 'k-1' },
        } as never,
        ctx,
        {},
    ) as Promise<{ statusCode: number; body: string }>;
}

beforeEach(() => {
    enqueueJob.mockReset();
    enqueueJob.mockResolvedValue({
        jobId: 'job-1',
        status: 'queued',
        statusUrl: '/models/jobs/job-1',
        estimatedCompletionSeconds: 45,
    });
});

describe.each(ROUTES)('POST /generate/$name run cap', ({ handler, input }) => {
    it('passes the signed principal and the run id to enqueueJob', async () => {
        const response = await call(handler, input, pipelineCtx);
        expect(response.statusCode).toBe(202);
        expect(enqueueJob).toHaveBeenCalledWith(
            expect.objectContaining({
                principal: { type: 'service', id: 'pipeline-node', pipelineId: 'p-1' },
                sourceService: 'pipeline-node',
                callerContext: { pipelineId: 'p-1', executionId: 'exec-1' },
                idempotencyKey: 'k-1',
            }),
        );
    });

    it("passes a person's principal as a user", async () => {
        await call(handler, input, personCtx);
        expect(enqueueJob.mock.calls[0]![0].principal).toEqual({ type: 'user', id: 'u-1' });
    });

    it('renders the cap as 429 RUN_GENERATION_LIMIT with limit and used', async () => {
        enqueueJob.mockRejectedValueOnce(new RunGenerationLimitError(2, 2));
        const response = await routed(call(handler, input, pipelineCtx));
        expect(response.statusCode).toBe(429);
        const error = JSON.parse(response.body).error;
        expect(error.code).toBe('RUN_GENERATION_LIMIT');
        expect(error.details).toEqual({ limit: 2, used: 2 });
    });

    it('renders a missing run id as 400 RUN_ID_REQUIRED', async () => {
        enqueueJob.mockRejectedValueOnce(new RunIdRequiredError());
        const response = await routed(call(handler, input, pipelineCtx));
        expect(response.statusCode).toBe(400);
        expect(JSON.parse(response.body).error.code).toBe('RUN_ID_REQUIRED');
    });

    it('renders an unreadable limit as 503 TENANT_SETTINGS_UNAVAILABLE', async () => {
        enqueueJob.mockRejectedValueOnce(new TenantSettingsUnavailableError('HTTP 500'));
        const response = await routed(call(handler, input, pipelineCtx));
        expect(response.statusCode).toBe(503);
        expect(JSON.parse(response.body).error.code).toBe('TENANT_SETTINGS_UNAVAILABLE');
    });

    it('lets errors through to the router', async () => {
        enqueueJob.mockRejectedValueOnce(new Error('boom'));
        await expect(call(handler, input, pipelineCtx)).rejects.toThrow('boom');
    });
});

describe('N4: options cannot set length or count', () => {
    it('drops duration and num_* keys from audio and video options', async () => {
        const { AudioGenerateRequestSchema, VideoGenerateRequestSchema } = await import('../../api/models.js');
        const options = { duration: 600, num_videos: 9, numImages: 1, duration_seconds: 5, voice: 'x', num_steps: 3 };
        const audio = AudioGenerateRequestSchema.parse({ model: 'm', input: { prompt: 'a', options } });
        const video = VideoGenerateRequestSchema.parse({ model: 'm', input: { prompt: 'a', options } });
        expect(audio.input.options).toEqual({ numImages: 1, voice: 'x' });
        expect(video.input.options).toEqual({ numImages: 1, voice: 'x' });
    });
});
