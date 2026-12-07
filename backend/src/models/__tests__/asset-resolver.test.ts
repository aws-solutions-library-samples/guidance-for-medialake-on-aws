/**
 * `kind: "asset"` media refs — the Models Service resolves the asset itself.
 *
 * What is pinned here is the contract that makes the feature safe, not the
 * HTTP plumbing: the default purpose preference puts the displayable proxy
 * before the ingested original (so a 42 GB master is never shipped to a vision
 * model by accident), a caller override is honoured verbatim, the primary
 * component is picked by id and never by position, and the Asset Service's own
 * decision codes survive into the thrown error so "restore it" stays
 * distinguishable from "re-ingest it".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AssetResolveError, resolveAssetUrl } from '../infra/asset-resolver.js';

const ENV = { ...process.env };

function mockResolveResponse(body: unknown, status = 200) {
    return vi.fn().mockResolvedValue(
        new Response(JSON.stringify(body), {
            status,
            headers: { 'Content-Type': 'application/json' },
        }),
    );
}

function resolvedEnvelope(overrides: Record<string, unknown> = {}) {
    return {
        data: {
            representationId: 'rep-1',
            purpose: 'proxy/viewing',
            primaryComponentId: 'comp-primary',
            components: [
                {
                    component_id: 'comp-other',
                    location: { signed_url: 'https://signed.example/OTHER' },
                },
                {
                    component_id: 'comp-primary',
                    location: { signed_url: 'https://signed.example/PRIMARY' },
                },
            ],
            ...overrides,
        },
    };
}

describe('resolveAssetUrl', () => {
    beforeEach(() => {
        process.env.PLATFORM_API_BASE_URL = 'https://api.example.test/v1';
        process.env.AWS_REGION = 'us-east-1';
        process.env.AWS_ACCESS_KEY_ID = 'test';
        process.env.AWS_SECRET_ACCESS_KEY = 'test';
    });

    afterEach(() => {
        process.env = { ...ENV };
        vi.restoreAllMocks();
    });

    it('resolves to the PRIMARY component, by id and not by position', async () => {
        vi.stubGlobal('fetch', mockResolveResponse(resolvedEnvelope()));
        const url = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' });
        expect(url).toBe('https://signed.example/PRIMARY');
    });

    it('defaults accepts to the displayable proxy before the ingested original', async () => {
        const fetchMock = mockResolveResponse(resolvedEnvelope());
        vi.stubGlobal('fetch', fetchMock);
        await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' });
        const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
        // Order is the contract: the proxy is sized for delivery, the original
        // may be a multi-gigabyte master.
        expect(body.accepts).toEqual(['proxy/viewing', 'source/original']);
        expect(body.sign).toBe(true);
    });

    it('defaults an audio part to the full-mix listening copy first', async () => {
        const fetchMock = mockResolveResponse(resolvedEnvelope());
        vi.stubGlobal('fetch', fetchMock);
        await resolveAssetUrl({ assetId: 'a1', mediaType: 'audio' });
        const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
        // On a video, proxy/viewing is the MP4 with its picture; the MP3 is what an
        // audio model needs. On an audio asset the MP3 carries both purposes.
        expect(body.accepts).toEqual(['proxy/audio', 'proxy/viewing', 'source/original']);
    });

    it('honours a caller-supplied accepts override verbatim', async () => {
        const fetchMock = mockResolveResponse(resolvedEnvelope());
        vi.stubGlobal('fetch', fetchMock);
        await resolveAssetUrl({
            assetId: 'a1',
            mediaType: 'video',
            accepts: ['source/original'],
        });
        const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
        expect(body.accepts).toEqual(['source/original']);
    });

    it("carries the Asset Service's own decision code through the thrown error", async () => {
        vi.stubGlobal(
            'fetch',
            mockResolveResponse(
                {
                    data: null,
                    error: {
                        code: 'ASSET_RESOLVE_ARCHIVED',
                        message: 'The requested essence is in archival storage',
                    },
                },
                409,
            ),
        );
        const err = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' }).catch(
            (e) => e,
        );
        expect(err).toBeInstanceOf(AssetResolveError);
        // "Restore it" must stay distinguishable from "re-ingest it".
        expect(err.code).toBe('ASSET_RESOLVE_ARCHIVED');
        expect(err.statusCode).toBe(409);
        expect(err.details.assetId).toBe('a1');
    });

    it('reads only the snake_case keys the Asset Service ships for components', async () => {
        vi.stubGlobal(
            'fetch',
            mockResolveResponse(
                resolvedEnvelope({
                    components: [
                        {
                            componentId: 'comp-primary',
                            location: { signedUrl: 'https://signed.example/CAMEL' },
                        },
                    ],
                }),
            ),
        );
        const err = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' }).catch(
            (e) => e,
        );
        expect(err).toBeInstanceOf(AssetResolveError);
        expect(err.code).toBe('ASSET_RESOLVE_NO_URL');
    });

    it('fails loudly when resolution succeeds but no signed URL comes back', async () => {
        vi.stubGlobal(
            'fetch',
            mockResolveResponse(
                resolvedEnvelope({
                    components: [{ component_id: 'comp-primary', location: { uri: 's3://x/y' } }],
                }),
            ),
        );
        const err = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' }).catch(
            (e) => e,
        );
        expect(err).toBeInstanceOf(AssetResolveError);
        expect(err.code).toBe('ASSET_RESOLVE_NO_URL');
    });
});

describe('resolveAssetUrl cloudfront delivery', () => {
    beforeEach(() => {
        process.env.PLATFORM_API_BASE_URL = 'https://api.example.test/v1';
        process.env.AWS_REGION = 'us-east-1';
        process.env.AWS_ACCESS_KEY_ID = 'test';
        process.env.AWS_SECRET_ACCESS_KEY = 'test';
    });
    afterEach(() => {
        process.env = { ...ENV };
        vi.restoreAllMocks();
    });

    it('swaps a cookie-gated CloudFront URL for a presigned S3 URL', async () => {
        // A server-side fetch has no tenant media cookie, so the CloudFront URL
        // the resolve answers with would 403 — the resolver must presign the
        // underlying object instead, as the analyze-image node does.
        vi.stubGlobal(
            'fetch',
            mockResolveResponse(
                resolvedEnvelope({
                    components: [
                        {
                            component_id: 'comp-primary',
                            location: {
                                signed_url: 'https://dxxx.cloudfront.net/media/proxy/t/x.webp',
                                delivery: 'cloudfront',
                                uri: 's3://m2-dev-derived-x/tenant/default/x.webp',
                            },
                        },
                    ],
                }),
            ),
        );
        const url = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' });
        const parsed = new URL(url);
        // Presigned S3, not CloudFront: the host names the bucket and the query
        // carries a signature.
        expect(parsed.hostname).toContain('m2-dev-derived-x');
        expect(parsed.searchParams.has('X-Amz-Signature')).toBe(true);
    });

    it('uses the signed URL as-is for presigned delivery', async () => {
        vi.stubGlobal(
            'fetch',
            mockResolveResponse(
                resolvedEnvelope({
                    components: [
                        {
                            component_id: 'comp-primary',
                            location: {
                                signed_url: 'https://bucket.s3.amazonaws.com/k?X-Amz-Signature=abc',
                                delivery: 'presigned',
                                uri: 's3://bucket/k',
                            },
                        },
                    ],
                }),
            ),
        );
        const url = await resolveAssetUrl({ assetId: 'a1', mediaType: 'image' });
        expect(url).toBe('https://bucket.s3.amazonaws.com/k?X-Amz-Signature=abc');
    });
});

describe('MediaRefSchema asset kind', () => {
    it('accepts an asset ref and rejects one without assetId', async () => {
        const { MessageSchema } = await import('../api/models.js');
        const good = MessageSchema.safeParse({
            role: 'user',
            content: [
                {
                    type: 'media',
                    mediaType: 'image',
                    ref: { kind: 'asset', assetId: 'a1', accepts: ['proxy/viewing'] },
                },
            ],
        });
        expect(good.success).toBe(true);

        const bad = MessageSchema.safeParse({
            role: 'user',
            content: [{ type: 'media', mediaType: 'image', ref: { kind: 'asset' } }],
        });
        expect(bad.success).toBe(false);
        if (!bad.success) {
            expect(JSON.stringify(bad.error.issues)).toContain('assetId');
        }
    });

    it("still requires url for kind 'url'", async () => {
        const { MessageSchema } = await import('../api/models.js');
        const bad = MessageSchema.safeParse({
            role: 'user',
            content: [{ type: 'media', mediaType: 'image', ref: { kind: 'url' } }],
        });
        expect(bad.success).toBe(false);
    });
});
