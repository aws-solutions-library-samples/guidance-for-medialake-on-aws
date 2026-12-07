/**
 * fal first-frame input in the async job worker.
 *
 * fal fetches `image_url` itself and cannot reach a Media Lake asset (managed
 * media is cookie-gated CloudFront), and `input.image` used to be dropped
 * entirely. The worker now reads the asset and sends it as a `data:` URI.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const { readInputImage: realReadInputImage } = await vi.importActual<
    typeof import('../../infra/asset-resolver.js')
>('../../infra/asset-resolver.js');

vi.mock('../../infra/asset-resolver.js', async (orig) => ({
    ...(await orig<typeof import('../../infra/asset-resolver.js')>()),
    readInputImage: vi.fn(async (image: { assetId?: string }) => {
        if (image.assetId === 'unreadable') {
            throw new Error('Could not read the input image for asset unreadable: HTTP 403');
        }
        return { bytes: new Uint8Array([1, 2, 3]), contentType: 'image/webp' };
    }),
}));

import { readInputImage } from '../../infra/asset-resolver.js';
import { falInputImage } from '../../workers/async-job-worker/media-generator.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const payload = { tenantId: 'default', jobId: 'job-1' } as unknown as HydratedJobPayload;

beforeEach(() => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () =>
            new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { 'content-type': 'image/webp' } }),
        ),
    );
});
afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
});

describe('falInputImage', () => {
    it('reads an asset ref and sends it as a data URI', async () => {
        const out = await falInputImage(payload, { image: { kind: 'asset', assetId: 'a-1' } });
        expect(out).toEqual({ imageUrl: 'data:image/webp;base64,AQID' });
        expect(readInputImage).toHaveBeenCalledWith({ kind: 'asset', assetId: 'a-1' }, 'default');
    });

    it('passes a caller imageUrl through unchanged', async () => {
        expect(await falInputImage(payload, { imageUrl: 'https://example.com/a.jpg' })).toEqual({
            imageUrl: 'https://example.com/a.jpg',
        });
    });

    it('reports an unreadable asset as a 422 media error', async () => {
        await expect(
            falInputImage(payload, { image: { kind: 'asset', assetId: 'unreadable' } }),
        ).rejects.toMatchObject({ name: 'MediaGenerationError', statusCode: 422 });
    });

    it('returns nothing without a first frame', async () => {
        expect(await falInputImage(payload, { prompt: 'x' })).toEqual({});
    });
});

describe('readInputImage', () => {
    it('reads a url ref with its content type', async () => {
        const out = await realReadInputImage({ kind: 'url', url: 'https://example.com/a.webp' }, 'default');
        expect([...out.bytes]).toEqual([1, 2, 3]);
        expect(out.contentType).toBe('image/webp');
    });

    it('rejects a ref with neither an assetId nor a url', async () => {
        await expect(realReadInputImage({ kind: 'asset' }, 'default')).rejects.toThrow(/must be kind/);
    });

    it('names the HTTP status when the bytes cannot be read', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 403 })));
        await expect(
            realReadInputImage({ kind: 'url', url: 'https://example.com/a.webp' }, 'default'),
        ).rejects.toThrow(/HTTP 403/);
    });
});
