/**
 * Wiring tests for the audio-analysis invocation types (audio-intelligence A5).
 *
 * These three facts are load-bearing together, and each was a review finding:
 *
 * 1. **The enqueue path must map the audio modes to their own `InvocationType`.**
 *    Every other mode is stored as `chat`, which is fine because the worker re-reads
 *    the mode — but the audio modes' PROCESSOR and DEADLINE are both selected by
 *    this value. Left as `chat`, a healthy 20-minute separation is declared dead at
 *    15 by the sweeper and its pipeline failed while the endpoint keeps running.
 * 2. **The deadline must come from the poll bound, not the Lambda ceiling.**
 * 3. **A processor must exist for each type**, or the runner reports a caller error
 *    for a job the API accepted.
 *
 * Plus one AudioShake fact: the separation processor declares the unit its provider
 * bills in. Declaring `computeSeconds` for an AudioShake job would report a
 * credit-priced task as unpriced however an operator set its rate.
 *
 * And the AudioShake analysis modes (diarization, music detection and music
 * identification): their own types, their own processors, the AudioShake bound, and
 * a refusal for any other provider — no in-account model serves them.
 */

import { beforeEach, describe, it, expect, vi } from 'vitest';

const { processAudioAnalysis, processAudioShakeAnalysis, priceJob, processTranscription, invokeInternalFunction } =
    vi.hoisted(() => ({
        processAudioAnalysis: vi.fn(),
        processAudioShakeAnalysis: vi.fn(),
        priceJob: vi.fn(),
        processTranscription: vi.fn(),
        invokeInternalFunction: vi.fn(),
    }));
vi.mock('../../workers/async-job-worker/audio-processor.js', () => ({ processAudioAnalysis }));
vi.mock('../../workers/async-job-worker/audioshake-task.js', () => ({ processAudioShakeAnalysis }));
vi.mock('../../workers/async-job-worker/price-job.js', () => ({ priceJob }));
vi.mock('../../workers/async-job-worker/processors/transcribe.js', () => ({ processTranscription }));
vi.mock('../../infra/internal-lambda.js', () => ({
    invokeInternalFunction,
    invokeInternalFunctionMeasured: async (key: string, request: unknown) => ({
        payload: await invokeInternalFunction(key, request),
    }),
    transportKey: (provider: string, model: string) => `${provider}/${model}`,
}));

import { invocationTypeForMode } from '../../api/routes/invoke.js';
import {
    AUDIO_MAX_POLL_ATTEMPTS,
    AUDIO_REQUEUE_DELAY_SECONDS,
    AUDIOSHAKE_MAX_POLL_ATTEMPTS,
    AUDIOSHAKE_REQUEUE_DELAY_SECONDS,
    WORKER_MAX_RUNTIME_MS,
    deadlineMsFor,
} from '../../domain/job-deadlines.js';
import { PROCESSORS } from '../../workers/async-job-worker/processors/index.js';

/** The AudioShake analysis modes, the type each is recorded as, and its model. */
const ANALYSIS = [
    ['audio-diarize', 'audio_diarization', 'diarization'],
    ['audio-detect-music', 'music_detection', 'music_detection'],
    ['audio-identify-music', 'music_identification', 'music_identification'],
] as const;

describe('invocationTypeForMode', () => {
    it('maps the audio modes to their own types', () => {
        expect(invocationTypeForMode('audio-separate')).toBe('audio_separation');
        expect(invocationTypeForMode('audio-structure')).toBe('audio_structure');
    });

    it.each(ANALYSIS)('maps %s to %s, so its processor and deadline are its own', (mode, type) => {
        expect(invocationTypeForMode(mode)).toBe(type);
    });

    it('leaves every other mode as chat — the shape of the entry point', () => {
        for (const mode of [
            'chat',
            'image-generate',
            'image-process',
            'audio-transcribe',
            'video-analyze',
            'custom',
        ]) {
            expect(invocationTypeForMode(mode)).toBe('chat');
        }
    });
});

describe('deadlineMsFor', () => {
    it('derives the audio deadline from the poll bound, not the Lambda ceiling', () => {
        const expected = AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000;
        for (const type of ['audio_separation', 'audio_structure'] as const) {
            const deadline = deadlineMsFor(type);
            expect(deadline).toBeGreaterThan(expected);
            // Emphatically NOT the worker ceiling: a separation legitimately outlives it.
            expect(deadline).toBeGreaterThan(WORKER_MAX_RUNTIME_MS * 2);
        }
    });

    it('leaves synchronous-shaped types on the worker ceiling', () => {
        expect(deadlineMsFor('chat')).toBeLessThan(deadlineMsFor('audio_separation'));
    });

    it.each(ANALYSIS)("gives an AudioShake %s job (%s) the AudioShake poll bound", (_mode, type) => {
        const loopMs = AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000;
        expect(deadlineMsFor(type, 'audioshake')).toBe(deadlineMsFor('audio_separation', 'audioshake'));
        expect(deadlineMsFor(type, 'audioshake')).toBeGreaterThan(loopMs);
    });
});

describe('the processor registry', () => {
    it('has a processor for each audio type the enqueue path can produce', () => {
        expect(PROCESSORS.audio_separation).toBeDefined();
        expect(PROCESSORS.audio_structure).toBeDefined();
    });

    it('keeps them distinct, so per-capability cost stays separable', () => {
        expect(PROCESSORS.audio_separation).not.toBe(PROCESSORS.audio_structure);
    });

    it.each([
        ['audioshake', ['credits']],
        ['internal', ['computeSeconds']],
    ])('prices a finished %s separation by %j', async (provider, expected) => {
        const usage =
            provider === 'audioshake' ? { credits: 3, audioSeconds: 150 } : { computeSeconds: 120 };
        processAudioAnalysis.mockResolvedValueOnce({
            outcome: 'done',
            result: { resultUri: 's3://b/result.json' },
            usage,
            providerInvocations: [],
        });
        priceJob.mockResolvedValueOnce({ totalCost: null, currency: 'USD' });

        await PROCESSORS.audio_separation!.run(
            { jobId: 'j-1', tenantId: 't-1', provider, providerModelId: 'vocals' } as never,
            { remainingMs: 60_000, providerInvocations: [], pollAttempts: 2 },
        );

        expect(priceJob).toHaveBeenLastCalledWith(expect.objectContaining({ provider }), usage, {
            expected,
        });
    });

    it("hands the processor the pickup's budget and a mid-pickup handle writer", async () => {
        // The AudioShake branch stops its stem copies short of the Lambda's end and saves
        // each task id the moment AudioShake accepts it; without these it can do neither.
        processAudioAnalysis.mockResolvedValueOnce({
            outcome: 'pending',
            providerInvocations: [],
            requeueDelaySeconds: 20,
        });

        await PROCESSORS.audio_separation!.run(
            { jobId: 'j-1', tenantId: 't-1', provider: 'audioshake', providerModelId: 'vocals' } as never,
            { remainingMs: 61_000, providerInvocations: [], pollAttempts: 0 },
        );

        expect(processAudioAnalysis).toHaveBeenLastCalledWith(
            expect.anything(),
            [],
            0,
            'audio-separate',
            { remainingMs: 61_000, persistHandles: expect.any(Function) },
        );
    });
});

describe('the AudioShake analysis processors', () => {
    beforeEach(() => vi.clearAllMocks());

    const payload = (type: string, provider = 'audioshake', providerModelId = 'diarization') =>
        ({ jobId: 'j-1', tenantId: 't-1', provider, providerModelId, invocationType: type }) as never;

    it('has one for each analysis type, distinct from each other and from separation', () => {
        const processors = ANALYSIS.map(([, type]) => PROCESSORS[type]);
        for (const processor of processors) expect(processor).toBeDefined();
        expect(new Set([...processors, PROCESSORS.audio_separation]).size).toBe(4);
    });

    it.each(ANALYSIS)(
        "hands %s to the AudioShake task with the pickup's budget, a handle writer and its own mode",
        async (mode, type, model) => {
            processAudioShakeAnalysis.mockResolvedValueOnce({
                outcome: 'pending',
                providerInvocations: [{ itemIndex: 0 }],
                requeueDelaySeconds: 20,
            });

            const outcome = await PROCESSORS[type]!.run(payload(type, 'audioshake', model), {
                remainingMs: 61_000,
                providerInvocations: [],
                pollAttempts: 3,
            });

            expect(processAudioShakeAnalysis).toHaveBeenLastCalledWith(
                expect.objectContaining({ providerModelId: model }),
                [],
                3,
                { remainingMs: 61_000, persistHandles: expect.any(Function) },
                mode,
            );
            expect(outcome).toEqual({
                outcome: 'pending',
                providerInvocations: [{ itemIndex: 0 }],
                requeueDelaySeconds: 20,
            });
        },
    );

    it('prices a finished analysis by the credits AudioShake reported', async () => {
        const usage = { credits: 0.4, audioSeconds: 183 };
        const result = { resultUri: 's3://b/result.json', summary: { segmentCount: 2 } };
        processAudioShakeAnalysis.mockResolvedValueOnce({
            outcome: 'done',
            result,
            usage,
            providerInvocations: [{ itemIndex: 0, status: 'Completed' }],
        });
        priceJob.mockResolvedValueOnce({ totalCost: 0.02, currency: 'USD' });

        const outcome = await PROCESSORS.music_detection!.run(
            payload('music_detection', 'audioshake', 'music_detection'),
            { remainingMs: 60_000, providerInvocations: [], pollAttempts: 2 },
        );

        expect(priceJob).toHaveBeenLastCalledWith(expect.objectContaining({ provider: 'audioshake' }), usage, {
            expected: ['credits'],
        });
        expect(outcome).toEqual(
            expect.objectContaining({
                outcome: 'done',
                result,
                usage,
                cost: { totalCost: 0.02, currency: 'USD' },
                providerInvocations: [{ itemIndex: 0, status: 'Completed' }],
            }),
        );
    });

    it.each(ANALYSIS)(
        'refuses %s on any other provider as not invocable, without calling anything',
        async (mode, type) => {
            const error = await PROCESSORS[type]!.run(payload(type, 'internal', 'audio-stub-echo'), {
                remainingMs: 60_000,
                providerInvocations: [],
                pollAttempts: 0,
            }).catch((e: unknown) => e);

            expect(error).toMatchObject({ name: 'ModelNotInvocableError', code: 'MODEL_NOT_INVOCABLE', statusCode: 422 });
            expect((error as Error).message).toContain("'internal/audio-stub-echo'");
            expect((error as Error).message).toContain(`mode '${mode}' is served only by AudioShake`);
            expect(processAudioShakeAnalysis).not.toHaveBeenCalled();
            expect(priceJob).not.toHaveBeenCalled();
        },
    );
});

describe('transcription and alignment: one type, two transports, picked by the job provider', () => {
    beforeEach(() => vi.clearAllMocks());

    const payload = (type: string, provider: string, providerModelId: string) =>
        ({
            jobId: 'j-1',
            tenantId: 't-1',
            provider,
            providerModelId,
            invocationType: type,
            requestPayload: {
                request: { mode: 'audio-align', input: { audioUri: 's3://b/a.wav', transcript: 'la la' } },
            },
        }) as never;
    const ctx = { remainingMs: 61_000, providerInvocations: [], pollAttempts: 1 };
    const pending = { outcome: 'pending', providerInvocations: [{ itemIndex: 0 }], requeueDelaySeconds: 20 };

    it.each([
        ['audio_transcription', 'transcription', 'audio-transcribe'],
        ['audio_alignment', 'alignment', 'audio-align'],
    ] as const)('hands an AudioShake %s job to the AudioShake task as %s', async (type, model, mode) => {
        processAudioShakeAnalysis.mockResolvedValueOnce(pending);

        const outcome = await PROCESSORS[type]!.run(payload(type, 'audioshake', model), ctx);

        expect(processAudioShakeAnalysis).toHaveBeenLastCalledWith(
            expect.objectContaining({ provider: 'audioshake', providerModelId: model }),
            [],
            1,
            { remainingMs: 61_000, persistHandles: expect.any(Function) },
            mode,
        );
        expect(outcome).toEqual(pending);
        expect(processTranscription).not.toHaveBeenCalled();
        expect(invokeInternalFunction).not.toHaveBeenCalled();
    });

    it('keeps Amazon Transcribe on the batch processor', async () => {
        processTranscription.mockResolvedValueOnce(pending);
        await PROCESSORS.audio_transcription!.run(payload('audio_transcription', 'aws-transcribe', 'batch'), ctx);
        expect(processTranscription).toHaveBeenCalledTimes(1);
        expect(processAudioShakeAnalysis).not.toHaveBeenCalled();
    });

    it('keeps the in-account aligner on its one synchronous call', async () => {
        invokeInternalFunction.mockResolvedValueOnce({ task: 'align', words: [] });
        const outcome = await PROCESSORS.audio_alignment!.run(
            payload('audio_alignment', 'internal', 'wav2vec2-align-en-onnx'),
            ctx,
        );
        expect(invokeInternalFunction).toHaveBeenCalledWith('internal/wav2vec2-align-en-onnx', {
            audioUri: 's3://b/a.wav',
            transcript: 'la la',
        });
        expect(outcome).toEqual(expect.objectContaining({ outcome: 'done', result: { task: 'align', words: [] } }));
        expect(processAudioShakeAnalysis).not.toHaveBeenCalled();
    });
});
