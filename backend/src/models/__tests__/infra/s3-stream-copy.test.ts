/**
 * Copying a remote artifact into S3: which links may be fetched at all, how
 * redirects are followed, how every failure is classified, and that the bearer URL
 * — path and query — never reaches an error message or a log line.
 *
 * Mirrors `audioshake-client.test.ts`. The properties pinned are the ones a caller
 * acts on (`retryable` decides a re-drive, `expired` a re-read of fresh links) and
 * the ones that leak if they regress (the link is a credential for tenant media).
 * Fetch and S3 are both in-memory fakes injected through the modules' seams.
 *
 */

import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PutObjectCommand, type S3Client } from '@aws-sdk/client-s3';

const { logged } = vi.hoisted(() => ({ logged: [] as { level: string; args: unknown[] }[] }));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        debug = (...args: unknown[]) => logged.push({ level: 'debug', args });
        info = (...args: unknown[]) => logged.push({ level: 'info', args });
        warn = (...args: unknown[]) => logged.push({ level: 'warn', args });
        error = (...args: unknown[]) => logged.push({ level: 'error', args });
    },
}));

import {
    STREAM_COPY_MAX_REDIRECTS,
    STREAM_COPY_TIMEOUT_MS,
    _resetStreamCopyFetchFn,
    _setStreamCopyFetchFn,
    copyUrlToS3,
    isHostAllowed,
} from '../../infra/s3-stream-copy.js';
import { StreamTransferError, _resetStreamUploadS3Client, _setStreamUploadS3Client } from '../../infra/s3-stream-upload.js';

const PATH_SECRET = 'p4th-s3cr3t-task-0123';
const QUERY_SECRET = 'q5ig-s3cr3t-d34dbeef';
const LINK = `https://cdn.audioshake.ai/outputs/${PATH_SECRET}/vocals.wav?X-Amz-Signature=${QUERY_SECRET}&X-Amz-Expires=3600`;
const ALLOWED = ['.audioshake.ai'] as const;
const target = { bucket: 'out-bucket', key: 'tenants/t-1/jobs/j-1/stems/vocals.wav' };

// ── Fakes ─────────────────────────────────────────────────────────────

/** An S3 client that records each command, with a copy of any body. */
function fakeS3() {
    // Loosely typed on purpose: assertions read whichever fields the command has.
    const sent: { command: string; input: Record<string, any> }[] = [];
    const send = vi.fn(async (command: unknown) => {
        const input = (command as { input: Record<string, unknown> }).input;
        sent.push({
            command: command instanceof PutObjectCommand ? 'PutObject' : (command as object).constructor.name,
            input: { ...input, ...(input.Body instanceof Uint8Array ? { Body: Buffer.from(input.Body) } : {}) },
        });
        return {};
    });
    _setStreamUploadS3Client({ send } as unknown as S3Client);
    return sent;
}

type Route = (init: RequestInit) => Response | Promise<Response>;

/** A fetch that answers each exact URL from `routes`, recording every call. */
function fakeFetch(routes: Record<string, Route>) {
    const calls: { url: string; init: RequestInit }[] = [];
    const fn = vi.fn(async (input: unknown, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, init: init ?? {} });
        const route = routes[url];
        if (!route) throw new Error(`test fetched an unrouted URL: ${url}`);
        return route(init ?? {});
    });
    _setStreamCopyFetchFn(fn as unknown as typeof globalThis.fetch);
    return calls;
}

function failingFetch(error: Error) {
    const fn = vi.fn(async () => {
        throw error;
    });
    _setStreamCopyFetchFn(fn as unknown as typeof globalThis.fetch);
    return fn;
}

/** Deterministic bytes, so a misplaced slice cannot pass by accident. */
function bytes(length: number, seed = 3): Buffer {
    const out = Buffer.alloc(length);
    for (let i = 0; i < length; i++) out[i] = (i * 31 + seed) % 251;
    return out;
}

const sha256 = (data: Uint8Array) => createHash('sha256').update(data).digest('hex');

/**
 * A body over `chunks` that pulls lazily (high-water mark 0, so nothing is read
 * until someone reads), records reads and cancellation, and can fail at the end.
 */
function streamOf(chunks: Uint8Array[], failWith?: Error) {
    const state = { pulls: 0, cancelled: false };
    let index = 0;
    const stream = new ReadableStream<Uint8Array>(
        {
            pull(controller) {
                state.pulls += 1;
                if (index < chunks.length) controller.enqueue(chunks[index++]);
                else if (failWith) controller.error(failWith);
                else controller.close();
            },
            cancel() {
                state.cancelled = true;
            },
        },
        { highWaterMark: 0 },
    );
    return { stream, state };
}

// A Uint8Array body is copied into a fresh ArrayBuffer-backed view, which is what
// the DOM `BodyInit` type accepts; a Buffer's backing store may be shared.
const ok = (body: BodyInit | Uint8Array | null, headers: Record<string, string> = {}) => () =>
    new Response(body instanceof Uint8Array ? new Uint8Array(body) : body, { status: 200, headers });
const redirect = (status: number, location?: string) => () =>
    new Response(null, { status, headers: location ? { location } : {} });
const status = (code: number) => () => new Response(`denied for ${LINK}`, { status: code });

const copy = (overrides: Partial<Parameters<typeof copyUrlToS3>[0]> = {}) =>
    copyUrlToS3({ url: LINK, ...target, allowedHosts: ALLOWED, maxBytes: 1_000_000, ...overrides });

async function failure(overrides: Partial<Parameters<typeof copyUrlToS3>[0]> = {}): Promise<StreamTransferError> {
    const error = await copy(overrides).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(StreamTransferError);
    return error as StreamTransferError;
}

beforeEach(() => {
    logged.length = 0;
});

afterEach(() => {
    _resetStreamCopyFetchFn();
    _resetStreamUploadS3Client();
});

// ── The allowlist ─────────────────────────────────────────────────────

describe('isHostAllowed', () => {
    it.each([
        ['an exact entry', 'cdn.audioshake.ai', ['cdn.audioshake.ai'], true],
        ['an exact entry, whatever the case', 'CDN.AudioShake.AI', ['cdn.audioshake.ai'], true],
        ['an exact entry, not its siblings', 'api.audioshake.ai', ['cdn.audioshake.ai'], false],
        ['an exact entry, not its subdomains', 'cdn.audioshake.ai', ['audioshake.ai'], false],
        ['a suffix entry, for a subdomain', 'cdn.audioshake.ai', ['.audioshake.ai'], true],
        ['a suffix entry, for a deeper subdomain', 'a.b.audioshake.ai', ['.audioshake.ai'], true],
        ['a suffix entry, for the bare domain', 'audioshake.ai', ['.audioshake.ai'], true],
        ['a suffix entry, on whole labels only', 'evilaudioshake.ai', ['.audioshake.ai'], false],
        ['a suffix entry, not as a prefix', 'audioshake.ai.evil.test', ['.audioshake.ai'], false],
        ['the trailing dot of a fully-qualified name', 'cdn.audioshake.ai.', ['cdn.audioshake.ai'], true],
        ['an empty allowlist, which admits nothing', 'cdn.audioshake.ai', [], false],
        ['a bare dot, which is not a domain', 'cdn.audioshake.ai', ['.'], false],
        ['an empty entry', 'cdn.audioshake.ai', [''], false],
    ])('%s', (_case, host, allowed, expected) => {
        expect(isHostAllowed(host, allowed)).toBe(expected);
    });
});

// ── Copying ───────────────────────────────────────────────────────────

describe('copying an allowed link', () => {
    it('streams the body into S3 and reports its size and sha256', async () => {
        const sent = fakeS3();
        const data = bytes(3000);
        const { stream } = streamOf([data.subarray(0, 1000), data.subarray(1000, 2500), data.subarray(2500)]);
        const calls = fakeFetch({ [LINK]: ok(stream, { 'content-type': 'audio/wav', 'content-length': '3000' }) });

        const result = await copy({ maxBytes: 3000 });

        expect(calls).toHaveLength(1);
        expect(calls[0].init).toMatchObject({ method: 'GET', redirect: 'manual' });
        expect(calls[0].init.signal).toBeInstanceOf(AbortSignal);
        expect(result).toEqual({
            bucket: target.bucket,
            key: target.key,
            uri: `s3://${target.bucket}/${target.key}`,
            sizeBytes: 3000,
            sha256: sha256(data),
            contentType: 'audio/wav',
        });
        expect(sent.map((s) => s.command)).toEqual(['PutObject']);
        expect(Buffer.compare(sent[0].input.Body, data)).toBe(0);
        expect(sent[0].input.ContentType).toBe('audio/wav');
    });

    it("stores the caller's content type instead of the response header", async () => {
        const sent = fakeS3();
        fakeFetch({ [LINK]: ok(bytes(10), { 'content-type': 'application/octet-stream' }) });
        const result = await copy({ contentType: 'audio/wav' });
        expect(result.contentType).toBe('audio/wav');
        expect(sent[0].input.ContentType).toBe('audio/wav');
    });

    it('budgets five minutes for the whole transfer by default', () => {
        expect(STREAM_COPY_TIMEOUT_MS).toBe(5 * 60 * 1000);
        expect(STREAM_COPY_MAX_REDIRECTS).toBe(3);
    });

    it('accepts a fractional budget, as one derived from remaining invocation time can be, and refuses none at all', async () => {
        fakeS3();
        fakeFetch({ [LINK]: ok(bytes(10)) });
        await expect(copy({ timeoutMs: 1500.7 })).resolves.toMatchObject({ sizeBytes: 10 });
        await expect(copy({ timeoutMs: 0 })).rejects.toThrow(RangeError);
    });
});

describe('a link that is never fetched', () => {
    it.each([
        ['plain http', LINK.replace('https:', 'http:')],
        ['ftp', `ftp://cdn.audioshake.ai/outputs/${PATH_SECRET}`],
        ['a data URI', 'data:audio/wav;base64,UklGRg=='],
        ['an s3 URI', `s3://audioshake-out/${PATH_SECRET}`],
        ['credentials in the authority', `https://user:${QUERY_SECRET}@cdn.audioshake.ai/${PATH_SECRET}`],
        ['a host off the allowlist', `https://evil.example.test/outputs/${PATH_SECRET}?sig=${QUERY_SECRET}`],
        ['a host that only ends with the allowed domain', `https://evilaudioshake.ai/${PATH_SECRET}`],
        ['not a URL at all', `cdn.audioshake.ai/${PATH_SECRET}`],
    ])('%s is refused as ARTIFACT_HOST_NOT_ALLOWED', async (_case, url) => {
        const sent = fakeS3();
        const calls = fakeFetch({});
        const error = await failure({ url });
        expect(error).toMatchObject({ code: 'ARTIFACT_HOST_NOT_ALLOWED', retryable: false, statusCode: 422 });
        expect(calls).toHaveLength(0);
        expect(sent).toHaveLength(0);
    });

    it('names the refused host, so an operator can fix the allowlist', async () => {
        fakeFetch({});
        const error = await failure({ url: `https://evil.example.test/outputs/${PATH_SECRET}` });
        expect(error.message).toContain('evil.example.test');
    });
});

// ── Redirects ─────────────────────────────────────────────────────────

describe('redirects', () => {
    const RELATIVE = `/v2/${PATH_SECRET}/vocals.wav?sig=${QUERY_SECRET}`;
    const HOP_2 = `https://cdn.audioshake.ai${RELATIVE}`;
    const HOP_3 = `https://files.audioshake.ai/blob/${PATH_SECRET}?sig=${QUERY_SECRET}`;

    it('follows allowed hops, resolving a relative Location against its own hop, and drops each redirect body', async () => {
        fakeS3();
        const data = bytes(500);
        const firstBody = streamOf([bytes(5)]);
        const calls = fakeFetch({
            [LINK]: () => new Response(firstBody.stream, { status: 302, headers: { location: RELATIVE } }),
            [HOP_2]: redirect(307, HOP_3),
            [HOP_3]: ok(data),
        });

        const result = await copy();

        expect(calls.map((c) => c.url)).toEqual([LINK, HOP_2, HOP_3]);
        expect(calls.every((c) => c.init.redirect === 'manual')).toBe(true);
        expect(firstBody.state.cancelled).toBe(true);
        expect(result.sha256).toBe(sha256(data));
    });

    it('refuses a hop to a host off the allowlist without requesting it', async () => {
        const sent = fakeS3();
        const calls = fakeFetch({ [LINK]: redirect(302, `https://evil.example.test/collect?u=${QUERY_SECRET}`) });
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_HOST_NOT_ALLOWED', retryable: false });
        expect(error.message).toContain('evil.example.test');
        expect(calls).toHaveLength(1);
        expect(sent).toHaveLength(0);
    });

    it('refuses a hop that downgrades to http, even on an allowed host', async () => {
        const calls = fakeFetch({ [LINK]: redirect(301, LINK.replace('https:', 'http:')) });
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_HOST_NOT_ALLOWED', retryable: false });
        expect(calls).toHaveLength(1);
    });

    it('refuses a protocol-relative hop to another host', async () => {
        const calls = fakeFetch({ [LINK]: redirect(303, '//evil.example.test/x') });
        const error = await failure();
        expect(error.code).toBe('ARTIFACT_HOST_NOT_ALLOWED');
        expect(calls).toHaveLength(1);
    });

    it(`stops a redirect loop after ${STREAM_COPY_MAX_REDIRECTS} hops`, async () => {
        const sent = fakeS3();
        const calls = fakeFetch({ [LINK]: redirect(302, LINK) });
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_REJECTED', retryable: false, upstreamStatus: 302 });
        expect(error.message).toMatch(/more than 3 times/);
        // The first request plus three followed redirects; the fourth is refused.
        expect(calls).toHaveLength(1 + STREAM_COPY_MAX_REDIRECTS);
        expect(sent).toHaveLength(0);
    });

    it('rejects a redirect with no Location', async () => {
        fakeFetch({ [LINK]: redirect(302) });
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_REJECTED', retryable: false, upstreamStatus: 302 });
    });
});

// ── Classification ────────────────────────────────────────────────────

describe('failure classification', () => {
    it.each([500, 502, 503, 504, 429])('%i is a retryable ARTIFACT_FETCH_FAILED carrying the status', async (code) => {
        fakeFetch({ [LINK]: status(code) });
        const error = await failure();
        expect(error).toMatchObject({
            code: 'ARTIFACT_FETCH_FAILED',
            retryable: true,
            statusCode: 503,
            upstreamStatus: code,
            expired: false,
        });
    });

    it.each([400, 401, 404, 410])('%i is a non-retryable ARTIFACT_FETCH_REJECTED', async (code) => {
        fakeFetch({ [LINK]: status(code) });
        const error = await failure();
        expect(error).toMatchObject({
            code: 'ARTIFACT_FETCH_REJECTED',
            retryable: false,
            statusCode: 422,
            upstreamStatus: code,
            expired: false,
        });
    });

    it('403 is rejected with the expired hint, so the caller re-reads fresh links', async () => {
        fakeFetch({ [LINK]: status(403) });
        const error = await failure();
        expect(error).toMatchObject({
            code: 'ARTIFACT_FETCH_REJECTED',
            retryable: false,
            upstreamStatus: 403,
            expired: true,
        });
        expect(error.message).toMatch(/fresh link/);
    });

    it('a connection failure is retryable and reports only the error name', async () => {
        failingFetch(new TypeError(`fetch failed: ${LINK}`));
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_FAILED', retryable: true, statusCode: 503, upstreamStatus: null });
        expect(error.message).toContain('(TypeError)');
        expect(error.message).toContain('cdn.audioshake.ai');
    });

    it('a timeout before the response is retryable and names the budget', async () => {
        fakeFetch({
            [LINK]: (init) =>
                new Promise<Response>((_resolve, reject) => {
                    init.signal?.addEventListener('abort', () => reject(init.signal?.reason));
                }),
        });
        const error = await failure({ timeoutMs: 20 });
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_FAILED', retryable: true, statusCode: 503 });
        expect(error.message).toContain('did not finish within 20 ms');
    });

    it('a body that stalls past the timeout is retryable, and nothing is written', async () => {
        const sent = fakeS3();
        fakeFetch({
            // As Node's fetch does: aborting the request's signal errors its body stream.
            [LINK]: (init) =>
                new Response(
                    new ReadableStream<Uint8Array>({
                        start(controller) {
                            controller.enqueue(bytes(100));
                            init.signal?.addEventListener('abort', () => controller.error(init.signal?.reason));
                        },
                    }),
                    { status: 200 },
                ),
        });
        const error = await failure({ timeoutMs: 20 });
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_FAILED', retryable: true });
        expect(error.message).toContain('did not finish within 20 ms');
        expect(sent).toHaveLength(0);
    });

    it('a body that breaks mid-stream is retryable, and nothing is written', async () => {
        const sent = fakeS3();
        const { stream } = streamOf([bytes(100), bytes(100)], new TypeError('terminated'));
        fakeFetch({ [LINK]: ok(stream) });
        const error = await failure();
        expect(error).toMatchObject({ code: 'ARTIFACT_FETCH_FAILED', retryable: true, upstreamStatus: null });
        expect(error.message).toContain('(TypeError)');
        expect(sent).toHaveLength(0);
    });
});

// ── The size cap ──────────────────────────────────────────────────────

describe('the size cap', () => {
    it('refuses a declared Content-Length over the cap before reading a byte', async () => {
        const sent = fakeS3();
        const { stream, state } = streamOf([bytes(5000)]);
        fakeFetch({ [LINK]: ok(stream, { 'content-length': '5000' }) });

        const error = await failure({ maxBytes: 4096 });

        expect(error).toMatchObject({ code: 'ARTIFACT_TOO_LARGE', retryable: false, statusCode: 422 });
        expect(error.message).toContain('5000');
        expect(state.pulls).toBe(0);
        expect(state.cancelled).toBe(true);
        expect(sent).toHaveLength(0);
    });

    it('refuses a body that outgrows the cap with no Content-Length, and stops reading it', async () => {
        const sent = fakeS3();
        const { stream, state } = streamOf([bytes(2000), bytes(2000), bytes(2000), bytes(2000)]);
        fakeFetch({ [LINK]: ok(stream) });

        const error = await failure({ maxBytes: 4096 });

        expect(error).toMatchObject({ code: 'ARTIFACT_TOO_LARGE', retryable: false });
        expect(state.cancelled).toBe(true);
        expect(state.pulls).toBeLessThan(4);
        expect(sent).toHaveLength(0);
    });
});

// ── The link never leaks ──────────────────────────────────────────────

describe('the presigned link', () => {
    it('never appears, path or query, in any error message or logged field', async () => {
        fakeS3();
        const errors: Error[] = [];
        const attempt = async (overrides: Partial<Parameters<typeof copyUrlToS3>[0]> = {}) => {
            const error = await copy(overrides).catch((e: unknown) => e);
            if (error instanceof Error) errors.push(error);
        };

        fakeFetch({});
        await attempt({ url: `https://evil.example.test/outputs/${PATH_SECRET}?X-Amz-Signature=${QUERY_SECRET}` });
        await attempt({ url: LINK.replace('https:', 'http:') });
        fakeFetch({ [LINK]: redirect(302, `https://evil.example.test/${PATH_SECRET}?X-Amz-Signature=${QUERY_SECRET}`) });
        await attempt();
        fakeFetch({ [LINK]: redirect(302, LINK) });
        await attempt();
        for (const code of [403, 404, 500]) {
            fakeFetch({ [LINK]: status(code) });
            await attempt();
        }
        failingFetch(new TypeError(`fetch failed for ${LINK}`));
        await attempt();
        fakeFetch({ [LINK]: ok(bytes(10), { 'content-length': '999999999' }) });
        await attempt();
        fakeFetch({ [LINK]: ok(streamOf([bytes(10)], new TypeError(`socket hang up ${LINK}`)).stream) });
        await attempt();
        // And a success through a redirect, so the info and debug lines are covered too.
        const hop = `https://files.audioshake.ai/${PATH_SECRET}?X-Amz-Signature=${QUERY_SECRET}`;
        fakeFetch({ [LINK]: redirect(302, hop), [hop]: ok(bytes(10)) });
        await attempt();

        expect(errors).toHaveLength(10);
        const logText = JSON.stringify(logged);
        // The capture is live: the hosts were logged, so absence below is meaningful.
        expect(logText).toContain('files.audioshake.ai');
        expect(logText).toContain('evil.example.test');
        for (const text of [logText, ...errors.flatMap((e) => [e.message, String(e.stack), JSON.stringify(e)])]) {
            expect(text).not.toContain(PATH_SECRET);
            expect(text).not.toContain(QUERY_SECRET);
            expect(text).not.toContain('X-Amz-Signature');
        }
    });
});
