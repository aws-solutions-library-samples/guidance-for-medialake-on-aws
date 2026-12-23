/**
 * Tests for the resumable asynchronous embedding poll loop.
 *
 * The properties under test are the ones that cost real money or real data when
 * broken:
 *
 * * **Idempotent start.** A re-driven job must resume the SAME provider
 *   invocations. Starting fresh doubles the provider bill and produces two sets of
 *   vectors for one asset — and neither shows up as an error.
 * * **Handles are persisted before polling.** Until the write lands, a crash
 *   loses the only pointer to provider work that is already running and already
 *   billing.
 * * **Pending is not failure.** A long job must be re-driven with a delayed send,
 *   not returned by throwing, because a throw counts against `maxReceiveCount`
 *   and would DLQ a healthy video embed on its third poll.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const startAsyncInvoke = vi.fn();
const getAsyncInvoke = vi.fn();
const readAsyncOutputDocuments = vi.fn();
const markProcessing = vi.fn();

vi.mock('../../infra/bedrock-async-invoke.js', () => ({
    startAsyncInvoke: (...args: unknown[]) => startAsyncInvoke(...args),
    getAsyncInvoke: (...args: unknown[]) => getAsyncInvoke(...args),
    readAsyncOutputDocuments: (...args: unknown[]) => readAsyncOutputDocuments(...args),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    markProcessing: (...args: unknown[]) => markProcessing(...args),
}));

const {
    processEmbedding,
    isThrottlingError,
    EmbedJobFailedError,
    EmbedJobTimeoutError,
} = await import('../../workers/async-job-worker/embed-processor.js');

import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';

/** Enough remaining time for one poll pass, not enough for a long loop. */
const AMPLE_MS = 300_000;

/** Below the 45s headroom, so the loop re-drives on its first pass. */
const TIGHT_MS = 40_000;

function payload(overrides: Partial<HydratedJobPayload> = {}): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'm-1',
        aliasId: null,
        routeIndex: null,
        provider: 'bedrock',
        providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
        region: 'us-east-1',
        invocationType: 'embedding',
        requestPayload: {
            items: [{ id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/p.mp4' } }],
            options: { dimension: 1024 },
        },
        ...overrides,
    };
}

function handle(overrides: Partial<ProviderInvocationHandle> = {}): ProviderInvocationHandle {
    return {
        itemIndex: 0,
        itemId: 'a-1',
        invocationArn: 'arn:aws:bedrock:us-east-1:1:async-invoke/existing',
        outputS3Uri: 's3://out/models/t-1/embed/job-1/0/',
        status: 'InProgress',
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    // Bedrock requires `s3Location.bucketOwner` on every media reference, so the
    // request builder refuses to construct one without it. CDK wires this in at
    // deploy time (models_service.py: MEDIA_BUCKET_OWNER_ACCOUNT_ID =
    // stack.account); the suite sets it here so that every test below exercises
    // the path a deployed environment actually takes. Its ABSENCE is covered by
    // the request builder's own test, which is where that contract lives.
    process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID = '123456789012';
    startAsyncInvoke.mockResolvedValue({
        invocationArn: 'arn:aws:bedrock:us-east-1:1:async-invoke/new',
        outputS3Uri: 's3://out/models/t-1/embed/job-1/0/',
    });
    markProcessing.mockResolvedValue(null);
});

afterEach(() => {
    vi.useRealTimers();
    delete process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID;
});

describe('starting provider invocations', () => {
    it('starts one invocation per item on a first pickup', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1, 0.2] }]);

        const result = await processEmbedding(payload(), [], 0, AMPLE_MS);

        expect(startAsyncInvoke).toHaveBeenCalledTimes(1);
        expect(result.outcome).toBe('completed');
    });

    it('stamps the bucket owner Marengo 3.0 requires onto the media reference', async () => {
        // Marengo 3.0 REJECTS an s3Location without bucketOwner ("required
        // property 'bucketOwner' not found") — found live on the first real
        // invocation. CDK wires the deployment account in; without it every
        // media embedding fails validation before any work happens.
        const previous = process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID;
        process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID = '123456789012';
        try {
            getAsyncInvoke.mockResolvedValue({
                status: 'Completed',
                failureMessage: null,
                outputS3Uri: 's3://out/x/',
            });
            readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1, 0.2] }]);

            await processEmbedding(payload(), [], 0, AMPLE_MS);

            const modelInput = startAsyncInvoke.mock.calls[0]![0].modelInput as Record<
                string,
                { mediaSource: { s3Location: Record<string, unknown> } }
            >;
            expect(modelInput.video!.mediaSource.s3Location.bucketOwner).toBe('123456789012');
        } finally {
            // Restore in `finally`: a failed assertion must not leak the variable
            // into every test that runs after this one.
            if (previous === undefined) {
                delete process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID;
            } else {
                process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID = previous;
            }
        }
    });

    it('keeps the handles of invocations that started before a later one failed', async () => {
        // The double-bill guard. A fan-out that fails on item 2 has already
        // started — and is already being billed for — item 1. Discarding item
        // 1's handle would make the next pickup invoke it a second time and
        // store its vectors twice.
        getAsyncInvoke.mockResolvedValue({
            status: 'InProgress',
            failureMessage: null,
            outputS3Uri: null,
        });
        startAsyncInvoke
            .mockResolvedValueOnce({
                invocationArn: 'arn:aws:bedrock:us-east-1:1:async-invoke/first',
                outputS3Uri: 's3://out/0/',
            })
            .mockRejectedValueOnce(new Error('ValidationException: bad media reference'));

        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
                options: {},
            },
        });

        await expect(processEmbedding(twoItems, [], 0, AMPLE_MS)).rejects.toThrow(
            /ValidationException/,
        );

        const persisted = markProcessing.mock.calls.at(-1)![2] as {
            providerInvocations: { invocationArn: string }[];
        };
        expect(persisted.providerInvocations).toHaveLength(1);
        expect(persisted.providerInvocations[0]!.invocationArn).toContain('first');
    });

    it('never restarts an invocation that already has a handle', async () => {
        // The load-bearing idempotency test: a second invocation would double the
        // provider bill and produce two sets of vectors for one asset.
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);

        await processEmbedding(payload(), [handle()], 1, AMPLE_MS);

        expect(startAsyncInvoke).not.toHaveBeenCalled();
    });

    it('starts only the items that are missing a handle', async () => {
        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
            },
        });
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);

        await processEmbedding(twoItems, [handle({ itemIndex: 0 })], 1, AMPLE_MS);

        expect(startAsyncInvoke).toHaveBeenCalledTimes(1);
        expect(startAsyncInvoke.mock.calls[0]![0]).toMatchObject({ jobId: 'job-1/1' });
    });

    it('gives each item its own output prefix', async () => {
        // A shared prefix would let one item's output overwrite another's.
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);

        await processEmbedding(payload(), [], 0, AMPLE_MS);

        expect(startAsyncInvoke.mock.calls[0]![0]).toMatchObject({ jobId: 'job-1/0' });
    });

    it('persists handles before polling', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'InProgress',
            failureMessage: null,
            outputS3Uri: null,
        });

        await processEmbedding(payload(), [], 0, TIGHT_MS);

        // The handle — with this pickup counted — is written the moment the
        // invocation exists and BEFORE any GetAsyncInvoke. A crash before that write
        // would strand running, billing provider work with no pointer to it.
        expect(markProcessing).toHaveBeenCalled();
        const [, , updates] = markProcessing.mock.calls[0]!;
        expect(updates).toMatchObject({ pollAttempts: 1 });
        expect((updates as { providerInvocations: unknown[] }).providerInvocations).toHaveLength(1);
        expect(markProcessing.mock.invocationCallOrder[0]!).toBeLessThan(
            getAsyncInvoke.mock.invocationCallOrder[0]!,
        );
    });

    it('counts a resumed pickup before polling, so a worker lost mid-poll still advances', async () => {
        getAsyncInvoke.mockResolvedValue({ status: 'InProgress', failureMessage: null, outputS3Uri: null });
        await processEmbedding(payload(), [handle()], 4, TIGHT_MS);
        expect(markProcessing).toHaveBeenCalled();
        expect(markProcessing.mock.calls[0]![2]).toMatchObject({ pollAttempts: 5 });
        expect(markProcessing.mock.invocationCallOrder[0]!).toBeLessThan(
            getAsyncInvoke.mock.invocationCallOrder[0]!,
        );
    });

    it('starts each invocation with an idempotency token, so a repeated start is the same invocation', async () => {
        getAsyncInvoke.mockResolvedValue({ status: 'InProgress', failureMessage: null, outputS3Uri: null });
        await processEmbedding(payload(), [], 0, TIGHT_MS);
        expect(startAsyncInvoke.mock.calls[0]![0]).toMatchObject({ clientRequestToken: 'job-1-0' });
    });

    it('refuses a model with no async adapter', async () => {
        const unsupported = payload({ providerModelId: 'amazon.titan-embed-text-v2:0' });
        await expect(processEmbedding(unsupported, [], 0, AMPLE_MS)).rejects.toThrow(
            EmbedJobFailedError,
        );
    });

    it('refuses a job with no items', async () => {
        const empty = payload({ requestPayload: { items: [] } });
        await expect(processEmbedding(empty, [], 0, AMPLE_MS)).rejects.toThrow(
            /no input items/,
        );
    });

    it('reads items only from `items`, not from an `input.items` nesting', async () => {
        const nested = payload({
            requestPayload: {
                input: { items: [{ id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/p' } }] },
            },
        });
        await expect(processEmbedding(nested, [], 0, AMPLE_MS)).rejects.toThrow(/no input items/);
    });
});

describe('completion', () => {
    it('normalizes clip output into per-segment results', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([
            {
                embeddings: [
                    { embedding: [0.1, 0.2], startMs: 0, endMs: 6000 },
                    { embedding: [0.3, 0.4], startMs: 6000, endMs: 12000 },
                ],
            },
        ]);

        const result = await processEmbedding(payload(), [], 0, AMPLE_MS);

        expect(result.outcome).toBe('completed');
        const embeddings = (result as unknown as { result: { embeddings: unknown[] } }).result
            .embeddings;
        expect(embeddings).toHaveLength(2);
        expect(embeddings[1]).toMatchObject({
            id: 'a-1',
            metadata: { scope: 'clip', startMs: 6000, endMs: 12000 },
        });
    });

    it('reports the shared dimension for the batch', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embeddings: [{ embedding: Array(1024).fill(0.1) }] }]);

        const result = await processEmbedding(payload(), [], 0, AMPLE_MS);

        expect((result as unknown as { result: { dimension: number } }).result.dimension).toBe(1024);
    });

    it('prefers the output location Bedrock reports over the one we asked for', async () => {
        // A model that nests its output deeper than requested still resolves.
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/actual/place/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);

        await processEmbedding(payload(), [handle()], 0, AMPLE_MS);

        expect(readAsyncOutputDocuments).toHaveBeenCalledWith('s3://out/actual/place/');
    });
});

describe('failure', () => {
    it('fails the job when a provider invocation fails', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Failed',
            failureMessage: 'unsupported codec',
            outputS3Uri: null,
        });

        await expect(processEmbedding(payload(), [], 0, AMPLE_MS)).rejects.toThrow(
            /unsupported codec/,
        );
    });

    it('names every failed item', async () => {
        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
            },
        });
        getAsyncInvoke.mockResolvedValue({
            status: 'Failed',
            failureMessage: 'bad input',
            outputS3Uri: null,
        });

        await expect(processEmbedding(twoItems, [], 0, AMPLE_MS)).rejects.toThrow(/a-1.*a-2/s);
    });

    it('reports a missing failure message rather than an empty one', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Failed',
            failureMessage: null,
            outputS3Uri: null,
        });

        await expect(processEmbedding(payload(), [], 0, AMPLE_MS)).rejects.toThrow(
            /unspecified provider failure/,
        );
    });

    it('stops a job that has exceeded its pickup ceiling', async () => {
        getAsyncInvoke.mockResolvedValue({ status: 'InProgress', failureMessage: null, outputS3Uri: null });
        await expect(processEmbedding(payload(), [handle()], 100, AMPLE_MS)).rejects.toThrow(
            EmbedJobTimeoutError,
        );
        // Nothing new is started, and the running invocation is read exactly once
        // more — so work that finished since the last pickup is not failed.
        expect(startAsyncInvoke).not.toHaveBeenCalled();
        expect(getAsyncInvoke).toHaveBeenCalledTimes(1);
    });

    it('at the ceiling, an invocation that finished since the last pickup still completes', async () => {
        getAsyncInvoke.mockResolvedValue({ status: 'Completed', failureMessage: null, outputS3Uri: 's3://out/x/' });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);
        const result = await processEmbedding(payload(), [handle()], 100, AMPLE_MS);
        expect(result.outcome).toBe('completed');
    });
});

describe('quota backpressure at start', () => {
    // Marengo's async admission is tight (account quota 10 by default). A bulk
    // ingest gets a burst of StartAsyncInvoke accepted and then Bedrock refuses
    // every further one with ThrottlingException for minutes at a time.
    // Observed in a dev environment: 25 video-embedding jobs failed inside a second with
    // INTERNAL_ERROR "Too many requests". Nothing was started or billed, so the
    // right answer is to wait and try again, not to fail the job.
    function throttling(): Error {
        const error = new Error(
            'Too many requests, please wait before trying again. You have sent too many requests.',
        );
        error.name = 'ThrottlingException';
        return error;
    }

    it('re-drives instead of failing when Bedrock refuses to start for quota', async () => {
        startAsyncInvoke.mockRejectedValueOnce(throttling());

        const result = await processEmbedding(payload(), [], 0, AMPLE_MS);

        expect(result.outcome).toBe('pending');
        expect((result as { providerInvocations: unknown[] }).providerInvocations).toHaveLength(0);
        // Nothing to poll: no invocation exists yet.
        expect(getAsyncInvoke).not.toHaveBeenCalled();
    });

    it('waits between 30 and 60 seconds before trying again', async () => {
        // Shorter than the poll re-drive so a freed slot is taken promptly, with
        // jitter so twenty waiting jobs do not all wake on the same second and
        // refuse each other again — and never longer than the poll delay, so the
        // job deadline derived from it stays an upper bound.
        startAsyncInvoke.mockRejectedValue(throttling());

        for (let i = 0; i < 20; i += 1) {
            const result = await processEmbedding(payload(), [], 0, AMPLE_MS);
            const delay = (result as { requeueDelaySeconds: number }).requeueDelaySeconds;
            expect(delay).toBeGreaterThanOrEqual(30);
            expect(delay).toBeLessThanOrEqual(60);
        }
    });

    it('keeps the handles that did start and re-drives for the rest', async () => {
        // The double-bill guard again, on the quota path: item 0 started and is
        // billing; item 1 was refused. The next pickup must start ONLY item 1.
        startAsyncInvoke
            .mockResolvedValueOnce({
                invocationArn: 'arn:aws:bedrock:us-east-1:1:async-invoke/first',
                outputS3Uri: 's3://out/0/',
            })
            .mockRejectedValueOnce(throttling());

        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
                options: {},
            },
        });

        const result = await processEmbedding(twoItems, [], 0, AMPLE_MS);

        expect(result.outcome).toBe('pending');
        const handles = (result as { providerInvocations: ProviderInvocationHandle[] })
            .providerInvocations;
        expect(handles).toHaveLength(1);
        expect(handles[0]!.invocationArn).toContain('first');

        const persisted = markProcessing.mock.calls.at(-1)![2] as {
            providerInvocations: { invocationArn: string }[];
            pollAttempts: number;
        };
        expect(persisted.providerInvocations).toHaveLength(1);
        expect(persisted.pollAttempts).toBe(1);
    });

    it('the pickup after a throttle starts only the refused items', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'Completed',
            failureMessage: null,
            outputS3Uri: 's3://out/x/',
        });
        readAsyncOutputDocuments.mockResolvedValue([{ embedding: [0.1] }]);
        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
                options: {},
            },
        });

        await processEmbedding(twoItems, [handle({ itemIndex: 0 })], 1, AMPLE_MS);

        expect(startAsyncInvoke).toHaveBeenCalledTimes(1);
        expect(startAsyncInvoke.mock.calls[0]![0]).toMatchObject({ jobId: 'job-1/1' });
    });

    it('recognises the transport markers as well as the error name', () => {
        const byStatus = Object.assign(new Error('x'), { $metadata: { httpStatusCode: 429 } });
        const byRetryable = Object.assign(new Error('x'), { $retryable: { throttling: true } });
        const byName = Object.assign(new Error('x'), { name: 'TooManyRequestsException' });
        const plain = new Error('ThrottlingException');

        expect(isThrottlingError(byStatus)).toBe(true);
        expect(isThrottlingError(byRetryable)).toBe(true);
        expect(isThrottlingError(byName)).toBe(true);
        // The word in a message is not a classification.
        expect(isThrottlingError(plain)).toBe(false);
        expect(isThrottlingError('ThrottlingException')).toBe(false);
    });

    it('still fails the job on a refusal that is not about quota', async () => {
        const rejected = Object.assign(new Error('bucketOwner is required'), {
            name: 'ValidationException',
        });
        startAsyncInvoke.mockRejectedValueOnce(rejected);

        await expect(processEmbedding(payload(), [], 0, AMPLE_MS)).rejects.toThrow(
            /bucketOwner/,
        );
    });

    it('still bounds a quota that never frees by the pickup ceiling', async () => {
        startAsyncInvoke.mockRejectedValue(throttling());

        await expect(processEmbedding(payload(), [], 100, AMPLE_MS)).rejects.toBeInstanceOf(
            EmbedJobTimeoutError,
        );
        expect(startAsyncInvoke).not.toHaveBeenCalled();
    });
});

describe('re-drive', () => {
    it('returns pending rather than throwing when the budget runs out', async () => {
        // Throwing would count against maxReceiveCount and DLQ a healthy long job
        // on its third poll.
        getAsyncInvoke.mockResolvedValue({
            status: 'InProgress',
            failureMessage: null,
            outputS3Uri: null,
        });

        const result = await processEmbedding(payload(), [], 0, TIGHT_MS);

        expect(result.outcome).toBe('pending');
        expect((result as { requeueDelaySeconds: number }).requeueDelaySeconds).toBeGreaterThan(0);
    });

    it('carries the handles forward so the next pickup resumes the same work', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'InProgress',
            failureMessage: null,
            outputS3Uri: null,
        });

        const result = await processEmbedding(payload(), [], 0, TIGHT_MS);

        const handles = (result as { providerInvocations: ProviderInvocationHandle[] })
            .providerInvocations;
        expect(handles).toHaveLength(1);
        expect(handles[0]!.invocationArn).toBe('arn:aws:bedrock:us-east-1:1:async-invoke/new');
        expect(handles[0]!.status).toBe('InProgress');
    });

    it('re-drives when only some items are done', async () => {
        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
            },
        });
        getAsyncInvoke
            .mockResolvedValueOnce({
                status: 'Completed',
                failureMessage: null,
                outputS3Uri: 's3://out/0/',
            })
            .mockResolvedValueOnce({
                status: 'InProgress',
                failureMessage: null,
                outputS3Uri: null,
            });

        const result = await processEmbedding(twoItems, [], 0, TIGHT_MS);

        expect(result.outcome).toBe('pending');
        // No output is read while any item is still running — a partial read
        // would store half an asset's vectors as if it were complete.
        expect(readAsyncOutputDocuments).not.toHaveBeenCalled();
    });

    it('does not re-poll an already-terminal handle', async () => {
        getAsyncInvoke.mockResolvedValue({
            status: 'InProgress',
            failureMessage: null,
            outputS3Uri: null,
        });
        const twoItems = payload({
            requestPayload: {
                items: [
                    { id: 'a-1', modality: 'video', content: { s3Uri: 's3://b/1.mp4' } },
                    { id: 'a-2', modality: 'video', content: { s3Uri: 's3://b/2.mp4' } },
                ],
            },
        });

        await processEmbedding(
            twoItems,
            [
                handle({ itemIndex: 0, status: 'Completed' }),
                handle({ itemIndex: 1, status: 'InProgress' }),
            ],
            1,
            TIGHT_MS,
        );

        expect(getAsyncInvoke).toHaveBeenCalledTimes(1);
    });
});
