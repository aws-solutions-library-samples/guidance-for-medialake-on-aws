/**
 * Unit tests for workers/catalog-sync/sync-elevenlabs.ts
 *
 * The catalog is static (a scoped key lacks `models_read`), so what matters is:
 * the key is verified with a generation call before any model is advertised, a
 * failed verification throws instead of emptying the catalog, and each model's
 * modalities classify it to the right capability (TTS/music/SFX audio-out,
 * Scribe audio-in → transcribe).
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import {
    ELEVENLABS_DOCUMENTED_MODELS,
    classifyListedModel,
    mergeCatalog,
    syncElevenLabsModels,
    _setFetchFn,
    _resetFetchFn,
} from '../../workers/catalog-sync/sync-elevenlabs.js';

afterEach(() => {
    _resetFetchFn();
});

function okModels(): Response {
    return new Response('[]', { status: 200 });
}

describe('syncElevenLabsModels', () => {
    it('verifies the key with a free GET /v1/models, never a billable generation', async () => {
        const fetchMock = vi.fn().mockResolvedValue(new Response('[]', { status: 200 }));
        _setFetchFn(fetchMock as unknown as typeof fetch);

        const models = await syncElevenLabsModels('t1', 'k');

        expect(fetchMock).toHaveBeenCalledTimes(1);
        const [url, init] = fetchMock.mock.calls[0];
        expect(url).toBe('https://api.elevenlabs.io/v1/models');
        expect(init.method).toBe('GET');
        expect(init.body).toBeUndefined();
        expect(init.headers['xi-api-key']).toBe('k');
        expect(models.length).toBeGreaterThan(0);
        expect(models.every((m) => m.providerId === 'elevenlabs' && m.tenantId === 't1')).toBe(true);
    });

    it.each([
        [401, { detail: { type: 'authentication_error', code: 'unauthorized', status: 'missing_permissions' } }],
        [403, { detail: { type: 'authorization_error', code: 'insufficient_permissions' } }],
    ])('accepts a scoped key the API refuses with %i for permissions only', async (status, body) => {
        _setFetchFn(vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status })) as unknown as typeof fetch);
        const models = await syncElevenLabsModels('t1', 'scoped');
        expect(models.length).toBe(ELEVENLABS_DOCUMENTED_MODELS.length);
    });

    it('registers TTS, sound effects, music and Scribe with correct modalities', async () => {
        _setFetchFn(vi.fn().mockResolvedValue(okModels()) as unknown as typeof fetch);
        const models = await syncElevenLabsModels('t1', 'k');
        const byId = new Map(models.map((m) => [m.providerModelId, m]));

        for (const id of ['eleven_v4', 'eleven_multilingual_v2', 'eleven_flash_v2_5', 'eleven_text_to_sound_v2', 'music_v2_5']) {
            expect(byId.get(id)?.inputModalities).toEqual(['text']);
            expect(byId.get(id)?.outputModalities).toEqual(['audio']);
        }
        for (const id of ['scribe_v2', 'scribe_v2_medical']) {
            expect(byId.get(id)?.inputModalities).toEqual(['audio']);
            expect(byId.get(id)?.outputModalities).toEqual(['text']);
        }
    });

    it('registers realtime and voice-changer models, flagged as not invocable here', async () => {
        _setFetchFn(vi.fn().mockResolvedValue(okModels()) as unknown as typeof fetch);
        const byId = new Map((await syncElevenLabsModels('t1', 'k')).map((m) => [m.providerModelId, m]));
        expect(byId.get('scribe_v2_realtime')?.unsupportedReason).toMatch(/WebSocket/);
        expect(byId.get('eleven_multilingual_sts_v2')?.unsupportedReason).toMatch(/voice changer/);
        expect(byId.get('eleven_ttv_v3')?.unsupportedReason).toMatch(/voice design/);
        // Invocable entries carry no flag at all (absent, not empty).
        expect('unsupportedReason' in (byId.get('scribe_v2') ?? {})).toBe(false);
    });

    it('marks music_v1 deprecated rather than removing it', async () => {
        _setFetchFn(vi.fn().mockResolvedValue(okModels()) as unknown as typeof fetch);
        const models = await syncElevenLabsModels('t1', 'k');
        expect(models.find((m) => m.providerModelId === 'music_v1')?.status).toBe('deprecated');
        expect(models.find((m) => m.providerModelId === 'music_v2_5')?.status).toBe('active');
    });

    it.each([
        [401, 'invalid_api_key'],
        [401, 'missing_api_key'],
        [500, 'internal_error'],
    ])('throws on %i %s instead of returning an empty catalog', async (status, code) => {
        const body = JSON.stringify({ detail: { code, message: 'echoed secret-ish text' } });
        _setFetchFn(vi.fn().mockResolvedValue(new Response(body, { status })) as unknown as typeof fetch);
        const error = (await syncElevenLabsModels('t1', 'bad').catch((e: Error) => e)) as Error;
        expect(error).toBeInstanceOf(Error);
        expect(error.message).toContain(String(status));
        expect(error.message).toContain(code);
        expect(error.message).not.toContain('echoed');
    });

    it('verifies against a data-residency endpoint when one is configured', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okModels());
        _setFetchFn(fetchMock as unknown as typeof fetch);
        await syncElevenLabsModels('t1', 'k', 'https://api.eu.residency.elevenlabs.io/');
        expect(fetchMock.mock.calls[0][0]).toBe('https://api.eu.residency.elevenlabs.io/v1/models');
    });
});

describe('live discovery when the key can list models', () => {
    const listing = [
        { model_id: 'eleven_multilingual_v2', name: 'Eleven Multilingual v2 (listed)', can_do_text_to_speech: true },
        { model_id: 'eleven_v5_preview', name: 'Eleven v5 Preview', can_do_text_to_speech: true },
        { model_id: 'eleven_english_sts_v3', name: 'English v3 STS', can_do_voice_conversion: true },
        { model_id: 'eleven_v5_conversational', name: 'v5 Conversational', can_do_text_to_speech: true },
        { name: 'malformed, no id' },
    ];

    it('registers every listed model and keeps the documented families the listing omits', async () => {
        _setFetchFn(
            vi.fn().mockResolvedValue(new Response(JSON.stringify(listing), { status: 200 })) as unknown as typeof fetch,
        );
        const byId = new Map((await syncElevenLabsModels('t1', 'k')).map((m) => [m.providerModelId, m]));

        // A new TTS engine is usable the day it is listed.
        expect(byId.get('eleven_v5_preview')).toMatchObject({
            inputModalities: ['text'],
            outputModalities: ['audio'],
            status: 'active',
        });
        expect('unsupportedReason' in (byId.get('eleven_v5_preview') ?? {})).toBe(false);
        // Listed but not callable here: registered, flagged.
        expect(byId.get('eleven_english_sts_v3')?.unsupportedReason).toMatch(/voice changer/);
        expect(byId.get('eleven_v5_conversational')?.unsupportedReason).toMatch(/WebSocket/);
        // /v1/models does not list Scribe, music or sound effects; they are still there.
        for (const id of ['scribe_v2', 'music_v2_5', 'eleven_text_to_sound_v2']) expect(byId.has(id)).toBe(true);
        // The documented entry keeps its curated shape; the listing supplies the name.
        expect(byId.get('eleven_multilingual_v2')?.modelName).toBe('Eleven Multilingual v2 (listed)');
        // The malformed entry is dropped, not registered with an empty id.
        expect(byId.has('')).toBe(false);
    });

    it('flags an unrecognised model type instead of guessing it can speak', () => {
        const spec = classifyListedModel({ id: 'eleven_mystery_x', name: '?', canTts: false, canVoiceConversion: false });
        expect(spec.unsupportedReason).toMatch(/not recognised/);
    });

    it('lets a documented entry win over a listed one for the same id', () => {
        const merged = mergeCatalog([
            { id: 'music_v1', name: 'Music v1', inputModalities: ['text'], outputModalities: ['audio'] },
        ]);
        expect(merged.find((m) => m.id === 'music_v1')?.deprecated).toBe(true);
    });
});
