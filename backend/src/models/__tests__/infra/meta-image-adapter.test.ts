/**
 * Muse Image via the Responses API in background mode (dev.meta.ai).
 */
import { afterEach, describe, expect, it } from 'vitest';
import {
    _resetFetchFn,
    _setFetchFn,
    cancelMetaImage,
    checkMetaImage,
    imageGenerationTool,
    normalizeMetaImageResponse,
    sniffImageType,
    submitMetaImage,
} from '../../infra/meta-image-adapter.js';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import { endUserId } from '../../domain/end-user.js';
import type { ResolvedModel } from '../../domain/models.js';

const CREDS = { apiKey: 'meta-key' };
const MODEL = { providerModelId: 'muse-image-1.0' } as ResolvedModel;
const WEBP_B64 = Buffer.from('RIFF\x00\x00\x00\x00WEBPVP8 ', 'binary').toString('base64');
const PNG_B64 = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).toString('base64');

type Call = { url: string; init?: RequestInit };
function serve(handler: (c: Call) => Response): Call[] {
    const calls: Call[] = [];
    _setFetchFn((async (url: string, init?: RequestInit) => {
        const c = { url: String(url), init };
        calls.push(c);
        return handler(c);
    }) as typeof fetch);
    return calls;
}
const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers });

afterEach(() => _resetFetchFn());

describe('submitMetaImage', () => {
    it('submits in background mode with every built-in tool off and a hashed safety_identifier', async () => {
        const calls = serve(() => json(200, { id: 'resp_1', status: 'queued', background: true }));
        const handle = await submitMetaImage(MODEL, CREDS, {
            prompt: 'a fox',
            tenantId: 't-1',
            userId: 'u-1',
        });
        expect(handle).toEqual({
            requestId: 'resp_1',
            statusUrl: 'https://api.meta.ai/v1/responses/resp_1',
            cancelUrl: 'https://api.meta.ai/v1/responses/resp_1/cancel',
        });
        const body = JSON.parse(String(calls[0].init!.body));
        expect(calls[0].url).toBe('https://api.meta.ai/v1/responses');
        expect(body.background).toBe(true);
        expect(body.tools).toEqual([
            {
                type: 'image_generation',
                enable_web_search: false,
                enable_image_search: false,
                enable_shell: false,
            },
        ]);
        expect(body.safety_identifier).toBe(endUserId('t-1', 'u-1'));
        expect(JSON.stringify(body)).not.toContain('u-1');
    });

    it('turns on only the tools the request opted in to', () => {
        expect(
            imageGenerationTool({
                prompt: 'p',
                tenantId: 't',
                tools: { imageSearch: true },
                reasoningStrength: 'low',
                size: '1536x1024',
            }),
        ).toEqual({
            type: 'image_generation',
            enable_web_search: false,
            enable_image_search: true,
            enable_shell: false,
            reasoning_strength: 'low',
            size: '1536x1024',
        });
    });

    it('uploads a reference image to the Files API (1 h expiry) and sends its file_id', async () => {
        const calls = serve((c) =>
            c.url.endsWith('/files')
                ? json(200, { id: 'file_9' })
                : json(200, { id: 'resp_2', status: 'queued' }),
        );
        await submitMetaImage(MODEL, CREDS, {
            prompt: 'restyle',
            images: [{ bytes: new Uint8Array([1, 2, 3]), contentType: 'image/png' }],
            tenantId: 't',
        });
        const form = calls[0].init!.body as FormData;
        expect(form.get('purpose')).toBe('user_data');
        expect(form.get('expires_after[seconds]')).toBe('3600');
        const content = JSON.parse(String(calls[1].init!.body)).input[0].content;
        expect(content).toContainEqual({ type: 'input_image', file_id: 'file_9' });
        // Never inlined: a background body is capped at 1 MiB.
        expect(JSON.stringify(content)).not.toContain('base64');
    });

    it('parks on 429 / 503 overloaded, honouring Retry-After', async () => {
        serve(() =>
            json(
                429,
                {
                    error: {
                        type: 'rate_limit_error',
                        code: 'rate_limit_exceeded',
                        message: 'slow down',
                    },
                },
                { 'retry-after': '12' },
            ),
        );
        const err = await submitMetaImage(MODEL, CREDS, { prompt: 'p', tenantId: 't' }).catch(
            (e) => e,
        );
        expect(err).toBeInstanceOf(MediaGenerationError);
        expect(err.throttled).toBe(true);
        expect(err.retryAfterSeconds).toBe(12);

        serve(() =>
            json(
                503,
                { error: { code: 'service_overloaded', message: 'busy' } },
                { 'retry-after': '60' },
            ),
        );
        const busy = await submitMetaImage(MODEL, CREDS, { prompt: 'p', tenantId: 't' }).catch(
            (e) => e,
        );
        expect(busy.throttled).toBe(true);
        expect(busy.retryAfterSeconds).toBe(60);
    });

    it('a validation 400 is permanent', async () => {
        serve(() =>
            json(400, {
                error: {
                    type: 'invalid_request_error',
                    message: 'image models only support the image_generation tool',
                },
            }),
        );
        const err = await submitMetaImage(MODEL, CREDS, { prompt: 'p', tenantId: 't' }).catch(
            (e) => e,
        );
        expect(err.throttled).toBe(false);
        expect(err.retryable).toBe(false);
    });
});

describe('checkMetaImage', () => {
    const handle = {
        requestId: 'resp_1',
        statusUrl: 'https://api.meta.ai/v1/responses/resp_1',
        cancelUrl: 'https://api.meta.ai/v1/responses/resp_1/cancel',
    };

    it('reports queued / in_progress as pending', async () => {
        serve(() => json(200, { id: 'resp_1', status: 'in_progress' }));
        expect(await checkMetaImage(CREDS, handle)).toEqual({
            state: 'pending',
            status: 'in_progress',
        });
    });

    it('returns the image bytes, typed from the bytes themselves', async () => {
        serve(() =>
            json(200, {
                id: 'resp_1',
                status: 'completed',
                output: [
                    {
                        type: 'reasoning',
                        summary: [{ type: 'summary_text', text: 'Laid out the panel.' }],
                    },
                    { type: 'message', content: [] },
                    {
                        type: 'image_generation_call',
                        id: 'ig_1',
                        status: 'completed',
                        result: PNG_B64,
                    },
                ],
            }),
        );
        const read = await checkMetaImage(CREDS, handle);
        expect(read.state).toBe('done');
        if (read.state !== 'done') return;
        expect(read.result.items[0].contentType).toBe('image/png');
        expect(read.result.items[0].url.startsWith('data:image/png;base64,')).toBe(true);
        expect(read.result.metadata.summary).toBe('Laid out the panel.');
    });

    it('a completed response with no image (filtered) fails without billing', () => {
        expect(() => normalizeMetaImageResponse({ status: 'completed', output: [] })).toThrow(
            /not billed/,
        );
    });

    it('failed / cancelled / incomplete are permanent', async () => {
        serve(() =>
            json(200, {
                id: 'resp_1',
                status: 'failed',
                error: { code: 'content_policy_violation', message: 'blocked' },
            }),
        );
        const err = await checkMetaImage(CREDS, handle).catch((e) => e);
        expect(err.retryable).toBe(false);
        expect(err.message).toMatch(/blocked/);
    });

    it("never sends the key off Meta's host", async () => {
        const calls = serve(() => json(200, {}));
        await expect(
            checkMetaImage(CREDS, { ...handle, statusUrl: 'https://evil.example/r' }),
        ).rejects.toThrow();
        expect(calls).toHaveLength(0);
    });

    it('cancel is best-effort', async () => {
        serve(() => json(400, { error: { message: 'already completed' } }));
        await expect(cancelMetaImage(CREDS, handle)).resolves.toBeUndefined();
    });
});

describe('sniffImageType', () => {
    it('recognizes webp, png and jpeg', () => {
        expect(sniffImageType(WEBP_B64)).toBe('image/webp');
        expect(sniffImageType(PNG_B64)).toBe('image/png');
        expect(sniffImageType(Buffer.from([0xff, 0xd8, 0xff, 0xe0]).toString('base64'))).toBe(
            'image/jpeg',
        );
    });
});
