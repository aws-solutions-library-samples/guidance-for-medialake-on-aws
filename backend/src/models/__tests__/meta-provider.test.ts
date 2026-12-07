/**
 * Meta Model API provider tests.
 *
 * Grouped in one file because the provider is one unit of behaviour spread over
 * four modules — chat adapter, transcription adapter, catalog discovery and seeded
 * pricing — and the properties worth pinning are the ones where Meta differs from
 * the provider it most resembles (Fireworks):
 *
 * - it publishes NO embeddings model, so the embedding path must refuse it by name
 *   rather than building a client that 404s at request time;
 * - its speech-to-text takes multipart audio BYTES and only WAV, not a URL, which
 *   is unlike every other external transcription provider here;
 * - `GET /v1/models` carries no capability information at all, so the catalog rows
 *   come from declared families — and the families are what make `transcribe` and
 *   `image` derive correctly;
 * - its rates are seeded from a published page because it has no rate API.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { ResolvedModel } from '../domain/models.js';

const {
    toAiSdkModel,
    toAiSdkEmbeddingModel,
    META_BASE_URL,
} = await import('../infra/provider-adapters.js');
const {
    transcribeWithMeta,
    normalizeMetaTranscription,
    metaLanguageBias,
    TranscriptionError,
    _setFetchFn,
    _resetFetchFn,
} = await import('../infra/transcription-adapters.js');
const {
    syncMetaModels,
    familyFor,
    _setFetchFn: _setSyncFetchFn,
    _resetFetchFn: _resetSyncFetchFn,
} = await import('../workers/catalog-sync/sync-meta.js');
const { SEEDED_PRICES } = await import('../domain/price-seed.js');
const { deriveCapabilities } = await import('../domain/catalog-resolver.js');
const { buildDestinationProfile } = await import('../domain/destination-profile.js');

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'meta/muse-spark-1.3',
        providerId: 'meta',
        providerModelId: 'muse-spark-1.3',
        region: '',
        status: 'active',
        capabilities: ['chat'],
        inputModalities: ['text'],
        outputModalities: ['text'],
        ...overrides,
    } as unknown as ResolvedModel;
}

// ─── Chat adapter ─────────────────────────────────────────────────────

describe('Meta chat adapter', () => {
    it('builds a language model from an API key', () => {
        const built = toAiSdkModel(model(), { apiKey: 'LLM|1|secret' });
        expect(built).toBeTruthy();
        // The id the caller invokes is the id the catalog stored — no profile
        // prefixing or remapping, unlike Bedrock.
        expect(built.modelId).toBe('muse-spark-1.3');
    });

    it('refuses to build without an API key', () => {
        expect(() => toAiSdkModel(model(), undefined)).toThrow(/requires an API key/);
    });

    it('points at the published base URL', () => {
        expect(META_BASE_URL).toBe('https://api.meta.ai/v1');
    });
});

describe('Meta embedding path', () => {
    it('refuses by name, because Meta publishes no embeddings model', () => {
        // The failure that matters: folded into the OpenAI-compatible arm this would
        // construct happily and then 404 at request time, which reads as an outage.
        expect(() =>
            toAiSdkEmbeddingModel(model({ providerModelId: 'muse-spark-1.3' }), {
                apiKey: 'k',
            }),
        ).toThrow(/no embedding surface/);
    });
});

// ─── Destination profile ──────────────────────────────────────────────

describe('Meta destination profile', () => {
    it('declares the protocol features the gates depend on', () => {
        const profile = buildDestinationProfile(model());
        expect(profile.supportsRoles).toBe(true);
        expect(profile.supportsToolUse).toBe(true);
        expect(profile.supportsNativeStructuredOutput).toBe(true);
        // A real discount on the busiest path; declaring it false would forgo it.
        expect(profile.supportsPromptCaching).toBe(true);
        expect(profile.requiresCredentials).toBe(true);
        // Pegasus-only protocol features.
        expect(profile.supportsTimeBasedSegmentation).toBe(false);
        expect(profile.supportsEntityAnchor).toBe(false);
    });
});

// ─── Catalog discovery ────────────────────────────────────────────────

describe('Meta catalog discovery', () => {
    afterEach(() => _resetSyncFetchFn());

    function respondWith(ids: string[]) {
        _setSyncFetchFn(
            vi.fn(async () =>
                new Response(
                    JSON.stringify({
                        object: 'list',
                        data: ids.map((id) => ({ id, object: 'model', created: 1_714_502_400 })),
                    }),
                    { status: 200, headers: { 'content-type': 'application/json' } },
                ),
            ) as unknown as typeof globalThis.fetch,
        );
    }

    it('maps the families so transcribe and image DERIVE correctly', async () => {
        respondWith(['muse-spark-1.3', 'muse-voice-transcribe-1.0', 'muse-image-1.0']);

        const { models } = await syncMetaModels('t-1', 'k');
        const byId = Object.fromEntries(models.map((m) => [m.providerModelId, m]));

        // The whole point of the declared families: `GET /v1/models` says nothing
        // about modality, so these derivations come from the table.
        expect(deriveCapabilities(byId['muse-voice-transcribe-1.0'])).toContain('transcribe');
        expect(deriveCapabilities(byId['muse-image-1.0'])).toContain('image');
        expect(deriveCapabilities(byId['muse-spark-1.3'])).toContain('chat');
    });

    it('records the ASR model as audio-in, text-out and not streaming', async () => {
        respondWith(['muse-voice-transcribe-1.0']);
        const { models } = await syncMetaModels('t-1', 'k');
        expect(models[0].inputModalities).toEqual(['audio']);
        expect(models[0].outputModalities).toEqual(['text']);
        // Its streaming form is a WebSocket, not a streamed HTTP response.
        expect(models[0].responseStreamingSupported).toBe(false);
    });

    it('carries the Muse Spark context window as metadata', async () => {
        respondWith(['muse-spark-1.3']);
        const { models } = await syncMetaModels('t-1', 'k');
        expect(models[0].metadata?.maxInputTokens).toBe(1_048_576);
    });

    it('treats a contributor variant as the same protocol as its tier sibling', () => {
        // The tier changes the price, not the wire shape, so prefix matching covers it
        // without an entry per variant.
        expect(familyFor('muse-spark-1.3-contributor').family).toBe('muse-spark');
        expect(familyFor('muse-spark-1.4').family).toBe('muse-spark');
    });

    it('registers an unknown id as chat rather than dropping it', () => {
        // A model launched after this table was written stays usable the day it
        // appears; invisible-until-edited would be the worse failure.
        expect(familyFor('muse-something-new-2.0').family).toBe('muse-spark');
    });

    it('reports a failed listing with the status', async () => {
        _setSyncFetchFn(
            vi.fn(async () => new Response('nope', { status: 401 })) as unknown as typeof globalThis.fetch,
        );
        await expect(syncMetaModels('t-1', 'bad')).rejects.toThrow(/401/);
    });
});

// ─── Transcription ────────────────────────────────────────────────────

const META_RESPONSE = {
    sessionId: '9f1c',
    transcript: 'How is the weather? It is raining.',
    audioDurationMs: 8240,
    turns: [
        { turnId: 1, startMs: 1520, endMs: 4640, transcript: 'How is the weather?', speaker: 'A' },
        { turnId: 2, startMs: 5900, endMs: 8240, transcript: 'It is raining.', speaker: 'B' },
    ],
};

describe('normalizeMetaTranscription', () => {
    it('maps turn boundaries to OTIO ranges with duration, never an end time', () => {
        const result = normalizeMetaTranscription(META_RESPONSE);
        expect(result.segments).toHaveLength(2);
        const first = result.segments[0];
        expect(first.timeRange.startTime.value).toBeCloseTo(1.52);
        expect(first.timeRange.duration.value).toBeCloseTo(3.12);
        expect(first.timeRange).not.toHaveProperty('endTime');
        expect(first.speaker).toBe('A');
        // Meta reports no per-turn confidence; null means "did not say".
        expect(first.confidence).toBeNull();
    });

    it('prefers the MEASURED audio duration over the last turn end', () => {
        // It is also the billed quantity, so deriving it from the final turn would
        // under-report trailing silence.
        const result = normalizeMetaTranscription({
            ...META_RESPONSE,
            audioDurationMs: 12_000,
        });
        expect(result.durationSeconds).toBeCloseTo(12);
    });

    it('keeps the top-level transcript, which is present even with no turns', () => {
        // PUSH_TO_TALK returns an empty turns array; the transcript is still complete.
        const result = normalizeMetaTranscription({
            transcript: 'one run of text',
            turns: [],
            audioDurationMs: 4000,
        });
        expect(result.text).toBe('one run of text');
        expect(result.segments).toEqual([]);
    });

    it('reports no language, because Meta echoes none', () => {
        // languageBias is a steer, not a verdict — returning it would present a
        // request parameter as a measurement.
        expect(normalizeMetaTranscription(META_RESPONSE).language).toBeNull();
    });

    it('treats a blank speaker label as unattributed', () => {
        const result = normalizeMetaTranscription({
            transcript: 'x',
            audioDurationMs: 2000,
            turns: [{ startMs: 0, endMs: 1000, transcript: 'x', speaker: '' }],
        });
        expect(result.segments[0].speaker).toBeNull();
    });
});

describe('transcribeWithMeta', () => {
    const asrModel = model({
        modelId: 'meta/muse-voice-transcribe-1.0',
        providerModelId: 'muse-voice-transcribe-1.0',
        capabilities: ['transcribe'],
        inputModalities: ['audio'],
    });

    beforeEach(() => _resetFetchFn());
    afterEach(() => _resetFetchFn());

    /** Answers the audio GET then the ASR POST. */
    function stubFetch(asrStatus = 200, asrBody: unknown = META_RESPONSE) {
        const calls: { url: string; init?: RequestInit }[] = [];
        const fn = vi.fn(async (url: unknown, init?: RequestInit) => {
            calls.push({ url: String(url), init });
            if (String(url).includes('/v1/asr/transcribe')) {
                return new Response(JSON.stringify(asrBody), { status: asrStatus });
            }
            return new Response(new Uint8Array([1, 2, 3, 4]), {
                status: 200,
                headers: { 'content-length': '4' },
            });
        });
        _setFetchFn(fn as unknown as typeof globalThis.fetch);
        return calls;
    }

    it('uploads the fetched bytes as multipart and returns segments', async () => {
        const calls = stubFetch();

        const result = await transcribeWithMeta(asrModel, { apiKey: 'k' }, {
            audioUrl: 'https://signed/audio.wav',
        });

        expect(result.segments).toHaveLength(2);
        // The audio was FETCHED first, then posted — Meta takes bytes, not a URL.
        expect(calls[0].url).toBe('https://signed/audio.wav');
        expect(calls[1].url).toContain('/v1/asr/transcribe');
        expect(calls[1].init?.body).toBeInstanceOf(FormData);
    });

    it('asks for ENDPOINTING by default, never PUSH_TO_TALK', async () => {
        // PUSH_TO_TALK is Meta's default and returns NO turns, so the transcript would
        // arrive with no timings at all.
        const calls = stubFetch();
        await transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/a.wav' });

        const form = calls[1].init?.body as FormData;
        const settings = JSON.parse(await (form.get('request') as Blob).text());
        expect(settings.mode).toBe('ENDPOINTING');
        expect(settings.audioEncoding).toBe('WAV');
        expect(settings.model).toBe('muse-voice-transcribe-1.0');
    });

    it('asks for DIARIZATION when the caller wants speaker labels', async () => {
        const calls = stubFetch();
        await transcribeWithMeta(
            asrModel,
            { apiKey: 'k' },
            { audioUrl: 'https://s/a.wav', diarize: true },
        );
        const form = calls[1].init?.body as FormData;
        const settings = JSON.parse(await (form.get('request') as Blob).text());
        expect(settings.mode).toBe('DIARIZATION');
    });

    it('reports whether speakers actually came back, rather than assuming', async () => {
        const calls = stubFetch();
        const result = await transcribeWithMeta(
            asrModel,
            { apiKey: 'k' },
            { audioUrl: 'https://s/a.wav', diarize: true },
        );
        expect(result.diarizationRequested).toBe(true);
        expect(result.diarized).toBe(true);
        expect(calls).toHaveLength(2);
    });

    it('names the WAV constraint on a 400, which is its usual cause', async () => {
        stubFetch(400, { error: 'unsupported audio' });
        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/a.mp3' }),
        ).rejects.toThrow(/mono 16-bit PCM at 16 kHz or 24 kHz/);
    });

    it('marks a 429 retryable and a rejected format not', async () => {
        stubFetch(429, {});
        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/a.wav' }),
        ).rejects.toMatchObject({ retryable: true });

        stubFetch(400, {});
        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/a.wav' }),
        ).rejects.toMatchObject({ retryable: false });
    });

    it('requires a fetchable URL, because an s3 URI cannot be read here', async () => {
        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, {
                audioUrl: '',
                audioS3Uri: 's3://b/a.wav',
            }),
        ).rejects.toThrow(/fetchable https URL/);
    });

    it('requires an API key', async () => {
        await expect(
            transcribeWithMeta(asrModel, undefined, { audioUrl: 'https://s/a.wav' }),
        ).rejects.toThrow(/requires an API key/);
    });

    it('refuses a Muse Spark model by name instead of letting Meta 400', async () => {
        // Muse Spark derives `transcribe` (audio in, text out) so a picker will offer
        // it, but /v1/asr/transcribe serves only the voice family.
        await expect(
            transcribeWithMeta(model(), { apiKey: 'k' }, { audioUrl: 'https://s/a.wav' }),
        ).rejects.toThrow(/not served by \/v1\/asr\/transcribe/);
    });

    it('refuses audio past the buffering bound without downloading it', async () => {
        const fn = vi.fn(async (url: unknown) => {
            if (String(url).includes('asr')) return new Response('{}', { status: 200 });
            return new Response(new Uint8Array([1]), {
                status: 200,
                // Declared, so the refusal happens before the body is read.
                headers: { 'content-length': String(200 * 1024 * 1024) },
            });
        });
        _setFetchFn(fn as unknown as typeof globalThis.fetch);

        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/big.wav' }),
        ).rejects.toThrow(/upload bound/);
        // Only the audio GET happened; nothing was uploaded.
        expect(fn).toHaveBeenCalledTimes(1);
    });

    it('says a presigned URL may have expired when the audio fetch 403s', async () => {
        _setFetchFn(
            vi.fn(async () => new Response('denied', { status: 403 })) as unknown as typeof globalThis.fetch,
        );
        await expect(
            transcribeWithMeta(asrModel, { apiKey: 'k' }, { audioUrl: 'https://s/a.wav' }),
        ).rejects.toThrow(/may have expired/);
    });
});

describe('metaLanguageBias', () => {
    it('maps a code to the NAME Meta expects', () => {
        expect(metaLanguageBias('en-US')).toBe('English');
        expect(metaLanguageBias('fr')).toBe('French');
    });

    it('omits an unmapped code rather than sending a code where a name goes', () => {
        // Omitting lets the model detect the language, which is the documented
        // behaviour with no bias. Passing "sw-KE" through would bias toward nothing.
        expect(metaLanguageBias('sw-KE')).toBeNull();
        expect(metaLanguageBias(undefined)).toBeNull();
    });
});

// ─── Seeded pricing ───────────────────────────────────────────────────

describe('Meta seeded prices', () => {
    const meta = SEEDED_PRICES.filter((p) => p.providerModelId.startsWith('muse-'));

    it('prices both tiers, which are an order of magnitude apart', () => {
        const standard = meta.find((p) => p.providerModelId === 'muse-spark-1.3');
        const contributor = meta.find(
            (p) => p.providerModelId === 'muse-spark-1.3-contributor',
        );
        // Published per 1M tokens; stored per 1k.
        expect(standard?.inputPer1kTokens).toBeCloseTo(0.00125);
        expect(standard?.outputPer1kTokens).toBeCloseTo(0.00425);
        expect(contributor?.inputPer1kTokens).toBeCloseTo(0.0001);
        expect(contributor?.outputPer1kTokens).toBeCloseTo(0.0002);
    });

    it('converts the per-hour audio rate to the per-second unit this service bills', () => {
        const asr = meta.find((p) => p.providerModelId === 'muse-voice-transcribe-1.0');
        // $0.18/hour.
        expect(asr?.perAudioSecond).toBeCloseTo(0.18 / 3600);
    });

    it('prices Muse Image flat per image', () => {
        expect(meta.find((p) => p.providerModelId === 'muse-image-1.0')?.perImage).toBe(0.01);
    });

    it('prices worldwide, because Meta has no regional endpoint', () => {
        expect(meta.every((p) => p.region === '*')).toBe(true);
    });

    it('cites a source and a verification date on every row', () => {
        // Required by the seed contract: a number with no citation is
        // indistinguishable from a guess.
        for (const price of meta) {
            expect(price.source).toMatch(/^https:\/\//);
            expect(price.note).toMatch(/Read \d{4}-\d{2}-\d{2}/);
            expect(price.effectiveFrom).toMatch(/^\d{4}-\d{2}-\d{2}T/);
        }
    });
});
