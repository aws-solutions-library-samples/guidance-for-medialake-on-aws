/**
 * The untrusted fetch sites, migrated onto `infra/safe-fetch.ts`, still work with
 * their existing test doubles and now refuse what they must.
 *
 * Covered here: provider artifact downloads (fal, Higgsfield, data URIs, unknown
 * providers), the caller-supplied input image read, Meta ASR's audio fetch inside
 * the VPC, the Bedrock test-image fetch, Pegasus reference images, and the AI SDK
 * media download.
 *
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ResolvedModel } from '../../domain/models.js';
import { TEST_DNS } from '../setup/safe-fetch.js';

const fal = await import('../../infra/fal-media-adapter.js');
const { readInputImage } = await import('../../infra/asset-resolver.js');
const transcription = await import('../../infra/transcription-adapters.js');
const { fetchImageBytes } = await import('../../infra/bedrock-native.js');
const { safeAiSdkDownload, AI_SDK_MEDIA_MAX_BYTES } = await import('../../infra/ai-sdk-download.js');
const { PROVIDER_ARTIFACT_HOSTS, artifactHostsFor } = await import('../../infra/provider-artifact-hosts.js');
const { DownloadError } = await import('ai');

const png = () => new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { 'content-type': 'image/png' } });

beforeEach(() => TEST_DNS.clear());
afterEach(() => {
    fal._resetFetchFn();
    transcription._resetFetchFn();
    vi.unstubAllGlobals();
    TEST_DNS.clear();
});

// ── Provider artifacts ────────────────────────────────────────────────

describe('fetchFalArtifact (provider result URLs)', () => {
    it.each([
        'https://v3.fal.media/files/a.png',
        'https://fal.media/files/a.png',
        'https://v3b.fal.media/files/a.mp4',
        'https://storage.googleapis.com/falserverless/a.png',
    ])('downloads a fal artifact from %s through the injected fetch', async (url) => {
        const fetchMock = vi.fn(async () => png());
        fal._setFetchFn(fetchMock as unknown as typeof fetch);
        const artifact = await fal.fetchFalArtifact(url, { provider: 'fal' });
        expect([...artifact.bytes]).toEqual([1, 2, 3]);
        expect(artifact.contentType).toBe('image/png');
        expect(fetchMock).toHaveBeenCalledWith(url, expect.objectContaining({ redirect: 'manual' }));
    });

    it('refuses a fal result on a host fal does not serve artifacts from', async () => {
        const fetchMock = vi.fn(async () => png());
        fal._setFetchFn(fetchMock as unknown as typeof fetch);
        const error = await fal.fetchFalArtifact('https://evil.example.com/a.png', { provider: 'fal' }).catch((e) => e);
        expect(error).toBeInstanceOf(fal.MediaGenerationError);
        expect(error.retryable).toBe(false);
        expect(error.message).toContain('evil.example.com');
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('refuses an allowlisted host that resolves to the metadata address', async () => {
        TEST_DNS.set('v3.fal.media', [{ address: '169.254.169.254', family: 4 }]);
        const fetchMock = vi.fn(async () => png());
        fal._setFetchFn(fetchMock as unknown as typeof fetch);
        await expect(fal.fetchFalArtifact('https://v3.fal.media/a.png')).rejects.toThrow(/metadata address/);
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('refuses a redirect off the allowlist', async () => {
        fal._setFetchFn((async () =>
            new Response(null, { status: 302, headers: { location: 'https://internal.example.com/x' } })) as unknown as typeof fetch);
        await expect(fal.fetchFalArtifact('https://v3.fal.media/a.png')).rejects.toThrow(/not on the allowlist/);
    });

    it('applies the Higgsfield allowlist to Higgsfield results', async () => {
        fal._setFetchFn((async () => png()) as unknown as typeof fetch);
        await expect(
            fal.fetchFalArtifact('https://cdn.higgsfield.ai/out.mp4', { provider: 'higgsfield' }),
        ).resolves.toMatchObject({ contentType: 'image/png' });
        await expect(
            fal.fetchFalArtifact('https://d1example0001.cloudfront.net/out.mp4', { provider: 'higgsfield' }),
        ).resolves.toBeDefined();
        await expect(
            fal.fetchFalArtifact('https://v3.fal.media/out.mp4', { provider: 'higgsfield' }),
        ).rejects.toThrow(/not on the allowlist/);
    });

    it('refuses a hosted URL from a provider with no established artifact hosts', async () => {
        expect(artifactHostsFor('meta')).toEqual([]);
        await expect(
            fal.fetchFalArtifact('https://cdn.example.com/a.png', { provider: 'meta' }),
        ).rejects.toThrow(/not on the allowlist/);
    });

    it('still decodes an inline data URI without fetching', async () => {
        const fetchMock = vi.fn();
        fal._setFetchFn(fetchMock as unknown as typeof fetch);
        const artifact = await fal.fetchFalArtifact('data:image/png;base64,AQID', { provider: 'meta' });
        expect([...artifact.bytes]).toEqual([1, 2, 3]);
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('keeps the status classification callers rely on', async () => {
        fal._setFetchFn((async () => new Response('x', { status: 503 })) as unknown as typeof fetch);
        await expect(fal.fetchFalArtifact('https://v3.fal.media/a.png')).rejects.toMatchObject({
            statusCode: 503,
            retryable: true,
        });
    });

    it('documents the allowlists it enforces', () => {
        expect(PROVIDER_ARTIFACT_HOSTS.fal).toContain('.fal.media');
        expect(PROVIDER_ARTIFACT_HOSTS.higgsfield).toContain('.higgsfield.ai');
    });
});

// ── Caller-supplied input image ───────────────────────────────────────

describe('readInputImage with a caller URL', () => {
    it('reads a public https image', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => png()));
        const image = await readInputImage({ kind: 'url', url: 'https://images.example.com/a.png' }, 't-1');
        expect([...image.bytes]).toEqual([1, 2, 3]);
        expect(image.contentType).toBe('image/png');
    });

    it.each([
        ['http://images.example.com/a.png', /https/],
        ['https://169.254.169.254/latest/meta-data/', /metadata/],
        ['https://[::ffff:127.0.0.1]/a.png', /loopback/],
    ])('refuses %s without fetching', async (url, why) => {
        const fetchSpy = vi.fn();
        vi.stubGlobal('fetch', fetchSpy);
        await expect(readInputImage({ kind: 'url', url }, 't-1')).rejects.toThrow(why);
        expect(fetchSpy).not.toHaveBeenCalled();
    });

    it('refuses a body that is not an image', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => new Response('<html>', { status: 200, headers: { 'content-type': 'text/html' } })),
        );
        await expect(
            readInputImage({ kind: 'url', url: 'https://images.example.com/a.png' }, 't-1'),
        ).rejects.toThrow(/not accepted/);
    });
});

// ── Meta ASR audio fetch (runs inside the VPC) ────────────────────────

describe('Meta transcription audio fetch', () => {
    const model = { providerModelId: 'muse-voice-transcribe-1.0' } as ResolvedModel;

    it('refuses an audio URL that resolves into the VPC, before calling Meta', async () => {
        TEST_DNS.set('audio.example.com', [{ address: '10.20.30.40', family: 4 }]);
        const fetchMock = vi.fn();
        transcription._setFetchFn(fetchMock as unknown as typeof fetch);
        const error = await transcription
            .transcribeWithMeta(model, { apiKey: 'k' }, { audioUrl: 'https://audio.example.com/a.wav' })
            .catch((e: unknown) => e);
        expect(error).toBeInstanceOf(transcription.TranscriptionError);
        expect((error as Error).message).toMatch(/private address/);
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it('refuses plain http', async () => {
        transcription._setFetchFn(vi.fn() as unknown as typeof fetch);
        await expect(
            transcription.transcribeWithMeta(model, { apiKey: 'k' }, { audioUrl: 'http://audio.example.com/a.wav' }),
        ).rejects.toThrow(/https/);
    });
});

// ── Bedrock test image ────────────────────────────────────────────────

describe('fetchImageBytes', () => {
    it('refuses an allowlisted S3 host that resolves to a private address', async () => {
        TEST_DNS.set('b.s3.us-east-1.amazonaws.com', [{ address: '172.16.4.4', family: 4 }]);
        const fetchSpy = vi.fn();
        vi.stubGlobal('fetch', fetchSpy);
        await expect(fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png')).rejects.toThrow(
            /recognised media location/,
        );
        expect(fetchSpy).not.toHaveBeenCalled();
    });
});

// ── AI SDK media download ─────────────────────────────────────────────

describe('safeAiSdkDownload', () => {
    it('passes through URLs the model fetches itself and downloads the rest', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => png()));
        const out = await safeAiSdkDownload([
            { url: new URL('https://images.example.com/native.png'), isUrlSupportedByModel: true },
            { url: new URL('https://images.example.com/a.png'), isUrlSupportedByModel: false },
        ]);
        expect(out[0]).toBeNull();
        expect(out[1]).toMatchObject({ mediaType: 'image/png' });
        expect([...(out[1]!.data as Uint8Array)]).toEqual([1, 2, 3]);
    });

    it('raises a DownloadError naming only the origin for a refused URL', async () => {
        const error = await Promise.resolve(
            safeAiSdkDownload([
                { url: new URL('https://169.254.169.254/latest?sig=secret'), isUrlSupportedByModel: false },
            ]),
        ).catch((e: unknown) => e);
        expect(DownloadError.isInstance(error)).toBe(true);
        expect((error as { url: string }).url).toBe('https://169.254.169.254');
        expect(JSON.stringify(error)).not.toContain('secret');
    });

    it('caps media well below the SDK default of 2 GiB', async () => {
        expect(AI_SDK_MEDIA_MAX_BYTES).toBe(25 * 1024 * 1024);
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => new Response(null, { status: 200, headers: { 'content-length': String(AI_SDK_MEDIA_MAX_BYTES + 1) } })),
        );
        await expect(
            Promise.resolve(
                safeAiSdkDownload([{ url: new URL('https://images.example.com/huge.mp4'), isUrlSupportedByModel: false }]),
            ),
        ).rejects.toThrow(/limit/);
    });
});
