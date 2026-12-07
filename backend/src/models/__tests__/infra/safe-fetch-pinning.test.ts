/**
 * The production transport pins the connection to the address safe-fetch validated.
 *
 * `node:https` is replaced with a recorder, so the test sees exactly what the real
 * request would have been given — in particular the `lookup` function, which is the
 * DNS-rebinding defence: whatever hostname the socket layer asks it about, it can
 * only answer with the address that passed validation. TLS still verifies against
 * the hostname (`servername`), and no pooled socket is reused (`agent: false`).
 *
 */

import { EventEmitter } from 'node:events';
import { Readable } from 'node:stream';
import { afterAll, beforeEach, describe, expect, it, vi } from 'vitest';

interface Recorded {
    options: Record<string, unknown> & {
        lookup: (host: string, opts: Record<string, unknown>, cb: (...a: unknown[]) => void) => void;
    };
}
const requests: Recorded[] = [];

vi.mock('node:https', () => ({
    request: (options: Recorded['options'], onResponse: (res: unknown) => void) => {
        requests.push({ options });
        const req = new EventEmitter() as EventEmitter & { end: () => void };
        req.end = () => {
            const res = Object.assign(Readable.from([Buffer.from('pinned-body')]), {
                statusCode: 200,
                statusMessage: 'OK',
                rawHeaders: ['Content-Type', 'image/png', 'Content-Length', '11'],
            });
            queueMicrotask(() => onResponse(res));
        };
        return req;
    },
}));

// The setup file already loaded safe-fetch with the real `node:https`; load a fresh
// instance so it binds to the recorder above.
vi.resetModules();
const { _setSafeFetchTestHooks, safeDownload } = await import('../../infra/safe-fetch.js');

const resolve = vi.fn();

beforeEach(() => {
    requests.length = 0;
    resolve.mockReset();
    // The REAL (pinned) transport, with a scripted resolver.
    _setSafeFetchTestHooks({ transport: null, resolve });
});

afterAll(() => {
    // This instance is private to this file; leave it inert anyway.
    _setSafeFetchTestHooks({ transport: 'global', resolve: null });
});

describe('pinned https transport', () => {
    it('connects only to the validated address, verifying TLS against the hostname', async () => {
        // A rebinding resolver: public on the check, private if asked again.
        resolve
            .mockResolvedValueOnce([{ address: '93.184.216.34', family: 4 }])
            .mockResolvedValue([{ address: '169.254.169.254', family: 4 }]);

        const result = await safeDownload('https://media.example.com/a.png?sig=x', { maxBytes: 100 });

        expect(result.bytes.toString()).toBe('pinned-body');
        expect(result.contentType).toBe('image/png');
        // Resolved exactly once, by the validator; the socket layer never re-resolves.
        expect(resolve).toHaveBeenCalledTimes(1);

        const { options } = requests[0];
        expect(options).toMatchObject({
            hostname: 'media.example.com',
            servername: 'media.example.com',
            path: '/a.png?sig=x',
            method: 'GET',
            agent: false,
        });
        expect((options.headers as Record<string, string>)['accept-encoding']).toBe('identity');
        expect(options.signal).toBeInstanceOf(AbortSignal);

        // Whatever the socket layer asks, the answer is the pinned address.
        const single = vi.fn();
        options.lookup('media.example.com', {}, single);
        expect(single).toHaveBeenCalledWith(null, '93.184.216.34', 4);
        const all = vi.fn();
        options.lookup('anything.else', { all: true }, all);
        expect(all).toHaveBeenCalledWith(null, [{ address: '93.184.216.34', family: 4 }]);
    });

    it('pins an IPv6 answer with its family and sends no SNI for an IP literal', async () => {
        resolve.mockResolvedValue([{ address: '2606:4700:4700::1111', family: 6 }]);
        await safeDownload('https://v6.example.com/a', { maxBytes: 100 });
        const single = vi.fn();
        requests[0].options.lookup('v6.example.com', {}, single);
        expect(single).toHaveBeenCalledWith(null, '2606:4700:4700::1111', 6);

        await safeDownload('https://[2606:4700:4700::1111]/a', { maxBytes: 100 });
        expect(requests[1].options.hostname).toBe('2606:4700:4700::1111');
        expect(requests[1].options.servername).toBeUndefined();
    });

    it('never opens a connection when validation refuses the answer', async () => {
        resolve.mockResolvedValue([{ address: '10.0.0.7', family: 4 }]);
        await expect(safeDownload('https://internal.example.com/a', { maxBytes: 100 })).rejects.toMatchObject({
            code: 'ADDRESS_NOT_ALLOWED',
        });
        expect(requests).toHaveLength(0);
    });

    it('ignores any injected transport unless test hooks are installed (production)', async () => {
        // A fresh instance on which nothing ever called _setSafeFetchTestHooks — the
        // production state. An adapter's captured fetch, or an explicit transport
        // option, must not be able to bypass the pinned connection.
        vi.resetModules();
        const prod = await import('../../infra/safe-fetch.js');
        const injected = vi.fn();
        const viaAdapter = prod.injectedTransport(injected as unknown as typeof fetch);
        expect(viaAdapter).toBeUndefined();

        // An IP literal, so the system resolver is not consulted.
        const result = await prod.safeDownload('https://93.184.216.34/a', {
            maxBytes: 100,
            transport: injected as never,
        });
        expect(result.bytes.toString()).toBe('pinned-body');
        expect(injected).not.toHaveBeenCalled();
        expect(requests).toHaveLength(1);
    });
});
