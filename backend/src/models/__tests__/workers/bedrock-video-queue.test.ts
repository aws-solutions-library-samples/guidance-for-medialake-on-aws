/**
 * Bedrock video (nova-reel) on the shared queued lifecycle: start once with the job
 * id as Bedrock's idempotency token, save the invocation ARN before waiting, park,
 * and finish on a later pickup without ever starting a second (billed) video.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const start = vi.fn();
const get = vi.fn();
const read = vi.fn();
const store = vi.fn();
const mint = vi.fn();

vi.mock('../../infra/bedrock-async-invoke.js', () => ({
    startAsyncInvoke: (...a: unknown[]) => start(...a),
    getAsyncInvoke: (...a: unknown[]) => get(...a),
    readAsyncOutputMedia: (...a: unknown[]) => read(...a),
}));
vi.mock('../../infra/job-payload-store.js', () => ({
    storeMediaArtifact: (...a: unknown[]) => store(...a),
}));
vi.mock('../../infra/webhook-callbacks.js', () => ({
    mintJobCallback: (...a: unknown[]) => mint(...a),
}));

const { _setClock, _resetClock } = await import('../../workers/async-job-worker/queued-media.js');
const { _setBedrockStartSleep, BEDROCK_VIDEO_ITEM_ID } =
    await import('../../workers/async-job-worker/queued-media-adapters.js');
const { processMediaGenerationStep } =
    await import('../../workers/async-job-worker/media-generator.js');

const ARN = 'arn:aws:bedrock:us-east-1:123456789012:async-invoke/abc';
const OUT = 's3://out/tenants/t-1/video/job-1/';
const PAYLOAD = (requestPayload: Record<string, unknown> = { prompt: 'a fox' }) =>
    ({
        tenantId: 't-1',
        jobId: 'job-1',
        invocationType: 'video_generation',
        logicalModelId: 'nova-reel',
        provider: 'bedrock',
        providerModelId: 'amazon.nova-reel-v1:1',
        region: 'us-east-1',
        requestPayload,
    }) as never;
const persisted: unknown[][] = [];
const step = (providerInvocations: unknown[] = [], pollAttempts = 0) => ({
    providerInvocations: providerInvocations as never,
    pollAttempts,
    allowQueue: true,
    remainingMs: 14 * 60 * 1000,
    persistHandles: async (h: unknown[]) => {
        persisted.push(h);
    },
});
const placed = () => ({
    itemIndex: 0,
    itemId: BEDROCK_VIDEO_ITEM_ID,
    invocationArn: ARN,
    outputS3Uri: '',
    status: 'InProgress',
    statusUrl: '',
    responseUrl: OUT,
});

beforeEach(() => {
    for (const f of [start, get, read, store, mint]) f.mockReset();
    persisted.length = 0;
    let now = 1_000_000;
    _setClock(
        async (ms) => {
            now += ms;
        },
        () => now,
    );
    _setBedrockStartSleep(async () => undefined);
    store.mockResolvedValue({ bucket: 'media', key: 'tenants/t-1/job-1/video-0.mp4' });
});
afterEach(() => {
    _resetClock();
    _setBedrockStartSleep(undefined);
});

describe('Bedrock video on the queued lifecycle', () => {
    it('starts once with the unit-scoped job key as clientRequestToken, saves the ARN, and parks', async () => {
        start.mockResolvedValue({ invocationArn: ARN, outputS3Uri: OUT });
        get.mockResolvedValue({ status: 'InProgress', failureMessage: null, outputS3Uri: OUT });

        const out = await processMediaGenerationStep(PAYLOAD(), 'video', step());

        expect(start).toHaveBeenCalledOnce();
        expect(start.mock.calls[0][0]).toMatchObject({
            clientRequestToken: 'job-1-0',
            purpose: 'video',
            modelInput: { taskType: 'TEXT_VIDEO', textToVideoParams: { text: 'a fox' } },
        });
        // No webhook exists for Bedrock.
        expect(mint).not.toHaveBeenCalled();
        // Saved BEFORE the inline wait: a worker lost mid-wait resumes this ARN.
        expect(persisted[0]).toEqual([expect.objectContaining({ invocationArn: ARN })]);
        expect(out.outcome).toBe('pending');
    });

    it('a later pickup reads the same invocation and never starts another', async () => {
        get.mockResolvedValue({ status: 'Completed', failureMessage: null, outputS3Uri: OUT });
        read.mockResolvedValue({
            bytes: new Uint8Array([0, 0, 0, 0x18, 0x66, 0x74, 0x79, 0x70]),
            contentType: 'application/octet-stream',
            key: 'tenants/t-1/video/job-1/output.mp4',
        });

        const out = await processMediaGenerationStep(PAYLOAD(), 'video', step([placed()], 3));

        expect(start).not.toHaveBeenCalled();
        expect(get).toHaveBeenCalledWith('us-east-1', ARN);
        expect(out.outcome).toBe('done');
        if (out.outcome !== 'done') return;
        const [media] = out.generated.mediaOutputs;
        // Bedrock's octet-stream is corrected to the requested type.
        expect(media).toMatchObject({ contentType: 'video/mp4', durationSeconds: 6, sizeBytes: 8 });
        expect(media).not.toHaveProperty('providerUrl');
        expect(store.mock.calls[0][2]).toBe('video-0.mp4');
        expect(out.generated.usage).toMatchObject({ videoSeconds: 6, outputs: 1 });
        expect(out.generated.result).toMatchObject({ invocationArn: ARN });
    });

    it('a failed invocation fails the job', async () => {
        get.mockResolvedValue({
            status: 'Failed',
            failureMessage: 'content filtered',
            outputS3Uri: null,
        });
        await expect(
            processMediaGenerationStep(PAYLOAD(), 'video', step([placed()], 1)),
        ).rejects.toThrow(/content filtered/);
    });

    it('a throttled start parks without retrying in-process', async () => {
        start.mockRejectedValue(
            Object.assign(new Error('slow down'), { name: 'ThrottlingException' }),
        );
        const out = await processMediaGenerationStep(PAYLOAD(), 'video', step());
        expect(start).toHaveBeenCalledOnce();
        expect(out).toMatchObject({ outcome: 'pending', requeueDelaySeconds: 30 });
    });

    it("retries nova-reel's transient refusal, then fails naming the attempts", async () => {
        start.mockRejectedValue(new Error('Bedrock is unable to process your request.'));
        await expect(processMediaGenerationStep(PAYLOAD(), 'video', step())).rejects.toThrow(
            /refused the video request 3 times/,
        );
        expect(start).toHaveBeenCalledTimes(3);
    });

    it('refuses an unsupported request before starting anything', async () => {
        await expect(
            processMediaGenerationStep(
                PAYLOAD({ prompt: 'x', durationSeconds: 12 }),
                'video',
                step(),
            ),
        ).rejects.toThrow(/durationSeconds 6/);
        await expect(processMediaGenerationStep(PAYLOAD({}), 'video', step())).rejects.toThrow(
            /requires input.prompt/,
        );
        expect(start).not.toHaveBeenCalled();
    });

    it('a transient status read keeps the job parked on the same ARN', async () => {
        get.mockRejectedValue(Object.assign(new Error('rate'), { name: 'ThrottlingException' }));
        const out = await processMediaGenerationStep(PAYLOAD(), 'video', step([placed()], 2));
        expect(out.outcome).toBe('pending');
        if (out.outcome === 'pending') expect(out.providerInvocations[0].invocationArn).toBe(ARN);
    });
});
