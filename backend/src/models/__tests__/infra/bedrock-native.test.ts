/**
 * Unit tests for the native Bedrock adapter's client caching and media-URL gate.
 *
 * Both cover defects rather than happy paths: a client cached without regard to
 * region silently sends a model to the wrong endpoint, and an unchecked
 * caller-supplied URL turns this Lambda into an outbound-request primitive.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { ResolvedModel } from '../../domain/models.js';

const constructedRegions: string[] = [];
const mockSend = vi.fn();

vi.mock('@aws-sdk/client-bedrock-runtime', () => ({
    BedrockRuntimeClient: class {
        constructor(config: { region: string }) {
            constructedRegions.push(config.region);
        }
        send = mockSend;
    },
    InvokeModelCommand: class {
        constructor(public input: unknown) {}
    },
}));

const { nativeEmbedText, assertFetchableMediaUrl, fetchImageBytes, _resetBedrockNativeClient } =
    await import('../../infra/bedrock-native.js');

function makeModel(region: string): ResolvedModel {
    return {
        providerId: 'bedrock',
        providerModelId: 'cohere.embed-english-v3',
        modelName: 'Embed English',
        region,
        inputModalities: ['TEXT'],
        outputModalities: ['EMBEDDING'],
    } as unknown as ResolvedModel;
}

function embedResponse() {
    return {
        body: new TextEncoder().encode(JSON.stringify({ embeddings: [[0.1, 0.2, 0.3]] })),
    };
}

beforeEach(() => {
    constructedRegions.length = 0;
    mockSend.mockReset();
    mockSend.mockResolvedValue(embedResponse());
    _resetBedrockNativeClient();
    delete process.env.MEDIA_DOMAIN;
});

describe('Bedrock client caching', () => {
    it('builds one client per region, not one globally', async () => {
        await nativeEmbedText(makeModel('us-east-1'), 'hello');
        await nativeEmbedText(makeModel('us-west-2'), 'hello');

        // The defect this covers: a single cached client kept whichever region
        // was invoked first, so the second model was sent to the wrong endpoint
        // and came back as a spurious "model not found".
        expect(constructedRegions).toEqual(['us-east-1', 'us-west-2']);
    });

    it('reuses the client for a region already seen', async () => {
        await nativeEmbedText(makeModel('eu-west-1'), 'a');
        await nativeEmbedText(makeModel('eu-west-1'), 'b');

        expect(constructedRegions).toEqual(['eu-west-1']);
        expect(mockSend).toHaveBeenCalledTimes(2);
    });

    it('falls back to the ambient region when the model carries none', async () => {
        const original = process.env.AWS_REGION;
        process.env.AWS_REGION = 'ap-southeast-2';
        try {
            await nativeEmbedText(makeModel(''), 'hello');
            expect(constructedRegions).toEqual(['ap-southeast-2']);
        } finally {
            // Restored even on failure: leaking this would silently retarget
            // every later test that resolves a region.
            if (original === undefined) delete process.env.AWS_REGION;
            else process.env.AWS_REGION = original;
        }
    });
});

describe('assertFetchableMediaUrl', () => {
    it('accepts an S3 presigned URL', () => {
        expect(() =>
            assertFetchableMediaUrl('https://my-bucket.s3.us-east-1.amazonaws.com/a.png?X-Amz-Signature=x')
        ).not.toThrow();
    });

    it('accepts the CloudFront media domain', () => {
        expect(() => assertFetchableMediaUrl('https://d123.cloudfront.net/a.png')).not.toThrow();
    });

    it('accepts an explicitly configured custom media domain', () => {
        process.env.MEDIA_DOMAIN = 'media.example.com';
        expect(() => assertFetchableMediaUrl('https://media.example.com/a.png')).not.toThrow();
    });

    it('rejects the instance metadata address', () => {
        // The reason the scheme check exists: this is the canonical SSRF target.
        expect(() =>
            assertFetchableMediaUrl('http://169.254.169.254/latest/meta-data/iam/security-credentials/')
        ).toThrow(/https/);
    });

    it('rejects plain http even on an allowed host', () => {
        expect(() => assertFetchableMediaUrl('http://d123.cloudfront.net/a.png')).toThrow(/https/);
    });

    it('rejects a non-HTTP scheme', () => {
        expect(() => assertFetchableMediaUrl('file:///etc/passwd')).toThrow(/https/);
    });

    it('rejects an arbitrary external host', () => {
        expect(() => assertFetchableMediaUrl('https://evil.example.com/a.png')).toThrow(
            /recognised media location/
        );
    });

    it('rejects a host that merely embeds an allowed domain', () => {
        // Suffix matching must not be fooled by `amazonaws.com.evil.test`.
        expect(() => assertFetchableMediaUrl('https://s3.amazonaws.com.evil.test/a.png')).toThrow(
            /recognised media location/
        );
    });

    it('rejects a non-S3 AWS service endpoint', () => {
        // A bare `.amazonaws.com` allowlist would admit every service endpoint
        // reachable from this Lambda, not just object storage.
        expect(() =>
            assertFetchableMediaUrl('https://secretsmanager.us-east-1.amazonaws.com/')
        ).toThrow(/recognised media location/);
    });

    it('rejects an unparseable URL', () => {
        expect(() => assertFetchableMediaUrl('not a url')).toThrow(/not a valid URL/);
    });
});

describe('fetchImageBytes', () => {
    /** A fetch Response whose body is a real stream, as `readBounded` expects. */
    function streamResponse(
        bytes: Uint8Array,
        status = 200,
        headers: Record<string, string> = {}
    ) {
        return {
            ok: status >= 200 && status < 300,
            status,
            headers: new Headers(headers),
            body: new ReadableStream<Uint8Array>({
                start(controller) {
                    if (bytes.byteLength > 0) controller.enqueue(bytes);
                    controller.close();
                },
            }),
        } as unknown as Response;
    }

    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('refuses a disallowed URL without issuing a request', async () => {
        const fetchSpy = vi.fn();
        vi.stubGlobal('fetch', fetchSpy);

        await expect(fetchImageBytes('https://evil.example.com/a.png')).rejects.toThrow(
            /recognised media location/
        );
        expect(fetchSpy).not.toHaveBeenCalled();
    });

    it('passes an abort signal so a hanging host cannot consume the whole budget', async () => {
        const fetchSpy = vi.fn().mockResolvedValue(streamResponse(new Uint8Array([1, 2, 3])));
        vi.stubGlobal('fetch', fetchSpy);

        await fetchImageBytes('https://d123.cloudfront.net/a.png');

        expect(fetchSpy).toHaveBeenCalledWith(
            'https://d123.cloudfront.net/a.png',
            expect.objectContaining({ signal: expect.anything() })
        );
    });

    it('does not follow redirects, so the allowlist cannot be bypassed', async () => {
        const fetchSpy = vi.fn().mockResolvedValue(streamResponse(new Uint8Array(), 302));
        vi.stubGlobal('fetch', fetchSpy);

        // An allowlisted host could otherwise 302 to an internal address, and
        // the allowlist would only ever have checked the first hop.
        await expect(fetchImageBytes('https://d123.cloudfront.net/a.png')).rejects.toThrow(
            /redirects/
        );
        expect(fetchSpy).toHaveBeenCalledWith(
            'https://d123.cloudfront.net/a.png',
            expect.objectContaining({ redirect: 'manual' })
        );
    });

    it('returns the body when it is within the cap', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse(new Uint8Array([7, 8]))));

        const bytes = await fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png');
        expect(Array.from(bytes)).toEqual([7, 8]);
    });

    it('aborts an oversized body that understates its content-length', async () => {
        // The cap has to hold against a lying header, so the body is streamed
        // and stopped at the limit rather than buffered and measured after.
        const huge = new Uint8Array(5 * 1024 * 1024);
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(streamResponse(huge, 200, { 'content-length': '3' }))
        );

        await expect(
            fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png')
        ).rejects.toThrow(/exceeds/);
    });

    it('rejects an oversized body up front when content-length admits it', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(
                streamResponse(new Uint8Array(), 200, { 'content-length': String(9 * 1024 * 1024) })
            )
        );

        await expect(
            fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png')
        ).rejects.toThrow(/accepts up to/);
    });

    it('rejects a response that is not image bytes', async () => {
        // What an internal endpoint would return if the allowlist were ever
        // bypassed — and in any case not something to hand to Bedrock.
        vi.stubGlobal(
            'fetch',
            vi
                .fn()
                .mockResolvedValue(
                    streamResponse(new Uint8Array([1]), 200, { 'content-type': 'text/html' })
                )
        );

        await expect(
            fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png')
        ).rejects.toThrow(/not an image/);
    });

    it('accepts octet-stream, which S3 serves for objects with no declared type', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(
                streamResponse(new Uint8Array([1, 2]), 200, {
                    'content-type': 'binary/octet-stream',
                })
            )
        );

        const bytes = await fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png');
        expect(Array.from(bytes)).toEqual([1, 2]);
    });

    it('accepts an image type carrying parameters', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(
                streamResponse(new Uint8Array([3]), 200, { 'content-type': 'image/png; charset=x' })
            )
        );

        await expect(
            fetchImageBytes('https://b.s3.us-east-1.amazonaws.com/a.png')
        ).resolves.toBeInstanceOf(Uint8Array);
    });
});
