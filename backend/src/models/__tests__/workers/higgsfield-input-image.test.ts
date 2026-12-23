/**
 * Higgsfield first-frame input handling in the async job worker, and the
 * image-request → endpoint-field translation.
 *
 * Regression for the test deployment finding that image-to-video from a library asset could
 * never work: the asset's media URL is cookie-gated and Higgsfield rejects data
 * URIs, so the worker must read the bytes itself and upload them.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('../../infra/asset-resolver.js', () => ({
    resolveAssetUrl: vi.fn(async () => 'https://bucket.s3.amazonaws.com/proxy.webp?X-Amz-Signature=x'),
}));

import { resolveAssetUrl } from '../../infra/asset-resolver.js';
import { higgsfieldInputImage } from '../../workers/async-job-worker/media-generator.js';
import { higgsfieldImageExtra } from '../../workers/async-job-worker/image-generator.js';
import { _reset, _setFetchFn } from '../../infra/higgsfield-media-adapter.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const CREDS = { apiKey: 'hf-id:hf-secret' };
const payload = { tenantId: 'default', jobId: 'job-1' } as unknown as HydratedJobPayload;

function uploadMock() {
    const calls: string[] = [];
    _setFetchFn((async (url: string) => {
        calls.push(url);
        if (url.endsWith('/files/generate-upload-url')) {
            return new Response(
                JSON.stringify({
                    public_url: 'https://cdn.higgsfield.ai/input/frame.webp',
                    upload_url: 'https://storage.example.com/put',
                    upload_headers: {},
                }),
                { status: 200 },
            );
        }
        return new Response('', { status: 200 });
    }) as unknown as typeof fetch);
    return calls;
}

beforeEach(() => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(new Uint8Array([1, 2, 3]), {
            status: 200,
            headers: { 'content-type': 'image/webp' },
        })),
    );
});

afterEach(() => {
    _reset();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
});

describe('higgsfieldInputImage', () => {
    it('resolves an asset ref, reads it with the worker role, and uploads it', async () => {
        const calls = uploadMock();
        const out = await higgsfieldInputImage(
            payload,
            { image: { kind: 'asset', assetId: 'a-1' } },
            CREDS,
        );
        expect(out).toEqual({ imageUrl: 'https://cdn.higgsfield.ai/input/frame.webp' });
        expect(resolveAssetUrl).toHaveBeenCalledWith(
            expect.objectContaining({
                assetId: 'a-1',
                tenantId: 'default',
                accepts: ['proxy/viewing', 'still/thumbnail', 'source/original'],
            }),
        );
        expect(calls).toEqual([
            'https://api.higgsfield.ai/files/generate-upload-url',
            'https://storage.example.com/put',
        ]);
    });

    it('uploads a data: URI instead of sending it (Higgsfield rejects data URIs)', async () => {
        const calls = uploadMock();
        const out = await higgsfieldInputImage(payload, { imageUrl: 'data:image/png;base64,AQID' }, CREDS);
        expect(out.imageUrl).toBe('https://cdn.higgsfield.ai/input/frame.webp');
        expect(calls).toHaveLength(2);
    });

    it('passes a public HTTPS imageUrl straight through', async () => {
        const calls = uploadMock();
        const out = await higgsfieldInputImage(payload, { imageUrl: 'https://example.com/a.jpg' }, CREDS);
        expect(out).toEqual({ imageUrl: 'https://example.com/a.jpg' });
        expect(calls).toHaveLength(0);
    });

    it('fails clearly when the asset bytes cannot be read', async () => {
        uploadMock();
        vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 403 })));
        await expect(
            higgsfieldInputImage(payload, { image: { kind: 'asset', assetId: 'a-1' } }, CREDS),
        ).rejects.toThrow(/Could not read the input image for asset a-1: HTTP 403/);
    });

    it('returns nothing when no first frame was given', async () => {
        expect(await higgsfieldInputImage(payload, { prompt: 'x' }, CREDS)).toEqual({});
    });
});

describe('higgsfieldImageExtra', () => {
    it('maps config.size to the endpoint aspect_ratio and lets options win', () => {
        expect(
            higgsfieldImageExtra('higgsfield-ai/soul/v2/standard', { config: { size: '1024x1024' } }),
        ).toEqual({ aspect_ratio: '1:1' });
        expect(
            higgsfieldImageExtra('higgsfield-ai/soul/v2/standard', {
                config: { size: '1920x1080' },
                options: { aspect_ratio: '4:3', resolution: '1080p' },
            }),
        ).toEqual({ aspect_ratio: '4:3', resolution: '1080p' });
    });

    it('sends no steps/quality/style (no curated endpoint accepts them)', () => {
        expect(
            higgsfieldImageExtra('ideogram/v4.0', { config: { steps: 30, quality: 'hd', style: 'x' } }),
        ).toEqual({});
    });
});

describe('the Higgsfield image branch', () => {
    it('uploads the source image like the video branch does', async () => {
        // The image branch builds its endpoint input inside generateImageStep's
        // adapter closure, which no fixture reaches without a live queue; the
        // defect was that the closure never read `requestPayload.image`. Assert
        // the wiring at the source so a refactor that drops it fails here.
        const { readFileSync } = await import('node:fs');
        const source = readFileSync(
            new URL('../../workers/async-job-worker/image-generator.ts', import.meta.url),
            'utf8',
        );
        const branch = source.slice(source.indexOf("higgsfieldQueuedAdapter(resolvedModel, credentials, 'image'"));
        const closure = branch.slice(0, branch.indexOf('})'));
        expect(closure).toContain('higgsfieldInputImage(payload, requestPayload, credentials)');
    });
});
