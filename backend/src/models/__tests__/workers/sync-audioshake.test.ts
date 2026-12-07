/**
 * Unit tests for workers/catalog-sync/sync-audioshake.ts.
 *
 * Run against the captured public catalog (`fixtures/audioshake-models.json`, 30
 * models), because the properties worth pinning are the ones the live response is
 * known to stress: the two spellings of the gated access state, models whose output
 * formats put them in different modality classes, limits and languages published for
 * only some models, and entries the documentation does not describe at all.
 *
 * What must never regress: an access state the parser does not recognise fails
 * CLOSED, every row stays listed while its Media Lake mode is unwired, and a broken
 * response throws instead of reconciling the catalog to empty.
 *
 */

import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { warn } = vi.hoisted(() => ({ warn: vi.fn() }));
vi.mock('@aws-lambda-powertools/logger', () => ({
    // A function, not an arrow: the module calls `new Logger(...)`, and an arrow
    // implementation is not constructible.
    Logger: vi.fn().mockImplementation(function () {
        return { info: vi.fn(), warn, error: vi.fn(), debug: vi.fn() };
    }),
}));

import {
    AUDIOSHAKE_MODEL_MODES,
    AUDIOSHAKE_WIRED_MODES,
    syncAudioShakeModels,
    toAudioShakeModels,
    type AudioShakeMode,
} from '../../workers/catalog-sync/sync-audioshake.js';
import {
    AudioShakeApiError,
    _resetAudioShakeFetchFn,
    _setAudioShakeFetchFn,
} from '../../infra/audioshake-client.js';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import type { ProviderModel } from '../../domain/models.js';

type CatalogEntry = Record<string, unknown> & { id: string };

const FIXTURE = JSON.parse(
    readFileSync(new URL('../fixtures/audioshake-models.json', import.meta.url), 'utf8'),
) as { models: CatalogEntry[] };

const NOW = '2026-10-14T00:00:00.000Z';

/** The catalog the fixture maps to, keyed by model id. */
function rows(
    body: unknown = FIXTURE,
    wiredModes?: ReadonlySet<AudioShakeMode>,
): Map<string, ProviderModel> {
    const models = toAudioShakeModels(body, 't-1', { now: NOW, ...(wiredModes ? { wiredModes } : {}) });
    return new Map(models.map((m) => [m.providerModelId, m]));
}

/** A fixture entry by id, copied so a test can alter it. */
function entry(id: string, overrides: Record<string, unknown> = {}): CatalogEntry {
    const found = FIXTURE.models.find((m) => m.id === id);
    if (!found) throw new Error(`fixture has no '${id}'`);
    return { ...structuredClone(found), ...overrides };
}

const only = (...entries: unknown[]) => ({ models: entries });

beforeEach(() => warn.mockClear());
afterEach(() => _resetAudioShakeFetchFn());

describe('the captured catalog', () => {
    it('holds the live public catalog: 30 models, 28 enabled and 2 requestAccess', () => {
        // The fixture is the contract the rest of this suite runs against; if it is
        // re-captured and the provider's catalog moved, these numbers move first.
        expect(FIXTURE.models).toHaveLength(30);
        expect(FIXTURE.models.filter((m) => m.access === 'enabled')).toHaveLength(28);
        expect(
            FIXTURE.models.filter((m) => m.access === 'requestAccess').map((m) => m.id).sort(),
        ).toEqual(['music', 'smart_mute']);
    });
});

describe('toAudioShakeModels — every model is registered', () => {
    it('maps all 30 entries to AudioShake rows for the tenant', () => {
        const models = toAudioShakeModels(FIXTURE, 't-1', { now: NOW });

        expect(models).toHaveLength(30);
        for (const model of models) {
            expect(model).toMatchObject({
                providerId: 'audioshake',
                tenantId: 't-1',
                providerName: 'AudioShake',
                region: '',
                responseStreamingSupported: false,
                inferenceTypesSupported: ['ASYNC'],
                status: 'active',
                lastSyncedAt: NOW,
            });
        }
    });

    it('carries the provider name, category, description and credits rate', () => {
        const byId = rows();
        expect(byId.get('vocals')).toMatchObject({
            modelName: 'Vocals',
            category: 'instrumentStemSeparation',
            description: expect.stringMatching(/sung voices/i),
            creditsPerMinute: 1,
        });
        // The live rate, not the documented 1.0: the sync trusts the response.
        expect(byId.get('other-x-guitar')?.creditsPerMinute).toBe(1.5);
        expect(byId.get('diarization')?.creditsPerMinute).toBe(0.1);
    });

    it('omits a rate AudioShake does not publish rather than reporting it as free', () => {
        const byId = rows();
        expect('creditsPerMinute' in byId.get('music')!).toBe(false);
        expect('creditsPerMinute' in byId.get('smart_mute')!).toBe(false);

        const [odd] = toAudioShakeModels(only(entry('vocals', { creditsPerMinute: '1' })), 't-1');
        expect('creditsPerMinute' in odd).toBe(false);
    });

    it('falls back to the id when the provider gives no name', () => {
        const [model] = toAudioShakeModels(only(entry('vocals', { name: undefined })), 't-1');
        expect(model.modelName).toBe('vocals');
    });

    it('declares the audio-analysis spec, with no invented model version', () => {
        const vocals = rows().get('vocals')!;
        expect(vocals.audioAnalysis).toEqual({
            modelVersion: 'unversioned',
            outputFormats: ['aiff', 'wav', 'flac', 'mp3', 'mp4'],
            mode: 'audio-separate',
        });
    });
});

describe('toAudioShakeModels — access', () => {
    it('reads the live `requestAccess` spelling as request_access', () => {
        const byId = rows();
        expect(byId.get('music')?.access).toBe('request_access');
        expect(byId.get('smart_mute')?.access).toBe('request_access');
        expect(byId.get('vocals')?.access).toBe('enabled');
        expect([...byId.values()].filter((m) => m.access === 'enabled')).toHaveLength(28);
        expect(warn).not.toHaveBeenCalled();
    });

    it.each(['request_access', 'RequestAccess', 'REQUEST_ACCESS'])(
        'reads the documented %s spelling as request_access, without a warning',
        (spelling) => {
            const [model] = toAudioShakeModels(only(entry('vocals', { access: spelling })), 't-1');
            expect(model.access).toBe('request_access');
            expect(warn).not.toHaveBeenCalled();
        },
    );

    it.each([
        ['an unknown value', 'pending'],
        ['a differently-cased enabled', 'Enabled'],
        ['a non-string', true],
        ['null', null],
    ])('fails CLOSED on %s, with a warning', (_label, access) => {
        const [model] = toAudioShakeModels(only(entry('vocals', { access })), 't-1');
        expect(model.access).toBe('request_access');
        expect(warn).toHaveBeenCalledWith(
            expect.stringMatching(/access/i),
            expect.objectContaining({ providerModelId: 'vocals' }),
        );
    });

    it('fails CLOSED when the access field is missing', () => {
        const withoutAccess = entry('vocals');
        delete withoutAccess.access;
        const [model] = toAudioShakeModels(only(withoutAccess), 't-1');
        expect(model.access).toBe('request_access');
        expect(warn).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ providerModelId: 'vocals', access: 'missing' }),
        );
    });
});

describe('toAudioShakeModels — modalities and modes', () => {
    it('files a stem model as audio/video in, audio out, reached through audio-separate', () => {
        const vocals = rows().get('vocals')!;
        expect(vocals.inputModalities).toEqual(['audio', 'video']);
        expect(vocals.outputModalities).toEqual(['audio']);
        expect(vocals.audioAnalysis?.mode).toBe('audio-separate');
    });

    it.each([
        ['diarization', 'audio-diarize'],
        ['music_detection', 'audio-detect-music'],
        ['music_identification', 'audio-identify-music'],
    ])('files JSON-only %s as metadata out, reached through %s', (id, mode) => {
        const model = rows().get(id)!;
        expect(model.outputModalities).toEqual(['metadata']);
        expect(model.audioAnalysis?.mode).toBe(mode);
    });

    it('files lyric transcription as text out', () => {
        const transcription = rows().get('transcription')!;
        expect(transcription.inputModalities).toEqual(['audio', 'video']);
        expect(transcription.outputModalities).toEqual(['text']);
        expect(transcription.audioAnalysis?.mode).toBe('audio-transcribe');
    });

    it('files alignment as text out, with the transcript input declared as text', () => {
        const alignment = rows().get('alignment')!;
        expect(alignment.inputModalities).toEqual(['audio', 'video', 'text']);
        expect(alignment.outputModalities).toEqual(['text']);
        expect(alignment.audioAnalysis?.mode).toBe('audio-align');
    });

    it('defaults the inputs to audio and video when the entry declares none', () => {
        const [model] = toAudioShakeModels(only(entry('vocals', { inputs: undefined })), 't-1');
        expect(model.inputModalities).toEqual(['audio', 'video']);
    });

    it('maps every documented model id, including drum_kit, which the public catalog omits', () => {
        expect(AUDIOSHAKE_MODEL_MODES.drum_kit).toBe('audio-separate');
        for (const model of FIXTURE.models) {
            if (model.id === 'smart_mute') continue;
            expect(AUDIOSHAKE_MODEL_MODES[model.id], model.id).toBeDefined();
        }
        // Deliberately unmapped: AudioShake documents no request contract for it.
        expect('smart_mute' in AUDIOSHAKE_MODEL_MODES).toBe(false);
    });

    it('treats an unknown audio-out model as a separation, and an unknown JSON model as unknown', () => {
        const separation = { ...entry('vocals'), id: 'cowbell', name: 'Cowbell' };
        const analysis = { ...entry('diarization'), id: 'mood_detection', name: 'Mood' };
        // Nothing wired, so the separation's gate message is visible.
        const byId = rows(only(separation, analysis), new Set());

        expect(byId.get('cowbell')?.audioAnalysis?.mode).toBe('audio-separate');
        expect(byId.get('cowbell')?.unsupportedReason).toBe(
            'Media Lake does not invoke AudioShake audio-separate models yet.',
        );
        expect(byId.get('mood_detection')?.outputModalities).toEqual(['metadata']);
        expect(byId.get('mood_detection')?.audioAnalysis).not.toHaveProperty('mode');
        expect(byId.get('mood_detection')?.unsupportedReason).toBe(
            'AudioShake lists this model, but Media Lake does not know its result contract yet.',
        );
    });

    it('does not resolve a mode through the object prototype', () => {
        const [model] = toAudioShakeModels(
            only({ ...entry('diarization'), id: 'constructor' }),
            't-1',
        );
        expect(model.audioAnalysis).not.toHaveProperty('mode');
    });

    it('derives no generative audio and no chat capability for these rows', () => {
        // Without the audio-analysis rule a stem model would sit beside text-to-speech
        // in the `audio` picker, and alignment (text in, text out) in the chat picker.
        const byId = rows();
        expect(deriveCapabilities(byId.get('vocals')!)).toEqual([]);
        expect(deriveCapabilities(byId.get('diarization')!)).toEqual([]);
        expect(deriveCapabilities(byId.get('transcription')!)).toEqual(['transcribe']);
        expect(deriveCapabilities(byId.get('alignment')!)).toEqual(['transcribe']);
    });
});

describe('toAudioShakeModels — published limits and languages', () => {
    it('carries a published duration cap, and none where AudioShake states none', () => {
        const byId = rows();
        expect(byId.get('multi_voice')?.audioAnalysis?.maxDurationSeconds).toBe(5400);
        expect(byId.get('transcription')?.audioAnalysis?.maxDurationSeconds).toBe(2700);
        expect(byId.get('alignment')?.audioAnalysis?.maxDurationSeconds).toBe(2700);
        // Absent, not zero and not "unlimited": the stem models publish no cap.
        expect(byId.get('vocals')?.audioAnalysis).not.toHaveProperty('maxDurationSeconds');
    });

    it('leaves out a duration cap that is not a positive number', () => {
        const [model] = toAudioShakeModels(
            only(entry('multi_voice', { limits: { maxInputDurationSeconds: '5400' } })),
            't-1',
        );
        expect(model.audioAnalysis).not.toHaveProperty('maxDurationSeconds');
    });

    it('carries the 57 lyric languages, and omits languages where none are published', () => {
        const byId = rows();
        expect(byId.get('transcription')?.audioAnalysis?.supportedLanguages).toHaveLength(57);
        expect(byId.get('transcription')?.audioAnalysis?.supportedLanguages).toContain('fr');
        expect(byId.get('vocals')?.audioAnalysis).not.toHaveProperty('supportedLanguages');
    });
});

describe('toAudioShakeModels — phase gating', () => {
    it('lists every model as not invocable while no mode is wired', () => {
        const models = [...rows(FIXTURE, new Set()).values()];
        expect(models).toHaveLength(30);
        expect(models.every((m) => typeof m.unsupportedReason === 'string')).toBe(true);
        expect(rows(FIXTURE, new Set()).get('transcription')?.unsupportedReason).toBe(
            'Media Lake does not invoke AudioShake audio-transcribe models yet.',
        );
    });

    it('ships every documented mode invocable: separation, the three analyses, and the lyric models', () => {
        // Phases 2, 3a and 3b: the shipped set, not an injected one. Every model the
        // table sends to a wired mode clears the gate on the next sync; only a model
        // with no mode (smart_mute) keeps a reason.
        expect([...AUDIOSHAKE_WIRED_MODES]).toEqual([
            'audio-separate',
            'audio-diarize',
            'audio-detect-music',
            'audio-identify-music',
            'audio-transcribe',
            'audio-align',
        ]);
        const byId = rows();
        for (const model of FIXTURE.models) {
            const row = byId.get(model.id)!;
            if (AUDIOSHAKE_WIRED_MODES.has(AUDIOSHAKE_MODEL_MODES[model.id])) {
                expect(row, model.id).not.toHaveProperty('unsupportedReason');
            } else {
                expect(row.unsupportedReason, model.id).toEqual(expect.any(String));
            }
        }
        expect(byId.get('vocals')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('multi_voice')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('residual')).not.toHaveProperty('unsupportedReason');
        for (const id of [
            'diarization',
            'music_detection',
            'music_identification',
            'transcription',
            'alignment',
        ]) {
            expect(byId.get(id), id).not.toHaveProperty('unsupportedReason');
            expect(byId.get(id)?.access, id).toBe('enabled');
        }
        // Still refused for its contract, and gated music is a matter of AudioShake access.
        expect(byId.get('smart_mute')?.unsupportedReason).toMatch(/request contract/);
        expect(byId.get('music')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('music')?.access).toBe('request_access');
    });

    it('refuses smart_mute for its undocumented contract, whatever is wired', () => {
        const everything = new Set<AudioShakeMode>([
            'audio-separate',
            'audio-transcribe',
            'audio-align',
            'audio-diarize',
            'audio-detect-music',
            'audio-identify-music',
        ]);
        const smartMute = rows(FIXTURE, everything).get('smart_mute')!;
        expect(smartMute.unsupportedReason).toBe(
            "AudioShake has not documented this model's request contract, so Media Lake cannot call it yet.",
        );
        expect(smartMute.audioAnalysis).not.toHaveProperty('mode');
    });

    it('clears the gate for exactly the modes that are wired', () => {
        const byId = rows(FIXTURE, new Set<AudioShakeMode>(['audio-separate']));

        expect(byId.get('vocals')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('multi_voice')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('transcription')?.unsupportedReason).toMatch(/audio-transcribe/);
        // Wired, but still gated by AudioShake: access is a separate state.
        expect(byId.get('music')).not.toHaveProperty('unsupportedReason');
        expect(byId.get('music')?.access).toBe('request_access');
    });
});

describe('toAudioShakeModels — malformed responses', () => {
    it.each([
        ['an empty object', {}],
        ['a bare array', []],
        ['models as a string', { models: 'all of them' }],
        ['null', null],
    ])('throws on %s rather than returning an empty catalog', (_label, body) => {
        expect(() => toAudioShakeModels(body, 't-1')).toThrow(AudioShakeApiError);
        expect(() => toAudioShakeModels(body, 't-1')).toThrow(/not \{ models: \[\.\.\.\] \}/);
    });

    it('skips one unreadable entry with a warning and keeps the rest', () => {
        const models = toAudioShakeModels(
            only({ id: 42, name: 'not an id' }, entry('vocals'), { ...entry('bass'), outputFormats: 'wav' }),
            't-1',
        );
        expect(models.map((m) => m.providerModelId)).toEqual(['vocals']);
        expect(warn).toHaveBeenCalledTimes(2);
        expect(warn).toHaveBeenCalledWith(
            expect.stringMatching(/Skipping/),
            expect.objectContaining({ index: 2, providerModelId: 'bass' }),
        );
    });

    it('tolerates fields it does not know and nulls where a value is optional', () => {
        const [model] = toAudioShakeModels(
            only(entry('vocals', { brandNewField: { x: 1 }, description: null, limits: null })),
            't-1',
        );
        expect(model.providerModelId).toBe('vocals');
        expect(model).not.toHaveProperty('description');
    });

    it('refuses to reconcile to empty when nothing in the response is usable', () => {
        // Returning [] would mark every stored AudioShake row `removed` on the next
        // reconcile, over what is a provider or parsing problem.
        expect(() => toAudioShakeModels(only({ id: '' }, { name: 'x' }), 't-1')).toThrow(
            /no usable model/,
        );
        expect(() => toAudioShakeModels(only(), 't-1')).toThrow(/no usable model/);
    });
});

describe('syncAudioShakeModels', () => {
    /**
     * A stub of the two calls a sync makes: the credential check (`GET /tasks`) and the
     * catalog (`GET /models`). The catalog answers 200 whatever the key, as AudioShake's
     * really does (verified live 2026-10-14: an invalid key gets the public catalog).
     */
    function answer(models: { status: number; body: unknown }, tasks = { status: 200, body: [] as unknown }) {
        const calls: { url: string; init: RequestInit }[] = [];
        _setAudioShakeFetchFn((async (url: unknown, init: unknown) => {
            calls.push({ url: String(url), init: (init ?? {}) as RequestInit });
            const reply = new URL(String(url)).pathname.endsWith('/tasks') ? tasks : models;
            return new Response(JSON.stringify(reply.body), {
                status: reply.status,
                headers: { 'content-type': 'application/json' },
            });
        }) as unknown as typeof globalThis.fetch);
        return calls;
    }

    it('checks the key on an authenticated read, then lists models with it, and maps the response', async () => {
        const calls = answer({ status: 200, body: FIXTURE });
        const models = await syncAudioShakeModels('t-1', 'as-key');

        expect(calls.map((call) => call.url)).toEqual([
            'https://api.audioshake.ai/tasks?skip=0&take=1',
            'https://api.audioshake.ai/models',
        ]);
        for (const call of calls) {
            expect(call.init.method).toBe('GET');
            expect((call.init.headers as Record<string, string>)['x-api-key']).toBe('as-key');
        }
        expect(models).toHaveLength(30);
        expect(models.every((m) => m.tenantId === 't-1')).toBe(true);
    });

    it('honours an https endpoint override and an injected wired set', async () => {
        const calls = answer({ status: 200, body: only(entry('vocals')) });
        const [vocals] = await syncAudioShakeModels(
            't-1',
            'as-key',
            'https://as.example.test/',
            new Set<AudioShakeMode>(['audio-separate']),
        );
        expect(calls.map((call) => call.url)).toEqual([
            'https://as.example.test/tasks?skip=0&take=1',
            'https://as.example.test/models',
        ]);
        expect(vocals).not.toHaveProperty('unsupportedReason');
    });

    it('fails a key the catalog would accept: /models serves the public catalog to an invalid key', async () => {
        // The live behaviour this guards against: `GET /models` answered an invalid key
        // with 200 and the defaults, while every authenticated route answered 401.
        const calls = answer(
            { status: 200, body: FIXTURE },
            { status: 401, body: { statusCode: 401, error: 'Unauthorized', message: 'Invalid API key' } },
        );
        await expect(syncAudioShakeModels('t-1', 'bad')).rejects.toMatchObject({
            name: 'AudioShakeApiError',
            code: 'AUDIOSHAKE_UNAUTHORIZED',
            retryable: false,
        });
        // The catalog is never read, so no row is written from the public defaults.
        expect(calls).toHaveLength(1);
    });

    it('throws on a catalog failure instead of returning an empty catalog', async () => {
        answer({ status: 503, body: { message: 'unavailable' } });
        await expect(syncAudioShakeModels('t-1', 'as-key')).rejects.toMatchObject({
            name: 'AudioShakeApiError',
            code: 'AUDIOSHAKE_UNAVAILABLE',
        });
    });
});
