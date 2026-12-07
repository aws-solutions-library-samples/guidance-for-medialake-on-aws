/**
 * The AudioShake transport: how a request is built, how every failure is
 * classified, and what can never appear in an error message.
 *
 * Mirrors `twelvelabs-client.test.ts`. The properties worth pinning are the ones a
 * caller acts on — `retryable` decides whether the worker re-drives, `throttled`
 * whether it parks on `Retry-After` — and the ones that leak if they regress: the
 * API key and presigned media URLs must never reach a message a job stores.
 *
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
    AUDIOSHAKE_API_BASE,
    AUDIOSHAKE_MEDIA_URL_TTL_SECONDS,
    AUDIOSHAKE_REQUEST_TIMEOUT_MS,
    AudioShakeApiError,
    _resetAudioShakeFetchFn,
    _resetAudioShakePresignFn,
    _setAudioShakeFetchFn,
    _setAudioShakePresignFn,
    audioShakeRequest,
    baseUrlFor,
    requireApiKey,
    toFetchableUrl,
} from '../../infra/audioshake-client.js';

const KEY = 'as-live-key-0123456789abcdef';
const SIGNED = 'https://media.s3.amazonaws.com/t/a.wav?X-Amz-Signature=deadbeef&X-Amz-Expires=21600';

afterEach(() => {
    _resetAudioShakeFetchFn();
    _resetAudioShakePresignFn();
});

/** Install a fetch that records its calls and answers with one response. */
function answerWith(response: Response | (() => Response)) {
    const calls: { url: string; init: RequestInit }[] = [];
    const fn = vi.fn(async (url: unknown, init: unknown) => {
        calls.push({ url: String(url), init: (init ?? {}) as RequestInit });
        return typeof response === 'function' ? response() : response;
    });
    _setAudioShakeFetchFn(fn as unknown as typeof globalThis.fetch);
    return { calls, fn };
}

function failWith(error: Error) {
    const fn = vi.fn(async () => {
        throw error;
    });
    _setAudioShakeFetchFn(fn as unknown as typeof globalThis.fetch);
    return fn;
}

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json', ...headers },
    });

const call = (overrides: Partial<Parameters<typeof audioShakeRequest>[0]> = {}) =>
    audioShakeRequest({
        credentials: { apiKey: KEY },
        method: 'GET',
        path: '/models',
        operation: 'AudioShake list models',
        ...overrides,
    });

/** Run a call that must fail and return the typed error. */
async function failure(overrides: Partial<Parameters<typeof audioShakeRequest>[0]> = {}) {
    const error = await call(overrides).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(AudioShakeApiError);
    return error as AudioShakeApiError;
}

describe('request building', () => {
    it('sends the key as a bare x-api-key header, never in the URL', async () => {
        const { calls } = answerWith(json(200, { models: [] }));
        await call();

        expect(calls).toHaveLength(1);
        expect(calls[0].url).toBe(`${AUDIOSHAKE_API_BASE}/models`);
        expect(calls[0].init.method).toBe('GET');
        const headers = calls[0].init.headers as Record<string, string>;
        expect(headers['x-api-key']).toBe(KEY);
        expect(headers.Authorization).toBeUndefined();
        expect(calls[0].url).not.toContain(KEY);
    });

    it('encodes query parameters and skips undefined ones', async () => {
        const { calls } = answerWith(json(200, { tasks: [] }));
        await call({ path: 'tasks', query: { take: 100, cursor: undefined, q: 'a b&c' } });
        expect(calls[0].url).toBe(`${AUDIOSHAKE_API_BASE}/tasks?take=100&q=a+b%26c`);
    });

    it('sends a JSON body with a content type only when there is one', async () => {
        const { calls } = answerWith(json(200, { id: 'task-1' }));
        await call({ method: 'POST', path: '/tasks', body: { url: 'https://x.test/a.wav' } });
        const headers = calls[0].init.headers as Record<string, string>;
        expect(headers['Content-Type']).toBe('application/json');
        expect(JSON.parse(String(calls[0].init.body))).toEqual({ url: 'https://x.test/a.wav' });

        const get = answerWith(json(200, {}));
        await call();
        expect((get.calls[0].init.headers as Record<string, string>)['Content-Type']).toBeUndefined();
        expect(get.calls[0].init.body).toBeUndefined();
    });

    it('returns the parsed body, and an empty object for a 204', async () => {
        answerWith(json(200, { models: [{ id: 'vocals' }] }));
        await expect(call()).resolves.toEqual({ models: [{ id: 'vocals' }] });

        answerWith(new Response(null, { status: 204 }));
        await expect(call()).resolves.toEqual({});
    });
});

describe('credentials and endpoint', () => {
    it('refuses a missing key before any request', async () => {
        const { fn } = answerWith(json(200, {}));
        const error = await failure({ credentials: {} });
        expect(error).toMatchObject({ statusCode: 422, retryable: false, code: 'MISSING_CREDENTIALS' });
        expect(fn).not.toHaveBeenCalled();
        expect(() => requireApiKey(undefined)).toThrow(AudioShakeApiError);
    });

    it('uses the public API when no endpoint is configured', () => {
        expect(baseUrlFor({ apiKey: KEY })).toBe('https://api.audioshake.ai');
    });

    it('accepts an https override and trims its trailing slash', () => {
        expect(baseUrlFor({ apiKey: KEY, endpoint: ' https://as.example.test/ ' })).toBe(
            'https://as.example.test',
        );
    });

    it.each(['http://as.example.test', 'HTTP://as.example.test', 'as.example.test', 'ftp://x'])(
        'refuses %s so the API key never travels in cleartext',
        async (endpoint) => {
            const { fn } = answerWith(json(200, {}));
            const error = await failure({ credentials: { apiKey: KEY, endpoint } });
            expect(error).toMatchObject({
                statusCode: 422,
                retryable: false,
                code: 'AUDIOSHAKE_ENDPOINT_INSECURE',
            });
            expect(error.message).not.toContain(endpoint);
            expect(fn).not.toHaveBeenCalled();
        },
    );
});

describe('transport failures', () => {
    it('sends an abort signal with every request', async () => {
        const { calls } = answerWith(json(200, {}));
        await call();
        expect(calls[0].init.signal).toBeInstanceOf(AbortSignal);
    });

    it('defaults to a 20 s timeout, inside the API function budget', () => {
        expect(AUDIOSHAKE_REQUEST_TIMEOUT_MS).toBe(20_000);
        expect(AUDIOSHAKE_REQUEST_TIMEOUT_MS).toBeLessThan(29_000);
    });

    it('turns a timeout into a retryable 503 naming the budget', async () => {
        failWith(new DOMException('The operation was aborted due to timeout', 'TimeoutError'));
        const error = await failure({ timeoutMs: 1234 });
        expect(error).toMatchObject({ retryable: true, statusCode: 503, code: 'AUDIOSHAKE_TIMEOUT' });
        expect(error.throttled).toBe(false);
        expect(error.message).toMatch(/1234 ms/);
    });

    it('turns a connection failure into a retryable 503 that reports only the error name', async () => {
        failWith(new TypeError(`fetch failed: ${AUDIOSHAKE_API_BASE}/tasks?source=${SIGNED}`));
        const error = await failure();
        expect(error).toMatchObject({ retryable: true, statusCode: 503, code: 'AUDIOSHAKE_UNREACHABLE' });
        expect(error.message).toMatch(/\(TypeError\)/);
        expect(error.message).not.toMatch(/https?:|deadbeef|api\.audioshake/);
    });
});

describe('status classification', () => {
    it.each([401, 403])('a %i is a non-retryable 422 AUDIOSHAKE_UNAUTHORIZED', async (status) => {
        answerWith(json(status, { message: 'Invalid API key' }));
        const error = await failure();
        expect(error).toMatchObject({
            statusCode: 422,
            retryable: false,
            throttled: false,
            code: 'AUDIOSHAKE_UNAUTHORIZED',
        });
        expect(error.message).toMatch(new RegExp(`returned ${status}: Invalid API key`));
    });

    it('a 429 is retryable, throttled, and carries Retry-After', async () => {
        answerWith(json(429, { message: 'Too many requests' }, { 'retry-after': '45' }));
        const error = await failure();
        expect(error).toMatchObject({
            statusCode: 503,
            retryable: true,
            throttled: true,
            code: 'AUDIOSHAKE_THROTTLED',
            retryAfterSeconds: 45,
        });
    });

    it('a 429 with an empty body still names the status', async () => {
        answerWith(new Response('', { status: 429 }));
        const error = await failure();
        expect(error.message).toMatch(/returned 429/);
        expect(error.retryAfterSeconds).toBeUndefined();
    });

    it.each([500, 502, 503])('a %i is a retryable 503 AUDIOSHAKE_UNAVAILABLE', async (status) => {
        answerWith(new Response('upstream error', { status }));
        const error = await failure();
        expect(error).toMatchObject({
            statusCode: 503,
            retryable: true,
            throttled: false,
            code: 'AUDIOSHAKE_UNAVAILABLE',
        });
    });

    it('honours Retry-After on a 503 and omits it when absent', async () => {
        answerWith(new Response('', { status: 503, headers: { 'retry-after': '7' } }));
        expect((await failure()).retryAfterSeconds).toBe(7);

        answerWith(new Response('', { status: 503 }));
        expect((await failure()).retryAfterSeconds).toBeUndefined();
    });

    it.each([400, 404, 409, 422])('a %i is a non-retryable 422 AUDIOSHAKE_REQUEST_REJECTED', async (status) => {
        answerWith(json(status, { error: { code: 'invalid_target', message: 'Unknown model foo' } }));
        const error = await failure();
        expect(error).toMatchObject({
            statusCode: 422,
            retryable: false,
            code: 'AUDIOSHAKE_REQUEST_REJECTED',
            providerCode: 'invalid_target',
        });
        expect(error.message).toMatch(/\(invalid_target\): Unknown model foo/);
    });

    it('a 2xx body that is not JSON is unreadable, and not retried', async () => {
        // A 2xx means AudioShake accepted the call; repeating an accepted POST /tasks
        // would submit and bill the task twice.
        answerWith(new Response('<html>ok</html>', { status: 200 }));
        const error = await failure({ method: 'POST', path: '/tasks', body: {} });
        expect(error).toMatchObject({
            statusCode: 502,
            retryable: false,
            code: 'AUDIOSHAKE_RESPONSE_UNREADABLE',
        });
        expect(error.message).not.toContain('<html>');
    });
});

describe('provider error text', () => {
    it.each([
        ['message', { message: 'bad formats' }],
        ['error', { error: 'bad formats' }],
        ['error.message', { error: { message: 'bad formats' } }],
    ])('reads the detail from `%s`', async (_field, body) => {
        answerWith(json(400, body));
        expect((await failure()).message).toMatch(/: bad formats$/);
    });

    it('accepts a numeric provider code and refuses free text as one', async () => {
        answerWith(json(400, { code: 4001, message: 'x' }));
        expect((await failure()).providerCode).toBe('4001');

        answerWith(json(400, { code: 'not an identifier, just prose', message: 'x' }));
        expect((await failure()).providerCode).toBeNull();
    });

    it('falls back to the raw body when it is not JSON, and to statusText when empty', async () => {
        answerWith(new Response('plain words', { status: 400 }));
        expect((await failure()).message).toMatch(/returned 400: plain words$/);

        answerWith(new Response('', { status: 400, statusText: 'Bad Request' }));
        expect((await failure()).message).toMatch(/returned 400: Bad Request$/);
    });

    it('survives an unreadable error body', async () => {
        _setAudioShakeFetchFn((async () =>
            ({
                ok: false,
                status: 502,
                statusText: '',
                headers: new Headers(),
                text: async () => {
                    throw new Error('stream closed');
                },
            }) as unknown as Response) as unknown as typeof globalThis.fetch);
        const error = await failure();
        expect(error).toMatchObject({ retryable: true, code: 'AUDIOSHAKE_UNAVAILABLE' });
        expect(error.message).toMatch(/returned 502/);
    });

    it('never stores a presigned media URL the provider quotes back', async () => {
        answerWith(json(400, { message: `could not download ${SIGNED}` }));
        const error = await failure();
        expect(error.message).not.toMatch(/X-Amz-Signature|deadbeef|s3\.amazonaws/);
        expect(error.message).toMatch(/could not download <url>/);
    });

    it('redacts a URL in a non-JSON error body too', async () => {
        answerWith(new Response(`upstream fetch of ${SIGNED} failed`, { status: 502 }));
        const error = await failure();
        expect(error.retryable).toBe(true);
        expect(error.message).not.toMatch(/deadbeef/);
    });

    it('never echoes the API key, even when the provider does', async () => {
        for (const [status, body] of [
            [401, { message: `key ${KEY} is revoked` }],
            [400, `rejected key=${KEY}`],
            [500, { error: { message: `${KEY}${KEY}` } }],
        ] as const) {
            answerWith(new Response(typeof body === 'string' ? body : JSON.stringify(body), { status }));
            const error = await failure();
            expect(error.message).not.toContain(KEY);
            expect(error.message).toContain('[REDACTED]');
        }
    });

    it('caps provider text at 500 characters, after the key is removed', async () => {
        // The key sits across the cut: it must be redacted before truncation, or a
        // fragment of it would survive the slice.
        answerWith(json(400, { message: `${'x'.repeat(495)}${KEY}${'y'.repeat(1000)}` }));
        const error = await failure();
        const detail = error.message.slice(error.message.indexOf(': ') + 2);
        expect(detail.length).toBe(500);
        expect(error.message).not.toContain(KEY.slice(0, 6));
    });
});

describe('toFetchableUrl', () => {
    it('passes an https URL through unchanged', async () => {
        await expect(toFetchableUrl('https://cdn.example.test/a.wav')).resolves.toBe(
            'https://cdn.example.test/a.wav',
        );
    });

    it('presigns an s3:// URI with the six-hour default TTL, or the one given', async () => {
        const presign = vi.fn(async (uri: string, ttl: number) => `https://signed.test/${ttl}?u=${uri}`);
        _setAudioShakePresignFn(presign);

        await expect(toFetchableUrl('s3://bucket/key.wav')).resolves.toBe(
            `https://signed.test/${AUDIOSHAKE_MEDIA_URL_TTL_SECONDS}?u=s3://bucket/key.wav`,
        );
        expect(AUDIOSHAKE_MEDIA_URL_TTL_SECONDS).toBe(21_600);
        await toFetchableUrl('s3://bucket/key.wav', 60);
        expect(presign).toHaveBeenLastCalledWith('s3://bucket/key.wav', 60);
    });

    it('refuses an s3:// URI it cannot presign, without echoing it', async () => {
        _setAudioShakePresignFn(async () => null);
        const error = (await toFetchableUrl('s3://secret-bucket/k').catch((e: unknown) => e)) as AudioShakeApiError;
        expect(error).toMatchObject({ statusCode: 422, retryable: false, code: 'MEDIA_REFERENCE_UNSIGNABLE' });
        expect(error.message).not.toContain('secret-bucket');
    });

    it('reports only the error name when the presigner throws', async () => {
        _setAudioShakePresignFn(async () => {
            throw new Error('cannot sign s3://secret-bucket/k');
        });
        const error = (await toFetchableUrl('s3://secret-bucket/k').catch((e: unknown) => e)) as AudioShakeApiError;
        expect(error).toMatchObject({ retryable: true, code: 'MEDIA_PRESIGN_FAILED' });
        expect(error.message).not.toContain('secret-bucket');
    });

    it.each(['http://cdn.example.test/a.wav', 'gs://bucket/a.wav', 'file:///tmp/a.wav', 'asset-123'])(
        'refuses %s by name, without echoing it',
        async (reference) => {
            const error = (await toFetchableUrl(reference).catch((e: unknown) => e)) as AudioShakeApiError;
            expect(error).toMatchObject({ statusCode: 422, retryable: false, code: 'MEDIA_REFERENCE_UNSUPPORTED' });
            expect(error.message).not.toContain(reference);
        },
    );
});
