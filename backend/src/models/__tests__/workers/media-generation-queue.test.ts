/**
 * Media jobs through fal's queue: the first pickup submits (with a callback when one
 * can be minted) and parks; later pickups poll the SAME request; never a second submit.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const submit = vi.fn();
const poll = vi.fn();
const mint = vi.fn();
const sync = vi.fn();
const readInputImage = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: async () => ({ credentialRef: 'int-1' }),
}));
vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: async () => ({ credentials: { apiKey: 'k' } }),
}));
vi.mock('../../infra/job-payload-store.js', () => ({
    storeMediaArtifact: async () => ({ s3Uri: 's3://b/out.mp4', sizeBytes: 3 }),
}));
vi.mock('../../infra/asset-resolver.js', () => ({
    readInputImage: (...a: unknown[]) => readInputImage(...a),
    resolveAssetUrl: vi.fn(),
}));
vi.mock('../../infra/webhook-callbacks.js', () => ({
    mintJobCallback: (...a: unknown[]) => mint(...a),
}));
vi.mock('../../infra/fal-media-adapter.js', async (orig) => {
    const real = await orig<typeof import('../../infra/fal-media-adapter.js')>();
    return {
        ...real,
        submitFalMediaRequest: (...a: unknown[]) => submit(...a),
        pollFalMediaRequest: (...a: unknown[]) => poll(...a),
        generateFalMedia: (...a: unknown[]) => sync(...a),
        fetchFalArtifact: async () => ({
            bytes: new Uint8Array([1, 2, 3]),
            contentType: 'video/mp4',
        }),
    };
});

const { MediaGenerationError } = await import('../../infra/fal-media-adapter.js');
const { _setClock, _resetClock } = await import('../../workers/async-job-worker/queued-media.js');

const {
    processMediaGenerationStep,
    processVideoGeneration,
    FAL_QUEUE_ITEM_ID,
    FAL_POLL_DELAY_SECONDS,
    FAL_POLL_DELAY_WITH_CALLBACK_SECONDS,
    FAL_MAX_POLL_ATTEMPTS,
} = await import('../../workers/async-job-worker/media-generator.js');

const PAYLOAD = {
    tenantId: 't-1',
    jobId: 'job-1',
    invocationType: 'video_generation',
    logicalModelId: 'kling',
    provider: 'fal',
    providerModelId: 'fal-ai/kling-video/v2/text-to-video',
    region: 'us-east-1',
    requestPayload: { prompt: 'a fox' },
} as never;

const HANDLE = {
    requestId: 'req-1',
    statusUrl: 'https://queue.fal.run/s',
    responseUrl: 'https://queue.fal.run/r',
};
const step = (providerInvocations: unknown[] = [], pollAttempts = 0) => ({
    providerInvocations: providerInvocations as never,
    pollAttempts,
    allowQueue: true,
});

afterEach(() => _resetClock());

beforeEach(() => {
    for (const f of [submit, poll, mint, sync, readInputImage]) f.mockReset();
    // Fake clock: the inline wait's sleeps advance time instantly.
    let now = 1_000_000;
    _setClock(async (ms) => {
        now += ms;
    }, () => now);
    // The submit pickup now waits inline; by default fal is still running.
    poll.mockResolvedValue({ state: 'pending', queueStatus: 'IN_PROGRESS' });
});

describe('processMediaGenerationStep (fal queue)', () => {
    it('submits once with a callback and parks on the backstop delay', async () => {
        mint.mockResolvedValue('https://hooks.example.com/hooks/whk_a');
        submit.mockResolvedValue(HANDLE);
        const out = await processMediaGenerationStep(PAYLOAD, 'video', step());
        expect(submit.mock.calls[0][3]).toBe('https://hooks.example.com/hooks/whk_a');
        expect(out.outcome).toBe('pending');
        if (out.outcome !== 'pending') return;
        expect(out.requeueDelaySeconds).toBe(FAL_POLL_DELAY_WITH_CALLBACK_SECONDS);
        const [h] = out.providerInvocations;
        expect(h).toMatchObject({
            itemId: FAL_QUEUE_ITEM_ID,
            invocationArn: 'req-1',
            status: 'InProgress',
        });
        // The wake payload re-drives this job, without the request body.
        expect(h.wake).toMatchObject({ jobId: 'job-1', tenantId: 't-1' });
        expect(h.wake).not.toHaveProperty('requestPayload');
    });

    it('polls fast and carries no wake payload without a callback', async () => {
        mint.mockResolvedValue(null);
        submit.mockResolvedValue(HANDLE);
        const out = await processMediaGenerationStep(PAYLOAD, 'video', step());
        expect(out.outcome === 'pending' && out.requeueDelaySeconds).toBe(FAL_POLL_DELAY_SECONDS);
        expect(out.outcome === 'pending' && out.providerInvocations[0].wake).toBeUndefined();
    });

    const queued = {
        itemIndex: 0,
        itemId: FAL_QUEUE_ITEM_ID,
        invocationArn: 'req-1',
        outputS3Uri: '',
        status: 'InProgress',
        statusUrl: HANDLE.statusUrl,
        responseUrl: HANDLE.responseUrl,
    };

    it('polls the stored request instead of submitting again', async () => {
        poll.mockResolvedValue({ state: 'pending', queueStatus: 'IN_QUEUE' });
        const out = await processMediaGenerationStep(PAYLOAD, 'video', step([queued], 3));
        expect(submit).not.toHaveBeenCalled();
        expect(poll.mock.calls[0][1]).toEqual(HANDLE);
        expect(out.outcome).toBe('pending');
    });

    it('stores the artifact and completes the handle when fal is done', async () => {
        poll.mockResolvedValue({
            state: 'done',
            result: {
                kind: 'video',
                items: [
                    {
                        url: 'https://v3.fal.media/o.mp4',
                        contentType: 'video/mp4',
                        width: null,
                        height: null,
                        durationSeconds: 5,
                        sizeBytes: null,
                    },
                ],
                metadata: {},
            },
        });
        const out = await processMediaGenerationStep(
            PAYLOAD,
            'video',
            step([{ ...queued, wake: {} }]),
        );
        expect(out.outcome).toBe('done');
        if (out.outcome !== 'done') return;
        expect(out.generated.mediaOutputs).toHaveLength(1);
        expect(out.providerInvocations?.[0]).toMatchObject({ status: 'Completed' });
        expect(out.providerInvocations?.[0].wake).toBeUndefined();
    });

    it('keeps a submitted request parked when a status poll fails transiently', async () => {
        poll.mockRejectedValue(
            new MediaGenerationError('fal queue status returned 503', {
                statusCode: 503,
                retryable: true,
            }),
        );
        const out = await processMediaGenerationStep(PAYLOAD, 'video', step([queued], 3));
        expect(out.outcome).toBe('pending');
        expect(out.outcome === 'pending' && out.providerInvocations[0].invocationArn).toBe('req-1');
        expect(submit).not.toHaveBeenCalled();
    });

    it('fails the job when fal gives a definite answer', async () => {
        poll.mockRejectedValue(
            new MediaGenerationError('fal request req-1 failed: NSFW', { statusCode: 422 }),
        );
        await expect(
            processMediaGenerationStep(PAYLOAD, 'video', step([queued], 3)),
        ).rejects.toThrow(/NSFW/);
    });

    it('reads a library source image once, on submit, never on a poll', async () => {
        readInputImage.mockResolvedValue({
            bytes: new Uint8Array([1, 2, 3]),
            contentType: 'image/png',
        });
        const i2v = {
            ...(PAYLOAD as Record<string, unknown>),
            requestPayload: { prompt: 'animate', image: { kind: 'asset', assetId: 'asset-1' } },
        } as never;
        mint.mockResolvedValue(null);
        submit.mockResolvedValue(HANDLE);
        await processMediaGenerationStep(i2v, 'video', step());
        expect(readInputImage).toHaveBeenCalledTimes(1);
        expect((submit.mock.calls[0][2] as { imageUrl?: string }).imageUrl).toMatch(
            /^data:image\/png;base64,/,
        );

        poll.mockResolvedValue({ state: 'pending', queueStatus: 'IN_PROGRESS' });
        await processMediaGenerationStep(i2v, 'video', step([queued], 1));
        await processMediaGenerationStep(i2v, 'video', step([queued], 2));
        expect(readInputImage).toHaveBeenCalledTimes(1);
    });

    it('gives up after the poll cap', async () => {
        poll.mockResolvedValue({ state: 'pending', queueStatus: 'IN_PROGRESS' });
        await expect(
            processMediaGenerationStep(PAYLOAD, 'video', step([queued], FAL_MAX_POLL_ATTEMPTS)),
        ).rejects.toThrow(/did not complete/);
    });
});

describe('one-shot callers', () => {
    it('keep the synchronous fal call', async () => {
        sync.mockResolvedValue({
            kind: 'video',
            items: [
                {
                    url: 'https://v3.fal.media/o.mp4',
                    contentType: 'video/mp4',
                    width: null,
                    height: null,
                    durationSeconds: 5,
                    sizeBytes: null,
                },
            ],
            metadata: {},
        });
        const out = await processVideoGeneration(PAYLOAD);
        expect(out.mediaOutputs).toHaveLength(1);
        expect(submit).not.toHaveBeenCalled();
    });
});
