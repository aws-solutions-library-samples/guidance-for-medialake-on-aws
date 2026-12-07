/**
 * The shared fetch for untrusted URLs.
 *
 * Runs against the test transport (the stubbable global fetch, see
 * `__tests__/setup/safe-fetch.ts`) and a fake resolver, so nothing here resolves DNS
 * or opens a socket. The pinned production transport is covered separately in
 * `safe-fetch-pinning.test.ts`.
 *
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TEST_DNS, TEST_DNS_STALL, TEST_PUBLIC_ADDRESS } from '../setup/safe-fetch.js';

const {
    blockedAddressReason,
    isHostAllowed,
    isContentTypeAllowed,
    safeFetch,
    safeDownload,
    SafeFetchError,
    SAFE_FETCH_MAX_REDIRECTS,
} = await import('../../infra/safe-fetch.js');

type Call = { url: string; init: { headers: Record<string, string>; redirect: string; signal: AbortSignal }; pinned: unknown };

let calls: Call[];
let responses: Array<() => Response | Promise<Response>>;

/** A transport double recording every hop, answering from `responses` in order. */
const transport = vi.fn(async (url: string, init: Call['init'], pinned: unknown) => {
    calls.push({ url, init, pinned });
    const next = responses.shift();
    if (!next) throw new Error('unexpected request');
    return next();
});

const ok = (body = 'ok', headers: Record<string, string> = {}) => () =>
    new Response(body, { status: 200, headers });
const redirect = (location: string, status = 302) => () =>
    new Response(null, { status, headers: { location } });

async function refusal(promise: Promise<unknown>): Promise<InstanceType<typeof SafeFetchError>> {
    const error = await promise.then(
        () => {
            throw new Error('expected a refusal');
        },
        (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(SafeFetchError);
    return error as InstanceType<typeof SafeFetchError>;
}

beforeEach(() => {
    calls = [];
    responses = [];
    transport.mockClear();
    TEST_DNS.clear();
});
afterEach(() => TEST_DNS.clear());

// ── Address classification ────────────────────────────────────────────

describe('blockedAddressReason', () => {
    it.each([
        ['169.254.169.254', 'metadata'],
        ['127.0.0.1', 'loopback'],
        ['127.255.0.9', 'loopback'],
        ['10.1.2.3', 'private'],
        ['172.16.0.1', 'private'],
        ['172.31.255.255', 'private'],
        ['192.168.1.1', 'private'],
        ['169.254.10.10', 'link-local'],
        ['100.64.0.1', 'cgnat'],
        ['100.127.255.254', 'cgnat'],
        ['0.0.0.0', 'unspecified'],
        ['224.0.0.1', 'multicast'],
        ['239.255.255.250', 'multicast'],
        ['255.255.255.255', 'reserved'],
        ['192.0.2.1', 'reserved'],
        ['192.88.99.1', 'reserved'],
    ])('refuses IPv4 %s as %s', (ip, reason) => {
        expect(blockedAddressReason(ip)).toBe(reason);
    });

    it.each([
        ['fd00:ec2::254', 'metadata'],
        ['[fd00:ec2::254]', 'metadata'],
        ['::1', 'loopback'],
        ['::', 'unspecified'],
        ['fe80::1', 'link-local'],
        ['fe80::1%eth0', 'link-local'],
        ['fc00::1', 'unique-local'],
        ['fd12:3456::1', 'unique-local'],
        ['ff02::1', 'multicast'],
        ['2001:db8::1', 'reserved'],
        // IPv4-mapped, dotted and hex, and the other IPv4-embedding forms.
        ['::ffff:127.0.0.1', 'loopback'],
        ['::ffff:7f00:1', 'loopback'],
        ['::ffff:169.254.169.254', 'metadata'],
        ['::ffff:a9fe:a9fe', 'metadata'],
        ['::ffff:10.0.0.1', 'private'],
        ['::10.0.0.1', 'private'],
        ['64:ff9b::a9fe:a9fe', 'metadata'],
        ['2002:a9fe:a9fe::1', 'metadata'],
        ['2002:0a00:0001::', 'private'],
        // SIIT, local-use NAT64 and Teredo.
        ['::ffff:0:a00:1', 'private'],
        ['::ffff:0:808:808', 'reserved'],
        ['64:ff9b:1::a00:1', 'reserved'],
        ['2001:0:4136:e378:8000:63bf:3fff:fdd2', 'reserved'],
    ])('refuses IPv6 %s as %s', (ip, reason) => {
        expect(blockedAddressReason(ip)).toBe(reason);
    });

    it.each(['93.184.216.34', '8.8.8.8', '172.32.0.1', '100.128.0.1', '2606:4700:4700::1111', '::ffff:8.8.8.8'])(
        'admits public %s',
        (ip) => {
            expect(blockedAddressReason(ip)).toBeNull();
        },
    );

    it('refuses anything that is not an address', () => {
        expect(blockedAddressReason('not-an-ip')).toBe('reserved');
        expect(blockedAddressReason('1.2.3')).toBe('reserved');
    });
});

// ── Allowlists ────────────────────────────────────────────────────────

describe('isHostAllowed / isContentTypeAllowed', () => {
    it('matches exact hosts, .domain entries on whole labels, and RegExps', () => {
        expect(isHostAllowed('v3.fal.media', ['.fal.media'])).toBe(true);
        expect(isHostAllowed('fal.media', ['.fal.media'])).toBe(true);
        expect(isHostAllowed('evilfal.media', ['.fal.media'])).toBe(false);
        expect(isHostAllowed('fal.media.evil.com', ['.fal.media'])).toBe(false);
        expect(isHostAllowed('CDN.Example.com.', ['cdn.example.com'])).toBe(true);
        expect(isHostAllowed('b.s3.amazonaws.com', [/^[a-z0-9.-]+\.s3\.amazonaws\.com$/])).toBe(true);
        expect(isHostAllowed('anything', [])).toBe(false);
    });

    it('matches media types with parameters and wildcards; missing is octet-stream', () => {
        expect(isContentTypeAllowed('image/png; charset=x', ['image/*'])).toBe(true);
        expect(isContentTypeAllowed('text/html', ['image/*'])).toBe(false);
        expect(isContentTypeAllowed(null, ['application/octet-stream'])).toBe(true);
        expect(isContentTypeAllowed(null, ['image/*'])).toBe(false);
    });
});

// ── Refusals before any request ───────────────────────────────────────

describe('safeFetch refuses before connecting', () => {
    it('rejects http', async () => {
        const error = await refusal(safeFetch('http://cdn.example.com/a.png', { transport }));
        expect(error.code).toBe('SCHEME_NOT_ALLOWED');
        expect(transport).not.toHaveBeenCalled();
    });

    it('rejects credentials in the authority', async () => {
        const error = await refusal(safeFetch('https://u:p@cdn.example.com/a', { transport }));
        expect(error.code).toBe('CREDENTIALS_IN_URL');
    });

    it('rejects a host off the per-call allowlist', async () => {
        const error = await refusal(
            safeFetch('https://evil.example.com/a', { transport, allowedHosts: ['.fal.media'] }),
        );
        expect(error.code).toBe('HOST_NOT_ALLOWED');
        expect(error.message).toContain('evil.example.com');
        expect(transport).not.toHaveBeenCalled();
    });

    it.each([
        'https://127.0.0.1/x',
        'https://169.254.169.254/latest/meta-data/',
        'https://[::1]/x',
        'https://[fd00:ec2::254]/x',
        'https://[::ffff:169.254.169.254]/x',
        'https://10.0.0.8/x',
        // WHATWG normalises decimal / hex IPv4 hosts into dotted form.
        'https://2130706433/x',
        'https://0x7f.0.0.1/x',
    ])('rejects the IP-literal host %s', async (url) => {
        const error = await refusal(safeFetch(url, { transport }));
        expect(error.code).toBe('ADDRESS_NOT_ALLOWED');
        expect(transport).not.toHaveBeenCalled();
    });

    it('rejects a public-looking name that resolves to a private address', async () => {
        TEST_DNS.set('rebind.example.com', [{ address: '10.0.0.5', family: 4 }]);
        const error = await refusal(safeFetch('https://rebind.example.com/a', { transport }));
        expect(error.code).toBe('ADDRESS_NOT_ALLOWED');
        expect(error.message).toMatch(/private address/);
        expect(transport).not.toHaveBeenCalled();
    });

    it('rejects a name with ANY private answer, even when another is public', async () => {
        TEST_DNS.set('mixed.example.com', [
            { address: TEST_PUBLIC_ADDRESS, family: 4 },
            { address: 'fd00:ec2::254', family: 6 },
        ]);
        const error = await refusal(safeFetch('https://mixed.example.com/a', { transport }));
        expect(error.code).toBe('ADDRESS_NOT_ALLOWED');
    });

    it('reports a DNS failure as retryable', async () => {
        TEST_DNS.set('nxdomain.example.com', []);
        const error = await refusal(safeFetch('https://nxdomain.example.com/a', { transport }));
        expect(error).toMatchObject({ code: 'DNS_FAILED', retryable: true });
    });
});

// ── Pinning ───────────────────────────────────────────────────────────

describe('safeFetch pins every hop to the address it validated', () => {
    it('hands the transport the resolved address, with redirect manual and a signal', async () => {
        TEST_DNS.set('cdn.example.com', [{ address: '93.184.216.40', family: 4 }]);
        responses.push(ok());
        await safeFetch('https://cdn.example.com/a.png', { transport });
        expect(calls[0].pinned).toEqual({ address: '93.184.216.40', family: 4 });
        expect(calls[0].init.redirect).toBe('manual');
        expect(calls[0].init.signal).toBeInstanceOf(AbortSignal);
    });
});

// ── Redirects ─────────────────────────────────────────────────────────

describe('safeFetch redirects', () => {
    it('re-validates each hop and refuses a redirect to a private host', async () => {
        TEST_DNS.set('internal.example.com', [{ address: '169.254.169.254', family: 4 }]);
        responses.push(redirect('https://internal.example.com/latest/meta-data/'));
        const error = await refusal(safeFetch('https://cdn.example.com/a', { transport }));
        expect(error.code).toBe('ADDRESS_NOT_ALLOWED');
        expect(calls).toHaveLength(1);
    });

    it('refuses a redirect to http, and to a host off the allowlist', async () => {
        responses.push(redirect('http://cdn.example.com/a'));
        expect((await refusal(safeFetch('https://cdn.example.com/a', { transport }))).code).toBe(
            'SCHEME_NOT_ALLOWED',
        );
        responses.push(redirect('https://evil.example.com/a'));
        expect(
            (await refusal(safeFetch('https://v3.fal.media/a', { transport, allowedHosts: ['.fal.media'] })))
                .code,
        ).toBe('HOST_NOT_ALLOWED');
    });

    it(`follows at most ${SAFE_FETCH_MAX_REDIRECTS} hops`, async () => {
        for (let i = 0; i <= SAFE_FETCH_MAX_REDIRECTS; i++) responses.push(redirect(`/hop-${i}`));
        const error = await refusal(safeFetch('https://cdn.example.com/a', { transport }));
        expect(error.code).toBe('TOO_MANY_REDIRECTS');
        expect(calls).toHaveLength(SAFE_FETCH_MAX_REDIRECTS + 1);
    });

    it('follows a relative Location on the same host and returns the final URL', async () => {
        responses.push(redirect('/final.png', 307), ok('bytes'));
        const result = await safeFetch('https://cdn.example.com/a', { transport });
        expect(calls[1].url).toBe('https://cdn.example.com/final.png');
        expect(result.redirects).toBe(1);
        expect(result.url.pathname).toBe('/final.png');
    });

    it('refuses every redirect when maxRedirects is 0', async () => {
        responses.push(redirect('/b'));
        const error = await refusal(safeFetch('https://cdn.example.com/a', { transport, maxRedirects: 0 }));
        expect(error.code).toBe('TOO_MANY_REDIRECTS');
    });

    it('drops credential headers on a cross-origin hop', async () => {
        responses.push(redirect('https://other.example.com/b'), ok());
        await safeFetch('https://cdn.example.com/a', {
            transport,
            headers: { authorization: 'Key secret', accept: 'image/*' },
        });
        expect(calls[0].init.headers).toHaveProperty('authorization');
        expect(calls[1].init.headers).not.toHaveProperty('authorization');
        expect(calls[1].init.headers).toHaveProperty('accept', 'image/*');
    });
});

// ── Size, content type, deadline, status ──────────────────────────────

describe('safeFetch / safeDownload limits', () => {
    it('refuses a declared Content-Length over the cap before reading', async () => {
        const cancel = vi.fn();
        responses.push(() => {
            const body = new ReadableStream({ cancel });
            return new Response(body, { status: 200, headers: { 'content-length': '5000' } });
        });
        const error = await refusal(safeDownload('https://cdn.example.com/a', { transport, maxBytes: 100 }));
        expect(error.code).toBe('TOO_LARGE');
        expect(error.message).toContain('5000');
        expect(cancel).toHaveBeenCalled();
    });

    it('cuts off a streamed body that lies about its length', async () => {
        responses.push(() =>
            new Response(new Uint8Array(4096), { status: 200, headers: { 'content-length': '3' } }),
        );
        const error = await refusal(safeDownload('https://cdn.example.com/a', { transport, maxBytes: 1000 }));
        expect(error.code).toBe('TOO_LARGE');
    });

    it('returns the bytes and content type within the cap', async () => {
        responses.push(ok('hello', { 'content-type': 'image/png' }));
        const result = await safeDownload('https://cdn.example.com/a', { transport, maxBytes: 10 });
        expect(result.bytes.toString()).toBe('hello');
        expect(result.contentType).toBe('image/png');
        expect(result.host).toBe('cdn.example.com');
    });

    it('enforces the allowed content types', async () => {
        responses.push(ok('<html>', { 'content-type': 'text/html' }));
        const error = await refusal(
            safeDownload('https://cdn.example.com/a', {
                transport,
                maxBytes: 100,
                allowedContentTypes: ['image/*'],
            }),
        );
        expect(error.code).toBe('CONTENT_TYPE_NOT_ALLOWED');
        responses.push(ok('png', { 'content-type': 'image/png' }));
        await expect(
            safeDownload('https://cdn.example.com/a', {
                transport,
                maxBytes: 100,
                allowedContentTypes: ['image/*'],
            }),
        ).resolves.toMatchObject({ contentType: 'image/png' });
    });

    it('applies one deadline to the whole operation', async () => {
        responses.push(
            () =>
                new Promise<Response>((_resolve, reject) => {
                    calls.at(-1)!.init.signal.addEventListener('abort', () =>
                        reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
                    );
                }),
        );
        const error = await refusal(safeFetch('https://cdn.example.com/a', { transport, timeoutMs: 20 }));
        expect(error).toMatchObject({ code: 'TIMEOUT', retryable: true });
        expect(error.message).toContain('20 ms');
    });

    it('counts a stalled DNS lookup against the same deadline', async () => {
        TEST_DNS_STALL.add('slow-dns.example.com');
        try {
            const started = Date.now();
            const error = await refusal(
                safeFetch('https://slow-dns.example.com/a', { transport, timeoutMs: 30 }),
            );
            expect(error).toMatchObject({ code: 'TIMEOUT', retryable: true });
            expect(Date.now() - started).toBeLessThan(2000);
            expect(transport).not.toHaveBeenCalled();
        } finally {
            TEST_DNS_STALL.clear();
        }
    });

    it('applies the deadline to a stalled body too', async () => {
        // The test transport ignores the signal, so the deadline must surface via the
        // read: emulate the real transport, whose body errors when the signal fires.
        transport.mockImplementationOnce(async (url, init, pinned) => {
            calls.push({ url, init, pinned });
            const body = new ReadableStream<Uint8Array>({
                start(controller) {
                    init.signal.addEventListener('abort', () => controller.error(init.signal.reason));
                },
            });
            return new Response(body, { status: 200 });
        });
        const error = await refusal(safeDownload('https://cdn.example.com/a', { transport, maxBytes: 10, timeoutMs: 20 }));
        expect(error.code).toBe('TIMEOUT');
    });

    it('classifies a non-2xx answer in safeDownload', async () => {
        responses.push(() => new Response('x', { status: 503 }));
        expect(
            await refusal(safeDownload('https://cdn.example.com/a', { transport, maxBytes: 10 })),
        ).toMatchObject({ code: 'HTTP_STATUS', upstreamStatus: 503, retryable: true });
        responses.push(() => new Response('x', { status: 404 }));
        expect(
            await refusal(safeDownload('https://cdn.example.com/a', { transport, maxBytes: 10 })),
        ).toMatchObject({ code: 'HTTP_STATUS', upstreamStatus: 404, retryable: false });
    });

    it('never puts the path or query in an error', async () => {
        TEST_DNS.set('cdn.example.com', [{ address: '10.0.0.1', family: 4 }]);
        const error = await refusal(
            safeFetch('https://cdn.example.com/secret-path?X-Amz-Signature=sig', { transport }),
        );
        expect(error.message).not.toContain('secret-path');
        expect(error.message).not.toContain('X-Amz-Signature');
    });
});
