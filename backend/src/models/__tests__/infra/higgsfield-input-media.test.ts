/**
 * Higgsfield input-media and size handling — infra/higgsfield-media-adapter.ts.
 *
 * Regression coverage for three defects found by deployed validation on a test deployment
 * (2026-10-02):
 *  - image-to-video from a library asset failed: Higgsfield fetches only public
 *    HTTPS URLs and rejects `data:` URIs, so private bytes must go through the
 *    documented upload flow (`POST /files/generate-upload-url` then `PUT`);
 *  - `config.size` was dropped: Higgsfield image endpoints take `aspect_ratio`
 *    from an endpoint-specific enum, never pixels;
 *  - usage megapixels came from the REQUESTED size because Higgsfield reports no
 *    output dimensions; they are now read from the stored bytes.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import {
    _reset,
    _setFetchFn,
    decodeDataUri,
    imageDimensions,
    nearestAspectRatio,
    uploadHiggsfieldInput,
} from '../../infra/higgsfield-media-adapter.js';
import { aspectRatiosFor } from '../../workers/catalog-sync/sync-higgsfield.js';

afterEach(() => {
    _reset();
    vi.restoreAllMocks();
});

const CREDS = { apiKey: 'hf-id:hf-secret' };
const PNG = Buffer.from(
    '89504e470d0a1a0a0000000d49484452000006000000048008020000', // 1536 x 1152
    'hex',
);

function json(status: number, body: unknown): Response {
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

describe('uploadHiggsfieldInput', () => {
    it('requests an upload URL with Key auth, PUTs without credentials, returns public_url', async () => {
        const calls: { url: string; init: RequestInit }[] = [];
        _setFetchFn((async (url: string, init: RequestInit) => {
            calls.push({ url, init });
            if (url.endsWith('/files/generate-upload-url')) {
                expect(JSON.parse(String(init.body))).toEqual({ content_type: 'image/webp' });
                return json(200, {
                    public_url: 'https://cdn.higgsfield.ai/input/x.webp',
                    upload_url: 'https://storage.example.com/put?sig=1',
                    upload_headers: { 'Content-Type': 'image/webp', 'x-amz-tagging': 'retention=temporary' },
                });
            }
            return new Response('', { status: 200 });
        }) as unknown as typeof fetch);

        const url = await uploadHiggsfieldInput(new Uint8Array([1, 2, 3]), 'image/webp', CREDS);

        expect(url).toBe('https://cdn.higgsfield.ai/input/x.webp');
        expect((calls[0].init.headers as Record<string, string>).Authorization).toBe('Key hf-id:hf-secret');
        const putHeaders = calls[1].init.headers as Record<string, string>;
        expect(calls[1].init.method).toBe('PUT');
        // The storage host must never receive the Higgsfield credential.
        expect(Object.keys(putHeaders).map((k) => k.toLowerCase())).not.toContain('authorization');
        expect(putHeaders['x-amz-tagging']).toBe('retention=temporary');
    });

    it('refuses a content type Higgsfield does not accept, before any request', async () => {
        const fetchMock = vi.fn();
        _setFetchFn(fetchMock as unknown as typeof fetch);
        await expect(uploadHiggsfieldInput(new Uint8Array([1]), 'image/tiff', CREDS)).rejects.toThrow(
            /cannot accept 'image\/tiff'/,
        );
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('refuses a non-HTTPS upload or public URL', async () => {
        _setFetchFn((async () =>
            json(200, {
                public_url: 'http://cdn.higgsfield.ai/x.png',
                upload_url: 'https://storage.example.com/put',
            })) as unknown as typeof fetch);
        await expect(uploadHiggsfieldInput(new Uint8Array([1]), 'image/png', CREDS)).rejects.toThrow(
            /not HTTPS/,
        );
    });

    it('requires an API key', async () => {
        await expect(uploadHiggsfieldInput(new Uint8Array([1]), 'image/png', undefined)).rejects.toThrow(
            /requires an API key/,
        );
    });
});

describe('decodeDataUri', () => {
    it('decodes base64 data URIs and ignores everything else', () => {
        const d = decodeDataUri('data:image/png;base64,AQID');
        expect(d?.contentType).toBe('image/png');
        expect([...(d?.bytes ?? [])]).toEqual([1, 2, 3]);
        expect(decodeDataUri('https://example.com/a.png')).toBeNull();
    });
});

describe('nearestAspectRatio', () => {
    const soul = aspectRatiosFor('higgsfield-ai/soul/v2/standard');

    it('maps a requested size to the closest declared ratio', () => {
        expect(nearestAspectRatio(1024, 1024, soul)).toBe('1:1');
        expect(nearestAspectRatio(1920, 1080, soul)).toBe('16:9');
        expect(nearestAspectRatio(1080, 1920, soul)).toBe('9:16');
        expect(nearestAspectRatio(1200, 900, soul)).toBe('4:3');
    });

    it('returns null when the endpoint declares no ratios', () => {
        expect(nearestAspectRatio(100, 100, aspectRatiosFor('bytedance/seedance-2.5/text-to-video'))).toBeNull();
    });

    it('declares a ratio list for every curated image endpoint', () => {
        for (const ep of [
            'higgsfield-ai/soul/v2/standard',
            'higgsfield-ai/soul/standard',
            'higgsfield-ai/soul/cinema',
            'ideogram/v4.0',
            'alibaba/qwen-image-3/text-to-image',
            'recraft/v4.1/text-to-image',
            'z-image/turbo',
        ]) {
            expect(aspectRatiosFor(ep)).toContain('1:1');
        }
    });
});

describe('imageDimensions', () => {
    it('reads PNG dimensions (the 1536x1152 SOUL V2 output seen on a test deployment)', () => {
        expect(imageDimensions(PNG)).toEqual({ width: 1536, height: 1152 });
    });

    it('reads JPEG SOF dimensions', () => {
        // SOI, APP0 (length 16), SOF0 with height 600 width 800.
        const jpeg = Buffer.concat([
            Buffer.from('ffd8', 'hex'),
            Buffer.from('ffe00010' + '00'.repeat(14), 'hex'),
            Buffer.from('ffc00011080258032003012200021101031101', 'hex'),
        ]);
        expect(imageDimensions(jpeg)).toEqual({ width: 800, height: 600 });
    });

    it('reads lossy WebP (VP8) dimensions', () => {
        const webp = Buffer.alloc(30);
        webp.write('RIFF', 0, 'ascii');
        webp.write('WEBP', 8, 'ascii');
        webp.write('VP8 ', 12, 'ascii');
        webp.writeUInt16LE(800, 26);
        webp.writeUInt16LE(600, 28);
        expect(imageDimensions(webp)).toEqual({ width: 800, height: 600 });
    });

    it('returns null for unknown bytes', () => {
        expect(imageDimensions(Buffer.from('not an image'))).toBeNull();
    });
});
