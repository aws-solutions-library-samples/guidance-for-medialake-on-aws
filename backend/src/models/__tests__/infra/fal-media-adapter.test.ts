/**
 * Unit tests for the fal media-generation adapter: infra/fal-media-adapter.ts
 *
 * The response fixtures are the shapes fal actually returns, which differ per
 * endpoint family and are not inferable from the endpoint id: the FLUX/image
 * families answer `{images: [...]}`, the single-output editors (background
 * removers) answer `{image: {...}}`, ACE-Step and the TTS families answer
 * `{audio: {...}}` or a bare `{audio_url}`, and the video families answer
 * `{video: {...}}`. All are exercised because the capability-filtered picker can
 * hand this adapter any of them, and a shape it silently failed to read would
 * surface as a job that reports success with nothing attached.
 *
 * What these tests pin down:
 *  - fal auth is `Key`, not `Bearer`, and the request goes to
 *    `https://fal.run/{endpoint_id}` — NOT the OpenAI-compatible shim that made
 *    every media call return "Not Found".
 *  - A response carrying no media RAISES rather than returning an empty success,
 *    because a job that says `done` with no artifact is the failure that costs
 *    money and looks fine.
 *  - The balance-lock 403 is retryable, matching the transcription adapter (the
 *    lock propagates unevenly across fal hosts).
 *  - `image-process` answers in the BEDROCK response shape (base64 under
 *    `images`), because that is what the interface agent already reads; handing
 *    it fal's URL would break the caller and publish a link to tenant media.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import {
    MediaGenerationError,
    _setFetchFn,
    _resetFetchFn,
    buildFalMediaBody,
    parseSize,
    normalizeFalMedia,
    generateFalMedia,
    fetchFalArtifact,
    processFalImageEdit,
    coerceImageEditPayload,
    toDataUri,
} from '../../infra/fal-media-adapter.js';
import type { ProviderCredentials, ResolvedModel } from '../../domain/models.js';

afterEach(() => {
    _resetFetchFn();
    vi.restoreAllMocks();
});

const CREDS: ProviderCredentials = { apiKey: 'fal-id:fal-secret' };

function model(providerModelId: string): ResolvedModel {
    return {
        modelId: 'fal-test',
        type: 'model',
        tenantId: 'default',
        providerId: 'fal',
        providerModelId,
        region: 'us-east-1',
        displayName: '',
        description: '',
        capabilities: ['image'],
        inputModalities: ['text'],
        outputModalities: ['image'],
        supportsStreaming: false,
        supportsAsyncJobs: true,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: '',
        createdAt: '',
        updatedAt: '',
        version: 1,
    } as ResolvedModel;
}

function jsonResponse(body: unknown, init: { status?: number; contentType?: string } = {}): Response {
    return new Response(JSON.stringify(body), {
        status: init.status ?? 200,
        headers: { 'content-type': init.contentType ?? 'application/json' },
    });
}

describe('parseSize', () => {
    it('parses WxH', () => {
        expect(parseSize('512x512')).toEqual({ width: 512, height: 512 });
        expect(parseSize(' 1024 × 768 ')).toEqual({ width: 1024, height: 768 });
    });

    it('returns null for anything it cannot read rather than guessing', () => {
        for (const bad of ['', 'big', '512', '0x512', '-1x5', '512xabc']) {
            expect(parseSize(bad)).toBeNull();
        }
    });
});

describe('buildFalMediaBody', () => {
    it('sends image_size only for image endpoints with a parseable size', () => {
        expect(buildFalMediaBody({ kind: 'image', prompt: 'p', size: '512x512' })).toEqual({
            prompt: 'p',
            image_size: { width: 512, height: 512 },
        });
        // An audio endpoint must not receive image_size — several fal families 422
        // on unknown keys.
        //
        // `text` alongside `prompt` is the exception, and deliberate: speech
        // endpoints name the prompt `text` while music and sound-effect endpoints
        // name it `prompt`, and the model id does not say which. Verified live that
        // both can be present — elevenlabs TTS and sound-effects/v2 each generated
        // with both set, and minimax-music reported only its own genuinely missing
        // field rather than objecting to the spare one.
        expect(buildFalMediaBody({ kind: 'audio', prompt: 'p', size: '512x512' })).toEqual({
            prompt: 'p',
            text: 'p',
        });
    });

    it('names the prompt `text` for audio, which is what speech endpoints require', () => {
        // Without this every text-to-speech endpoint failed with
        // {"type":"missing","loc":["body","text"]} unless the caller repeated
        // itself through options.
        expect(buildFalMediaBody({ kind: 'audio', prompt: 'say hi' })).toEqual({
            prompt: 'say hi',
            text: 'say hi',
        });
        // Not for image or video: those families take `prompt`, and an extra key is
        // a risk taken only where it buys something.
        expect(buildFalMediaBody({ kind: 'video', prompt: 'waves' })).toEqual({ prompt: 'waves' });
        expect(buildFalMediaBody({ kind: 'image', prompt: 'apple' })).toEqual({ prompt: 'apple' });
    });

    it('omits every field the caller did not supply', () => {
        expect(buildFalMediaBody({ kind: 'image' })).toEqual({});
    });

    it('carries duration for audio and video', () => {
        expect(buildFalMediaBody({ kind: 'video', prompt: 'p', durationSeconds: 5 })).toEqual({
            prompt: 'p',
            duration: 5,
        });
    });

    it('lets endpoint-specific extras win, so a new endpoint is not a code change', () => {
        const body = buildFalMediaBody({
            kind: 'image',
            prompt: 'p',
            size: '512x512',
            extra: { image_size: 'square_hd', guidance_scale: 3.5 },
        });
        expect(body).toEqual({ prompt: 'p', image_size: 'square_hd', guidance_scale: 3.5 });
    });

    it('drops a non-positive duration or step count instead of sending zero', () => {
        const body = buildFalMediaBody({ kind: 'video', durationSeconds: 0, steps: 0 });
        expect(body).toEqual({});
    });
});

describe('normalizeFalMedia — every observed fal response shape', () => {
    it('reads the images[] array (FLUX and the image editors)', () => {
        const r = normalizeFalMedia('image', {
            images: [
                { url: 'https://f/1.png', content_type: 'image/png', width: 512, height: 512, file_size: 1234 },
            ],
            seed: 42,
            timings: { inference: 1.2 },
        });
        expect(r.kind).toBe('image');
        expect(r.items).toEqual([
            {
                url: 'https://f/1.png',
                contentType: 'image/png',
                width: 512,
                height: 512,
                durationSeconds: null,
                sizeBytes: 1234,
            },
        ]);
        // Provenance is kept: a generation with no seed recorded is unreproducible.
        expect(r.metadata).toEqual({ seed: 42, timings: { inference: 1.2 } });
    });

    it('reads a single image object (background removers)', () => {
        const r = normalizeFalMedia('image', { image: { url: 'https://f/out.png', width: 1024, height: 1024 } });
        expect(r.items).toHaveLength(1);
        expect(r.items[0].url).toBe('https://f/out.png');
    });

    it('reads audio objects and bare audio_url', () => {
        expect(
            normalizeFalMedia('audio', { audio: { url: 'https://f/a.mp3', duration: 5.5 } }).items[0],
        ).toMatchObject({ url: 'https://f/a.mp3', durationSeconds: 5.5 });
        expect(normalizeFalMedia('audio', { audio_url: 'https://f/b.mp3' }).items[0].url).toBe(
            'https://f/b.mp3',
        );
    });

    it('reads video objects', () => {
        const r = normalizeFalMedia('video', {
            video: { url: 'https://f/v.mp4', content_type: 'video/mp4', duration: 5 },
        });
        expect(r.items[0]).toMatchObject({ url: 'https://f/v.mp4', durationSeconds: 5 });
    });

    it('RAISES when no media can be located rather than reporting an empty success', () => {
        expect(() => normalizeFalMedia('image', { detail: 'queued' })).toThrow(MediaGenerationError);
        expect(() => normalizeFalMedia('image', {})).toThrow(/carried no image output/);
    });

    it('ignores entries with no url instead of emitting a useless item', () => {
        const r = normalizeFalMedia('image', {
            images: [{ width: 10 }, { url: 'https://f/ok.png' }],
        });
        expect(r.items).toHaveLength(1);
        expect(r.items[0].url).toBe('https://f/ok.png');
    });
});

describe('generateFalMedia — transport', () => {
    it('posts to fal.run/{endpoint_id} with Key auth, not the OpenAI shim', async () => {
        const fetchMock = vi.fn(async (_url?: string, _init?: RequestInit) =>
            jsonResponse({ images: [{ url: 'https://f/1.png' }] }),
        );
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await generateFalMedia(model('fal-ai/flux/schnell'), CREDS, {
            kind: 'image',
            prompt: 'a cube',
            size: '512x512',
        });

        const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        expect(url).toBe('https://fal.run/fal-ai/flux/schnell');
        expect(url).not.toContain('any-llm');
        expect(url).not.toContain('openai');
        const headers = init.headers as Record<string, string>;
        expect(headers.Authorization).toBe('Key fal-id:fal-secret');
        expect(headers.Authorization).not.toMatch(/Bearer/);
        expect(JSON.parse(init.body as string)).toEqual({
            prompt: 'a cube',
            image_size: { width: 512, height: 512 },
        });
    });

    it('requires an API key and says where it comes from', async () => {
        await expect(
            generateFalMedia(model('fal-ai/flux/schnell'), undefined, { kind: 'image', prompt: 'x' }),
        ).rejects.toThrow(/requires an API key from the Integration Service/);
    });

    it('honours a credential-supplied endpoint override', async () => {
        const fetchMock = vi.fn(async (_url?: string) =>
            jsonResponse({ images: [{ url: 'https://f/1.png' }] }),
        );
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);
        await generateFalMedia(
            model('fal-ai/flux/schnell'),
            { apiKey: 'k', endpoint: 'https://proxy.internal/fal/' },
            { kind: 'image', prompt: 'x' },
        );
        expect((fetchMock.mock.calls[0] as [string])[0]).toBe(
            'https://proxy.internal/fal/fal-ai/flux/schnell',
        );
    });

    it('admits exactly the proxy host for artifacts when an endpoint override is set', async () => {
        _setFetchFn((async () =>
            jsonResponse({ images: [{ url: 'https://proxy.example.com/a.png' }] })) as unknown as typeof globalThis.fetch);
        const proxied = await generateFalMedia(
            model('fal-ai/flux/schnell'),
            { apiKey: 'k', endpoint: 'https://proxy.example.com/fal/' },
            { kind: 'image', prompt: 'x' },
        );
        expect(proxied.extraArtifactHosts).toEqual(['proxy.example.com']);

        const direct = await generateFalMedia(model('fal-ai/flux/schnell'), CREDS, { kind: 'image', prompt: 'x' });
        expect(direct.extraArtifactHosts).toBeUndefined();

        _setFetchFn((async () =>
            new Response(new Uint8Array([7]), { status: 200, headers: { 'content-type': 'image/png' } })) as unknown as typeof globalThis.fetch);
        const artifact = await fetchFalArtifact('https://proxy.example.com/a.png', {
            extraHosts: proxied.extraArtifactHosts,
        });
        expect([...artifact.bytes]).toEqual([7]);
        await expect(fetchFalArtifact('https://proxy.example.com/a.png')).rejects.toThrow(/proxy\.example\.com/);
    });

    it('marks 5xx, 429 and the balance-lock 403 retryable; a plain 4xx not', async () => {
        const cases: Array<[number, string, boolean]> = [
            [500, 'boom', true],
            [429, 'slow down', true],
            [403, 'User is locked. Reason: Exhausted balance.', true],
            [422, 'bad input', false],
        ];
        for (const [status, body, retryable] of cases) {
            _setFetchFn((async () =>
                new Response(body, { status })) as unknown as typeof globalThis.fetch);
            await generateFalMedia(model('fal-ai/flux/schnell'), CREDS, {
                kind: 'image',
                prompt: 'x',
            }).then(
                () => {
                    throw new Error('expected rejection');
                },
                (err: MediaGenerationError) => {
                    expect(err).toBeInstanceOf(MediaGenerationError);
                    expect(err.statusCode).toBe(status);
                    expect(err.retryable).toBe(retryable);
                },
            );
        }
    });

    it('treats a network failure as retryable', async () => {
        _setFetchFn((async () => {
            throw new Error('ECONNRESET');
        }) as unknown as typeof globalThis.fetch);
        await expect(
            generateFalMedia(model('fal-ai/flux/schnell'), CREDS, { kind: 'image', prompt: 'x' }),
        ).rejects.toMatchObject({ retryable: true });
    });

    it('rejects a non-JSON body without leaking the whole payload', async () => {
        _setFetchFn((async () =>
            new Response('<html>gateway</html>', { status: 200 })) as unknown as typeof globalThis.fetch);
        await expect(
            generateFalMedia(model('fal-ai/flux/schnell'), CREDS, { kind: 'image', prompt: 'x' }),
        ).rejects.toThrow(/non-JSON/);
    });
});

describe('coerceImageEditPayload', () => {
    it('reads the JSON string the interface agent sends', () => {
        const p = coerceImageEditPayload(
            JSON.stringify({ image: 'QUJD', output_format: 'png' }),
        );
        expect(p.imageBase64).toBe('QUJD');
        // output_format is Stability's field; forwarding it 422s some fal families.
        expect(p.extra).toBeUndefined();
    });

    it('reads an object payload and fal-native image_url', () => {
        expect(coerceImageEditPayload({ image_url: 'https://x/y.png' }).imageUrl).toBe(
            'https://x/y.png',
        );
    });

    it('keeps unknown fields as endpoint extras', () => {
        expect(coerceImageEditPayload({ image: 'QQ', sync_mode: true }).extra).toEqual({
            sync_mode: true,
        });
    });

    it('raises on a malformed JSON string rather than silently editing nothing', () => {
        expect(() => coerceImageEditPayload('{not json')).toThrow(/not valid JSON/);
    });
});

describe('processFalImageEdit — keeps the Bedrock response contract', () => {
    it('answers with base64 under images[], which is what the agent reads', async () => {
        const png = Buffer.from('fake-png-bytes');
        const fetchMock = vi.fn(async (url: string) =>
            url.startsWith('https://fal.run')
                ? jsonResponse({ image: { url: 'https://v3.fal.media/files/out.png', width: 8, height: 8 }, seed: 7 })
                : new Response(png, { status: 200, headers: { 'content-type': 'image/png' } }),
        );
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        const out = await processFalImageEdit(
            model('fal-ai/imageutils/rembg'),
            CREDS,
            JSON.stringify({ image: Buffer.from('input').toString('base64'), output_format: 'png' }),
        );

        expect(out.images).toEqual([png.toString('base64')]);
        expect(out.seed).toBe(7);
        expect(out.fal).toMatchObject({
            endpointId: 'fal-ai/imageutils/rembg',
            contentType: 'image/png',
            sizeBytes: png.length,
        });
    });

    it('sends the source image as a data URI, so private bytes never need a public URL', async () => {
        const fetchMock = vi.fn(async (url: string, _init?: RequestInit) =>
            url.startsWith('https://fal.run')
                ? jsonResponse({ image: { url: 'https://v3.fal.media/files/out.png' } })
                : new Response(Buffer.from('x'), { status: 200 }),
        );
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await processFalImageEdit(model('fal-ai/imageutils/rembg'), CREDS, {
            image: Buffer.from('input').toString('base64'),
        });

        const body = JSON.parse((fetchMock.mock.calls[0] as [string, RequestInit])[1].body as string);
        expect(body.image_url).toMatch(/^data:image\/png;base64,/);
    });

    it('requires a source image and names both accepted spellings', async () => {
        await expect(
            processFalImageEdit(model('fal-ai/imageutils/rembg'), CREDS, { prompt: 'only text' }),
        ).rejects.toThrow(/requires an input image/);
    });
});

describe('toDataUri', () => {
    it('encodes bytes with the given content type', () => {
        expect(toDataUri(Buffer.from('AB'), 'image/webp')).toBe('data:image/webp;base64,QUI=');
    });
});
