/**
 * Tests for the batch-transcription processor.
 *
 * This processor is what replaced `POST /models/transcribe` + `GET
 * /models/transcribe/{jobId}`, so the behaviour under test is the lifecycle those
 * two routes used to span, now inside one queued job:
 *
 * - the first pickup submits to Amazon Transcribe and returns `pending`,
 *   persisting the job NAME as the provider handle;
 * - later pickups poll and stay `pending` until Transcribe answers;
 * - a completed job returns the SAME envelope the inline `/invoke` path returns,
 *   which is what lets one reader node serve both transports;
 * - the poll bound is a bound, not a timeout guess, and the job's own deadline is
 *   derived from the same number so the two cannot drift;
 * - a redelivery never resubmits, because the persisted handle is polled instead.
 *   That is the double-billing guard: `StartTranscriptionJob` has no client token.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';

const startTranscriptionJob = vi.hoisted(() => vi.fn());
const getTranscriptionJobResult = vi.hoisted(() => vi.fn());

vi.mock('../../infra/transcribe-jobs.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/transcribe-jobs.js')>()),
    startTranscriptionJob,
    getTranscriptionJobResult,
}));

const { TRANSCRIBE_MAX_POLL_ATTEMPTS, TRANSCRIBE_REQUEUE_DELAY_SECONDS } = await import(
    '../../domain/job-deadlines.js'
);
const { processTranscription } = await import(
    '../../workers/async-job-worker/processors/transcribe.js'
);
const { TranscriptionError } = await import('../../infra/transcription-adapters.js');
const { _setTaskClock, _resetTaskClock } = await import(
    '../../workers/async-job-worker/provider-task.js'
);

const JOB_NAME = 'mltx.dC0x.0123456789abcdef0123456789abcdef';

function payload(overrides: Record<string, unknown> = {}): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'default-transcribe-async',
        aliasId: 'default-transcribe-async',
        routeIndex: 0,
        provider: 'aws-transcribe',
        providerModelId: 'batch',
        region: 'us-east-1',
        invocationType: 'audio_transcription',
        requestPayload: {
            request: {
                mode: 'audio-transcribe',
                input: {
                    audioS3Uri: 's3://bucket/tenant/t-1/proxy.mp3',
                    language: 'en-US',
                },
                metadata: { executionId: 'e-1', instanceId: 'n-1' },
            },
        },
        ...overrides,
    } as unknown as HydratedJobPayload;
}

function handle(status: ProviderInvocationHandle['status'] = 'InProgress'): ProviderInvocationHandle {
    return {
        itemIndex: 0,
        itemId: JOB_NAME,
        invocationArn: JOB_NAME,
        outputS3Uri: '',
        status,
    };
}

const TRANSCRIPT = {
    text: 'Northwind reports growth.',
    language: 'en-US',
    durationSeconds: 6.02,
    segments: [
        {
            timeRange: {
                startTime: { value: 0, rate: 1 },
                duration: { value: 1.6, rate: 1 },
            },
            text: 'Northwind reports growth.',
            speaker: 'spk_0',
            confidence: 0.91,
        },
    ],
};

beforeEach(() => {
    startTranscriptionJob.mockReset();
    getTranscriptionJobResult.mockReset();
    // The first pickup now waits inline; by default Transcribe is still working.
    getTranscriptionJobResult.mockResolvedValue({ jobId: JOB_NAME, status: 'processing' });
    let now = 1_000_000;
    _setTaskClock(
        async (ms) => {
            now += ms;
        },
        () => now,
    );
});
afterEach(() => _resetTaskClock());

describe('first pickup', () => {
    it('submits the job and parks, persisting the Transcribe job name', async () => {
        startTranscriptionJob.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'processing',
            region: 'us-east-1',
        });

        const outcome = await processTranscription(payload(), [], 0);

        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome !== 'pending') throw new Error('unreachable');
        expect(outcome.providerInvocations[0].invocationArn).toBe(JOB_NAME);
        expect(outcome.requeueDelaySeconds).toBe(TRANSCRIBE_REQUEUE_DELAY_SECONDS);

        // The caller's execution/instance pair is forwarded, because it is what makes
        // the job NAME deterministic — Transcribe's only idempotency control.
        const [input, opts] = startTranscriptionJob.mock.calls[0];
        expect(input.audioS3Uri).toBe('s3://bucket/tenant/t-1/proxy.mp3');
        expect(input.language).toBe('en-US');
        expect(opts.tenantId).toBe('t-1');
        expect(opts.caller).toEqual({ executionId: 'e-1', instanceId: 'n-1' });
    });

    it('forwards a diarization request to the Transcribe job', async () => {
        startTranscriptionJob.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'processing',
            region: 'us-east-1',
        });
        await processTranscription(
            payload({
                requestPayload: {
                    request: {
                        mode: 'audio-transcribe',
                        input: {
                            audioS3Uri: 's3://bucket/tenant/t-1/proxy.mp3',
                            language: 'en-US',
                            diarize: true,
                            maxSpeakers: 8,
                        },
                    },
                },
            }),
            [],
            0,
        );
        const [input] = startTranscriptionJob.mock.calls[0];
        expect(input).toMatchObject({ diarize: true, maxSpeakers: 8 });
    });

    it('seeds idempotency from the job id when the caller sent no ids', async () => {
        // Without a seed the name would be random per attempt, so a redelivery
        // between submitting and persisting the handle would start a second billable
        // job. `jobId` is stable across redeliveries, which is all the seed needs.
        startTranscriptionJob.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'processing',
            region: 'us-east-1',
        });

        await processTranscription(
            payload({
                requestPayload: {
                    request: {
                        mode: 'audio-transcribe',
                        input: { audioS3Uri: 's3://b/a.mp3', language: 'en-US' },
                    },
                },
            }),
            [],
            0,
        );

        const [, opts] = startTranscriptionJob.mock.calls[0];
        expect(opts.caller).toEqual({ instanceId: 'job-1', executionId: 'job-1' });
    });

    it('refuses a request with no S3 URI, naming why a URL cannot substitute', async () => {
        await expect(
            processTranscription(
                payload({
                    requestPayload: {
                        request: {
                            mode: 'audio-transcribe',
                            input: { audioUrl: 'https://x/y.mp3', language: 'en-US' },
                        },
                    },
                }),
                [],
                0,
            ),
        ).rejects.toThrow(/audioS3Uri/);
        expect(startTranscriptionJob).not.toHaveBeenCalled();
    });

    it('refuses a request with no language rather than letting Transcribe auto-detect', async () => {
        // Auto-identification makes Transcribe emit a different event, so the
        // transcript would succeed while nothing observed it.
        await expect(
            processTranscription(
                payload({
                    requestPayload: {
                        request: {
                            mode: 'audio-transcribe',
                            input: { audioS3Uri: 's3://b/a.mp3' },
                        },
                    },
                }),
                [],
                0,
            ),
        ).rejects.toThrow(/language/);
        expect(startTranscriptionJob).not.toHaveBeenCalled();
    });
});

describe('inline wait and backpressure', () => {
    it('a short clip finishes in the submitting pickup, the job name saved first', async () => {
        startTranscriptionJob.mockResolvedValue({ jobId: JOB_NAME, status: 'processing', region: 'us-east-1' });
        getTranscriptionJobResult
            .mockResolvedValueOnce({ jobId: JOB_NAME, status: 'processing' })
            .mockResolvedValue({ jobId: JOB_NAME, status: 'completed', output: TRANSCRIPT, audioSeconds: 6.02 });
        const persisted: unknown[][] = [];
        const outcome = await processTranscription(payload(), [], 0, {
            remainingMs: 14 * 60_000,
            persistHandles: async (h) => {
                persisted.push(h);
            },
        });
        expect(outcome.outcome).toBe('done');
        expect(persisted[0]).toEqual([expect.objectContaining({ invocationArn: JOB_NAME })]);
        expect(startTranscriptionJob).toHaveBeenCalledOnce();
    });

    it('a throttled submit parks instead of failing the job', async () => {
        startTranscriptionJob.mockRejectedValue(
            new TranscriptionError('Amazon Transcribe StartTranscriptionJob failed: Rate exceeded', {
                statusCode: 503,
                retryable: true,
            }),
        );
        const outcome = await processTranscription(payload(), [], 0);
        expect(outcome).toMatchObject({ outcome: 'pending', providerInvocations: [] });
    });

    it('a throttled read keeps the job name and parks', async () => {
        getTranscriptionJobResult.mockRejectedValue(
            new TranscriptionError('GetTranscriptionJob failed: Rate exceeded', { statusCode: 503, retryable: true }),
        );
        const outcome = await processTranscription(payload(), [handle()], 3);
        expect(outcome).toMatchObject({ outcome: 'pending' });
        if (outcome.outcome === 'pending') expect(outcome.providerInvocations[0].invocationArn).toBe(JOB_NAME);
    });
});

describe('later pickups', () => {
    it('polls the persisted job name instead of resubmitting', async () => {
        getTranscriptionJobResult.mockResolvedValue({ jobId: JOB_NAME, status: 'processing' });

        const outcome = await processTranscription(payload(), [handle()], 1);

        expect(outcome.outcome).toBe('pending');
        expect(startTranscriptionJob).not.toHaveBeenCalled();
        expect(getTranscriptionJobResult).toHaveBeenCalledWith(JOB_NAME, { tenantId: 't-1' });
    });

    it('returns the same envelope the inline path returns when the job completes', async () => {
        getTranscriptionJobResult.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'completed',
            output: TRANSCRIPT,
            audioSeconds: 6.02,
        });

        const outcome = await processTranscription(payload(), [handle()], 2);

        expect(outcome.outcome).toBe('done');
        if (outcome.outcome !== 'done') throw new Error('unreachable');
        const output = (outcome.result as { output: Record<string, unknown> }).output;
        expect(output.text).toBe('Northwind reports growth.');
        expect(output.language).toBe('en-US');
        expect(output.segments).toHaveLength(1);
        // Billed per second of audio, and NO token fields: `inputTokens: 0` would read
        // as a measurement and price a real charge at exactly zero.
        expect(outcome.usage).toEqual({ audioSeconds: 6.02 });
        expect(outcome.usage).not.toHaveProperty('inputTokens');
        expect(outcome.providerInvocations[0].status).toBe('Completed');
    });

    it('leaves the cost explicitly unknown when Transcribe reported no duration', async () => {
        getTranscriptionJobResult.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'completed',
            output: TRANSCRIPT,
        });

        const outcome = await processTranscription(payload(), [handle()], 2);

        if (outcome.outcome !== 'done') throw new Error('unreachable');
        // Absent, not zero: an unreported duration means the amount is unknown.
        expect(outcome.usage).toEqual({});
    });

    it('fails the job with the provider reason when Transcribe reports failure', async () => {
        getTranscriptionJobResult.mockResolvedValue({
            jobId: JOB_NAME,
            status: 'failed',
            failureReason: 'The media format is not valid.',
        });

        await expect(processTranscription(payload(), [handle()], 1)).rejects.toThrow(
            /The media format is not valid\./,
        );
    });

    it('fails rather than polling forever once the bound is reached', async () => {
        getTranscriptionJobResult.mockResolvedValue({ jobId: JOB_NAME, status: 'processing' });

        await expect(
            processTranscription(payload(), [handle()], TRANSCRIBE_MAX_POLL_ATTEMPTS),
        ).rejects.toThrow(TranscriptionError);
    });

    it('does not poll to the deadline when the job vanished from Transcribe', async () => {
        // `null` is not "still running": polling it until the deadline would report a
        // wiring fault as a slow transcription.
        getTranscriptionJobResult.mockResolvedValue(null);

        await expect(processTranscription(payload(), [handle()], 1)).rejects.toThrow(
            /no longer known to Amazon Transcribe/,
        );
    });

    it('fails clearly if a completed job carries no transcript', async () => {
        getTranscriptionJobResult.mockResolvedValue({ jobId: JOB_NAME, status: 'completed' });

        await expect(processTranscription(payload(), [handle()], 1)).rejects.toThrow(
            /without a transcript/,
        );
    });
});
