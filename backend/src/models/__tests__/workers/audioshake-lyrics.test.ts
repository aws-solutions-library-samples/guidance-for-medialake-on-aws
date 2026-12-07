/**
 * AudioShake lyric transcription and lyric alignment: the request each mode
 * reads, the task it submits, the result it writes, and the pure normalisers behind
 * them. Driven against the same in-memory fakes as the separation and analysis suites
 * (`audioshake-fakes.ts`); no network and no AWS.
 *
 * What is pinned is what a regression would cost. A transcription consumer reads
 * `output.{text,language,segments}` whichever provider transcribed, so a missing
 * envelope strands it. The transcript an alignment is sent travels as a presigned link,
 * which is a credential and must appear nowhere but the task body. A language AudioShake
 * does not take, or spans it cannot honour, must be refused before anything is billed.
 * And as in every mode, a changed result shape must be refused, never read as "no lyrics".
 *
 */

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

import {
    AudioShakeApiError,
    _resetAudioShakeFetchFn,
    _resetAudioShakePresignFn,
    _setAudioShakePresignFn,
} from '../../infra/audioshake-client.js';
import { _resetStreamCopyFetchFn } from '../../infra/s3-stream-copy.js';
import { _resetStreamUploadS3Client } from '../../infra/s3-stream-upload.js';
import { _resetWavS3Client } from '../../infra/wav-pcm.js';
import {
    normaliseAudioShakeAnalysis,
    type AudioShakeAnalysisMode,
} from '../../workers/async-job-worker/audioshake-results.js';
import {
    _resetAudioShakeTaskClock,
    _resetAudioShakeTaskS3Client,
    _setAudioShakeTaskClock,
    processAudioShakeAnalysis,
} from '../../workers/async-job-worker/audioshake-task.js';
import { FakeAudioShake, FakeCdn, FakeS3, fakePresign, pcmWav } from './audioshake-fakes.js';

// ── Constants ─────────────────────────────────────────────────────────

const KEY = 'as-live-key-0123456789';
const CALLBACK = 'https://api.example.test/v1/webhooks/callbacks/cb-CALLBACKSECRET';
const AUDIO = 's3://derived/t-1/master.wav';
const IO = 'audio-models/audioshake/';
const RESULTS = `${IO}async-output/results/t-1/job-1/`;
const TRANSCRIPT_KEY = `${IO}async-input/t-1/job-1/transcript.txt`;
const FULL_BUDGET_MS = 14 * 60 * 1000;
/** Every value that must never reach a log line, a stored error or a result document. */
const SECRETS = ['PRESIGNSECRET', 'CALLBACKSECRET', KEY, 'https://'];

type LyricMode = Extract<AudioShakeAnalysisMode, 'audio-transcribe' | 'audio-align'>;

const MODEL_OF: Record<LyricMode, string> = {
    'audio-transcribe': 'transcription',
    'audio-align': 'alignment',
};
const TYPE_OF = {
    'audio-transcribe': 'audio_transcription',
    'audio-align': 'audio_alignment',
} as const;

// ── The shapes AudioShake answered with live (2026-10-15; undocumented) ──

const TRANSCRIPTION_DOC = {
    text: 'I walk the line\r\nunder neon light\n',
    metadata: { language: 'en' },
};

const ALIGNMENT_DOC = {
    text: 'Under neon light\nI walk the line',
    lines: [
        {
            start: 14.2,
            end: 17.9,
            text: 'I walk the line',
            words: [
                { start: 15.1, end: 15.6, text: 'walk' },
                { start: 14.2, end: 14.6, text: 'I' },
                { start: 15.7, end: 16.0, text: 'the' },
                { start: 16.1, end: 17.9, text: 'line' },
            ],
        },
        {
            start: 10.0,
            end: 13.5,
            text: 'Under neon light',
            words: [
                { start: 10.0, end: 10.8, text: 'Under' },
                { start: 11.0, end: 11.9, text: 'neon' },
                { start: 12.1, end: 13.5, text: 'light' },
            ],
        },
    ],
    metadata: { language: 'en' },
};

// ── Harness ───────────────────────────────────────────────────────────

let s3: FakeS3;
let cdn: FakeCdn;
let api: FakeAudioShake;
const persisted: ProviderInvocationHandle[][] = [];
const persistHandles = vi.fn(async (handles: ProviderInvocationHandle[]) => {
    persisted.push(structuredClone(handles));
});

function job(mode: LyricMode, input: Record<string, unknown>): HydratedJobPayload {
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

type Outcome = Awaited<ReturnType<typeof processAudioShakeAnalysis>>;

const pickup = (
    mode: LyricMode,
    input: Record<string, unknown>,
    handles: ProviderInvocationHandle[] = [],
    pollAttempts = 0,
) =>
    processAudioShakeAnalysis(
        job(mode, input),
        handles,
        pollAttempts,
        { remainingMs: FULL_BUDGET_MS, persistHandles },
        mode,
    );

function expectPending(outcome: Outcome) {
    if (outcome.outcome !== 'pending') throw new Error('expected a pending outcome');
    return outcome;
}

function expectDone(outcome: Outcome) {
    if (outcome.outcome !== 'done') throw new Error('expected a done outcome');
    return outcome;
}

/** Submit, finish task-1 with `document` as the target's JSON, and collect it. */
async function completed(mode: LyricMode, input: Record<string, unknown>, document: unknown): Promise<Outcome> {
    const handles = expectPending(await pickup(mode, input)).providerInvocations;
    api.finish('task-1', [
        {
            model: MODEL_OF[mode],
            status: 'completed',
            cost: 1,
            duration: 50,
            outputs: [{ name: MODEL_OF[mode], format: 'json', bytes: Buffer.from(JSON.stringify(document)) }],
        },
    ]);
    return pickup(mode, input, handles, 1);
}

const resultDocument = () => JSON.parse(s3.text(`pipe/${RESULTS}result.json`));

/** Everything this run wrote outside AudioShake's raw copy, as one string. */
const storedText = () =>
    [...s3.objects.entries()]
        .filter(([key]) => !key.endsWith(`${MODEL_OF['audio-align']}.json`) && !key.endsWith('transcript.txt'))
        .map(([, object]) => object.body.toString('utf8'))
        .join('\n');

const loggedText = () => JSON.stringify(logged.map((entry) => entry.args));

async function refusal(promise: Promise<unknown>): Promise<AudioShakeApiError> {
    try {
        await promise;
    } catch (error) {
        if (error instanceof AudioShakeApiError) return error;
        throw error;
    }
    throw new Error('expected a refusal');
}

beforeEach(() => {
    logged.length = 0;
    persisted.length = 0;
    vi.clearAllMocks();
    resolveKeyedProviderCredentials.mockResolvedValue({ apiKey: KEY });
    getProviderModel.mockResolvedValue({ audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-align' } });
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
    _setAudioShakeTaskClock(() => 1_760_000_000_000);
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
});

// ── Submission ────────────────────────────────────────────────────────

describe('lyric transcription — submission', () => {
    it('reads the audio as batch transcription names it, and sends the language cut to ISO 639-1', async () => {
        expectPending(await pickup('audio-transcribe', { audioS3Uri: AUDIO, language: 'en-US' }));
        expect(api.posts).toEqual([
            {
                url: 'https://derived.s3.amazonaws.com/t-1/master.wav?X-Amz-Signature=PRESIGNSECRET',
                targets: [{ model: 'transcription', formats: ['json'], language: 'en' }],
                webhookUrl: CALLBACK,
                metadata: 'job-1:r0',
            },
        ]);
    });

    it.each([undefined, '', 'auto', 'AUTO'])('sends no language for %j, so AudioShake detects it', async (language) => {
        expectPending(await pickup('audio-transcribe', { audioUri: AUDIO, language }));
        expect(api.posts[0]?.targets).toEqual([{ model: 'transcription', formats: ['json'] }]);
    });

    it('refuses a missing audio naming the field a transcription caller sends, submitting nothing', async () => {
        const error = await refusal(pickup('audio-transcribe', { audioUrl: 'https://example.test/a.wav' }));
        expect(error.code).toBe('AUDIOSHAKE_INPUT_MISSING');
        expect(error.message).toContain('input.audioS3Uri');
        expect(api.posts).toEqual([]);
    });
});

describe('lyric alignment — submission', () => {
    it('uploads the transcript and sends it as a presigned transcriptUrl, which is stored nowhere else', async () => {
        const transcript = 'Under neon light\nI walk the line';
        expectPending(await pickup('audio-align', { audioUri: AUDIO, transcript, language: 'fr' }));

        expect(s3.text(`pipe/${TRANSCRIPT_KEY}`)).toBe(transcript);
        expect(s3.objects.get(`pipe/${TRANSCRIPT_KEY}`)?.contentType).toBe('text/plain; charset=utf-8');
        expect(api.posts).toEqual([
            {
                url: 'https://derived.s3.amazonaws.com/t-1/master.wav?X-Amz-Signature=PRESIGNSECRET',
                targets: [
                    {
                        model: 'alignment',
                        formats: ['json'],
                        language: 'fr',
                        transcriptUrl: `https://pipe.s3.amazonaws.com/${TRANSCRIPT_KEY}?X-Amz-Signature=PRESIGNSECRET`,
                    },
                ],
                webhookUrl: CALLBACK,
                metadata: 'job-1:r0',
            },
        ]);
        // The link is a credential: on the handles, in the logs — nowhere.
        expect(JSON.stringify(persisted)).not.toContain('X-Amz-Signature');
        expect(loggedText()).not.toContain('X-Amz-Signature');
    });

    it('sends no transcript when the request has none, and AudioShake transcribes before it aligns', async () => {
        expectPending(await pickup('audio-align', { audioUri: AUDIO, transcript: '   ' }));
        expect(api.posts[0]?.targets).toEqual([{ model: 'alignment', formats: ['json'] }]);
        expect(s3.puts.filter((id) => id.includes('transcript'))).toEqual([]);
    });
});

describe('a request AudioShake cannot honour, refused before anything is billed', () => {
    it.each([
        ['audio-transcribe', { audioS3Uri: AUDIO, language: 'english' }, 'AUDIOSHAKE_LANGUAGE_INVALID'],
        ['audio-align', { audioUri: AUDIO, language: 'e' }, 'AUDIOSHAKE_LANGUAGE_INVALID'],
        [
            'audio-align',
            { audioUri: AUDIO, transcript: 'a b', transcriptSpans: [{ start: 0, end: 5, transcript: 'a b' }] },
            'AUDIOSHAKE_SPANS_UNSUPPORTED',
        ],
        ['audio-align', { audioUri: AUDIO, regions: [{ startMs: 0, endMs: 1000 }] }, 'AUDIOSHAKE_REGIONS_UNSUPPORTED'],
    ] as const)('%s with %j is refused as %s', async (mode, input, code) => {
        const error = await refusal(pickup(mode, input));
        expect(error.code).toBe(code);
        expect(error.retryable).toBe(false);
        expect(api.posts).toEqual([]);
        expect(persisted).toEqual([]);
    });
});

// ── Results ───────────────────────────────────────────────────────────

describe('the result', () => {
    const provenance = { provider: 'audioshake', modelVersion: 'unversioned', taskIds: ['task-1'] };

    it('lyric transcription: the text and language, and the envelope every transcription consumer reads', async () => {
        const outcome = expectDone(
            await completed('audio-transcribe', { audioS3Uri: AUDIO }, TRANSCRIPTION_DOC),
        );
        expect(resultDocument()).toEqual({
            schemaVersion: 1,
            producer: 'audioshake',
            model: 'audioshake/transcription',
            mode: 'audio-transcribe',
            taskId: 'task-1',
            rawUri: `s3://pipe/${RESULTS}r0/transcription.json`,
            durationSeconds: 50,
            transcription: { text: 'I walk the line\nunder neon light', language: 'en' },
            provenance,
        });
        expect(outcome.result).toEqual({
            resultUri: `s3://pipe/${RESULTS}result.json`,
            summary: { characterCount: 32, lineCount: 2, language: 'en' },
            provider: { name: 'audioshake', taskIds: ['task-1'] },
            // No timing from this model, so no segments — never invented ones.
            output: { text: 'I walk the line\nunder neon light', language: 'en', segments: [] },
        });
        expect(outcome.usage).toEqual({ audioSeconds: 50, credits: 1 });
    });

    it('lyric alignment: timed lines and words in time order, and no inline transcript', async () => {
        const outcome = expectDone(await completed('audio-align', { audioUri: AUDIO }, ALIGNMENT_DOC));
        const written = resultDocument();
        expect(written.alignment).toEqual({
            text: 'Under neon light\nI walk the line',
            language: 'en',
            lines: [
                {
                    start: 10,
                    end: 13.5,
                    text: 'Under neon light',
                    words: [
                        { start: 10, end: 10.8, text: 'Under' },
                        { start: 11, end: 11.9, text: 'neon' },
                        { start: 12.1, end: 13.5, text: 'light' },
                    ],
                },
                {
                    start: 14.2,
                    end: 17.9,
                    text: 'I walk the line',
                    words: [
                        { start: 14.2, end: 14.6, text: 'I' },
                        { start: 15.1, end: 15.6, text: 'walk' },
                        { start: 15.7, end: 16, text: 'the' },
                        { start: 16.1, end: 17.9, text: 'line' },
                    ],
                },
            ],
        });
        expect(Object.keys(written)).toEqual([
            'schemaVersion',
            'producer',
            'model',
            'mode',
            'taskId',
            'rawUri',
            'durationSeconds',
            'alignment',
            'provenance',
        ]);
        // Lines and words can be many: they stay in S3, the job carries a summary.
        expect(outcome.result).toEqual({
            resultUri: `s3://pipe/${RESULTS}result.json`,
            summary: { lineCount: 2, wordCount: 7, language: 'en' },
            provider: { name: 'audioshake', taskIds: ['task-1'] },
        });
    });

    it('stores no link — input, transcript or callback — in the result or the logs', async () => {
        expectDone(
            await completed('audio-align', { audioUri: AUDIO, transcript: 'I walk the line' }, ALIGNMENT_DOC),
        );
        const stored = storedText();
        for (const secret of SECRETS) {
            expect(stored).not.toContain(secret);
            expect(loggedText()).not.toContain(secret);
        }
    });
});

// ── Normalisers (pure) ────────────────────────────────────────────────

describe('normaliseAudioShakeAnalysis — lyric transcription', () => {
    it('keeps empty text: an instrumental has no lyrics, and that is an answer', () => {
        expect(normaliseAudioShakeAnalysis('audio-transcribe', { text: '', metadata: {} })).toEqual({
            key: 'transcription',
            block: { text: '', language: null },
            summary: { characterCount: 0, lineCount: 0 },
            dropped: 0,
        });
    });

    it.each([
        [{ text: 'la', metadata: { language: 'PT-br' } }, 'pt-br'],
        [{ text: 'la', language: 'de' }, 'de'],
        [{ text: 'la', metadata: { language: 'not a language code' } }, null],
        [{ text: 'la', metadata: { language: 7 } }, null],
    ])('reads the language of %j as %j', (document, language) => {
        const normalised = normaliseAudioShakeAnalysis('audio-transcribe', document);
        expect(normalised.key === 'transcription' && normalised.block.language).toBe(language ?? null);
    });

    it.each([[null], [[]], [{ transcript: 'LYRICSVALUE' }], [{ text: 3 }]])(
        'refuses %j as AUDIOSHAKE_RESULT_UNREADABLE, naming no value',
        (document) => {
            let thrown: unknown;
            try {
                normaliseAudioShakeAnalysis('audio-transcribe', document);
            } catch (error) {
                thrown = error;
            }
            expect(thrown).toBeInstanceOf(AudioShakeApiError);
            expect((thrown as AudioShakeApiError).code).toBe('AUDIOSHAKE_RESULT_UNREADABLE');
            expect((thrown as Error).message).not.toContain('LYRICSVALUE');
        },
    );
});

describe('normaliseAudioShakeAnalysis — lyric alignment', () => {
    it('drops unreadable lines and words, counts them, and keeps a line whose words name it', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-align', {
            lines: [
                { start: 'soon', end: 3, text: 'no time' },
                { start: -0.02, end: 2, text: ' clamped\tline ', words: [{ start: 0, end: 'x', text: 'w' }] },
                { start: 4, end: 6, words: [{ start: 4, end: 5, text: 'from' }, { start: 5, end: 6, text: 'words' }] },
                { start: 7, end: 7, text: 'ends where it starts' },
            ],
        });
        expect(normalised).toEqual({
            key: 'alignment',
            block: {
                text: 'clamped line\nfrom words',
                language: null,
                lines: [
                    { start: 0, end: 2, text: 'clamped line', words: [] },
                    {
                        start: 4,
                        end: 6,
                        text: 'from words',
                        words: [
                            { start: 4, end: 5, text: 'from' },
                            { start: 5, end: 6, text: 'words' },
                        ],
                    },
                ],
            },
            summary: { lineCount: 2, wordCount: 2 },
            // Two lines (no readable time; ends where it starts) and one word.
            dropped: 3,
        });
    });

    it('keeps an empty lines list: nothing was sung', () => {
        const normalised = normaliseAudioShakeAnalysis('audio-align', { text: '', lines: [] });
        expect(normalised.summary).toEqual({ lineCount: 0, wordCount: 0 });
    });

    it('refuses a lines list in which no line is readable, rather than reporting no lyrics', () => {
        expect(() =>
            normaliseAudioShakeAnalysis('audio-align', { lines: [{ begin: 1, finish: 2, text: 'renamed' }] }),
        ).toThrow(/lyric alignment result lists 1 entry and none is readable \(the first has keys: begin, finish, text\)/);
    });

    it.each([[{ text: 'only text' }], [{ lines: 'not a list' }], [[]]])(
        'refuses %j as AUDIOSHAKE_RESULT_UNREADABLE',
        (document) => {
            expect(() => normaliseAudioShakeAnalysis('audio-align', document)).toThrow(AudioShakeApiError);
        },
    );
});
