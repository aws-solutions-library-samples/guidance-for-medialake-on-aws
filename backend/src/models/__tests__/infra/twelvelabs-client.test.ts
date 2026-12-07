/**
 * Transport failures on the TwelveLabs client: timeouts and unreachable hosts.
 *
 * Both must become a RETRYABLE typed error, so the async worker re-drives and alias
 * failover advances, and neither may leak the request URL (which can be a
 * presigned media URL) into the message a job stores.
 *
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
    _resetTwelveLabsFetchFn,
    baseUrlFor,
    _setTwelveLabsFetchFn,
    TWELVELABS_REQUEST_TIMEOUT_MS,
    redactUrls,
    twelveLabsRequest,
    TwelveLabsApiError,
} from '../../infra/twelvelabs-client.js';

afterEach(() => _resetTwelveLabsFetchFn());

function failWith(error: Error) {
    const fn = vi.fn(async () => {
        throw error;
    });
    _setTwelveLabsFetchFn(fn as unknown as typeof globalThis.fetch);
    return fn;
}

const call = (timeoutMs?: number) =>
    twelveLabsRequest({
        credentials: { apiKey: 'k' },
        method: 'GET',
        path: '/embed-v2/tasks/t-1?sig=secret-presigned-query',
        operation: 'TwelveLabs embed task status',
        timeoutMs,
    });

describe('twelveLabsRequest transport failures', () => {
    it('sends an abort signal with every request', async () => {
        const fn = vi.fn(async (_url: unknown, init: RequestInit) => {
            expect(init.signal).toBeInstanceOf(AbortSignal);
            return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
        });
        _setTwelveLabsFetchFn(fn as unknown as typeof globalThis.fetch);
        await call();
        expect(fn).toHaveBeenCalledOnce();
    });

    it('turns a timeout into a retryable 503 naming the budget', async () => {
        failWith(new DOMException('The operation was aborted due to timeout', 'TimeoutError'));
        const error = await call(1234).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(TwelveLabsApiError);
        expect(error).toMatchObject({ retryable: true, statusCode: 503, code: 'TWELVELABS_TIMEOUT' });
        expect((error as Error).message).toMatch(/1234 ms/);
    });

    it('turns a connection failure into a retryable 503 without the URL', async () => {
        failWith(new TypeError('fetch failed: https://api.twelvelabs.io/v1.3/...?sig=secret-presigned-query'));
        const error = await call().catch((e: unknown) => e);
        expect(error).toMatchObject({ retryable: true, statusCode: 503, code: 'TWELVELABS_UNREACHABLE' });
        expect((error as Error).message).not.toMatch(/secret-presigned-query/);
    });

    it('defaults to a timeout inside the API function budget', () => {
        expect(TWELVELABS_REQUEST_TIMEOUT_MS).toBeLessThan(29_000);
    });
});

describe('provider error text', () => {
    const SIGNED = 'https://media.s3.amazonaws.com/t/a.mp4?X-Amz-Signature=deadbeef&X-Amz-Expires=21600';

    function answerWith(status: number, body: string) {
        _setTwelveLabsFetchFn((async () =>
            ({
                ok: false,
                status,
                statusText: 'Bad Request',
                text: async () => body,
            }) as unknown as Response) as unknown as typeof globalThis.fetch);
    }

    it('never stores a presigned media URL the provider quotes back', async () => {
        answerWith(400, JSON.stringify({ code: 'video_file_broken', message: `could not download ${SIGNED}` }));
        const error = (await call().catch((e: unknown) => e)) as TwelveLabsApiError;
        expect(error).toMatchObject({ statusCode: 422, providerCode: 'video_file_broken' });
        expect(error.message).not.toMatch(/X-Amz-Signature|deadbeef|s3\.amazonaws/);
        expect(error.message).toMatch(/could not download <url>/);
    });

    it('redacts a URL in a non-JSON error body too', async () => {
        answerWith(502, `upstream fetch of ${SIGNED} failed`);
        const error = (await call().catch((e: unknown) => e)) as TwelveLabsApiError;
        expect(error.retryable).toBe(true);
        expect(error.message).not.toMatch(/deadbeef/);
    });

    it('leaves text without a URL alone', () => {
        expect(redactUrls('max_tokens exceeded (98304)')).toBe('max_tokens exceeded (98304)');
        expect(redactUrls('see s3://bucket/key and http://x.test/a?b=c.')).toBe('see <url> and <url>');
    });
});

describe('endpoint override', () => {
    it('uses the public API when no endpoint is configured', () => {
        expect(baseUrlFor({ apiKey: 'k' })).toBe('https://api.twelvelabs.io/v1.3');
    });

    it('accepts an https override and trims its trailing slash', () => {
        expect(baseUrlFor({ apiKey: 'k', endpoint: 'https://tl.example.test/v1.3/' })).toBe(
            'https://tl.example.test/v1.3',
        );
    });

    it.each(['http://tl.example.test/v1.3', 'HTTP://tl.example.test', 'tl.example.test/v1.3', 'ftp://x'])(
        'refuses %s so the API key never travels in cleartext',
        async (endpoint) => {
            const fetchFn = vi.fn();
            _setTwelveLabsFetchFn(fetchFn as unknown as typeof globalThis.fetch);
            const error = await twelveLabsRequest({
                credentials: { apiKey: 'k', endpoint },
                method: 'GET',
                path: '/tasks/t-1',
                operation: 'TwelveLabs task status',
            }).catch((e: unknown) => e);
            expect(error).toMatchObject({ statusCode: 422, retryable: false, code: 'TWELVELABS_ENDPOINT_INSECURE' });
            expect((error as Error).message).not.toContain(endpoint);
            expect(fetchFn).not.toHaveBeenCalled();
        },
    );
});

describe('Retry-After', () => {
    it('carries a 429 Retry-After on the error, and nothing when absent', async () => {
        _setTwelveLabsFetchFn((async () =>
            new Response('', { status: 429, headers: { 'retry-after': '45' } })) as typeof fetch);
        const limited = await call().catch((e: unknown) => e);
        expect(limited).toMatchObject({ retryable: true, retryAfterSeconds: 45 });

        _setTwelveLabsFetchFn((async () => new Response('', { status: 503 })) as typeof fetch);
        const busy = (await call().catch((e: unknown) => e)) as TwelveLabsApiError;
        expect(busy.retryable).toBe(true);
        expect(busy.retryAfterSeconds).toBeUndefined();
    });
});
