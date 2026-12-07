/**
 * The embed processor's TwelveLabs SaaS branch (Marengo 3.5).
 *
 * Same resumable contract as the Bedrock path — never start an item twice,
 * re-drive rather than hold a Lambda, normalize into the shared envelope — over
 * TwelveLabs Embed API v2 tasks.
 *
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { JobPayload } from '../../infra/sqs-client.js';

const createTwelveLabsEmbedTask = vi.fn();
const getTwelveLabsEmbedTask = vi.fn();
const markProcessing = vi.fn();
const resolveKeyedProviderCredentials = vi.fn();
const startAsyncInvoke = vi.fn();

vi.mock('../../infra/twelvelabs-embed.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/twelvelabs-embed.js')>()),
    createTwelveLabsEmbedTask: (...args: unknown[]) => createTwelveLabsEmbedTask(...args),
    getTwelveLabsEmbedTask: (...args: unknown[]) => getTwelveLabsEmbedTask(...args),
}));
vi.mock('../../application/provider-credentials.js', () => ({
    resolveKeyedProviderCredentials: (...args: unknown[]) => resolveKeyedProviderCredentials(...args),
}));
vi.mock('../../infra/invocation-repository.js', () => ({
    markProcessing: (...args: unknown[]) => markProcessing(...args),
}));
vi.mock('../../infra/bedrock-async-invoke.js', () => ({
    startAsyncInvoke: (...args: unknown[]) => startAsyncInvoke(...args),
    getAsyncInvoke: vi.fn(),
    readAsyncOutputDocuments: vi.fn(),
}));

const { processEmbedding, EmbedJobFailedError } = await import(
    '../../workers/async-job-worker/embed-processor.js'
);

function payload(): JobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'm-1',
        aliasId: null,
        routeIndex: null,
        provider: 'twelvelabs',
        providerModelId: 'marengo3.5',
        region: 'us-east-1',
        invocationType: 'embedding',
        requestPayload: {
            items: [{ id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/news.mp4' } }],
            options: { embeddingOptions: ['visual', 'audio'] },
        },
    };
}

const readyBody = {
    _id: 'emb-1',
    status: 'ready',
    data: [
        { embedding: [0.1, 0.2], embedding_option: 'visual', embedding_scope: 'clip', start_sec: 0, end_sec: 4 },
        { embedding: [0.3, 0.4], embedding_option: 'audio', embedding_scope: 'clip', start_sec: 0, end_sec: 4 },
    ],
    usage: { input_tokens: { video: 100 }, truncated: false },
};

beforeEach(() => {
    vi.clearAllMocks();
    resolveKeyedProviderCredentials.mockResolvedValue({ apiKey: 'tl-key' });
    markProcessing.mockResolvedValue(undefined);
});

describe('processEmbedding — TwelveLabs SaaS', () => {
    it('submits one task per item, idempotently keyed, and never touches Bedrock', async () => {
        createTwelveLabsEmbedTask.mockResolvedValue({ taskId: 'emb-1' });
        getTwelveLabsEmbedTask.mockResolvedValue({ status: 'processing', body: {} });

        const outcome = await processEmbedding(payload() as never, [], 0, 40_000);

        expect(startAsyncInvoke).not.toHaveBeenCalled();
        expect(createTwelveLabsEmbedTask).toHaveBeenCalledWith(
            expect.objectContaining({
                providerModelId: 'marengo3.5',
                idempotencyKey: 'job-1-0',
                credentials: { apiKey: 'tl-key' },
                options: { embeddingOptions: ['visual', 'audio'] },
            }),
        );
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome === 'pending') {
            expect(outcome.providerInvocations[0]).toMatchObject({
                invocationArn: 'emb-1',
                status: 'InProgress',
            });
        }
        // The handle is persisted before polling, so a crash cannot orphan the task.
        expect(markProcessing).toHaveBeenCalled();
    });

    it('resumes an existing task instead of starting a second one', async () => {
        getTwelveLabsEmbedTask.mockResolvedValue({ status: 'ready', body: readyBody });

        const outcome = await processEmbedding(
            payload() as never,
            [
                {
                    itemIndex: 0,
                    itemId: 'a-1',
                    invocationArn: 'emb-1',
                    outputS3Uri: 'twelvelabs-embed-task',
                    status: 'InProgress',
                },
            ],
            1,
            300_000,
        );

        expect(createTwelveLabsEmbedTask).not.toHaveBeenCalled();
        expect(outcome.outcome).toBe('completed');
        if (outcome.outcome === 'completed') {
            const embeddings = outcome.result.embeddings as { metadata: Record<string, unknown> }[];
            expect(embeddings).toHaveLength(2);
            expect(embeddings[0].metadata).toMatchObject({ startMs: 0, endMs: 4000, embeddingOption: 'visual' });
            expect(outcome.result.dimension).toBe(2);
            expect(outcome.result.provider).toEqual({
                id: 'twelvelabs',
                modelId: 'marengo3.5',
                region: 'us-east-1',
            });
        }
    });

    it('fails with the provider reason when a task fails', async () => {
        getTwelveLabsEmbedTask.mockResolvedValue({
            status: 'failed',
            body: {},
            failureMessage: 'video too short',
        });
        await expect(
            processEmbedding(
                payload() as never,
                [
                    {
                        itemIndex: 0,
                        itemId: 'a-1',
                        invocationArn: 'emb-1',
                        outputS3Uri: 'twelvelabs-embed-task',
                        status: 'InProgress',
                    },
                ],
                1,
                300_000,
            ),
        ).rejects.toBeInstanceOf(EmbedJobFailedError);
    });
});

describe('processEmbedding — TwelveLabs backpressure', () => {
    it('re-drives instead of failing when TwelveLabs rate-limits a poll', async () => {
        const { TwelveLabsApiError } = await import('../../infra/twelvelabs-client.js');
        getTwelveLabsEmbedTask.mockRejectedValue(
            new TwelveLabsApiError('TwelveLabs embed task status returned 429', {
                statusCode: 503,
                retryable: true,
            }),
        );
        const handle = {
            itemIndex: 0,
            itemId: 'a-1',
            invocationArn: 'emb-1',
            outputS3Uri: 'twelvelabs-embed-task',
            status: 'InProgress' as const,
        };
        const outcome = await processEmbedding(payload() as never, [handle], 1, 300_000);
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome === 'pending') {
            expect(outcome.providerInvocations).toEqual([handle]);
            expect(outcome.requeueDelaySeconds).toBeGreaterThan(0);
        }
    });

    it('keeps the handles already started when a later submit is rate-limited', async () => {
        const { TwelveLabsApiError } = await import('../../infra/twelvelabs-client.js');
        createTwelveLabsEmbedTask
            .mockResolvedValueOnce({ taskId: 'emb-1' })
            .mockRejectedValueOnce(
                new TwelveLabsApiError('429', { statusCode: 503, retryable: true }),
            );
        const twoItems = payload();
        (twoItems.requestPayload as { items: unknown[] }).items.push({
            id: 'a-2',
            modality: 'video',
            content: { s3Uri: 's3://b/second.mp4' },
        });
        const outcome = await processEmbedding(twoItems as never, [], 0, 300_000);
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome === 'pending') {
            expect(outcome.providerInvocations.map((h) => h.invocationArn)).toEqual(['emb-1']);
        }
        expect(getTwelveLabsEmbedTask).not.toHaveBeenCalled();
    });

    it("waits for TwelveLabs' Retry-After before the next pickup", async () => {
        const { TwelveLabsApiError } = await import('../../infra/twelvelabs-client.js');
        getTwelveLabsEmbedTask.mockRejectedValue(
            new TwelveLabsApiError('429', { statusCode: 503, retryable: true, retryAfterSeconds: 240 }),
        );
        const outcome = await processEmbedding(
            payload() as never,
            [
                {
                    itemIndex: 0,
                    itemId: 'a-1',
                    invocationArn: 'emb-1',
                    outputS3Uri: 'twelvelabs-embed-task',
                    status: 'InProgress',
                },
            ],
            1,
            300_000,
        );
        expect(outcome).toMatchObject({ outcome: 'pending', requeueDelaySeconds: 240 });
    });

    it('still fails on a non-retryable provider error', async () => {
        const { TwelveLabsApiError } = await import('../../infra/twelvelabs-client.js');
        createTwelveLabsEmbedTask.mockRejectedValue(
            new TwelveLabsApiError('400 parameter_invalid', { statusCode: 422, retryable: false }),
        );
        await expect(processEmbedding(payload() as never, [], 0, 300_000)).rejects.toThrow(
            /parameter_invalid/,
        );
    });
});
