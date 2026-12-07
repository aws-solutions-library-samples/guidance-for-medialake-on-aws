/**
 * Higgsfield on the queued step: single-shot status reads and limit classification
 * (docs.higgsfield.ai: concepts/requests, concepts/errors, concepts/rate-limits).
 */
import { afterEach, describe, expect, it } from 'vitest';
import {
    _reset,
    _setFetchFn,
    checkHiggsfieldRequest,
    submitHiggsfieldRequest,
} from '../../infra/higgsfield-media-adapter.js';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import type { ResolvedModel } from '../../domain/models.js';

const CREDS = { apiKey: 'id:secret' };
const MODEL = { providerModelId: 'higgsfield-ai/soul/v2/standard' } as ResolvedModel;
const SUB = {
    requestId: 'r-1',
    statusUrl: 'https://api.higgsfield.ai/requests/r-1/status',
    cancelUrl: 'https://api.higgsfield.ai/requests/r-1/cancel',
    trustedOrigin: 'https://api.higgsfield.ai',
};

function answer(status: number, body: unknown, headers: Record<string, string> = {}) {
    const seen: { url: string; init?: RequestInit }[] = [];
    _setFetchFn((async (url: string, init?: RequestInit) => {
        seen.push({ url: String(url), init });
        return new Response(typeof body === 'string' ? body : JSON.stringify(body), {
            status,
            headers,
        });
    }) as typeof fetch);
    return seen;
}

afterEach(() => _reset());

describe('submit', () => {
    it('sends the job id as Idempotency-Key and the callback as hf_webhook', async () => {
        const seen = answer(200, {
            status: 'queued',
            request_id: 'r-1',
            status_url: SUB.statusUrl,
            cancel_url: SUB.cancelUrl,
        });
        await submitHiggsfieldRequest(MODEL, CREDS, {
            kind: 'image',
            prompt: 'p',
            idempotencyKey: 'job-1',
            webhookUrl: 'https://hooks.example.com/hooks/whk_a',
        });
        const url = new URL(seen[0].url);
        expect(url.searchParams.get('hf_webhook')).toBe('https://hooks.example.com/hooks/whk_a');
        expect((seen[0].init!.headers as Record<string, string>)['Idempotency-Key']).toBe('job-1');
    });

    it('treats the concurrency-limit 400 as throttled, not a bad request', async () => {
        answer(400, { detail: 'Maximum number of concurrent requests (4) has been reached' });
        const err = await submitHiggsfieldRequest(MODEL, CREDS, {
            kind: 'image',
            prompt: 'p',
        }).catch((e) => e);
        expect(err).toBeInstanceOf(MediaGenerationError);
        expect(err.throttled).toBe(true);
        expect(err.retryable).toBe(true);
    });

    it('names insufficient credits (403) as permanent', async () => {
        answer(403, { detail: 'Not enough credits' });
        const err = await submitHiggsfieldRequest(MODEL, CREDS, {
            kind: 'image',
            prompt: 'p',
        }).catch((e) => e);
        expect(err.throttled).toBe(false);
        expect(err.retryable).toBe(false);
        expect(err.message).toMatch(/insufficient credits/);
    });

    it('a plain validation 400 stays permanent', async () => {
        answer(400, { detail: 'prompt is required' });
        const err = await submitHiggsfieldRequest(MODEL, CREDS, { kind: 'image' }).catch((e) => e);
        expect(err.throttled).toBe(false);
        expect(err.retryable).toBe(false);
    });
});

describe('checkHiggsfieldRequest (one read, no sleeping)', () => {
    it('reports a running request as pending', async () => {
        answer(200, { status: 'in_progress', request_id: 'r-1' });
        expect(await checkHiggsfieldRequest(SUB, CREDS, 'image')).toEqual({
            state: 'pending',
            status: 'in_progress',
        });
    });

    it('normalizes a completed image', async () => {
        answer(200, {
            status: 'completed',
            request_id: 'r-1',
            images: [{ url: 'https://cdn/x.jpg' }],
        });
        const read = await checkHiggsfieldRequest(SUB, CREDS, 'image');
        expect(read.state === 'done' && read.result.items[0].url).toBe('https://cdn/x.jpg');
    });

    it('fails nsfw and failed permanently, naming the correlation id', async () => {
        answer(200, { status: 'nsfw', request_id: 'r-1' }, { 'x-correlation-id': 'corr-9' });
        const err = await checkHiggsfieldRequest(SUB, CREDS, 'image').catch((e) => e);
        expect(err.retryable).toBe(false);
        expect(err.message).toMatch(/corr-9/);
    });

    it('a 5xx read is retryable (the job parks and reads again)', async () => {
        answer(503, 'down');
        const err = await checkHiggsfieldRequest(SUB, CREDS, 'image').catch((e) => e);
        expect(err.retryable).toBe(true);
    });

    it('never sends the key to a status URL on another origin', async () => {
        const seen = answer(200, { status: 'completed' });
        await expect(
            checkHiggsfieldRequest({ ...SUB, statusUrl: 'https://evil.example/s' }, CREDS, 'image'),
        ).rejects.toThrow();
        expect(seen).toHaveLength(0);
    });
});
