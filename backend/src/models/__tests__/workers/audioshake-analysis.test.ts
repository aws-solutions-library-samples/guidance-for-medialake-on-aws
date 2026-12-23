/**
 * AudioShake analysis — diarization, music detection and music identification — as a
 * resumable job (`processAudioShakeAnalysis` in `audioshake-task.ts`) and the pure
 * normalisers behind it (`audioshake-results.ts`), driven against the in-memory fakes
 * the separation suite uses (`audioshake-fakes.ts`). No network and no AWS.
 *
 * What is pinned is what a regression would cost. The result document is a contract:
 * the analysis collect nodes read exactly its field names and shapes, so a renamed key
 * or a reordered block strands them. A second submit is a second charge. A region or
 * stem list silently ignored bills minutes the caller asked to skip, or returns a
 * result that ignored what was asked. A merged region list over 200 is refused by the
 * very next request it feeds. A URL in a log line or a stored error is a credential.
 *
 */

import fc from 'fast-check';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const { logged, resolveKeyedProviderCredentials, getProviderModel, mintJobCallback } = vi.hoisted(() => ({
    logged: [] as { level: string; args: unknown[] }[],
    resolveKeyedProviderCredentials: vi.fn(),
    getProviderModel: vi.fn(),
    mintJobCallback: vi.fn(),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        debug = (...args: unknown[]) => logged.push({ level: 'debug', args });
        info = (...args: unknown[]) => logged.push({ level: 'info', args });
        warn = (...args: unknown[]) => logged.push({ level: 'warn', args });
        error = (...args: unknown[]) => logged.push({ level: 'error', args });
    },
}));
vi.mock('../../application/provider-credentials.js', () => ({
    resolveKeyedProviderCredentials: (...args: unknown[]) => resolveKeyedProviderCredentials(...args),
}));
vi.mock('../../infra/catalog-repository.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/catalog-repository.js')>()),
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
}));
vi.mock('../../infra/webhook-callbacks.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/webhook-callbacks.js')>()),
    mintJobCallback: (...args: unknown[]) => mintJobCallback(...args),
}));

import { CheckedInvokeRequestSchema } from '../../api/models.js';
import { AUDIOSHAKE_MAX_POLL_ATTEMPTS, AUDIOSHAKE_REQUEUE_DELAY_SECONDS } from '../../domain/job-deadlines.js';
import {
    AudioShakeApiError,
    _resetAudioShakeFetchFn,
    _resetAudioShakePresignFn,
    _setAudioShakePresignFn,
} from '../../infra/audioshake-client.js';
import { _resetStreamCopyFetchFn } from '../../infra/s3-stream-copy.js';
import { StreamTransferError, _resetStreamUploadS3Client } from '../../infra/s3-stream-upload.js';
import { _resetWavS3Client } from '../../infra/wav-pcm.js';
import {
    MAX_MUSIC_REGIONS,
    MUSIC_DETECTION_INTERVAL_SECONDS,
    mergeMusicRegions,
    normaliseAudioShakeAnalysis,
    type AudioShakeAnalysisMode as AllAnalysisModes,
} from '../../workers/async-job-worker/audioshake-results.js';
import {
    AUDIOSHAKE_RESULT_MAX_BYTES,
    AUDIOSHAKE_TAIL_RESERVE_MS,
    _resetAudioShakeTaskClock,
    _resetAudioShakeTaskS3Client,
    _setAudioShakeTaskClock,
    processAudioShakeAnalysis,
} from '../../workers/async-job-worker/audioshake-task.js';
import {
    FakeAudioShake,
    FakeCdn,
    FakeS3,
    NOT_A_WAV,
    fakePresign,
    json,
    pcmWav,
    rejection,
    type FakeTarget,
} from './audioshake-fakes.js';

// ── Constants ─────────────────────────────────────────────────────────

const KEY = 'as-live-key-0123456789';
const CALLBACK = 'https://api.example.test/v1/webhooks/callbacks/cb-CALLBACKSECRET';
const AUDIO = 's3://derived/t-1/master.wav';
const IO = 'audio-models/audioshake/';
const RESULTS = `${IO}async-output/results/t-1/job-1/`;
const FULL_BUDGET_MS = 14 * 60 * 1000;
/** Every value that must never reach a log line, a stored error or a result document. */
const SECRETS = ['PRESIGNSECRET', 'CALLBACKSECRET', 'SIGSECRET', 'LEAKTOKEN', KEY, 'https://'];

// The result module also has `audio-transcribe` and `audio-align`; this file does not cover
// them (see the report), so its tables are keyed by the three modes it does.
type AudioShakeAnalysisMode = Exclude<AllAnalysisModes, 'audio-transcribe' | 'audio-align'>;

const MODES: AudioShakeAnalysisMode[] = ['audio-diarize', 'audio-detect-music', 'audio-identify-music'];

/** The AudioShake model each mode reaches, which is also the task's one target. */
const MODEL_OF: Record<AudioShakeAnalysisMode, string> = {
    'audio-diarize': 'diarization',
    'audio-detect-music': 'music_detection',
    'audio-identify-music': 'music_identification',
};

const TYPE_OF = {
    'audio-diarize': 'audio_diarization',
    'audio-detect-music': 'music_detection',
    'audio-identify-music': 'music_identification',
} as const;

// ── AudioShake's documented result documents ─────────────────────────

const DIARIZATION_DOC = {
    results: {
        diarization: {
            segments: [
                { speaker: 'SPEAKER_02', start: 4.8, end: 9.1 },
                { speaker: 'speaker_1', start: 0.213, end: 4.673 },
            ],
            num_speakers: 2,
            scores: { scores: { assignment_confidence: 0.946 } },
        },
    },
};

const MUSIC_DETECTION_DOC = [
    { start_time: 30.0, end_time: 40.0, confidence: 0.92 },
    { start_time: 20.0, end_time: 30.0, confidence: 0.18 },
    { start_time: 60.0, end_time: 70.0, confidence: 0.5 },
];

const MUSIC_IDENTIFICATION_DOC = {
    events: [
        {
            start_time_s: 12.0,
            end_time_s: 18.0,
            music_detected: true,
            music_identified: true,
            detection_confidence: 0.99,
            identification_confidence: 0.76,
            title: 'Example Song',
            artists: ['Example Artist', 'Second Example Artist'],
            album: 'Example Album',
            label: 'Example Label',
            release_date: '1996-09-02',
            isrc: 'XXA000000001',
        },
        { start_time_s: 0.0, end_time_s: 10.0, music_detected: true, music_identified: false, detection_confidence: 0.7 },
    ],
};

const DOC_OF: Record<AudioShakeAnalysisMode, unknown> = {
    'audio-diarize': DIARIZATION_DOC,
    'audio-detect-music': MUSIC_DETECTION_DOC,
    'audio-identify-music': MUSIC_IDENTIFICATION_DOC,
};

// ── Harness ───────────────────────────────────────────────────────────

let s3: FakeS3;
let cdn: FakeCdn;
let api: FakeAudioShake;
let now: number;
const persisted: ProviderInvocationHandle[][] = [];
const persistHandles = vi.fn(async (handles: ProviderInvocationHandle[]) => {
    persisted.push(structuredClone(handles));
});

/** A queued analysis, stored as enqueue stores it: `{ request, caller }`. */
function job(mode: AudioShakeAnalysisMode, input: Record<string, unknown> = { audioUri: AUDIO }): HydratedJobPayload {
    const providerModelId = MODEL_OF[mode];
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: `audioshake/${providerModelId}`,
        aliasId: null,
        routeIndex: null,
        provider: 'audioshake',
        providerModelId,
        region: '',
        invocationType: TYPE_OF[mode],
        requestPayload: {
            request: { model: { providerId: 'audioshake', providerModelId }, mode, input },
            caller: {},
        },
    };
}

const step = (remainingMs = FULL_BUDGET_MS) => ({ remainingMs, persistHandles });

type Outcome = Awaited<ReturnType<typeof processAudioShakeAnalysis>>;

function expectPending(outcome: Outcome) {
    if (outcome.outcome !== 'pending') throw new Error('expected a pending outcome');
    return outcome;
}

function expectDone(outcome: Outcome) {
    if (outcome.outcome !== 'done') throw new Error('expected a done outcome');
    return outcome;
}

const submittedHandle = (taskId: string): ProviderInvocationHandle => ({
    itemIndex: 0,
    itemId: 'audioshake-r0',
    invocationArn: taskId,
    outputS3Uri: '',
    status: 'InProgress',
    callbackUrl: CALLBACK,
});

/** Run one pickup of `mode`. */
const pickup = (
    mode: AudioShakeAnalysisMode,
    handles: ProviderInvocationHandle[] = [],
    pollAttempts = 0,
    remainingMs = FULL_BUDGET_MS,
    input?: Record<string, unknown>,
) => processAudioShakeAnalysis(job(mode, input), handles, pollAttempts, step(remainingMs), mode);

/** The first pickup's handles. */
async function submitted(mode: AudioShakeAnalysisMode): Promise<ProviderInvocationHandle[]> {
    return expectPending(await pickup(mode)).providerInvocations;
}

/** Finish task-1 with one completed target whose JSON output is `document`. */
function finishWith(
    mode: AudioShakeAnalysisMode,
    document: unknown,
    target: Partial<FakeTarget> = {},
    options: { taskCost?: number; raw?: Buffer } = {},
): void {
    api.finish(
        'task-1',
        [
            {
                model: MODEL_OF[mode],
                status: 'completed',
                cost: 0.4,
                duration: 183,
                // Named unlike the stored copy, so the copy's key is shown to be the model's.
                outputs: [{ name: 'output.json', format: 'json', bytes: options.raw ?? Buffer.from(JSON.stringify(document)) }],
                ...target,
            },
        ],
        options.taskCost !== undefined ? { taskCost: options.taskCost } : {},
    );
}

/** Submit, finish with `document`, and run the pickup that collects it. */
async function completed(
    mode: AudioShakeAnalysisMode,
    document: unknown = DOC_OF[mode],
    target: Partial<FakeTarget> = {},
    options: { taskCost?: number; raw?: Buffer } = {},
): Promise<Outcome> {
    const handles = await submitted(mode);
    finishWith(mode, document, target, options);
    return pickup(mode, handles, 1);
}

const resultDocument = () => JSON.parse(s3.text(`pipe/${RESULTS}result.json`));

const loggedMessages = (level: string) => logged.filter((entry) => entry.level === level).map((entry) => entry.args[0]);

beforeEach(() => {
    logged.length = 0;
    persisted.length = 0;
    vi.clearAllMocks();
    resolveKeyedProviderCredentials.mockResolvedValue({ apiKey: KEY });
    getProviderModel.mockResolvedValue({ audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-diarize' } });
    mintJobCallback.mockResolvedValue(CALLBACK);
    process.env.AUDIOSHAKE_IO_PREFIX = 's3://pipe/audio-models/audioshake/';
    delete process.env.AUDIOSHAKE_ARTIFACT_HOSTS;

    s3 = new FakeS3();
    s3.install();
    s3.objects.set('derived/t-1/master.wav', { body: pcmWav(10) });
    cdn = new FakeCdn();
    cdn.install();
    api = new FakeAudioShake(cdn);
    api.install();
    _setAudioShakePresignFn(fakePresign);
    now = 1_760_000_000_000;
    _setAudioShakeTaskClock(() => now);
});

afterEach(() => {
    _resetAudioShakeFetchFn();
    _resetAudioShakePresignFn();
    _resetStreamCopyFetchFn();
    _resetStreamUploadS3Client();
    _resetWavS3Client();
    _resetAudioShakeTaskS3Client();
    _resetAudioShakeTaskClock();
    delete process.env.AUDIOSHAKE_IO_PREFIX;
    delete process.env.AUDIOSHAKE_ARTIFACT_HOSTS;
});

// ── Submission ────────────────────────────────────────────────────────

describe('submission', () => {
    it.each(MODES)(
        '%s submits one whole-file task: the referenced model as its one target, JSON only, the job id as metadata and the callback',
        async (mode) => {
            const outcome = expectPending(await pickup(mode));

            expect(api.posts).toEqual([
                {
                    url: 'https://derived.s3.amazonaws.com/t-1/master.wav?X-Amz-Signature=PRESIGNSECRET',
                    targets: [{ model: MODEL_OF[mode], formats: ['json'] }],
                    webhookUrl: CALLBACK,
                    metadata: 'job-1:r0',
                },
            ]);
            expect(mintJobCallback).toHaveBeenCalledWith({
                tenantId: 't-1',
                jobId: 'job-1',
                ttlSeconds: 6 * 3600,
                provider: 'audioshake',
            });
            // The whole file, as it is: nothing is cropped.
            expect(s3.puts.filter((id) => id.includes('async-input'))).toEqual([]);

            // The marker reached the record BEFORE the POST; the task id followed it.
            const { requestPayload: _request, ...wake } = job(mode);
            void _request;
            expect(persisted[0]).toEqual([
                {
                    itemIndex: 0,
                    itemId: 'audioshake-r0',
                    invocationArn: '',
                    outputS3Uri: '',
                    status: 'InProgress',
                    callbackUrl: CALLBACK,
                    wake,
                },
            ]);
            expect(persisted[1][0].invocationArn).toBe('task-1');
            expect(outcome.providerInvocations).toEqual([expect.objectContaining({ itemIndex: 0, invocationArn: 'task-1' })]);
            expect(outcome.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
        },
    );

    it('submits without webhookUrl when no callback can be minted, and logs AUDIOSHAKE_CALLBACK_UNAVAILABLE', async () => {
        mintJobCallback.mockResolvedValue(null);

        const handles = await submitted('audio-detect-music');

        expect(api.posts[0]).not.toHaveProperty('webhookUrl');
        expect(api.posts[0].metadata).toBe('job-1:r0');
        expect(handles[0]).not.toHaveProperty('callbackUrl');
        expect(loggedMessages('warn')).toContain('AUDIOSHAKE_CALLBACK_UNAVAILABLE');
    });

    it('reads an empty regions list as no regions, as audio-separate does', async () => {
        await pickup('audio-diarize', [], 0, FULL_BUDGET_MS, { audioUri: AUDIO, regions: [] });
        expect(api.posts).toHaveLength(1);
    });
});

// ── Request shape ─────────────────────────────────────────────────────

describe('a request no analysis task can honour', () => {
    it.each([
        ['regions', { regions: [{ startMs: 0, endMs: 5000 }] }, 'AUDIOSHAKE_REGIONS_UNSUPPORTED', 'input.regions'],
        ['stems', { stems: [{ id: 'vocals' }] }, 'AUDIOSHAKE_STEMS_UNSUPPORTED', 'input.stems'],
        ['no audioUri', { audioUri: undefined }, 'AUDIOSHAKE_INPUT_MISSING', 'input.audioUri'],
        ['an https audioUri', { audioUri: 'https://example.test/a.wav' }, 'AUDIOSHAKE_INPUT_MISSING', 'input.audioUri'],
    ])('is refused for %s before anything is read or spent', async (_label, input, code, field) => {
        const error = await rejection(pickup('audio-identify-music', [], 0, FULL_BUDGET_MS, { audioUri: AUDIO, ...input }));

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect(error).toMatchObject({ code, retryable: false, statusCode: 422 });
        expect(error.message).toContain("mode 'audio-identify-music'");
        expect(error.message).toContain(field);
        expect(resolveKeyedProviderCredentials).not.toHaveBeenCalled();
        expect(api.calls).toEqual([]);
        expect(s3.send).not.toHaveBeenCalled();
    });
});

// ── Guards ────────────────────────────────────────────────────────────

describe('guards before the submit', () => {
    it('refuses a whole file over 2 GB, saying the whole file is what an analysis takes', async () => {
        s3.sizeOverride.set('derived/t-1/master.wav', 2_100_000_000);

        const error = await rejection(pickup('audio-diarize'));

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_INPUT_TOO_LARGE', retryable: false });
        expect(error.message).toContain('analyses the whole file');
        expect(error.message).not.toContain('music regions');
        expect(api.posts).toEqual([]);
        expect(mintJobCallback).not.toHaveBeenCalled();
    });

    it("refuses a duration over the referenced model's catalog limit", async () => {
        getProviderModel.mockResolvedValue({ audioAnalysis: { modelVersion: 'unversioned', maxDurationSeconds: 5 } });

        const error = await rejection(pickup('audio-diarize'));

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_DURATION_LIMIT', retryable: false });
        expect(error.message).toContain("'diarization'");
        expect(getProviderModel).toHaveBeenCalledWith('t-1', 'audioshake', 'diarization');
        expect(api.posts).toEqual([]);
    });

    it('checks an input that is not a PCM WAV by size alone', async () => {
        s3.objects.set('derived/t-1/master.wav', { body: NOT_A_WAV });
        // Its duration is unknown, so a duration cap cannot refuse it.
        getProviderModel.mockResolvedValue({ audioAnalysis: { modelVersion: 'unversioned', maxDurationSeconds: 1 } });
        s3.sizeOverride.set('derived/t-1/master.wav', 2_000_000_001);
        const tooLarge = await rejection(pickup('audio-detect-music'));
        expect((tooLarge as AudioShakeApiError).code).toBe('AUDIOSHAKE_INPUT_TOO_LARGE');

        s3.sizeOverride.delete('derived/t-1/master.wav');
        await submitted('audio-detect-music');
        expect(api.posts).toHaveLength(1);
    });
});

// ── Recovery after an interrupted submit ──────────────────────────────

describe('a marker left by an interrupted submit', () => {
    const marker: ProviderInvocationHandle = { ...submittedHandle(''), invocationArn: '' };

    it('adopts the listed task whose metadata matches instead of submitting again', async () => {
        api.tasks.set('task-77', { id: 'task-77', metadata: 'job-9:r0', targets: [{ model: 'diarization', status: 'processing' }] });
        api.tasks.set('task-78', { id: 'task-78', metadata: 'job-1:r0', targets: [{ model: 'diarization', status: 'processing' }] });

        const outcome = expectPending(await pickup('audio-diarize', [marker], 1));

        expect(api.posts).toEqual([]);
        expect(api.lists).toBe(1);
        expect(outcome.providerInvocations).toEqual([{ ...marker, invocationArn: 'task-78' }]);
        expect(persisted.at(-1)?.[0].invocationArn).toBe('task-78');
        // The guards ran before the marker was written, not again.
        expect(getProviderModel).not.toHaveBeenCalled();
    });
});

// ── Polling ───────────────────────────────────────────────────────────

describe('polling', () => {
    beforeEach(() => {
        api.tasks.set('task-1', { id: 'task-1', metadata: 'job-1:r0', targets: [{ model: 'music_detection', status: 'processing' }] });
    });

    it('stays pending while the target is processing, copying nothing', async () => {
        const outcome = expectPending(await pickup('audio-detect-music', [submittedHandle('task-1')], 3));

        expect(outcome.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
        expect(outcome.providerInvocations).toEqual([submittedHandle('task-1')]);
        expect(cdn.fetched).toEqual([]);
        expect(api.posts).toEqual([]);
    });

    it('fails at the poll bound, naming the mode and the task and no URL', async () => {
        const error = await rejection(pickup('audio-detect-music', [submittedHandle('task-1')], AUDIOSHAKE_MAX_POLL_ATTEMPTS));

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_TASK_TIMEOUT', retryable: false });
        expect(error.message).toContain('AudioShake music detection did not complete');
        expect(error.message).toContain('task-1');
        expect(error.message).not.toContain('region');
        expect(error.message).not.toContain('://');
    });
});

// ── The result document ───────────────────────────────────────────────

describe('the result document', () => {
    const rawUri = (model: string) => `s3://pipe/${RESULTS}r0/${model}.json`;
    const provenance = { provider: 'audioshake', modelVersion: 'unversioned', taskIds: ['task-1'] };

    it('diarization: speaker turns in SPEAKER_NN form, sorted, at the exact key and in the exact shape', async () => {
        const outcome = expectDone(await completed('audio-diarize'));

        const written = resultDocument();
        expect(written).toEqual({
            schemaVersion: 1,
            producer: 'audioshake',
            model: 'audioshake/diarization',
            mode: 'audio-diarize',
            taskId: 'task-1',
            rawUri: rawUri('diarization'),
            durationSeconds: 183,
            diarization: {
                segments: [
                    { speaker: 'SPEAKER_01', start: 0.213, end: 4.673 },
                    { speaker: 'SPEAKER_02', start: 4.8, end: 9.1 },
                ],
                numSpeakers: 2,
                confidence: { assignment: 0.946 },
            },
            provenance,
        });
        // Key order is part of the contract a reader diffs against.
        expect(Object.keys(written)).toEqual([
            'schemaVersion',
            'producer',
            'model',
            'mode',
            'taskId',
            'rawUri',
            'durationSeconds',
            'diarization',
            'provenance',
        ]);
        expect(Object.keys(written.diarization)).toEqual(['segments', 'numSpeakers', 'confidence']);

        // AudioShake's own document is kept, byte for byte, where rawUri says.
        expect(s3.objects.get(`pipe/${RESULTS}r0/diarization.json`)).toEqual({
            body: Buffer.from(JSON.stringify(DIARIZATION_DOC)),
            contentType: 'application/json',
        });
        expect(s3.objects.get(`pipe/${RESULTS}result.json`)?.contentType).toBe('application/json');

        expect(outcome.result).toEqual({
            resultUri: `s3://pipe/${RESULTS}result.json`,
            summary: { segmentCount: 2, numSpeakers: 2 },
            provider: { name: 'audioshake', taskIds: ['task-1'] },
        });
        expect(outcome.usage).toEqual({ audioSeconds: 183, credits: 0.4 });
        expect(outcome.providerInvocations).toEqual([
            expect.objectContaining({
                itemIndex: 0,
                invocationArn: 'task-1',
                status: 'Completed',
                outputS3Uri: `s3://pipe/${RESULTS}result.json`,
            }),
        ]);
        // The wake payload only serves a handle the wake worker can still match.
        expect(outcome.providerInvocations[0]).not.toHaveProperty('wake');
        expect(cdn.names()).toEqual(['output.json@v1']);
    });

    it('music detection: the windows, whether there is music, and the merged regions', async () => {
        const outcome = expectDone(await completed('audio-detect-music'));

        const written = resultDocument();
        expect(written).toEqual({
            schemaVersion: 1,
            producer: 'audioshake',
            model: 'audioshake/music_detection',
            mode: 'audio-detect-music',
            taskId: 'task-1',
            rawUri: rawUri('music_detection'),
            durationSeconds: 183,
            musicDetection: {
                intervalSeconds: 10,
                segments: [
                    { start: 20, end: 30, confidence: 0.18 },
                    { start: 30, end: 40, confidence: 0.92 },
                    { start: 60, end: 70, confidence: 0.5 },
                ],
                hasMusic: true,
                // The two windows that meet are one region.
                regions: [
                    { startMs: 20_000, endMs: 40_000 },
                    { startMs: 60_000, endMs: 70_000 },
                ],
            },
            provenance,
        });
        expect(Object.keys(written)[7]).toBe('musicDetection');
        expect(Object.keys(written.musicDetection)).toEqual(['intervalSeconds', 'segments', 'hasMusic', 'regions']);
        expect(outcome.result.summary).toEqual({ segmentCount: 3, hasMusic: true });
    });

    it('music identification: the events in camelCase, with track fields only on identified ones', async () => {
        const outcome = expectDone(await completed('audio-identify-music'));

        const written = resultDocument();
        expect(written).toEqual({
            schemaVersion: 1,
            producer: 'audioshake',
            model: 'audioshake/music_identification',
            mode: 'audio-identify-music',
            taskId: 'task-1',
            rawUri: rawUri('music_identification'),
            durationSeconds: 183,
            musicIdentification: {
                events: [
                    { start: 0, end: 10, musicDetected: true, musicIdentified: false, detectionConfidence: 0.7 },
                    {
                        start: 12,
                        end: 18,
                        musicDetected: true,
                        musicIdentified: true,
                        detectionConfidence: 0.99,
                        identificationConfidence: 0.76,
                        title: 'Example Song',
                        artists: ['Example Artist', 'Second Example Artist'],
                        album: 'Example Album',
                        label: 'Example Label',
                        releaseDate: '1996-09-02',
                        isrc: 'XXA000000001',
                    },
                ],
            },
            provenance,
        });
        expect(Object.keys(written)[7]).toBe('musicIdentification');
        expect(Object.keys(written.musicIdentification.events[1])).toEqual([
            'start',
            'end',
            'musicDetected',
            'musicIdentified',
            'detectionConfidence',
            'identificationConfidence',
            'title',
            'artists',
            'album',
            'label',
            'releaseDate',
            'isrc',
        ]);
        expect(outcome.result.summary).toEqual({ eventCount: 2, identifiedCount: 1 });
    });

    it('records a duration AudioShake did not report as null, and leaves its units out of usage', async () => {
        const outcome = expectDone(await completed('audio-diarize', DIARIZATION_DOC, { cost: undefined, duration: undefined }));

        expect(resultDocument().durationSeconds).toBeNull();
        // Unmeasured, not zero: a zero would price the job as free.
        expect(outcome.usage).toEqual({});
    });

    it("takes the credits from the task when its one target carries none", async () => {
        const outcome = expectDone(await completed('audio-detect-music', MUSIC_DETECTION_DOC, { cost: undefined }, { taskCost: 1.5 }));
        expect(outcome.usage).toEqual({ audioSeconds: 183, credits: 1.5 });
    });

    it('logs the entries it dropped as a count, never their values', async () => {
        const document = { events: [...MUSIC_IDENTIFICATION_DOC.events, { start_time_s: 'https://x.test/?LEAKTOKEN', end_time_s: 1 }] };

        const outcome = expectDone(await completed('audio-identify-music', document));

        expect(outcome.result.summary).toEqual({ eventCount: 2, identifiedCount: 1 });
        const dropped = logged.find((entry) => entry.args[0] === 'Unreadable entries were dropped from the AudioShake result');
        expect(dropped?.args[1]).toEqual(expect.objectContaining({ mode: 'audio-identify-music', dropped: 1 }));
        expect(JSON.stringify(logged)).not.toContain('LEAKTOKEN');
    });
});

// ── Failures ──────────────────────────────────────────────────────────

describe('a task that produced nothing to read', () => {
    it('fails non-retryably when the target failed, naming its code, redacting its text, copying nothing', async () => {
        const handles = await submitted('audio-diarize');
        api.finish('task-1', [
            {
                model: 'diarization',
                status: 'error',
                error: { code: 4001, message: 'Insufficient credits; top up at https://dash.audioshake.ai/billing?t=LEAKTOKEN' },
            },
        ]);

        const error = await rejection(pickup('audio-diarize', handles, 1));

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect(error).toMatchObject({ code: 'AUDIOSHAKE_TASK_FAILED', retryable: false });
        expect(error.message).toContain('error 4001');
        expect(error.message).toContain('task-1');
        expect(error.message).toContain('Insufficient credits');
        expect(error.message).not.toContain('://');
        expect(error.message).not.toContain('LEAKTOKEN');
        expect(cdn.fetched).toEqual([]);
        expect(s3.objects.has(`pipe/${RESULTS}result.json`)).toBe(false);
    });

    it.each([
        ['an output in another format', [{ name: 'diarization.txt', format: 'txt' }], 'txt'],
        ['no output at all', [], 'none'],
    ])('fails a target reported completed with %s as AUDIOSHAKE_OUTPUT_MISSING', async (_label, outputs, formats) => {
        const handles = await submitted('audio-diarize');
        api.finish('task-1', [{ model: 'diarization', status: 'completed', cost: 0.1, duration: 10, outputs }]);

        const error = await rejection(pickup('audio-diarize', handles, 1));

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_OUTPUT_MISSING', retryable: false });
        expect(error.message).toContain('no JSON output');
        expect(error.message).toContain(`formats: ${formats}`);
        expect(s3.objects.has(`pipe/${RESULTS}result.json`)).toBe(false);
    });

    it('fails a document in no documented shape as AUDIOSHAKE_RESULT_UNREADABLE, keeping the raw copy', async () => {
        const error = await rejection(completed('audio-diarize', { results: { speakers: [] } }));

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_RESULT_UNREADABLE', retryable: false });
        expect(error.message).toContain('keys: results');
        expect(s3.objects.has(`pipe/${RESULTS}r0/diarization.json`)).toBe(true);
        expect(s3.objects.has(`pipe/${RESULTS}result.json`)).toBe(false);
    });

    it('fails an output that is not JSON at all as AUDIOSHAKE_RESULT_UNREADABLE', async () => {
        const error = await rejection(
            completed('audio-detect-music', undefined, {}, { raw: Buffer.from('<html>https://x.test/?LEAKTOKEN</html>') }),
        );

        expect(error).toMatchObject({ code: 'AUDIOSHAKE_RESULT_UNREADABLE', retryable: false });
        expect(error.message).toContain('not a JSON document');
        expect(error.message).not.toContain('LEAKTOKEN');
    });
});

// ── Copying the result ────────────────────────────────────────────────

describe('copying the result', () => {
    it('re-reads the task once for a fresh link when the first has expired', async () => {
        const handles = await submitted('audio-identify-music');
        finishWith('audio-identify-music', MUSIC_IDENTIFICATION_DOC);
        cdn.answer = (url) => (url.searchParams.get('v') === '1' ? new Response(null, { status: 403 }) : undefined);

        expectDone(await pickup('audio-identify-music', handles, 1));

        expect(api.reads.get('task-1')).toBe(2);
        expect(cdn.names()).toEqual(['output.json@v1', 'output.json@v2']);
    });

    it('fails a link still refused after the one re-read', async () => {
        const handles = await submitted('audio-identify-music');
        finishWith('audio-identify-music', MUSIC_IDENTIFICATION_DOC);
        cdn.answer = () => new Response(null, { status: 403 });

        const error = await rejection(pickup('audio-identify-music', handles, 1));

        expect(error).toBeInstanceOf(StreamTransferError);
        expect((error as StreamTransferError).code).toBe('ARTIFACT_FETCH_REJECTED');
        expect(error.message).not.toContain('://');
        expect(api.reads.get('task-1')).toBe(2);
    });

    it('parks with no delay when the copy fails transiently', async () => {
        const handles = await submitted('audio-diarize');
        finishWith('audio-diarize', DIARIZATION_DOC);
        cdn.answer = () => new Response(null, { status: 503 });

        const outcome = expectPending(await pickup('audio-diarize', handles, 1));

        expect(outcome.requeueDelaySeconds).toBe(0);
        expect(outcome.providerInvocations[0].status).toBe('InProgress');
    });

    it('parks with no delay when too little time is left to start the copy, fetching nothing', async () => {
        const handles = await submitted('audio-diarize');
        finishWith('audio-diarize', DIARIZATION_DOC);

        const outcome = expectPending(await pickup('audio-diarize', handles, 1, AUDIOSHAKE_TAIL_RESERVE_MS + 10_000));

        expect(outcome.requeueDelaySeconds).toBe(0);
        expect(cdn.fetched).toEqual([]);
    });

    it('refuses a result larger than the 64 MiB analysis cap, before reading it', async () => {
        const handles = await submitted('audio-detect-music');
        finishWith('audio-detect-music', MUSIC_DETECTION_DOC);
        cdn.answer = () =>
            new Response('[]', { status: 200, headers: { 'content-length': String(AUDIOSHAKE_RESULT_MAX_BYTES + 1) } });

        const error = await rejection(pickup('audio-detect-music', handles, 1));

        expect(AUDIOSHAKE_RESULT_MAX_BYTES).toBe(64 * 1024 * 1024);
        expect(error).toBeInstanceOf(StreamTransferError);
        expect((error as StreamTransferError).code).toBe('ARTIFACT_TOO_LARGE');
        expect(error.message).toContain(String(AUDIOSHAKE_RESULT_MAX_BYTES));
    });

    it('fails a link whose host the allowlist does not admit, naming only the host', async () => {
        process.env.AUDIOSHAKE_ARTIFACT_HOSTS = 'media.example.test';
        const handles = await submitted('audio-diarize');
        finishWith('audio-diarize', DIARIZATION_DOC);

        const error = await rejection(pickup('audio-diarize', handles, 1));

        expect((error as StreamTransferError).code).toBe('ARTIFACT_HOST_NOT_ALLOWED');
        expect(error.message).toContain('cdn.audioshake.ai');
        expect(error.message).not.toContain('SIGSECRET');
        expect(cdn.fetched).toEqual([]);
    });
});

// ── Normalisers ───────────────────────────────────────────────────────

describe('normaliseAudioShakeAnalysis — diarization', () => {
    it('accepts the diarization object at the top level, and reads unnested scores', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-diarize', {
            diarization: {
                segments: [{ speaker: 'speaker_3', start: 1, end: 2 }],
                num_speakers: 1,
                scores: { assignment_confidence: 0.8 },
            },
        });
        expect(normalised).toEqual({
            key: 'diarization',
            block: {
                segments: [{ speaker: 'SPEAKER_03', start: 1, end: 2 }],
                numSpeakers: 1,
                confidence: { assignment: 0.8 },
            },
            summary: { segmentCount: 1, numSpeakers: 1 },
            dropped: 0,
        });
    });

    it('drops entries with no speaker, non-finite times or times that end where or before they start', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-diarize', {
            results: {
                diarization: {
                    segments: [
                        'not an object',
                        null,
                        { speaker: 'SPEAKER_01', start: '1.0', end: 2 },
                        { speaker: 'SPEAKER_01', start: 0, end: Number.POSITIVE_INFINITY },
                        { speaker: 'SPEAKER_01', start: Number.NaN, end: 2 },
                        { speaker: 'SPEAKER_01', start: 5, end: 4 },
                        { speaker: 'SPEAKER_01', start: 3, end: 3 },
                        { start: 1, end: 2 },
                        { speaker: '  ', start: 1, end: 2 },
                        { speaker: 2, start: 7, end: 8 },
                        { speaker: 'narrator', start: 2, end: 3 },
                        // A start just before zero is rounding at the start of the audio.
                        { speaker: 'Speaker 1', start: -0.02, end: 1.5 },
                    ],
                    // Not a count: the distinct speakers decide instead.
                    num_speakers: 2.5,
                },
            },
        });
        expect(normalised.dropped).toBe(9);
        expect(normalised.block).toEqual({
            segments: [
                { speaker: 'SPEAKER_01', start: 0, end: 1.5 },
                { speaker: 'narrator', start: 2, end: 3 },
                { speaker: 'SPEAKER_02', start: 7, end: 8 },
            ],
            numSpeakers: 3,
            confidence: { assignment: null },
        });
    });

    it('reports no speaker count when there is neither a count nor a segment', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-diarize', { results: { diarization: { segments: [] } } });
        expect(normalised.block).toEqual({ segments: [], numSpeakers: null, confidence: { assignment: null } });
        expect(normalised.summary).toEqual({ segmentCount: 0 });

        const silent = normaliseAudioShakeAnalysis('audio-diarize', {
            results: { diarization: { segments: [], num_speakers: 0 } },
        });
        expect(silent.summary).toEqual({ segmentCount: 0, numSpeakers: 0 });
    });
});

describe('normaliseAudioShakeAnalysis — music detection', () => {
    it.each([
        ['{ segments: [...] }', { segments: MUSIC_DETECTION_DOC }],
        ['{ results: [...] }', { results: MUSIC_DETECTION_DOC }],
    ])('reads %s as it reads the bare array', (_label, document) => {
        expect(normaliseAudioShakeAnalysis('audio-detect-music', document)).toEqual(
            normaliseAudioShakeAnalysis('audio-detect-music', MUSIC_DETECTION_DOC),
        );
    });

    it('drops unreadable windows and keeps a window with no usable score, score null', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-detect-music', [
            { start_time: 'x', end_time: 10, confidence: 0.9 },
            { start_time: 10, end_time: 5, confidence: 0.9 },
            42,
            { start_time: 50, end_time: 60, confidence: 'high' },
            { start_time: 0, end_time: 10 },
        ]);
        expect(normalised.dropped).toBe(3);
        expect(normalised.block).toEqual({
            intervalSeconds: MUSIC_DETECTION_INTERVAL_SECONDS,
            segments: [
                { start: 0, end: 10, confidence: null },
                { start: 50, end: 60, confidence: null },
            ],
            hasMusic: true,
            regions: [
                { startMs: 0, endMs: 10_000 },
                { startMs: 50_000, endMs: 60_000 },
            ],
        });
    });

    it('reports no music, and no regions, for an empty list', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-detect-music', []);
        expect(normalised.block).toEqual({ intervalSeconds: 10, segments: [], hasMusic: false, regions: [] });
        expect(normalised.summary).toEqual({ segmentCount: 0, hasMusic: false });
    });

    it('reads the live shape: start/end rather than the documented start_time/end_time, merged past 10 s', () => {
        // Byte-for-byte what AudioShake returned for a 50 s synthetic clip on 2026-10-15.
        // Read with the documented spelling only, this one entry was dropped and the job
        // succeeded reporting no music.
        const normalised = normaliseAudioShakeAnalysis('audio-detect-music', [
            { start: 10.0, end: 50.0, confidence: 0.9953110814094543 },
        ]);
        expect(normalised.dropped).toBe(0);
        expect(normalised.block).toEqual({
            intervalSeconds: MUSIC_DETECTION_INTERVAL_SECONDS,
            segments: [{ start: 10, end: 50, confidence: 0.9953110814094543 }],
            hasMusic: true,
            regions: [{ startMs: 10_000, endMs: 50_000 }],
        });
        expect(normalised.summary).toEqual({ segmentCount: 1, hasMusic: true });
    });
});

describe('normaliseAudioShakeAnalysis — a list in which nothing is readable', () => {
    // One unreadable entry costs that entry; every entry unreadable is a changed shape,
    // and reading it as "nothing found" is how an asset full of music became "no music".
    it.each([
        ['audio-detect-music', [{ from: 10, to: 50, confidence: 0.99 }], 'from, to, confidence'],
        ['audio-detect-music', { segments: [{ start: 'ten', end: 50 }, { start: 9, end: 9 }] }, 'start, end'],
        [
            'audio-diarize',
            { results: { diarization: { segments: [{ who: 'SPEAKER_00', begin: 0, finish: 2 }] } } },
            'who, begin, finish',
        ],
        ['audio-identify-music', { events: [{ start: 0, end: 10, music_detected: true }] }, 'start, end, music_detected'],
        ['audio-identify-music', { events: ['event'] }, 'the first is a string'],
    ] as const)('refuses %s %j, describing the first entry by %s', (mode, document, described) => {
        let error: unknown;
        try {
            normaliseAudioShakeAnalysis(mode, document);
        } catch (thrown) {
            error = thrown;
        }
        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect(error).toMatchObject({ code: 'AUDIOSHAKE_RESULT_UNREADABLE', retryable: false, statusCode: 502 });
        expect((error as Error).message).toContain(described);
        expect((error as Error).message).toContain('none is readable');
    });

    it('names keys, never values, when it refuses', () => {
        let message = '';
        try {
            normaliseAudioShakeAnalysis('audio-detect-music', [
                { note: 'see https://x.test/?t=LEAKTOKEN', 'https://evil.test/?t=LEAKTOKEN': 1 },
            ]);
        } catch (error) {
            message = (error as Error).message;
        }
        expect(message).toContain('keys: note, <other>');
        expect(message).not.toContain('LEAKTOKEN');
        expect(message).not.toContain('://');
    });

    it.each(MODES)('still accepts an empty list for %s as a real answer', (mode) => {
        const empty = {
            'audio-diarize': { results: { diarization: { segments: [] } } },
            'audio-detect-music': [],
            'audio-identify-music': { events: [] },
        }[mode];
        expect(() => normaliseAudioShakeAnalysis(mode, empty)).not.toThrow();
    });
});

/**
 * The cap phase as the requirement states it: merge the pair with the smallest gap,
 * again and again, until `cap` remain — earliest pair first on a tie. The
 * implementation sorts the gaps once instead; this is what it must agree with.
 */
function mergeIteratively(spans: ReadonlyArray<{ start: number; end: number }>, cap: number) {
    const regions = spans
        .map((span) => ({ startMs: Math.round(span.start * 1000), endMs: Math.round(span.end * 1000) }))
        .filter((region) => region.endMs > region.startMs)
        .sort((a, b) => a.startMs - b.startMs || a.endMs - b.endMs);
    const merged: { startMs: number; endMs: number }[] = [];
    for (const region of regions) {
        const last = merged.at(-1);
        if (last && region.startMs - last.endMs <= 1) last.endMs = Math.max(last.endMs, region.endMs);
        else merged.push({ ...region });
    }
    while (merged.length > cap) {
        let best = 0;
        for (let i = 1; i < merged.length - 1; i++) {
            if (merged[i + 1].startMs - merged[i].endMs < merged[best + 1].startMs - merged[best].endMs) best = i;
        }
        merged.splice(best, 2, { startMs: merged[best].startMs, endMs: Math.max(merged[best].endMs, merged[best + 1].endMs) });
    }
    return merged;
}

describe('mergeMusicRegions', () => {
    it('merges regions that overlap or touch (gap ≤ 1 ms), keeps a 2 ms gap, and sorts', () => {
        expect(
            mergeMusicRegions([
                { start: 20.003, end: 30 },
                { start: 0, end: 10 },
                { start: 25, end: 28 },
                { start: 10.001, end: 20 },
                { start: 40, end: 50 },
                { start: 50.002, end: 60 },
            ]),
        ).toEqual([
            { startMs: 0, endMs: 20_000 },
            { startMs: 20_003, endMs: 30_000 },
            { startMs: 40_000, endMs: 50_000 },
            { startMs: 50_002, endMs: 60_000 },
        ]);
    });

    it('drops a window too short to hold a millisecond', () => {
        expect(mergeMusicRegions([{ start: 5.0001, end: 5.0002 }])).toEqual([]);
    });

    it(`caps a fragmented file at ${MAX_MUSIC_REGIONS} regions, closing the smallest gaps first`, () => {
        // 300 five-second windows whose gaps grow along the file: the 100 smallest gaps
        // are the first 100, so the first 101 windows become one region.
        let at = 0;
        const spans = Array.from({ length: 300 }, (_, i) => {
            const span = { start: at, end: at + 5 };
            at += 5 + 1 + i * 0.01;
            return span;
        });

        const regions = mergeMusicRegions(spans);

        expect(MAX_MUSIC_REGIONS).toBe(200);
        expect(regions).toHaveLength(200);
        expect(regions[0]).toEqual({ startMs: 0, endMs: Math.round(spans[100].end * 1000) });
        expect(regions[1]).toEqual({ startMs: Math.round(spans[101].start * 1000), endMs: Math.round(spans[101].end * 1000) });
        expect(regions.at(-1)).toEqual({ startMs: Math.round(spans[299].start * 1000), endMs: Math.round(spans[299].end * 1000) });
    });

    it('closes the earliest of equal gaps first', () => {
        const spans = [0, 10, 20, 30].map((start) => ({ start, end: start + 5 }));
        expect(mergeMusicRegions(spans, 3)).toEqual([
            { startMs: 0, endMs: 15_000 },
            { startMs: 20_000, endMs: 25_000 },
            { startMs: 30_000, endMs: 35_000 },
        ]);
    });

    it('agrees with merging the smallest gap one pair at a time', () => {
        const span = fc
            .record({ startMs: fc.integer({ min: 0, max: 200_000 }), lengthMs: fc.integer({ min: 0, max: 20_000 }) })
            .map(({ startMs, lengthMs }) => ({ start: startMs / 1000, end: (startMs + lengthMs) / 1000 }));
        fc.assert(
            fc.property(fc.array(span, { maxLength: 80 }), fc.integer({ min: 1, max: 30 }), (spans, cap) => {
                expect(mergeMusicRegions(spans, cap)).toEqual(mergeIteratively(spans, cap));
            }),
            { numRuns: 300 },
        );
    });

    it('caps at what the Models Service accepts as input.regions, so the result can be passed straight on', () => {
        const request = (count: number) =>
            CheckedInvokeRequestSchema.safeParse({
                model: { providerId: 'audioshake', providerModelId: 'vocals' },
                mode: 'audio-separate',
                input: {
                    audioUri: AUDIO,
                    regions: Array.from({ length: count }, (_, i) => ({ startMs: i * 1000, endMs: i * 1000 + 500 })),
                },
            }).success;
        expect(request(MAX_MUSIC_REGIONS)).toBe(true);
        expect(request(MAX_MUSIC_REGIONS + 1)).toBe(false);
    });
});

describe('normaliseAudioShakeAnalysis — music identification', () => {
    const event = (fields: Record<string, unknown>) =>
        normaliseAudioShakeAnalysis('audio-identify-music', { events: [{ start_time_s: 1, end_time_s: 2, ...fields }] });

    it('carries no track field it was not given, even on an identified event', () => {
        expect(event({ music_detected: true, music_identified: true, detection_confidence: 0.9 }).block).toEqual({
            events: [{ start: 1, end: 2, musicDetected: true, musicIdentified: true, detectionConfidence: 0.9 }],
        });
    });

    it('keeps track fields off an event AudioShake did not identify', () => {
        const normalised = event({
            music_detected: true,
            music_identified: false,
            detection_confidence: 0.4,
            identification_confidence: 0.2,
            title: 'A Guess',
            artists: ['Someone'],
            isrc: 'XXA000000002',
        });
        expect(normalised.block).toEqual({
            events: [{ start: 1, end: 2, musicDetected: true, musicIdentified: false, detectionConfidence: 0.4 }],
        });
        expect(normalised.summary).toEqual({ eventCount: 1, identifiedCount: 0 });
    });

    it('reads artists as an array of strings, and bounds what it keeps', () => {
        const long = 'x'.repeat(2000);
        const many = Array.from({ length: 40 }, (_, i) => `Artist ${i}`);
        const identified = { music_detected: true, music_identified: true };

        expect(event({ ...identified, artists: 'Solo Example' }).block).toEqual({
            events: [expect.objectContaining({ artists: ['Solo Example'] })],
        });
        expect(event({ ...identified, artists: ['A', 7, null, '  ', ' B '] }).block).toEqual({
            events: [expect.objectContaining({ artists: ['A', 'B'] })],
        });
        const bounded = event({ ...identified, title: long, artists: many }).block as { events: Array<Record<string, any>> };
        expect(bounded.events[0].title).toHaveLength(512);
        expect(bounded.events[0].artists).toHaveLength(32);
        // Not a usable value, so not a field.
        expect(event({ ...identified, title: 42, album: '', label: null }).block).toEqual({
            events: [{ start: 1, end: 2, musicDetected: true, musicIdentified: true, detectionConfidence: null }],
        });
    });

    it('reads the flags strictly and drops events without readable times', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-identify-music', {
            events: [
                { start_time_s: 3, end_time_s: 4, music_detected: 'true', music_identified: 1 },
                { end_time_s: 4, music_detected: true },
                { start_time_s: 9, end_time_s: 8, music_detected: true },
                'event',
            ],
        });
        expect(normalised.dropped).toBe(3);
        expect(normalised.block).toEqual({
            events: [{ start: 3, end: 4, musicDetected: false, musicIdentified: false, detectionConfidence: null }],
        });
    });
});

describe('normaliseAudioShakeAnalysis — a document in no documented shape', () => {
    it.each([
        ['audio-diarize', { results: { speakers: [] } }, 'an object with keys: results'],
        ['audio-diarize', { diarization: { segments: 'none' } }, 'an object with keys: diarization'],
        ['audio-diarize', { diarization: [] }, 'an object with keys: diarization'],
        ['audio-diarize', null, 'got null'],
        ['audio-detect-music', { windows: [] }, 'an object with keys: windows'],
        ['audio-detect-music', 'music everywhere', 'a string'],
        ['audio-detect-music', 42, 'a number'],
        ['audio-identify-music', [{ start_time_s: 1 }], 'an array of 1 entry'],
        ['audio-identify-music', { events: {} }, 'an object with keys: events'],
        ['audio-identify-music', {}, 'an empty object'],
    ] as const)('refuses %s %j, naming %s', (mode, document, described) => {
        let error: unknown;
        try {
            normaliseAudioShakeAnalysis(mode, document);
        } catch (thrown) {
            error = thrown;
        }
        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect(error).toMatchObject({ code: 'AUDIOSHAKE_RESULT_UNREADABLE', retryable: false, statusCode: 502 });
        expect((error as Error).message).toContain(described);
    });

    it('names keys, never values, and no key that is not an identifier', () => {
        let message = '';
        try {
            normaliseAudioShakeAnalysis('audio-identify-music', {
                status: 'see https://x.test/?t=LEAKTOKEN',
                'https://evil.test/?t=LEAKTOKEN': true,
            });
        } catch (error) {
            message = (error as Error).message;
        }
        expect(message).toContain('keys: status, <other>');
        expect(message).not.toContain('LEAKTOKEN');
        expect(message).not.toContain('://');
    });
});

// ── Links are credentials ─────────────────────────────────────────────

describe('links are credentials', () => {
    it('keeps every URL out of the logs, the stored errors and the result document', async () => {
        // A success that re-read an expired link and dropped an entry: both are logged.
        const handles = await submitted('audio-diarize');
        finishWith('audio-diarize', {
            results: { diarization: { ...DIARIZATION_DOC.results.diarization, segments: [...DIARIZATION_DOC.results.diarization.segments, { speaker: 'x' }] } },
        });
        cdn.answer = (url) => (url.searchParams.get('v') === '1' ? new Response(null, { status: 403 }) : undefined);
        const done = expectDone(await pickup('audio-diarize', handles, 1));
        cdn.answer = undefined;

        // A failed target whose text carries a link.
        api.tasks.set('task-8', { id: 'task-8', metadata: 'job-1:r0', targets: [] });
        api.finish('task-8', [
            { model: 'diarization', status: 'error', error: { code: 4001, message: 'Failed to fetch https://derived.s3.amazonaws.com/x?LEAKTOKEN' } },
        ]);
        const failed = await rejection(pickup('audio-diarize', [submittedHandle('task-8')], 2));
        expect((failed as AudioShakeApiError).code).toBe('AUDIOSHAKE_TASK_FAILED');

        // The poll bound, and a request AudioShake refused with a link in its message.
        api.tasks.set('task-9', { id: 'task-9', metadata: 'job-1:r0', targets: [{ model: 'diarization', status: 'processing' }] });
        const timeout = await rejection(pickup('audio-diarize', [submittedHandle('task-9')], AUDIOSHAKE_MAX_POLL_ATTEMPTS));
        expect((timeout as AudioShakeApiError).code).toBe('AUDIOSHAKE_TASK_TIMEOUT');
        api.onGet = () => json(400, { message: 'Bad link https://cdn.audioshake.ai/a?X-Amz-Signature=SIGSECRET9' });
        const rejected = await rejection(pickup('audio-diarize', [submittedHandle('task-1')], 2));
        expect((rejected as AudioShakeApiError).code).toBe('AUDIOSHAKE_REQUEST_REJECTED');

        const everyLogLine = JSON.stringify(logged);
        const storedErrors = [failed.message, timeout.message, rejected.message].join('\n');
        const resultText = s3.text(`pipe/${RESULTS}result.json`);
        for (const secret of SECRETS) {
            expect(everyLogLine).not.toContain(secret);
            expect(storedErrors).not.toContain(secret);
            expect(resultText).not.toContain(secret);
            expect(JSON.stringify(done.result)).not.toContain(secret);
        }
        expect(api.posts.map((post) => post.metadata)).toEqual(['job-1:r0']);
        // Something was logged, so the scan above is not vacuous.
        expect(loggedMessages('info')).toContain('The AudioShake result link expired; re-reading the task for a fresh link');
        expect(loggedMessages('warn')).toContain('Unreadable entries were dropped from the AudioShake result');
    });
});
