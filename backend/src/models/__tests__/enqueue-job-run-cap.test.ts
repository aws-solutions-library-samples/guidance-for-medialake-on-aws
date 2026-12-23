/**
 * The per-run generation cap inside `enqueueJob`: only a NEW job counts.
 *
 * Real counter (`run-generation-cap.ts`) over an atomic in-memory table; the job
 * store is a fake with the conditional put `createJob` really does, so a replay by
 * key takes the `JobAlreadyExistsError` branch exactly as it would live.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { ConditionalCheckFailedException } from '@aws-sdk/client-dynamodb';
import { DynamoDBDocumentClient, UpdateCommand } from '@aws-sdk/lib-dynamodb';

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations';

const mockSubmitJob = vi.fn();
const mockMarkFailed = vi.fn();
const mockLimit = vi.fn();
const jobs = new Map<string, Record<string, unknown>>();

class JobAlreadyExistsError extends Error {
    constructor(readonly jobId: string) {
        super(`Job '${jobId}' already exists`);
        this.name = 'JobAlreadyExistsError';
    }
}

const mockCreateJob = vi.fn(async (job: Record<string, unknown>, opts?: { failIfExists?: boolean }) => {
    const id = `${job.tenantId}|${job.jobId}`;
    if (opts?.failIfExists && jobs.has(id)) throw new JobAlreadyExistsError(String(job.jobId));
    jobs.set(id, job);
});

vi.mock('../domain/catalog-resolver.js', () => ({
    resolveModelReference: async () => ({
        modelId: 'm',
        providerId: 'fal',
        providerModelId: 'pm',
        region: 'us-east-1',
        status: 'active',
    }),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: () => 'm',
}));
vi.mock('../domain/policy-checker.js', () => ({ validateModelPolicy: () => undefined }));
vi.mock('../infra/catalog-repository.js', () => ({ getModelPolicy: async () => null }));
vi.mock('../infra/invocation-repository.js', () => ({
    createJob: (...args: unknown[]) => mockCreateJob(...(args as [Record<string, unknown>])),
    getJob: async (tenantId: string, jobId: string) => jobs.get(`${tenantId}|${jobId}`) ?? null,
    markFailed: (...args: unknown[]) => mockMarkFailed(...args),
    JobAlreadyExistsError,
}));
vi.mock('../infra/sqs-client.js', () => ({ submitJob: (...args: unknown[]) => mockSubmitJob(...args) }));
vi.mock('../infra/prompt-resolver.js', () => ({ resolvePrompt: vi.fn() }));
vi.mock('../infra/tenants-client.js', () => ({
    getMaxGenerationsPerRun: (...args: unknown[]) => mockLimit(...args),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const ddbMock = mockClient(DynamoDBDocumentClient);
const counters = new Map<string, number>();

const { enqueueJob, JobEnqueueFailedError } = await import('../application/enqueue-job.js');
const { RunGenerationLimitError, RunIdRequiredError, PipelineMismatchError } = await import(
    '../application/run-generation-cap.js'
);

const PIPELINE_NODE = { type: 'service', id: 'pipeline-node', pipelineId: 'p-1' };
const ctx = { tenantId: 't-1', userId: '', correlationId: 'c-1' };

function args(key: string, overrides: Record<string, unknown> = {}) {
    return {
        ctx,
        userId: '',
        invocationType: 'audio_generation' as const,
        model: 'm',
        requestPayload: { prompt: 'a bell' },
        idempotencyKey: key,
        estimatedCompletionSeconds: 45,
        principal: PIPELINE_NODE,
        sourceService: 'pipeline-node',
        callerContext: { pipelineId: 'p-1', executionId: 'exec-1' },
        ...overrides,
    };
}

const used = (execution = 'exec-1') => counters.get(`TENANT#t-1|RUNGEN#${execution}`) ?? 0;

beforeEach(() => {
    vi.clearAllMocks();
    jobs.clear();
    counters.clear();
    ddbMock.reset();
    ddbMock.on(UpdateCommand).callsFake(async (input: Record<string, any>) => {
        const id = `${input.Key.PK}|${input.Key.SK}`;
        const current = counters.get(id);
        const v = input.ExpressionAttributeValues;
        const cond = String(input.ConditionExpression);
        const ok = cond.includes(':limit')
            ? current === undefined || current < v[':limit']
            : current !== undefined && current > v[':zero'];
        if (!ok) {
            throw new ConditionalCheckFailedException({
                message: 'failed',
                $metadata: {},
                Item: current === undefined ? undefined : { used: { N: String(current) } },
            } as never);
        }
        counters.set(id, (current ?? 0) + v[':delta']);
        return {};
    });
    mockLimit.mockResolvedValue(2);
    mockSubmitJob.mockResolvedValue('msg-1');
});

describe('enqueueJob per-run generation cap', () => {
    it('cap 2: two calls pass, the third is 429 RUN_GENERATION_LIMIT and writes no job', async () => {
        await enqueueJob(args('k1'));
        await enqueueJob(args('k2'));
        const error = await enqueueJob(args('k3')).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(RunGenerationLimitError);
        expect(error).toMatchObject({ code: 'RUN_GENERATION_LIMIT', statusCode: 429, limit: 2, used: 2 });
        expect(mockCreateJob).toHaveBeenCalledTimes(2);
        expect(mockSubmitJob).toHaveBeenCalledTimes(2);
        expect(jobs.size).toBe(2);
        expect(mockLimit).toHaveBeenCalledWith('t-1');
    });

    it('audio and video share one count per run', async () => {
        await enqueueJob(args('k1'));
        await enqueueJob(args('k2', { invocationType: 'video_generation' }));
        await expect(
            enqueueJob(args('k3', { invocationType: 'video_generation' })),
        ).rejects.toMatchObject({ code: 'RUN_GENERATION_LIMIT' });
    });

    it('a replay with the same key returns the first job and leaves used unchanged', async () => {
        const first = await enqueueJob(args('k1'));
        expect(used()).toBe(1);
        const replay = await enqueueJob(args('k1'));
        expect(replay.jobId).toBe(first.jobId);
        expect(replay.deduplicated).toBe(true);
        expect(used()).toBe(1);
        expect(mockSubmitJob).toHaveBeenCalledTimes(1);
    });

    it('a replay after the cap is reached still returns its job, not 429', async () => {
        await enqueueJob(args('k1'));
        const second = await enqueueJob(args('k2'));
        const replay = await enqueueJob(args('k2'));
        expect(replay.jobId).toBe(second.jobId);
        expect(replay.deduplicated).toBe(true);
        expect(used()).toBe(2);
    });

    it('a submitJob failure gives the slot back', async () => {
        mockSubmitJob.mockRejectedValueOnce(new Error('sqs down'));
        await expect(enqueueJob(args('k1'))).rejects.toBeInstanceOf(JobEnqueueFailedError);
        expect(mockMarkFailed).toHaveBeenCalledTimes(1);
        expect(used()).toBe(0);
    });

    it('B1: a child run counts against its root run and is refused at the root limit', async () => {
        await enqueueJob(args('k1'));
        await enqueueJob(args('k2'));
        // A child run (its own execution id) whose root is exec-1: refused at exec-1's limit.
        const child = args('k3', {
            callerContext: { pipelineId: 'p-1', executionId: 'exec-child', rootExecutionId: 'exec-1' },
        });
        await expect(enqueueJob(child)).rejects.toMatchObject({
            code: 'RUN_GENERATION_LIMIT',
            limit: 2,
            used: 2,
        });
        expect(used('exec-child')).toBe(0);
        expect(jobs.size).toBe(2);
    });

    it('B1: a child run with a root takes its slot on the root row', async () => {
        await enqueueJob(
            args('k1', {
                callerContext: { pipelineId: 'p-1', executionId: 'exec-child', rootExecutionId: 'exec-1' },
            }),
        );
        expect(used('exec-1')).toBe(1);
        expect(used('exec-child')).toBe(0);
    });

    it('S1: a pipeline-node call naming another pipeline is 403 PIPELINE_MISMATCH and writes nothing', async () => {
        const error = await enqueueJob(
            args('k1', { callerContext: { pipelineId: 'p-other', executionId: 'exec-1' } }),
        ).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(PipelineMismatchError);
        expect(error).toMatchObject({ code: 'PIPELINE_MISMATCH', statusCode: 403 });
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('S1: a signed pipeline-node with no caller pipeline id is refused', async () => {
        await expect(
            enqueueJob(args('k1', { principal: { type: 'service', id: 'pipeline-node' } })),
        ).rejects.toBeInstanceOf(PipelineMismatchError);
    });

    it('an uncounted pipeline-node job is not bound to a pipeline', async () => {
        // Video analysis, async image generation and upscale from a node keep working when
        // the node sends no or another pipeline id: only counted calls are bound.
        for (const callerContext of [undefined, { pipelineId: 'p-other', executionId: 'exec-1' }]) {
            await expect(
                enqueueJob(args(`k-${String(callerContext)}`, { invocationType: 'image_generation', callerContext })),
            ).resolves.toBeDefined();
        }
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
    });

    it('N3: when markFailed also fails the slot stays spent', async () => {
        mockSubmitJob.mockRejectedValueOnce(new Error('sqs down'));
        mockMarkFailed.mockRejectedValueOnce(new Error('ddb down'));
        await expect(enqueueJob(args('k1'))).rejects.toBeInstanceOf(JobEnqueueFailedError);
        expect(used()).toBe(1);
    });

    it('a pipeline-node call with no executionId is 400 RUN_ID_REQUIRED and writes nothing', async () => {
        const error = await enqueueJob(
            args('k1', { callerContext: { pipelineId: 'p-1' } }),
        ).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(RunIdRequiredError);
        expect(error).toMatchObject({ code: 'RUN_ID_REQUIRED', statusCode: 400 });
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockLimit).not.toHaveBeenCalled();
    });

    it('a call that only says X-Source-Service: pipeline-node is counted too', async () => {
        await enqueueJob(args('k1', { principal: { type: 'service', id: 'models-api' } }));
        expect(used()).toBe(1);
        await expect(
            enqueueJob(args('k2', { principal: undefined, callerContext: undefined })),
        ).rejects.toBeInstanceOf(RunIdRequiredError);
    });

    it("a person's call is not counted", async () => {
        for (const key of ['k1', 'k2', 'k3']) {
            await enqueueJob(
                args(key, {
                    principal: { type: 'user', id: 'u-1' },
                    sourceService: undefined,
                    callerContext: undefined,
                }),
            );
        }
        expect(mockCreateJob).toHaveBeenCalledTimes(3);
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
        expect(mockLimit).not.toHaveBeenCalled();
    });

    it('other invocation types from pipeline-node are not counted', async () => {
        for (const key of ['k1', 'k2', 'k3']) {
            await enqueueJob(args(key, { invocationType: 'image_generation' }));
        }
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
    });

    it('parallel calls never pass the cap', async () => {
        const results = await Promise.allSettled(
            Array.from({ length: 8 }, (_, i) => enqueueJob(args(`p${i}`))),
        );
        expect(results.filter((r) => r.status === 'fulfilled')).toHaveLength(2);
        expect(
            results.filter(
                (r) => r.status === 'rejected' && (r.reason as { code?: string }).code === 'RUN_GENERATION_LIMIT',
            ),
        ).toHaveLength(6);
        expect(jobs.size).toBe(2);
        expect(used()).toBe(2);
    });

    it('a failed limit read refuses the call before any slot or job', async () => {
        mockLimit.mockRejectedValueOnce(
            Object.assign(new Error('Tenants Service answered HTTP 500'), {
                name: 'TenantSettingsUnavailableError',
            }),
        );
        await expect(enqueueJob(args('k1'))).rejects.toThrow('HTTP 500');
        expect(ddbMock.commandCalls(UpdateCommand)).toHaveLength(0);
        expect(mockCreateJob).not.toHaveBeenCalled();
    });
});
