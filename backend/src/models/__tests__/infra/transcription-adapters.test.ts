/**
 * Unit tests for the speech-to-text adapters: infra/transcription-adapters.ts
 *
 * The fixtures are the payloads captured from the LIVE fal API, not invented
 * shapes — `fal-ai/wizper` returns `{text, chunks[], languages[]}` while the
 * ElevenLabs endpoints return `{text, words[], language_code}`. Both are
 * exercised because the capability-filtered model picker can hand this service
 * either one, and a shape it silently failed to read would surface as an empty
 * transcript rather than an error.
 *
 * What these tests pin down:
 *  - OTIO output is start + DURATION, never an end (the Asset Service's
 *    `SegmentRange` invariant — a segment that carried an end would be rejected
 *    or, worse, silently misread).
 *  - A malformed cue is DROPPED rather than emitted, because segment batches are
 *    validated all-or-nothing downstream: one unusable range would discard an
 *    entire transcript.
 *  - Coarse provider cues are NOT subdivided (splitting on punctuation would
 *    fabricate timings the model never reported).
 *  - fal auth is `Key`, not `Bearer`, and the balance-lock 403 is retryable.
 */
import { mockClient } from 'aws-sdk-client-mock';
import { LambdaClient, InvokeCommand, type InvokeCommandOutput } from '@aws-sdk/client-lambda';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
    TranscriptionError,
    toTimeRange,
    normalizeFalChunks,
    normalizeFalWords,
    normalizeFalTranscription,
    transcribeWithFal,
    transcribe,
    normalizeInternalTranscription,
    _setFetchFn,
    _resetFetchFn,
} from '../../infra/transcription-adapters.js';
import type { ProviderCredentials, ResolvedModel, TimeRange } from '../../domain/models.js';
import { aliasArnFor, installRuntimeModels, lambdaView } from './runtime-lambda-fixture.js';

const lambdaMock = mockClient(LambdaClient);

// ─── Fixtures ─────────────────────────────────────────────────────────

/**
 * Captured from `POST https://fal.run/fal-ai/wizper` for a 6.02s clip.
 * Note the single coarse chunk: wizper emits roughly one per Whisper decode
 * window, so a continuous utterance arrives whole.
 */
const WIZPER_RESPONSE = {
    text: 'This is the MediaLake presign URL node end-to-end test. The video proxy carries this audio track.',
    chunks: [
        {
            timestamp: [0.7, 6.02],
            text: 'This is the MediaLake presign URL node end-to-end test. The video proxy carries this audio track.',
        },
    ],
    languages: ['en'],
};

/** Captured from the same clip via `fal-ai/elevenlabs/speech-to-text`. */
const ELEVENLABS_RESPONSE = {
    text: 'This is the MediaLeg presign URL node test. The video proxy carries this audio track.',
    words: [
        { text: 'This', start: 0.72, end: 0.9, type: 'word', speaker_id: 'speaker_0' },
        { text: ' ', start: 0.9, end: 0.92, type: 'spacing', speaker_id: 'speaker_0' },
        { text: 'is', start: 0.92, end: 1.02, type: 'word', speaker_id: 'speaker_0' },
        { text: 'the', start: 1.02, end: 1.18, type: 'word', speaker_id: 'speaker_0' },
        { text: 'MediaLeg', start: 1.18, end: 1.74, type: 'word', speaker_id: 'speaker_0' },
        { text: 'test.', start: 1.74, end: 2.2, type: 'word', speaker_id: 'speaker_0' },
        { text: 'The', start: 2.5, end: 2.68, type: 'word', speaker_id: 'speaker_0' },
        { text: 'video', start: 2.68, end: 3.0, type: 'word', speaker_id: 'speaker_0' },
        { text: 'proxy', start: 3.0, end: 3.4, type: 'word', speaker_id: 'speaker_0' },
        { text: 'carries', start: 3.4, end: 3.9, type: 'word', speaker_id: 'speaker_0' },
        { text: 'audio.', start: 3.9, end: 4.4, type: 'word', speaker_id: 'speaker_0' },
    ],
    language_code: 'eng',
    language_probability: 0.98,
};

function falModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'fal/fal-ai/wizper',
        type: 'model',
        tenantId: 't-1',
        providerId: 'fal',
        providerModelId: 'fal-ai/wizper',
        region: undefined,
        displayName: 'Whisper v3',
        description: '',
        capabilities: ['transcribe'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        inferenceTypesSupported: [],
        status: 'active' as ResolvedModel['status'],
        tags: [],
        metadata: {} as ResolvedModel['metadata'],
        deprecation: null,
        createdBy: 'u-1',
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    } as ResolvedModel;
}

const CREDS: ProviderCredentials = { apiKey: 'key-id:key-secret' };

/** Seconds at the end of an OTIO range — derived, never stored. */
function endSeconds(range: TimeRange): number {
    return (
        range.startTime.value / range.startTime.rate +
        range.duration.value / range.duration.rate
    );
}

/** A fetch double returning one JSON body. */
function jsonFetch(body: unknown, status = 200) {
    return vi.fn(async (_url?: string, _init?: RequestInit) =>
        new Response(JSON.stringify(body), {
            status,
            headers: { 'Content-Type': 'application/json' },
        }),
    );
}

afterEach(() => {
    _resetFetchFn();
    vi.restoreAllMocks();
});

// ─── toTimeRange ──────────────────────────────────────────────────────

describe('toTimeRange', () => {
    it('builds start + duration from a start/end pair', () => {
        expect(toTimeRange(0.7, 6.02)).toEqual({
            startTime: { value: 0.7, rate: 1 },
            duration: { value: expect.closeTo(5.32, 6), rate: 1 },
        });
    });

    it('never emits an end field — the OTIO invariant the segment plane enforces', () => {
        const range = toTimeRange(1, 2);
        expect(range).not.toBeNull();
        expect(Object.keys(range!)).toEqual(['startTime', 'duration']);
    });

    it('accepts a zero start', () => {
        expect(toTimeRange(0, 1)?.startTime.value).toBe(0);
    });

    it.each([
        ['a negative start', -0.5, 2],
        ['a zero duration', 3, 3],
        ['an inverted pair', 5, 4],
        ['a NaN start', Number.NaN, 4],
        ['an infinite end', 0, Number.POSITIVE_INFINITY],
    ])('returns null for %s', (_label, start, end) => {
        expect(toTimeRange(start as number, end as number)).toBeNull();
    });
});

// ─── normalizeFalChunks (wizper family) ───────────────────────────────

describe('normalizeFalChunks', () => {
    it('normalizes the live wizper payload', () => {
        const result = normalizeFalChunks(WIZPER_RESPONSE);

        expect(result.language).toBe('en');
        expect(result.text).toBe(WIZPER_RESPONSE.text);
        expect(result.segments).toHaveLength(1);
        expect(result.segments[0].timeRange.startTime.value).toBe(0.7);
        expect(endSeconds(result.segments[0].timeRange)).toBeCloseTo(6.02, 6);
        expect(result.segments[0].text).toBe(WIZPER_RESPONSE.chunks[0].text);
    });

    it('does not subdivide a coarse chunk', () => {
        // The captured chunk contains TWO sentences. Splitting it would require
        // inventing a boundary timestamp the model never reported.
        const result = normalizeFalChunks(WIZPER_RESPONSE);
        expect(result.segments).toHaveLength(1);
        expect(result.segments[0].text).toContain('end-to-end test.');
        expect(result.segments[0].text).toContain('audio track.');
    });

    it('maps each chunk to its own segment, in order', () => {
        const result = normalizeFalChunks({
            chunks: [
                { timestamp: [0, 4.5], text: 'First window.' },
                { timestamp: [4.5, 9.1], text: 'Second window.' },
            ],
            languages: ['en'],
        });

        expect(result.segments.map((s) => s.text)).toEqual(['First window.', 'Second window.']);
        expect(result.segments.map((s) => s.timeRange.startTime.value)).toEqual([0, 4.5]);
    });

    it('reports no speaker or confidence — wizper supplies neither', () => {
        const [segment] = normalizeFalChunks(WIZPER_RESPONSE).segments;
        expect(segment.speaker).toBeNull();
        expect(segment.confidence).toBeNull();
    });

    it('derives durationSeconds from the last cue end', () => {
        expect(normalizeFalChunks(WIZPER_RESPONSE).durationSeconds).toBeCloseTo(6.02, 6);
    });

    it('drops an unusable cue but keeps the rest', () => {
        // One bad range must not cost the good ones: the Asset Service validates
        // a batch all-or-nothing, so emitting it would discard everything.
        const result = normalizeFalChunks({
            chunks: [
                { timestamp: [0, 2], text: 'Good.' },
                { timestamp: [5, 5], text: 'Zero duration.' },
                { timestamp: 'nonsense', text: 'Malformed stamp.' },
                { timestamp: [6, 7] }, // no text
                { timestamp: [8, 9], text: '   ' },
                { timestamp: [10, 12], text: 'Also good.' },
            ],
        });

        expect(result.segments.map((s) => s.text)).toEqual(['Good.', 'Also good.']);
    });

    it('falls back to joining segment text when the provider omits the full text', () => {
        const result = normalizeFalChunks({
            chunks: [
                { timestamp: [0, 1], text: 'Hello' },
                { timestamp: [1, 2], text: 'world.' },
            ],
        });
        expect(result.text).toBe('Hello world.');
    });

    it('reports a null language when none is given', () => {
        expect(normalizeFalChunks({ chunks: [], text: '' }).language).toBeNull();
    });

    it('returns an empty, non-throwing result for silence', () => {
        const result = normalizeFalChunks({ text: '', chunks: [], languages: [] });
        expect(result.segments).toEqual([]);
        expect(result.text).toBe('');
        expect(result.durationSeconds).toBeNull();
    });
});

// ─── normalizeFalWords (ElevenLabs family) ────────────────────────────

describe('normalizeFalWords', () => {
    it('groups word-level timings into phrase cues', () => {
        const result = normalizeFalWords(ELEVENLABS_RESPONSE);

        // 11 word entries would be useless as timeline segments; the two
        // sentence-terminated phrases are the useful grain.
        expect(result.segments).toHaveLength(2);
        expect(result.segments[0].text).toBe('This is the MediaLeg test.');
        expect(result.segments[1].text).toBe('The video proxy carries audio.');
    });

    it('spans each cue from the first word start to the last word end', () => {
        const [first, second] = normalizeFalWords(ELEVENLABS_RESPONSE).segments;

        expect(first.timeRange.startTime.value).toBe(0.72);
        expect(endSeconds(first.timeRange)).toBeCloseTo(2.2, 6);
        expect(second.timeRange.startTime.value).toBe(2.5);
        expect(endSeconds(second.timeRange)).toBeCloseTo(4.4, 6);
    });

    it('skips spacing entries, which carry no text', () => {
        const result = normalizeFalWords(ELEVENLABS_RESPONSE);
        expect(result.segments.some((s) => /\s{2}/.test(s.text))).toBe(false);
    });

    it('carries the speaker label through for diarized audio', () => {
        const result = normalizeFalWords(ELEVENLABS_RESPONSE);
        expect(result.segments.every((s) => s.speaker === 'speaker_0')).toBe(true);
    });

    it('breaks a cue on a speaker change even mid-sentence', () => {
        const result = normalizeFalWords({
            words: [
                { text: 'Are', start: 0, end: 0.2, type: 'word', speaker_id: 'speaker_0' },
                { text: 'you', start: 0.2, end: 0.4, type: 'word', speaker_id: 'speaker_0' },
                { text: 'Yes', start: 0.5, end: 0.7, type: 'word', speaker_id: 'speaker_1' },
            ],
            language_code: 'eng',
        });

        expect(result.segments).toHaveLength(2);
        expect(result.segments[0]).toMatchObject({ text: 'Are you', speaker: 'speaker_0' });
        expect(result.segments[1]).toMatchObject({ text: 'Yes', speaker: 'speaker_1' });
    });

    it('flushes a trailing cue that never hits punctuation', () => {
        const result = normalizeFalWords({
            words: [{ text: 'Unterminated', start: 0, end: 1, type: 'word' }],
        });
        expect(result.segments.map((s) => s.text)).toEqual(['Unterminated']);
    });

    it('tightens spacing before punctuation', () => {
        const result = normalizeFalWords({
            words: [
                { text: 'Wait', start: 0, end: 0.3, type: 'word' },
                { text: ',', start: 0.3, end: 0.31, type: 'word' },
                { text: 'stop.', start: 0.4, end: 0.8, type: 'word' },
            ],
        });
        expect(result.segments[0].text).toBe('Wait, stop.');
    });

    it('reads the language from language_code', () => {
        expect(normalizeFalWords(ELEVENLABS_RESPONSE).language).toBe('eng');
    });

    it('prefers the provider full text over the joined cues', () => {
        // The grouped cues drop some words; the provider's own text is canonical.
        expect(normalizeFalWords(ELEVENLABS_RESPONSE).text).toBe(ELEVENLABS_RESPONSE.text);
    });

    it('skips words with unusable timings', () => {
        const result = normalizeFalWords({
            words: [
                { text: 'Fine.', start: 0, end: 1, type: 'word' },
                { text: 'Broken', start: 'x', end: 2, type: 'word' },
                { text: 'Also fine.', start: 3, end: 4, type: 'word' },
            ],
        });
        expect(result.segments.map((s) => s.text)).toEqual(['Fine.', 'Also fine.']);
    });
});

// ─── normalizeFalTranscription (shape detection) ──────────────────────

describe('normalizeFalTranscription', () => {
    it('routes a chunk payload to the chunk normalizer', () => {
        const result = normalizeFalTranscription(WIZPER_RESPONSE);
        expect(result.segments).toHaveLength(1);
        expect(result.language).toBe('en');
    });

    it('routes a word payload to the word normalizer', () => {
        const result = normalizeFalTranscription(ELEVENLABS_RESPONSE);
        expect(result.segments).toHaveLength(2);
        expect(result.segments[0].speaker).toBe('speaker_0');
    });

    it('prefers chunks when a payload somehow carries both', () => {
        const result = normalizeFalTranscription({
            chunks: WIZPER_RESPONSE.chunks,
            words: ELEVENLABS_RESPONSE.words,
            languages: ['en'],
        });
        expect(result.segments).toHaveLength(1);
    });

    it('surfaces a timing-less text payload with no segments rather than failing', () => {
        // `fal-ai/speech-to-text` returns `{output, partial}` — the text is real,
        // but there is no honest range to attach to it.
        const result = normalizeFalTranscription({ output: 'Bare text with no timings.' });
        expect(result.text).toBe('Bare text with no timings.');
        expect(result.segments).toEqual([]);
        expect(result.durationSeconds).toBeNull();
    });

    it('throws when the payload carries no readable transcript at all', () => {
        expect(() => normalizeFalTranscription({ partial: false })).toThrow(TranscriptionError);
    });
});

// ─── transcribeWithFal (transport) ────────────────────────────────────

describe('transcribeWithFal', () => {
    it('posts to the endpoint id with fal Key auth, not Bearer', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, { audioUrl: 'https://x/y.mp3' });

        const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        expect(url).toBe('https://fal.run/fal-ai/wizper');
        const headers = init.headers as Record<string, string>;
        expect(headers.Authorization).toBe('Key key-id:key-secret');
        expect(headers.Authorization).not.toMatch(/Bearer/);
    });

    it('pins chunk_level to segment — the only value wizper accepts', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, { audioUrl: 'https://x/y.mp3' });

        const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
        expect(body).toMatchObject({
            audio_url: 'https://x/y.mp3',
            task: 'transcribe',
            chunk_level: 'segment',
        });
    });

    it('omits the language key when no hint is given', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, { audioUrl: 'https://x/y.mp3' });

        const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
        expect(body).not.toHaveProperty('language');
    });

    it('forwards a language hint', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            language: 'fr',
        });

        const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
        expect(body.language).toBe('fr');
    });

    it('switches the task to translate', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            translate: true,
        });

        const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
        expect(body.task).toBe('translate');
    });

    it('honours a credential endpoint override', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(
            falModel(),
            { apiKey: 'k:s', endpoint: 'https://proxy.internal/fal/' },
            { audioUrl: 'https://x/y.mp3' },
        );

        expect(fetchMock.mock.calls[0][0]).toBe('https://proxy.internal/fal/fal-ai/wizper');
    });

    it('uses the provider model id verbatim as the endpoint path', async () => {
        const fetchMock = jsonFetch(ELEVENLABS_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(
            falModel({ providerModelId: 'fal-ai/elevenlabs/speech-to-text/scribe-v2' }),
            CREDS,
            { audioUrl: 'https://x/y.mp3' },
        );

        expect(fetchMock.mock.calls[0][0]).toBe(
            'https://fal.run/fal-ai/elevenlabs/speech-to-text/scribe-v2',
        );
    });

    it('rejects a missing API key before making a request', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await expect(
            transcribeWithFal(falModel(), undefined, { audioUrl: 'https://x/y.mp3' }),
        ).rejects.toThrow(/requires an API key/);
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('treats the balance-lock 403 as retryable', async () => {
        // Observed live: this 403 came back from queue.fal.run while fal.run was
        // concurrently succeeding on the same key, then cleared. Failing hard
        // would abort a pipeline over a condition that resolves in seconds.
        _setFetchFn(
            jsonFetch(
                { detail: 'User is locked. Reason: Exhausted balance. Top up to continue.' },
                403,
            ) as unknown as typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        }).catch((e) => e);

        expect(err).toBeInstanceOf(TranscriptionError);
        expect(err.retryable).toBe(true);
        expect(err.statusCode).toBe(403);
    });

    it('treats an ordinary 403 as non-retryable', async () => {
        _setFetchFn(
            jsonFetch({ detail: 'Forbidden' }, 403) as unknown as typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        }).catch((e) => e);

        expect(err.retryable).toBe(false);
    });

    it.each([
        [429, true],
        [500, true],
        [502, true],
        [503, true],
        [400, false],
        [404, false],
        [422, false],
    ])('classifies HTTP %i retryable=%s', async (status, retryable) => {
        _setFetchFn(
            jsonFetch({ detail: 'boom' }, status as number) as unknown as typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        }).catch((e) => e);

        expect(err.retryable).toBe(retryable);
    });

    it('treats a transport failure as retryable', async () => {
        _setFetchFn(
            vi.fn(async () => {
                throw new Error('ECONNRESET');
            }) as unknown as typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        }).catch((e) => e);

        expect(err.retryable).toBe(true);
    });

    it('reports a non-JSON body as a plain failure', async () => {
        _setFetchFn(
            vi.fn(async () => new Response('<html>gateway</html>', { status: 200 })) as unknown as
                typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        }).catch((e) => e);

        expect(err).toBeInstanceOf(TranscriptionError);
        expect(err.message).toMatch(/non-JSON/);
    });

    it('names the endpoint in the error so a bad model is identifiable', async () => {
        _setFetchFn(
            jsonFetch({ detail: 'nope' }, 422) as unknown as typeof globalThis.fetch,
        );

        const err = await transcribeWithFal(
            falModel({ providerModelId: 'fal-ai/wizper' }),
            CREDS,
            { audioUrl: 'https://x/y.mp3' },
        ).catch((e) => e);

        expect(err.message).toContain('fal-ai/wizper');
    });
});

// ─── transcribe (provider dispatch) ───────────────────────────────────

describe('transcribe', () => {
    it('dispatches fal to the fal adapter', async () => {
        _setFetchFn(jsonFetch(WIZPER_RESPONSE) as unknown as typeof globalThis.fetch);

        const result = await transcribe(falModel(), CREDS, { audioUrl: 'https://x/y.mp3' });

        expect(result.segments).toHaveLength(1);
        expect(result.language).toBe('en');
    });

    it('rejects a provider with no speech-to-text support, naming it', async () => {
        const err = await transcribe(
            falModel({ providerId: 'bedrock', providerModelId: 'amazon.nova-pro-v1:0' }),
            CREDS,
            { audioUrl: 'https://x/y.mp3' },
        ).catch((e) => e);

        expect(err).toBeInstanceOf(TranscriptionError);
        expect(err.message).toContain('bedrock');
        expect(err.statusCode).toBe(422);
    });
});

// ─── Cross-provider invariant ─────────────────────────────────────────

describe('provider-agnostic output', () => {
    it('yields the same segment shape for both providers', () => {
        // The whole point of normalizing here: a node reads one shape, so adding
        // a provider never touches a node.
        const fromChunks = normalizeFalTranscription(WIZPER_RESPONSE);
        const fromWords = normalizeFalTranscription(ELEVENLABS_RESPONSE);

        for (const result of [fromChunks, fromWords]) {
            expect(Object.keys(result).sort()).toEqual([
                'durationSeconds',
                'language',
                'segments',
                'text',
            ]);
            for (const segment of result.segments) {
                expect(Object.keys(segment).sort()).toEqual([
                    'confidence',
                    'speaker',
                    'text',
                    'timeRange',
                ]);
                expect(Object.keys(segment.timeRange).sort()).toEqual(['duration', 'startTime']);
                expect(segment.timeRange.startTime.rate).toBe(1);
                expect(segment.timeRange.duration.value).toBeGreaterThan(0);
            }
        }
    });
});

// ─── Speaker diarization ───────────────
//
// Diarization is what makes voice identity binding possible: `speaker-identify` groups
// turns by the provider's speaker tag. It is requestable but NOT guaranteed — the
// chunk-shaped endpoints (wizper, Whisper family) return no speaker whatever is asked,
// while the word-shaped ElevenLabs family carries `speaker_id`. Since the normalizers
// discriminate on RESPONSE shape, whether it happened is only knowable after the call,
// which is why the adapter reports it instead of letting the caller infer it from empty
// labels.

describe('transcribeWithFal diarization', () => {
    it('sends nothing extra when diarization is not requested', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, { audioUrl: 'https://x/y.mp3' });

        const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(body.diarize).toBeUndefined();
        expect(body.num_speakers).toBeUndefined();
        _resetFetchFn();
    });

    it('asks the provider to diarize when requested', async () => {
        const fetchMock = jsonFetch(ELEVENLABS_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            diarize: true,
        });

        const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(body.diarize).toBe(true);
        _resetFetchFn();
    });

    it('passes a positive speaker hint as num_speakers', async () => {
        const fetchMock = jsonFetch(ELEVENLABS_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            diarize: true,
            maxSpeakers: 3,
        });

        const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(body.num_speakers).toBe(3);
        _resetFetchFn();
    });

    it('omits a non-positive speaker hint rather than sending a nonsense count', async () => {
        const fetchMock = jsonFetch(ELEVENLABS_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            diarize: true,
            maxSpeakers: 0,
        });

        const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(body.num_speakers).toBeUndefined();
        expect(body.diarize).toBe(true);
        _resetFetchFn();
    });

    it('never sends the hint without the diarize flag', async () => {
        const fetchMock = jsonFetch(WIZPER_RESPONSE);
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            maxSpeakers: 2,
        });

        const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(body.num_speakers).toBeUndefined();
        _resetFetchFn();
    });

    it('reports diarized=true when the endpoint returned speaker labels', async () => {
        _setFetchFn(jsonFetch(ELEVENLABS_RESPONSE) as unknown as typeof globalThis.fetch);

        const result = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            diarize: true,
        });

        expect(result.diarizationRequested).toBe(true);
        expect(result.diarized).toBe(true);
        _resetFetchFn();
    });

    it('reports diarized=false when a chunk-shaped endpoint ignored the request', async () => {
        // THE case worth naming: wizper accepts `diarize` and returns a perfectly good
        // transcript with every speaker null. Read from the segments alone that is
        // indistinguishable from an asset in which nobody spoke.
        _setFetchFn(jsonFetch(WIZPER_RESPONSE) as unknown as typeof globalThis.fetch);

        const result = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
            diarize: true,
        });

        expect(result.diarizationRequested).toBe(true);
        expect(result.diarized).toBe(false);
        expect(result.segments.length).toBeGreaterThan(0);
        _resetFetchFn();
    });

    it('reports diarizationRequested=false when it was never asked for', async () => {
        _setFetchFn(jsonFetch(ELEVENLABS_RESPONSE) as unknown as typeof globalThis.fetch);

        const result = await transcribeWithFal(falModel(), CREDS, {
            audioUrl: 'https://x/y.mp3',
        });

        expect(result.diarizationRequested).toBe(false);
        // Still true: the endpoint labels speakers whether or not it was asked to, and
        // reporting otherwise would make the flag mean "requested" twice over.
        expect(result.diarized).toBe(true);
        _resetFetchFn();
    });
});


// ─── internal transcription (audio-intelligence B5) ───────────────────

/**
 * What these add, on top of the fal coverage above.
 *
 * The internal runner emits a `TranscriptionResult`-shaped document on purpose, and that
 * similarity is the hazard: it invites copying the payload through unvalidated. Every
 * assertion here is about a way that would fail QUIETLY —
 *
 *  - a missing `segments` array read as an empty transcript, which then publishes an
 *    empty lane over a good one and is indistinguishable from silence;
 *  - a malformed range copied instead of re-validated, which discards a whole batch
 *    downstream because the Asset Service validates segments all-or-nothing;
 *  - the ARN lookup keyed on `modelId` rather than the provider pair, which works for
 *    every direct reference and fails every ALIAS-routed call — and audio-intelligence
 *    puts every internal model behind an alias;
 *  - a presigned URL accepted where an `s3://` is required, which would have the runner
 *    fetch a credential it does not need on a job that may sit in a queue past its
 *    expiry.
 */
function internalModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        ...falModel(),
        modelId: 'lyrics-transcribe-default',
        providerId: 'internal',
        providerModelId: 'whisper-small-onnx',
        displayName: 'Whisper small (ONNX)',
        transport: 'internal-lambda',
        ...overrides,
    } as ResolvedModel;
}

const RUNNER_PAYLOAD = {
    schema: 'audio.transcription-result.v1',
    text: 'hot to go',
    language: 'en',
    durationSeconds: 4.2,
    segments: [
        {
            timeRange: { startTime: { value: 1.0, rate: 1 }, duration: { value: 1.5, rate: 1 } },
            text: 'hot to go',
            speaker: null,
            confidence: 0.82,
        },
    ],
    quality: { score: 0.82, compressionRatio: 1.1, probableLoop: false },
};

describe('normalizeInternalTranscription', () => {
    it('reads the runner payload into segments with OTIO start + duration', () => {
        const result = normalizeInternalTranscription('internal/whisper-small-onnx', RUNNER_PAYLOAD);
        expect(result.segments).toHaveLength(1);
        expect(result.segments[0].timeRange.startTime.value).toBe(1.0);
        expect(result.segments[0].timeRange.duration.value).toBe(1.5);
        expect(result.segments[0].timeRange).not.toHaveProperty('endTime');
        expect(result.text).toBe('hot to go');
        expect(result.language).toBe('en');
        expect(result.segments[0].confidence).toBe(0.82);
    });

    it('reports speaker as null rather than omitting it', () => {
        // 'nobody was labelled' and 'the field is missing' are different answers.
        const result = normalizeInternalTranscription('internal/whisper-small-onnx', RUNNER_PAYLOAD);
        expect(result.segments[0].speaker).toBeNull();
    });

    it('REFUSES a payload with no segments array instead of calling it empty', () => {
        expect(() =>
            normalizeInternalTranscription('internal/whisper-small-onnx', {
                text: 'something',
                language: 'en',
            }),
        ).toThrow(/no 'segments' array/);
    });

    it('rejects a non-object payload', () => {
        expect(() => normalizeInternalTranscription('m', 'a string')).toThrow(/expected an object/);
        expect(() => normalizeInternalTranscription('m', null)).toThrow(/expected an object/);
    });

    describe('per-word probability', () => {
        // The reason this needs its own block: m2cv6 derives every sentence's `confidence`
        // from the mean of these, so an adapter that drops them cannot produce a sentence
        // confidence at all — which is how every sentence this pipeline emitted carried 0.0
        // while the decoder upstream had the numbers.
        const withWords = (words: unknown) => ({
            ...RUNNER_PAYLOAD,
            segments: [{ ...RUNNER_PAYLOAD.segments[0], words }],
        });

        it('carries the words the runner reported', () => {
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                withWords([
                    { word: 'hot', probability: 0.9 },
                    { word: 'to', probability: 0.81 },
                ]),
            );
            expect(result.segments[0].words).toEqual([
                { word: 'hot', probability: 0.9 },
                { word: 'to', probability: 0.81 },
            ]);
        });

        it('omits the field entirely when the decoder reported none', () => {
            // Absent and empty are different answers: one means "this decoder does not
            // score words", the other means "it scored none of them".
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                RUNNER_PAYLOAD,
            );
            expect(result.segments[0]).not.toHaveProperty('words');
        });

        it('drops a word whose probability is not a usable number rather than clamping it', () => {
            // A clamped 0 or 1 would move m2cv6's sentence mean with nothing recording that
            // a number was invented.
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                withWords([
                    { word: 'good', probability: 0.5 },
                    { word: 'nan', probability: Number.NaN },
                    { word: 'high', probability: 1.4 },
                    { word: 'low', probability: -0.1 },
                    { word: 'missing' },
                    { probability: 0.5 },
                ]),
            );
            expect(result.segments[0].words).toEqual([{ word: 'good', probability: 0.5 }]);
        });

        it('omits the field when every reported word was unusable', () => {
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                withWords([{ word: 'nan', probability: Number.NaN }]),
            );
            expect(result.segments[0]).not.toHaveProperty('words');
        });

        it('ignores a words value that is not an array', () => {
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                withWords('hot to go'),
            );
            expect(result.segments[0]).not.toHaveProperty('words');
        });
    });

    describe('the quality block', () => {
        // This fixture has carried a `quality` block since it was written, and nothing
        // asserted it survived normalization — so it did not. The signals reached the
        // runner's response and were dropped here, which is why no asset ever had
        // `transcriptProbableLoop` and a transcript that looped eight times could not
        // be told from a clean one by any filter.
        it('carries the decoder signals through', () => {
            const result = normalizeInternalTranscription(
                'internal/whisper-small-onnx',
                RUNNER_PAYLOAD,
            );
            expect(result.quality).toEqual({
                score: 0.82,
                avgLogprob: null,
                noSpeechProb: null,
                compressionRatio: 1.1,
                probableLoop: false,
            });
        });

        it('reports probableLoop true when the runner does', () => {
            const result = normalizeInternalTranscription('m', {
                ...RUNNER_PAYLOAD,
                quality: { score: 0.26, compressionRatio: 3.37, probableLoop: true },
            });
            expect(result.quality?.probableLoop).toBe(true);
            expect(result.quality?.compressionRatio).toBe(3.37);
        });

        it('keeps a null score null instead of rendering it as zero', () => {
            // A decoder that reported no logprobs has NOT scored badly. A caller
            // thresholding on `score` must be able to tell those apart.
            const result = normalizeInternalTranscription('m', {
                ...RUNNER_PAYLOAD,
                quality: { score: null, compressionRatio: 1.4, probableLoop: false },
            });
            expect(result.quality?.score).toBeNull();
        });

        it('OMITS quality when the provider does not report it', () => {
            // Absent means "this provider does not measure quality"; an explicit null
            // would claim it measured and found nothing.
            const { quality: _dropped, ...noQuality } = RUNNER_PAYLOAD;
            const result = normalizeInternalTranscription('m', noQuality);
            expect(result).not.toHaveProperty('quality');
        });

        it('costs the quality block, never the transcript, when it is malformed', () => {
            // compressionRatio is the required field: probableLoop derives from it and
            // it is the regression signal. Without a usable one there is no block worth
            // publishing — but the cues are the payload that matters.
            for (const bad of [
                { score: 0.5, probableLoop: false },
                { compressionRatio: 'high', probableLoop: false },
                { compressionRatio: Number.NaN, probableLoop: false },
                'not an object',
                null,
            ]) {
                const result = normalizeInternalTranscription('m', {
                    ...RUNNER_PAYLOAD,
                    quality: bad,
                });
                expect(result).not.toHaveProperty('quality');
                expect(result.segments).toHaveLength(1);
                expect(result.text).toBe('hot to go');
            }
        });

        it('treats a non-boolean probableLoop as false rather than truthy', () => {
            const result = normalizeInternalTranscription('m', {
                ...RUNNER_PAYLOAD,
                quality: { compressionRatio: 1.2, probableLoop: 'yes' },
            });
            expect(result.quality?.probableLoop).toBe(false);
        });
    });

    it('drops a zero-duration cue rather than emitting it', () => {
        // One unusable range would discard the entire batch at the Asset Service.
        const result = normalizeInternalTranscription('m', {
            segments: [
                {
                    timeRange: {
                        startTime: { value: 2, rate: 1 },
                        duration: { value: 0, rate: 1 },
                    },
                    text: 'zero length',
                },
                RUNNER_PAYLOAD.segments[0],
            ],
        });
        expect(result.segments).toHaveLength(1);
        expect(result.segments[0].text).toBe('hot to go');
    });

    it('drops a cue with a negative start', () => {
        const result = normalizeInternalTranscription('m', {
            segments: [
                {
                    timeRange: {
                        startTime: { value: -1, rate: 1 },
                        duration: { value: 2, rate: 1 },
                    },
                    text: 'before the beginning',
                },
            ],
        });
        expect(result.segments).toHaveLength(0);
    });

    it('drops a cue with no text and one with no range', () => {
        const result = normalizeInternalTranscription('m', {
            segments: [
                { timeRange: RUNNER_PAYLOAD.segments[0].timeRange, text: '   ' },
                { text: 'no range at all' },
                RUNNER_PAYLOAD.segments[0],
            ],
        });
        expect(result.segments).toHaveLength(1);
    });

    it('derives the text from the cues when the payload omits it', () => {
        const result = normalizeInternalTranscription('m', {
            segments: RUNNER_PAYLOAD.segments,
        });
        expect(result.text).toBe('hot to go');
        expect(result.language).toBeNull();
    });

    it('honours a non-unit rate when converting a range', () => {
        const result = normalizeInternalTranscription('m', {
            segments: [
                {
                    timeRange: {
                        startTime: { value: 48000, rate: 48000 },
                        duration: { value: 96000, rate: 48000 },
                    },
                    text: 'one second in, two long',
                },
            ],
        });
        expect(result.segments[0].timeRange.startTime.value).toBe(1);
        expect(result.segments[0].timeRange.duration.value).toBe(2);
    });
});

describe('transcribe() dispatch for internal models', () => {
    let restore: () => void = () => {};
    afterEach(() => restore());

    it('requires audioS3Uri and does not fall back to audioUrl', async () => {
        await expect(
            transcribe(internalModel(), undefined, { audioUrl: 'https://presigned/x.wav' }),
        ).rejects.toThrow(/needs `audioS3Uri`/);
    });

    it('names the transport when it is not an internal one', async () => {
        await expect(
            transcribe(internalModel({ transport: undefined }), undefined, {
                audioUrl: 'https://x',
                audioS3Uri: 's3://b/k.wav',
            }),
        ).rejects.toThrow(/is not an internal transport/);
    });

    it('says internal-sagemaker is async-only and to resubmit with ?async=true', async () => {
        // The default branch's message would be actively misleading here: the provider
        // DOES transcribe; only this transport is async-only (MOSS on a SageMaker
        // endpoint). The caller is pointed at the transport that works.
        await expect(
            transcribe(internalModel({ transport: 'internal-sagemaker' }), undefined, {
                audioUrl: 'https://x',
                audioS3Uri: 's3://b/k.wav',
            }),
        ).rejects.toThrow(/async-only|async=true/);
    });

    it('resolves the function by PROVIDER PAIR, not by the alias modelId', async () => {
        // modelId is the alias id for an alias-routed call. Keyed on it, the lookup would
        // work for direct references and fail every aliased one — which is every call this
        // feature makes. Only the provider model is installed here.
        lambdaMock.reset();
        lambdaMock.on(InvokeCommand).resolves({
            StatusCode: 200,
            Payload: new TextEncoder().encode(
                JSON.stringify({ text: 'hi', language: 'en', segments: [] }),
            ) as NonNullable<InvokeCommandOutput['Payload']>,
        });
        restore = installRuntimeModels([lambdaView('whisper-small-onnx')]);
        await transcribe(internalModel(), undefined, { audioUrl: 'https://x', audioS3Uri: 's3://b/k.wav' });
        const [call] = lambdaMock.commandCalls(InvokeCommand);
        expect(call!.args[0].input.FunctionName).toBe(aliasArnFor('whisper-small-onnx'));
    });

    it('reports a model with no installation as MODEL_UNAVAILABLE', async () => {
        restore = installRuntimeModels([]);
        await expect(
            transcribe(internalModel(), undefined, {
                audioUrl: 'https://x',
                audioS3Uri: 's3://b/k.wav',
            }),
        ).rejects.toThrow(/not installed/);
    });
});


describe('the internal transport forwards the beam width', () => {
    // The hop between the request schema and the ASR image. A width the schema accepted
    // and this function drops is a request the caller made, the service acknowledged, and
    // the model never heard — the transcript is merely worse, with no error anywhere. Four
    // fields on this branch have already been lost at a hop exactly like this one.
    let restore: () => void = () => {};

    function payloadOf(call: number): Record<string, unknown> {
        const command = lambdaMock.commandCalls(InvokeCommand)[call];
        return JSON.parse(new TextDecoder().decode(command.args[0].input.Payload as Uint8Array));
    }

    beforeEach(() => {
        lambdaMock.reset();
        restore = installRuntimeModels([lambdaView('whisper-small-onnx')]);
        lambdaMock.on(InvokeCommand).resolves({
            StatusCode: 200,
            Payload: new TextEncoder().encode(
                JSON.stringify({ text: 'hi', language: 'en', segments: [] }),
            ) as NonNullable<InvokeCommandOutput['Payload']>,
        });
    });

    afterEach(() => restore());

    it('sends beamSize when the caller asked for one', async () => {
        await transcribe(internalModel(), undefined, {
            audioUrl: 'https://x',
            audioS3Uri: 's3://b/k.wav',
            beamSize: 2,
        });

        expect(payloadOf(0).beamSize).toBe(2);
    });

    it('sends initialPrompt when the caller supplied one', async () => {
        await transcribe(internalModel(), undefined, {
            audioUrl: 'https://x',
            audioS3Uri: 's3://b/k.wav',
            initialPrompt: 'Media Lake, Alex Bartholomew',
        });

        expect(payloadOf(0).initialPrompt).toBe('Media Lake, Alex Bartholomew');
    });

    it('omits an empty initialPrompt rather than conditioning on nothing', async () => {
        // m2cv6's default is "", and an empty string is a request to condition on nothing
        // — which the image would then have to special-case.
        await transcribe(internalModel(), undefined, {
            audioUrl: 'https://x',
            audioS3Uri: 's3://b/k.wav',
            initialPrompt: '',
        });

        expect('initialPrompt' in payloadOf(0)).toBe(false);
    });

    it('omits beamSize entirely when the caller did not ask', async () => {
        // Absent must stay absent rather than becoming an explicit 1: sending 1 would
        // override a provider whose own default is wider and silently make it worse.
        await transcribe(internalModel(), undefined, {
            audioUrl: 'https://x',
            audioS3Uri: 's3://b/k.wav',
        });

        expect('beamSize' in payloadOf(0)).toBe(false);
    });
});

describe('the internal normalizer carries the language detection through', () => {
    // A field the normalizer does not copy is a field no node can ever read, however
    // faithfully the runner reported it. This file already records that happening once — the
    // quality signals were dropped here, so `transcriptProbableLoop` was absent from every
    // asset and a looped transcript could not be filtered on. `languageConfidence` was the
    // same omission: the runner detects and reports, and the diarization document could still
    // only answer with a fabricated 0.0.
    const cue = (start: number, end: number, text: string) => ({
        timeRange: {
            startTime: { value: start, rate: 1 },
            duration: { value: end - start, rate: 1 },
        },
        text,
    });

    it('copies a detected confidence and its provenance', () => {
        const out = normalizeInternalTranscription(
            'internal/whisper-large-v3-turbo-onnx',
            {
                text: 'all right, here we are',
                language: 'en',
                segments: [cue(1.9, 3.0, 'all right, here we are')],
                languageConfidence: 0.9999,
                languageDetection: { method: 'whisper_majority_vote', probesUsed: 2 },
            },
        );

        expect(out.language).toBe('en');
        expect(out.languageConfidence).toBeCloseTo(0.9999);
        expect(out.languageDetection).toEqual({
            method: 'whisper_majority_vote',
            probesUsed: 2,
        });
    });

    it('omits the confidence entirely when the runner reported none', () => {
        // Absent, not null. Absent means "no detection happened"; null would claim one did
        // and produced nothing — which is the distinction the fabricated 0.0 destroyed.
        const out = normalizeInternalTranscription(
            'internal/whisper-large-v3-turbo-onnx',
            { text: 'hi', language: 'en', segments: [cue(0, 1, 'hi')] },
        );

        expect('languageConfidence' in out).toBe(false);
        expect('languageDetection' in out).toBe(false);
    });

    it('drops a malformed detection block without losing the transcript', () => {
        const out = normalizeInternalTranscription(
            'internal/whisper-large-v3-turbo-onnx',
            {
                text: 'hi',
                language: 'en',
                segments: [cue(0, 1, 'hi')],
                languageConfidence: 0.9,
                languageDetection: { method: '', probesUsed: 0 },
            },
        );

        expect(out.text).toBe('hi');
        expect(out.languageConfidence).toBeCloseTo(0.9);
        expect('languageDetection' in out).toBe(false);
    });

    it('ignores a non-numeric confidence', () => {
        const out = normalizeInternalTranscription(
            'internal/whisper-large-v3-turbo-onnx',
            {
                text: 'hi',
                language: 'en',
                segments: [cue(0, 1, 'hi')],
                languageConfidence: 'very',
            },
        );

        expect('languageConfidence' in out).toBe(false);
    });
});

describe('normalizeInternalTranscription: unmeasured words', () => {
    const cue = (extra: Record<string, unknown>) => ({
        text: 'Bram Okafor.',
        timeRange: {
            startTime: { value: 30.0, rate: 1 },
            duration: { value: 0.5, rate: 1 },
        },
        ...extra,
    });

    it('keeps the unavailable flag on a segment whose words have no score', () => {
        const result = normalizeInternalTranscription('internal/whisper-large-v3-turbo-ct2', {
            segments: [
                cue({ words: [{ word: 'Bram' }, { word: 'Okafor.' }], wordProbabilities: 'unavailable' }),
            ],
        });
        expect(result.segments[0].wordProbabilities).toBe('unavailable');
        expect(result.segments[0]).not.toHaveProperty('words');
    });

    it('leaves the flag absent on an ordinary segment', () => {
        const result = normalizeInternalTranscription('internal/whisper-large-v3-turbo-ct2', {
            segments: [cue({ words: [{ word: 'Bram', probability: 0.9 }] })],
        });
        expect(result.segments[0]).not.toHaveProperty('wordProbabilities');
    });

    it('carries the two quality counts when the runner reports them', () => {
        const result = normalizeInternalTranscription('internal/whisper-large-v3-turbo-ct2', {
            segments: [cue({})],
            quality: {
                compressionRatio: 1.8,
                wordTimingsEstimatedSegments: 1,
                wordProbabilitiesUnavailableSegments: 1,
            },
        });
        expect(result.quality).toMatchObject({
            wordTimingsEstimatedSegments: 1,
            wordProbabilitiesUnavailableSegments: 1,
        });
    });
});
