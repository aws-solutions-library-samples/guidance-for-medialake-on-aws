/**
 * Regression: ElevenLabs failures must be classified, not fall through to
 * 500 INTERNAL_ERROR with `retryable: true`.
 *
 * Before the fix a revoked key (401), a paid-plan refusal (402 — observed live
 * on the Music API) or a rejected request (422) from the ElevenLabs adapter was
 * unrecognised, so the worker treated it as transient and the actionable
 * provider message never reached the caller. Transcription failures from the
 * same adapter must surface through the existing TranscriptionError contract.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import { toErrorOutcome } from '../../application/error-outcome.js';
import { ElevenLabsError } from '../../infra/elevenlabs-adapter.js';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import {
    _setFetchFn as setElevenLabsFetch,
    _resetFetchFn,
    generateElevenLabsAudio,
} from '../../infra/elevenlabs-adapter.js';
import { transcribe } from '../../infra/transcription-adapters.js';
import type { ResolvedModel } from '../../domain/models.js';

describe('ElevenLabsError classification', () => {
    it.each([
        [401, false, 502, 'PROVIDER_AUTH_FAILED'],
        [402, false, 502, 'PROVIDER_BILLING_REQUIRED'],
        [422, false, 502, 'PROVIDER_REJECTED_REQUEST'],
        [429, true, 503, 'PROVIDER_RATE_LIMITED'],
        [503, true, 503, 'PROVIDER_UNAVAILABLE'],
    ])('status %i → retryable=%s, http %i, %s', (statusCode, retryable, httpStatus, code) => {
        const outcome = toErrorOutcome(new ElevenLabsError('provider said no', { statusCode, retryable }));
        expect(outcome.recognised).toBe(true);
        expect(outcome.retryable).toBe(retryable);
        expect(outcome.httpStatus).toBe(httpStatus);
        expect(outcome.code).toBe(code);
        expect(outcome.message).toContain('provider said no');
    });

    it('treats a network failure (no status) as retryable and unavailable', () => {
        const outcome = toErrorOutcome(new ElevenLabsError('ECONNRESET', { retryable: true }));
        expect(outcome.retryable).toBe(true);
        expect(outcome.code).toBe('PROVIDER_UNAVAILABLE');
    });

    it('redacts key-shaped strings from the provider message', () => {
        const key = `sk_${'a'.repeat(48)}`;
        const outcome = toErrorOutcome(new ElevenLabsError(`bad key ${key}`, { statusCode: 401 }));
        expect(outcome.message).not.toContain(key);
    });

    // ElevenLabs answers a spent character quota with 401 `quota_exceeded`. By status
    // alone that read as an auth failure and pointed an operator at a working key.
    it('classifies a 401 quota_exceeded as a non-retryable quota error, not an auth failure', () => {
        const outcome = toErrorOutcome(
            new ElevenLabsError('ElevenLabs tts endpoint returned 401 (quota_exceeded)', {
                statusCode: 401,
                providerCode: 'quota_exceeded',
            }),
        );
        expect(outcome).toMatchObject({
            recognised: true,
            code: 'PROVIDER_QUOTA_EXCEEDED',
            httpStatus: 502,
            retryable: false,
        });
    });

    it.each(['invalid_api_key', 'missing_permissions', null])(
        'keeps a 401 with provider code %s an auth failure',
        (providerCode) => {
            const outcome = toErrorOutcome(
                new ElevenLabsError('ElevenLabs tts endpoint returned 401', { statusCode: 401, providerCode }),
            );
            expect(outcome.code).toBe('PROVIDER_AUTH_FAILED');
            expect(outcome.retryable).toBe(false);
        },
    );

    it('keeps a 429 concurrency refusal a retryable rate limit', () => {
        const outcome = toErrorOutcome(
            new ElevenLabsError('ElevenLabs tts endpoint returned 429 (too_many_concurrent_requests)', {
                statusCode: 429,
                retryable: true,
                providerCode: 'too_many_concurrent_requests',
            }),
        );
        expect(outcome).toMatchObject({ code: 'PROVIDER_RATE_LIMITED', retryable: true, httpStatus: 503 });
    });
});

describe('ElevenLabs adapter — failure responses carry the provider code', () => {
    afterEach(() => _resetFetchFn());

    const tts = {
        providerId: 'elevenlabs',
        providerModelId: 'eleven_multilingual_v2',
    } as unknown as ResolvedModel;

    function failing(status: number, body: unknown) {
        setElevenLabsFetch(
            vi.fn(async () => new Response(JSON.stringify(body), { status })) as unknown as typeof fetch,
        );
    }

    it('turns a 401 quota_exceeded body into a non-retryable quota error', async () => {
        failing(401, { detail: { status: 'quota_exceeded', message: 'You have 0 credits remaining' } });
        const error = await generateElevenLabsAudio(tts, { apiKey: 'k' }, { prompt: 'hi' }).catch(
            (e: unknown) => e,
        );
        expect(error).toBeInstanceOf(ElevenLabsError);
        expect((error as ElevenLabsError).providerCode).toBe('quota_exceeded');
        expect((error as ElevenLabsError).retryable).toBe(false);
        // The body's free text never reaches the message.
        expect((error as Error).message).not.toContain('credits remaining');
        expect(toErrorOutcome(error).code).toBe('PROVIDER_QUOTA_EXCEEDED');
    });

    it('keeps a 401 invalid_api_key body an auth failure', async () => {
        failing(401, { detail: { status: 'invalid_api_key', message: 'Invalid API key' } });
        const error = await generateElevenLabsAudio(tts, { apiKey: 'k' }, { prompt: 'hi' }).catch(
            (e: unknown) => e,
        );
        expect((error as ElevenLabsError).providerCode).toBe('invalid_api_key');
        expect(toErrorOutcome(error).code).toBe('PROVIDER_AUTH_FAILED');
    });

    it('does not retry a quota_exceeded refusal even when it arrives as a 429', async () => {
        failing(429, { detail: { status: 'quota_exceeded' } });
        const error = await generateElevenLabsAudio(tts, { apiKey: 'k' }, { prompt: 'hi' }).catch(
            (e: unknown) => e,
        );
        expect((error as ElevenLabsError).retryable).toBe(false);
        expect(toErrorOutcome(error)).toMatchObject({ code: 'PROVIDER_QUOTA_EXCEEDED', retryable: false });
    });
});

describe('transcribe dispatcher — elevenlabs errors use the transcription contract', () => {
    afterEach(() => _resetFetchFn());

    const scribe = {
        providerId: 'elevenlabs',
        providerModelId: 'scribe_v2',
    } as unknown as ResolvedModel;

    it('re-throws a terminal Scribe failure as a non-retryable TranscriptionError', async () => {
        setElevenLabsFetch(
            vi.fn(async (url: string) =>
                url.startsWith('https://presigned.example')
                    ? new Response(Buffer.from('a'), { status: 200 })
                    : new Response('invalid', { status: 422 }),
            ) as unknown as typeof fetch,
        );
        const error = await transcribe(scribe, { apiKey: 'k' }, {
            audioUrl: 'https://presigned.example/a.mp3',
        }).catch((e: unknown) => e);
        expect((error as Error).name).toBe('TranscriptionError');
        const outcome = toErrorOutcome(error);
        expect(outcome.code).toBe('TRANSCRIPTION_FAILED');
        expect(outcome.retryable).toBe(false);
    });

    it.each([401, 402, 403])(
        'never forwards the provider %i as the caller-facing status',
        async (providerStatus) => {
            setElevenLabsFetch(
                vi.fn(async (url: string) =>
                    url.startsWith('https://presigned.example')
                        ? new Response(Buffer.from('a'), { status: 200 })
                        : new Response('{}', { status: providerStatus }),
                ) as unknown as typeof fetch,
            );
            const error = await transcribe(scribe, { apiKey: 'k' }, {
                audioUrl: 'https://presigned.example/a.mp3',
            }).catch((e: unknown) => e);
            const outcome = toErrorOutcome(error);
            expect(outcome.httpStatus).toBe(502);
            expect(outcome.retryable).toBe(false);
        },
    );

    it('re-throws a transient Scribe failure as retryable PROVIDER_UNAVAILABLE', async () => {
        setElevenLabsFetch(
            vi.fn(async (url: string) =>
                url.startsWith('https://presigned.example')
                    ? new Response(Buffer.from('a'), { status: 200 })
                    : new Response('busy', { status: 429 }),
            ) as unknown as typeof fetch,
        );
        const error = await transcribe(scribe, { apiKey: 'k' }, {
            audioUrl: 'https://presigned.example/a.mp3',
        }).catch((e: unknown) => e);
        const outcome = toErrorOutcome(error);
        expect(outcome.code).toBe('PROVIDER_UNAVAILABLE');
        expect(outcome.retryable).toBe(true);
        expect(outcome.httpStatus).toBe(503);
    });
});

describe('MediaGenerationError (fal) classification', () => {
    it.each([
        [401, false, 502, 'PROVIDER_AUTH_FAILED'],
        [422, false, 502, 'PROVIDER_REJECTED_REQUEST'],
        [429, true, 503, 'PROVIDER_RATE_LIMITED'],
        [500, true, 503, 'PROVIDER_UNAVAILABLE'],
    ])('status %i → retryable=%s, http %i, %s', (statusCode, retryable, httpStatus, code) => {
        const outcome = toErrorOutcome(new MediaGenerationError('fal said no', { statusCode, retryable }));
        expect(outcome).toMatchObject({ recognised: true, retryable, httpStatus, code });
    });

    it('does not retry a response it could not read', () => {
        // Thrown when fal answered 200 with no media: re-running bills again for the same result.
        const outcome = toErrorOutcome(new MediaGenerationError('fal response carried no image output'));
        expect(outcome.retryable).toBe(false);
        expect(outcome.httpStatus).toBe(502);
    });
});

describe('ModelNotInvocableError', () => {
    it('is a non-retryable 422 carrying the catalog reason', async () => {
        const { ModelNotInvocableError } = await import('../../application/errors.js');
        const outcome = toErrorOutcome(
            new ModelNotInvocableError('elevenlabs/scribe_v2_realtime', 'realtime model served only over a WebSocket'),
        );
        expect(outcome).toMatchObject({ httpStatus: 422, code: 'MODEL_NOT_INVOCABLE', retryable: false });
        expect(outcome.message).toContain('WebSocket');
    });
});
