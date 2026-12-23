/**
 * Tests for the shared enqueue path.
 *
 * All four async entry points (`/invoke?async=true`, `/generate/image`, `/batch`,
 * `/embed`) run through this, so a defect here is a defect in all of them — which
 * is the point: they were four copies and only one had learned to handle an
 * enqueue failure.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockResolveTarget = vi.fn();
const mockGetModelPolicy = vi.fn();
const mockValidateModelPolicy = vi.fn();
const mockCreateJob = vi.fn();
const mockGetJob = vi.fn();
const mockMarkFailed = vi.fn();
const mockSubmitJob = vi.fn();
const mockResolvePrompt = vi.fn();

class JobAlreadyExistsError extends Error {
    constructor(readonly jobId: string) {
        super(`Job '${jobId}' already exists`);
        this.name = 'JobAlreadyExistsError';
    }
}

vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: () => 'my-model',
}));

vi.mock('../../domain/policy-checker.js', () => ({
    validateModelPolicy: (...args: unknown[]) => mockValidateModelPolicy(...args),
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    createJob: (...args: unknown[]) => mockCreateJob(...args),
    getJob: (...args: unknown[]) => mockGetJob(...args),
    markFailed: (...args: unknown[]) => mockMarkFailed(...args),
    JobAlreadyExistsError,
}));

vi.mock('../../infra/sqs-client.js', () => ({
    submitJob: (...args: unknown[]) => mockSubmitJob(...args),
}));

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { enqueueJob, JobEnqueueFailedError, effectiveInvocationType } = await import(
    '../../application/enqueue-job.js'
);
const { ModelRemovedError } = await import('../../application/errors.js');
const { deadlineMsFor, queueAllowanceMs } = await import('../../domain/job-deadlines.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' };

function baseArgs(overrides: Record<string, unknown> = {}) {
    return {
        ctx,
        userId: 'u-1',
        invocationType: 'chat' as const,
        model: 'my-model',
        requestPayload: { request: { input: {} } },
        estimatedCompletionSeconds: 60,
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockResolveTarget.mockResolvedValue({
        modelId: 'my-model',
        providerId: 'bedrock',
        providerModelId: 'pm',
        region: 'us-east-1',
        status: 'active',
    });
    mockGetModelPolicy.mockResolvedValue(null);
    mockValidateModelPolicy.mockReturnValue(undefined);
    mockCreateJob.mockResolvedValue(undefined);
    mockSubmitJob.mockResolvedValue('msg-1');
});

// ── Happy path ────────────────────────────────────────────────────────

describe('enqueueJob', () => {
    it('creates a queued job and returns its status URL', async () => {
        const result = await enqueueJob(baseArgs());

        expect(result.status).toBe('queued');
        expect(result.statusUrl).toBe(`/v1/models/jobs/${result.jobId}`);
        expect(result.deduplicated).toBe(false);
        expect(mockCreateJob).toHaveBeenCalledWith(
            expect.objectContaining({ status: 'queued', invocationType: 'chat' }),
            expect.anything(),
        );
    });

    it('does NOT put the request on the queue', async () => {
        // SQS caps a message at 256 KB. A long-context invoke or a 100-input batch
        // would exceed it and the send would fail with the job row already written
        // as queued, leaving something nothing would ever process.
        await enqueueJob(
            baseArgs({ requestPayload: { huge: 'x'.repeat(1000) } }),
        );

        const message = mockSubmitJob.mock.calls[0][0];
        expect(message.requestPayload).toBeUndefined();
        expect(message.jobId).toBeTruthy();
        expect(message.tenantId).toBe('t-1');
    });

    it('stores the request on the record instead', async () => {
        await enqueueJob(baseArgs({ requestPayload: { marker: true } }));

        expect(mockCreateJob.mock.calls[0][0].requestPayload).toEqual({ marker: true });
    });

    it('sets a deadline so a lost worker does not leave the job running forever', async () => {
        await enqueueJob(baseArgs());

        const job = mockCreateJob.mock.calls[0][0];
        expect(job.deadlineAt).toBeTruthy();
        expect(new Date(job.deadlineAt).getTime()).toBeGreaterThan(Date.now());
    });

    it('adds the queue allowance in front of the run bound', async () => {
        // Queue time is not a lost worker: a burst-queued job must not be closed as
        // JOB_TIMEOUT before a worker picks it up. The worker re-derives the run
        // bound at pickup.
        const before = Date.now();
        await enqueueJob(baseArgs());

        const job = mockCreateJob.mock.calls[0][0];
        const expected = queueAllowanceMs() + deadlineMsFor(job.invocationType, job.provider);
        const deadline = Date.parse(job.deadlineAt) - before;
        expect(deadline).toBeGreaterThanOrEqual(expected);
        expect(deadline).toBeLessThan(expected + 5_000);
    });
});

// ── Fast-fail validation ──────────────────────────────────────────────

describe('enqueueJob validation', () => {
    it('rejects a removed model before creating any job', async () => {
        // Synchronously, so the caller gets an actionable 4xx instead of
        // discovering it minutes later by polling.
        mockResolveTarget.mockResolvedValue({
            modelId: 'm',
            providerId: 'bedrock',
            providerModelId: 'pm',
            region: 'us-east-1',
            status: 'removed',
        });

        await expect(enqueueJob(baseArgs())).rejects.toThrow(ModelRemovedError);
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('rejects a model this service cannot invoke before creating any job', async () => {
        mockResolveTarget.mockResolvedValue({
            modelId: 'my-model',
            providerId: 'elevenlabs',
            providerModelId: 'scribe_v2_realtime',
            region: 'us-east-1',
            status: 'active',
            unsupportedReason: 'realtime model served only over a WebSocket',
        });
        await expect(enqueueJob(baseArgs())).rejects.toMatchObject({
            name: 'ModelNotInvocableError',
            code: 'MODEL_NOT_INVOCABLE',
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('rejects a model the provider account is not entitled to before creating any job', async () => {
        // AudioShake lists its gated models as `requestAccess`. Queueing one would fail
        // at the provider once the job had started; refusing now names the real fix.
        mockResolveTarget.mockResolvedValue({
            modelId: 'audioshake/music',
            providerId: 'audioshake',
            providerModelId: 'music',
            region: '',
            status: 'active',
            access: 'request_access',
        });
        await expect(enqueueJob(baseArgs())).rejects.toMatchObject({
            name: 'ModelAccessRequiredError',
            code: 'MODEL_ACCESS_REQUIRED',
            statusCode: 422,
            message: expect.stringContaining('then run Sync models on the provider'),
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('queues a model whose access is enabled, or absent', async () => {
        for (const access of ['enabled', undefined]) {
            mockResolveTarget.mockResolvedValue({
                modelId: 'audioshake/vocals',
                providerId: 'audioshake',
                providerModelId: 'vocals',
                region: '',
                status: 'active',
                audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-separate' },
                ...(access ? { access } : {}),
            });
            await expect(
                enqueueJob(
                    baseArgs({
                        invocationType: 'audio_separation',
                        requestPayload: { request: { mode: 'audio-separate', input: {} } },
                    }),
                ),
            ).resolves.toBeDefined();
        }
    });

    it('rejects a policy violation before creating any job', async () => {
        mockValidateModelPolicy.mockImplementation(() => {
            throw Object.assign(new Error('MODEL_NOT_ALLOWED'), {
                name: 'ForbiddenError',
                code: 'MODEL_NOT_ALLOWED',
            });
        });

        await expect(enqueueJob(baseArgs())).rejects.toThrow('MODEL_NOT_ALLOWED');
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('propagates a resolution failure', async () => {
        mockResolveTarget.mockRejectedValue(
            Object.assign(new Error('not found'), { name: 'NotFoundError' }),
        );

        await expect(enqueueJob(baseArgs())).rejects.toThrow('not found');
        expect(mockCreateJob).not.toHaveBeenCalled();
    });
});

// ── AudioShake targets ────────────────────────────────────────────────

/**
 * An AudioShake separation runs every requested stem as a target of ONE task, and
 * each target is its own catalog row. The checks themselves are pinned in
 * `audioshake-targets.test.ts`; these pin that the enqueue path runs them for
 * AudioShake only, before anything is queued, and stores what they checked.
 */
describe('enqueueJob AudioShake targets', () => {
    const SEPARATE = { modelVersion: 'unversioned', mode: 'audio-separate' };

    function stemRow(providerModelId: string, overrides: Record<string, unknown> = {}) {
        return {
            modelId: `audioshake/${providerModelId}`,
            providerId: 'audioshake',
            providerModelId,
            region: '',
            status: 'active',
            access: 'enabled',
            audioAnalysis: SEPARATE,
            source: { kind: 'direct' },
            ...overrides,
        };
    }

    /** The referenced model is `audioshake/vocals`; a stem resolves to its own row. */
    function catalog(rows: Record<string, Record<string, unknown>> = {}) {
        mockResolveTarget.mockImplementation(async (ref: unknown) => {
            const id =
                typeof ref === 'object' && ref !== null && 'providerModelId' in ref
                    ? String((ref as { providerModelId: string }).providerModelId)
                    : 'vocals';
            return rows[id] ?? stemRow(id);
        });
    }

    function separation(input: Record<string, unknown>) {
        return baseArgs({
            invocationType: 'audio_separation',
            model: 'audioshake/vocals',
            requestPayload: {
                request: { mode: 'audio-separate', input: { audioUri: 's3://b/k.wav', ...input } },
                caller: { sourceService: 'pipeline-node' },
            },
        });
    }

    it('resolves each stem as its own row and stores the checked list', async () => {
        catalog();
        const before = Date.now();

        await enqueueJob(separation({ stems: ['vocals', { id: 'drums', residual: true }] }));

        // `drums` is looked up as `audioshake/drums`; `vocals` IS the referenced model.
        expect(mockResolveTarget).toHaveBeenCalledWith(
            { providerId: 'audioshake', providerModelId: 'drums' },
            ctx,
        );
        expect(mockResolveTarget).toHaveBeenCalledTimes(2);
        // The referenced model, then each stem.
        expect(mockValidateModelPolicy).toHaveBeenCalledTimes(3);
        const job = mockCreateJob.mock.calls[0][0];
        expect(job.requestPayload).toEqual({
            request: {
                mode: 'audio-separate',
                input: {
                    audioUri: 's3://b/k.wav',
                    stems: [{ id: 'vocals' }, { id: 'drums', residual: true }],
                },
            },
            caller: { sourceService: 'pipeline-node' },
        });
        // The deadline is the AudioShake loop's, so the call site passed the provider.
        const deadline = Date.parse(job.deadlineAt) - before;
        expect(deadline).toBeGreaterThanOrEqual(queueAllowanceMs() + deadlineMsFor('audio_separation', 'audioshake'));
        expect(deadline).toBeLessThan(queueAllowanceMs() + deadlineMsFor('audio_separation', 'audioshake') + 5_000);
    });

    it('refuses a gated stem before anything is queued', async () => {
        catalog({ music: stemRow('music', { access: 'request_access' }) });

        await expect(enqueueJob(separation({ stems: ['vocals', 'music'] }))).rejects.toMatchObject({
            name: 'ModelAccessRequiredError',
            message: expect.stringContaining("'audioshake/music'"),
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('does not run for another provider, whose payload is stored untouched', async () => {
        // The in-account SageMaker path ignores stems; nothing is resolved for them.
        const requestPayload = {
            request: { mode: 'audio-separate', input: { audioUri: 's3://b/k.wav', stems: ['music'] } },
        };
        mockResolveTarget.mockResolvedValue({
            modelId: 'internal/demucs',
            providerId: 'internal',
            providerModelId: 'demucs',
            region: 'us-east-1',
            status: 'active',
        });

        await enqueueJob(baseArgs({ invocationType: 'audio_separation', requestPayload }));

        expect(mockResolveTarget).toHaveBeenCalledTimes(1);
        expect(mockValidateModelPolicy).toHaveBeenCalledTimes(1);
        expect(mockCreateJob.mock.calls[0][0].requestPayload).toBe(requestPayload);
    });

    const analysisRow = (providerModelId: string, mode: string) =>
        stemRow(providerModelId, { audioAnalysis: { modelVersion: 'unversioned', mode } });

    it('queues an analysis job under its own type, with the AudioShake bound and the payload as sent', async () => {
        mockResolveTarget.mockResolvedValue(analysisRow('diarization', 'audio-diarize'));
        const requestPayload = {
            request: { mode: 'audio-diarize', input: { audioUri: 's3://b/k.wav' } },
            caller: { sourceService: 'pipeline-node' },
        };
        const before = Date.now();

        await enqueueJob(
            baseArgs({ invocationType: 'audio_diarization', model: 'audioshake/diarization', requestPayload }),
        );

        const job = mockCreateJob.mock.calls[0][0];
        expect(job.invocationType).toBe('audio_diarization');
        // One target, the referenced model: no stem is resolved and nothing is rewritten.
        expect(job.requestPayload).toBe(requestPayload);
        expect(mockResolveTarget).toHaveBeenCalledTimes(1);
        const deadline = Date.parse(job.deadlineAt) - before;
        expect(deadline).toBeGreaterThanOrEqual(queueAllowanceMs() + deadlineMsFor('audio_diarization', 'audioshake'));
        expect(deadline).toBeLessThan(queueAllowanceMs() + deadlineMsFor('audio_diarization', 'audioshake') + 5_000);
    });

    it('refuses stems on an analysis job before anything is queued', async () => {
        mockResolveTarget.mockResolvedValue(analysisRow('music_detection', 'audio-detect-music'));

        await expect(
            enqueueJob(
                baseArgs({
                    invocationType: 'music_detection',
                    model: 'audioshake/music_detection',
                    requestPayload: {
                        request: { mode: 'audio-detect-music', input: { audioUri: 's3://b/k.wav', stems: ['vocals'] } },
                    },
                }),
            ),
        ).rejects.toMatchObject({
            name: 'InvocationInputError',
            code: 'VALIDATION_ERROR',
            message: expect.stringContaining('input.stems'),
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });
});

// ── Idempotency ───────────────────────────────────────────────────────

describe('enqueueJob idempotency', () => {
    it('derives the job id from the key, so the same key is the same job', async () => {
        const a = await enqueueJob(baseArgs({ idempotencyKey: 'k-1' }));
        const b = await enqueueJob(baseArgs({ idempotencyKey: 'k-1' }));
        expect(a.jobId).toBe(b.jobId);
    });

    it('writes conditionally when a key was supplied', async () => {
        await enqueueJob(baseArgs({ idempotencyKey: 'k-1' }));
        expect(mockCreateJob.mock.calls[0][1]).toEqual({ failIfExists: true });
    });

    it('writes unconditionally for an unkeyed job', async () => {
        // The id is a fresh uuid, where a collision would be a bug rather than a
        // duplicate submission.
        await enqueueJob(baseArgs());
        expect(mockCreateJob.mock.calls[0][1]).toEqual({ failIfExists: false });
    });

    it('returns the existing job without enqueueing a second message', async () => {
        // This is the money case: a pipeline retry must not start a second billed
        // invocation of a model that may run for fifteen minutes.
        mockCreateJob.mockRejectedValue(new JobAlreadyExistsError('job-existing'));
        mockGetJob.mockResolvedValue({ jobId: 'job-existing', status: 'processing' });

        const result = await enqueueJob(baseArgs({ idempotencyKey: 'k-1' }));

        expect(result.deduplicated).toBe(true);
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('reports a deduplicated job that has FAILED as failed, with its error', async () => {
        // A Step Functions retry presents the same key after the job died. Told
        // `queued`, the caller parked on a job nothing would ever finish (test deployment).
        mockCreateJob.mockRejectedValue(new JobAlreadyExistsError('x'));
        mockGetJob.mockResolvedValue({
            jobId: 'x',
            status: 'failed',
            result: { error: { code: 'JOB_TIMEOUT', message: 'worker lost' } },
        });

        const result = await enqueueJob(baseArgs({ idempotencyKey: 'k-f' }));

        expect(result.deduplicated).toBe(true);
        expect(result.status).toBe('failed');
        expect(result.error).toEqual({ code: 'JOB_TIMEOUT', message: 'worker lost' });
        expect(mockSubmitJob).not.toHaveBeenCalled();
    });

    it('reports a deduplicated job that is still running as such, with no error', async () => {
        mockCreateJob.mockRejectedValue(new JobAlreadyExistsError('x'));
        mockGetJob.mockResolvedValue({ jobId: 'x', status: 'processing' });

        const result = await enqueueJob(baseArgs({ idempotencyKey: 'k-p' }));

        expect(result.status).toBe('processing');
        expect(result.error).toBeUndefined();
    });

    it('gives the same job id back when deduplicating', async () => {
        mockCreateJob.mockRejectedValue(new JobAlreadyExistsError('x'));
        mockGetJob.mockResolvedValue({ jobId: 'x', status: 'succeeded' });

        const first = await enqueueJob(baseArgs({ idempotencyKey: 'k-9' }));
        expect(first.statusUrl).toBe(`/v1/models/jobs/${first.jobId}`);
    });
});

// ── Enqueue failure ───────────────────────────────────────────────────

describe('enqueueJob failure handling', () => {
    it('marks the job failed and raises when the queue rejects the message', async () => {
        // The row already says `queued`. Answering 202 here would promise a job
        // nothing will ever process, and the client would poll `queued` forever.
        mockSubmitJob.mockRejectedValue(new Error('AWS.SimpleQueueService.Unavailable'));

        await expect(enqueueJob(baseArgs())).rejects.toBeInstanceOf(JobEnqueueFailedError);

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            expect.any(String),
            expect.objectContaining({ code: 'JOB_ENQUEUE_FAILED' }),
        );
    });

    it('still raises when marking the job failed also fails', async () => {
        // Two failures must not become a hang or a success.
        mockSubmitJob.mockRejectedValue(new Error('queue down'));
        mockMarkFailed.mockRejectedValue(new Error('dynamo down'));

        await expect(enqueueJob(baseArgs())).rejects.toBeInstanceOf(JobEnqueueFailedError);
    });
});

// ── Prompt version pinning ────────────────────────────────────────────

/**
 * The one place that decides WHICH queued transcription a job is.
 *
 * `mode: 'audio-transcribe'` covers two transports that share nothing, and the
 * stored type selects both the worker's processor and the job's deadline — so
 * getting this wrong does not fail loudly, it hands the job to the wrong runner.
 */
describe('effectiveInvocationType', () => {
    it('narrows a queued chat on a self-hosted SageMaker LLM to text_generation', () => {
        const qwen = {
            providerModelId: 'huggingface/Qwen/Qwen2.5-7B-Instruct#default',
            inputModalities: ['text'],
            outputModalities: ['text'],
            transport: 'internal-sagemaker',
        };
        expect(effectiveInvocationType('chat', 'chat', 'internal', qwen)).toBe('text_generation');
        expect(effectiveInvocationType('chat', undefined, 'internal', qwen)).toBe(
            'text_generation',
        );
        // A self-hosted Lambda model, and a SageMaker speech model, are not this path.
        expect(
            effectiveInvocationType('chat', 'chat', 'internal', { ...qwen, transport: 'internal-lambda' }),
        ).toBe('chat');
        expect(
            effectiveInvocationType('chat', 'chat', 'internal', {
                ...qwen,
                inputModalities: ['audio'],
            }),
        ).toBe('chat');
    });

    it('narrows a queued TwelveLabs video-analyze to the task-driving video_analysis type', () => {
        expect(effectiveInvocationType('chat', 'video-analyze', 'twelvelabs')).toBe('video_analysis');
    });

    it('narrows a queued Bedrock-hosted Pegasus to video_analysis, whatever the mode', () => {
        // One call per pickup, but the video-analysis processor is what hands it the
        // worker's deadline and re-drives a throttled call that never started.
        const pegasus = {
            providerModelId: 'twelvelabs.pegasus-1-5-v1:0',
            inputModalities: ['TEXT', 'VIDEO'],
            outputModalities: ['TEXT'],
        };
        expect(effectiveInvocationType('chat', 'video-analyze', 'bedrock', pegasus)).toBe('video_analysis');
        expect(effectiveInvocationType('chat', undefined, 'bedrock', pegasus)).toBe('video_analysis');
    });

    it('leaves any other Bedrock model, and an unknown model, on the invoke processor', () => {
        expect(
            effectiveInvocationType('chat', 'video-analyze', 'bedrock', {
                providerModelId: 'amazon.nova-pro-v1:0',
                inputModalities: ['TEXT', 'IMAGE', 'VIDEO'],
                outputModalities: ['TEXT'],
            }),
        ).toBe('chat');
        expect(effectiveInvocationType('chat', 'video-analyze', 'bedrock')).toBe('chat');
    });

    it('narrows a queued audio-transcribe on aws-transcribe to the batch type', () => {
        expect(effectiveInvocationType('chat', 'audio-transcribe', 'aws-transcribe')).toBe(
            'audio_transcription',
        );
    });

    it('narrows a queued audio-transcribe on AudioShake to the transcription type', () => {
        // An AudioShake lyric transcription is a submitted-then-polled task, so it needs
        // the processor that holds a pending job and the AudioShake deadline.
        expect(effectiveInvocationType('chat', 'audio-transcribe', 'audioshake')).toBe(
            'audio_transcription',
        );
        expect(effectiveInvocationType('chat', 'audio-separate', 'audioshake')).toBe('chat');
    });

    it.each(['fal', 'meta', 'internal'])(
        'leaves audio-transcribe on %s as chat, because it runs inside the worker',
        (providerId) => {
            // These answer through the ordinary invocation pipeline. Narrowing them
            // would route them to the Amazon Transcribe submit/poll processor, which
            // cannot invoke them at all. For `internal` this is the internal-LAMBDA
            // (Whisper) case: no transport, or internal-lambda, stays inline.
            expect(effectiveInvocationType('chat', 'audio-transcribe', providerId)).toBe('chat');
        },
    );

    it('narrows a queued internal-SAGEMAKER audio-transcribe (MOSS) to the transcription type', () => {
        // A self-hosted transcription model on a SageMaker async endpoint is
        // submit-then-poll, so it needs the SageMaker transport branch of the
        // transcription processor and the AUDIO deadline, not the inline pipeline.
        expect(
            effectiveInvocationType('chat', 'audio-transcribe', 'internal', {
                providerModelId: 'moss-transcribe-diarize-0-9b',
                transport: 'internal-sagemaker',
            }),
        ).toBe('audio_transcription');
    });

    it('leaves an internal-LAMBDA audio-transcribe as chat even with the model in hand', () => {
        expect(
            effectiveInvocationType('chat', 'audio-transcribe', 'internal', {
                providerModelId: 'whisper-small-onnx',
                transport: 'internal-lambda',
            }),
        ).toBe('chat');
    });

    it('leaves a type the route already narrowed untouched', () => {
        expect(
            effectiveInvocationType('audio_separation', 'audio-separate', 'internal'),
        ).toBe('audio_separation');
        expect(effectiveInvocationType('image_generation', undefined, 'bedrock')).toBe(
            'image_generation',
        );
    });

    it('does not narrow a non-transcribe mode on aws-transcribe', () => {
        expect(effectiveInvocationType('chat', 'chat', 'aws-transcribe')).toBe('chat');
    });
});

describe('enqueueJob prompt pinning', () => {
    it('pins the resolved version where the invoke worker reads it', async () => {
        // A label resolves at compile time. The route compiles now, the worker
        // compiles minutes later; if the prompt is republished in between, the
        // worker would execute a version nothing had checked. The invoke route
        // stores `{ request, caller }` and its worker runs `stored.request`, so
        // the pin has to land INSIDE `request`; at the top level it was never read.
        mockResolvePrompt.mockResolvedValue({ version: '1.4.0', promptId: 'p-1' });
        const prompt = {
            type: 'prompt_service',
            promptRef: { promptId: 'p-1', label: 'production' },
            variables: { a: 1 },
        };

        await enqueueJob(
            baseArgs({
                requestPayload: { request: { input: {}, prompt }, caller: {} },
                prompt,
            }),
        );

        const stored = mockCreateJob.mock.calls[0][0].requestPayload as {
            request: { prompt: { promptRef: Record<string, unknown>; variables: unknown } };
            caller: unknown;
            prompt?: unknown;
        };
        expect(stored.request.prompt.promptRef).toEqual({ promptId: 'p-1', version: '1.4.0' });
        expect(stored.request.prompt.variables).toEqual({ a: 1 });
        expect(stored.caller).toEqual({});
        expect(stored.prompt).toBeUndefined();
        // The person behind the submit is forwarded on the compile.
        expect(mockResolvePrompt).toHaveBeenCalledWith(prompt, ctx);
    });

    it('pins at the top level for a flat payload and leaves a draft unpinned', async () => {
        mockResolvePrompt.mockResolvedValue({ version: '2.0.0', promptId: 'p-1' });
        await enqueueJob(
            baseArgs({
                requestPayload: { input: {} },
                prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1', range: '^2' } },
            }),
        );
        const flat = mockCreateJob.mock.calls[0][0].requestPayload as {
            prompt: { promptRef: Record<string, unknown> };
        };
        expect(flat.prompt.promptRef).toEqual({ promptId: 'p-1', version: '2.0.0' });

        mockCreateJob.mockClear();
        await enqueueJob(
            baseArgs({
                requestPayload: { input: {} },
                prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1', draft: true } },
            }),
        );
        // A draft is the draft at run time by design (a test run), and is still
        // compiled now so a broken draft fails before a job exists.
        expect(mockResolvePrompt).toHaveBeenCalledTimes(2);
        expect(mockCreateJob.mock.calls[0][0].requestPayload).toEqual({ input: {} });
    });

    it('fails fast on a prompt error rather than queueing a doomed job', async () => {
        mockResolvePrompt.mockRejectedValue(
            Object.assign(new Error('slot missing'), { name: 'PromptSlotError' }),
        );

        await expect(
            enqueueJob(
                baseArgs({
                    prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1' }, variables: {} },
                }),
            ),
        ).rejects.toThrow('slot missing');
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('does not compile when no prompt was referenced', async () => {
        await enqueueJob(baseArgs());
        expect(mockResolvePrompt).not.toHaveBeenCalled();
    });
});

// ── Segmentation (SAM 3 on sam-async) ───────────────────────────────

describe('enqueueJob for /segment', () => {
    const segmentArgs = () =>
        baseArgs({
            invocationType: 'image_segmentation' as const,
            requestPayload: { image: { kind: 'asset', assetId: 'a-1' } },
        });

    it('refuses a model that does not declare segment before any job exists', async () => {
        await expect(enqueueJob(segmentArgs())).rejects.toMatchObject({
            code: 'CAPABILITY_NOT_DECLARED',
            statusCode: 422,
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('queues a job for a segmentation model with the SageMaker deadline', async () => {
        mockResolveTarget.mockResolvedValue({
            modelId: 'huggingface/facebook/sam3#default',
            providerId: 'internal',
            providerModelId: 'huggingface/facebook/sam3#default',
            region: '',
            status: 'active',
            transport: 'internal-sagemaker',
            capabilities: ['segment'],
            segmentation: {
                task: 'image-segmentation',
                family: 'sam2',
                prompts: ['box', 'point', 'auto'],
                maxInstances: 100,
                modelVersion: 'x',
            },
        });
        const result = await enqueueJob(segmentArgs());
        expect(result.status).toBe('queued');
        const job = mockCreateJob.mock.calls[0][0];
        expect(job.invocationType).toBe('image_segmentation');
        expect(new Date(job.deadlineAt).getTime() - Date.now()).toBeGreaterThan(
            deadlineMsFor('chat', 'internal'),
        );
    });

    it('refuses a prompt the model does not take before any job exists', async () => {
        mockResolveTarget.mockResolvedValue({
            modelId: 'huggingface/facebook/sam2.1-hiera-large#default',
            providerId: 'internal',
            providerModelId: 'huggingface/facebook/sam2.1-hiera-large#default',
            region: '',
            status: 'active',
            transport: 'internal-sagemaker',
            capabilities: ['segment'],
            segmentation: {
                task: 'image-segmentation',
                family: 'sam2',
                prompts: ['box', 'point', 'auto'],
                maxInstances: 100,
                modelVersion: 'x',
            },
        });
        await expect(
            enqueueJob(
                baseArgs({
                    invocationType: 'image_segmentation' as const,
                    requestPayload: { image: { kind: 'asset', assetId: 'a-1' }, text: 'dog' },
                }),
            ),
        ).rejects.toMatchObject({ code: 'VALIDATION_ERROR', statusCode: 422 });
        expect(mockCreateJob).not.toHaveBeenCalled();
    });
});

// ── Upscaling (SeedVR2 on seedvr-async) ─────────────────────────────

describe('enqueueJob for /upscale', () => {
    const upscaleArgs = (payload: Record<string, unknown> = {}) =>
        baseArgs({
            invocationType: 'media_upscale' as const,
            requestPayload: {
                task: 'video-upscale',
                video: { kind: 'asset', assetId: 'a-1' },
                options: { scale: 2 },
                ...payload,
            },
        });
    const declared = (upscale: Record<string, unknown> = {}) =>
        mockResolveTarget.mockResolvedValue({
            modelId: 'huggingface/Comfy-Org/SeedVR2#3b',
            providerId: 'internal',
            providerModelId: 'huggingface/Comfy-Org/SeedVR2#3b',
            region: '',
            status: 'active',
            transport: 'internal-sagemaker',
            capabilities: ['upscale'],
            upscale: {
                family: 'seedvr2',
                tasks: ['video-upscale', 'image-upscale'],
                maxFrames: 240,
                maxScale: 4,
                modelVersion: 'x',
                ...upscale,
            },
        });

    it('refuses a model that does not declare upscale before any job exists', async () => {
        await expect(enqueueJob(upscaleArgs())).rejects.toMatchObject({
            code: 'CAPABILITY_NOT_DECLARED',
            statusCode: 422,
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('queues a job for an upscale model with the SageMaker deadline', async () => {
        declared();
        const result = await enqueueJob(upscaleArgs());
        expect(result.status).toBe('queued');
        const job = mockCreateJob.mock.calls[0][0];
        expect(job.invocationType).toBe('media_upscale');
        expect(new Date(job.deadlineAt).getTime() - Date.now()).toBeGreaterThan(
            deadlineMsFor('chat', 'internal'),
        );
    });

    it.each([
        [{ options: {} }, 'exactly one'],
        [{ options: { scale: 2, resolution: 1080 } }, 'exactly one'],
        [{ options: { scale: 2, steps: 4 } }, 'not supported'],
        [{ image: { kind: 'url', url: 'https://x/y.png' } }, 'does not belong'],
        [{ video: undefined }, 'input.video is required'],
    ])('refuses a request outside the contract (%j)', async (payload, message) => {
        declared();
        await expect(enqueueJob(upscaleArgs(payload))).rejects.toMatchObject({
            code: 'VALIDATION_ERROR',
            statusCode: 422,
            message: expect.stringContaining(message),
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
    });

    it('refuses a task or a factor the model does not serve', async () => {
        declared({ tasks: ['image-upscale'] });
        await expect(enqueueJob(upscaleArgs())).rejects.toMatchObject({ statusCode: 422 });
        declared({ maxScale: 2 });
        await expect(enqueueJob(upscaleArgs({ options: { scale: 3 } }))).rejects.toMatchObject({
            statusCode: 422,
        });
        expect(mockCreateJob).not.toHaveBeenCalled();
    });
});
