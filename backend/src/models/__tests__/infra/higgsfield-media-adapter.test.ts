/**
 * Unit tests for the Higgsfield media-generation adapter:
 * infra/higgsfield-media-adapter.ts
 *
 * Higgsfield is asynchronous: a submission returns a `request_id` and a
 * `status_url`, and the caller polls that URL until a terminal state. These tests
 * pin the two halves and the seams between them:
 *  - Auth is `Key <id>:<secret>`, NOT `Bearer` — a bearer token is a 401.
 *  - Submit goes to `https://api.higgsfield.ai/{endpoint}`, the endpoint being the
 *    `providerModelId` verbatim, and an `hf_webhook` is passed as a query param.
 *  - Polling stops on every terminal state; `completed` normalizes the media,
 *    while `failed`/`nsfw` RAISE rather than returning an empty success — a job
 *    that says done with no artifact is the failure that costs money and looks fine.
 *  - Media is read from the top level (status endpoint) AND from a nested
 *    `payload` (webhook envelope), for image and video shapes alike.
 *  - The status URL from the submission response is polled verbatim — never
 *    reconstructed.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import {
    _setFetchFn,
    _setSleepFn,
    _reset,
    buildHiggsfieldBody,
    normalizeHiggsfieldMedia,
    submitHiggsfieldRequest,
    pollHiggsfieldRequest,
    generateHiggsfieldMedia,
    type HiggsfieldSubmission,
} from '../../infra/higgsfield-media-adapter.js';
import type { ProviderCredentials, ResolvedModel } from '../../domain/models.js';

afterEach(() => {
    _reset();
    vi.restoreAllMocks();
});

const CREDS: ProviderCredentials = { apiKey: 'hf-id:hf-secret' };

function model(providerModelId: string): ResolvedModel {
    return {
        modelId: 'hf-test',
        type: 'model',
        tenantId: 'default',
        providerId: 'higgsfield',
        providerModelId,
        region: '',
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
    };
}

function jsonResponse(status: number, body: unknown): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });
}

const SUBMISSION: HiggsfieldSubmission = {
    requestId: 'req-1',
    statusUrl: 'https://api.higgsfield.ai/requests/req-1/status',
    cancelUrl: 'https://api.higgsfield.ai/requests/req-1/cancel',
    trustedOrigin: 'https://api.higgsfield.ai',
};

describe('buildHiggsfieldBody', () => {
    it('sets prompt and image_url only when provided, and merges extra last', () => {
        expect(buildHiggsfieldBody({ kind: 'image', prompt: 'a cat' })).toEqual({ prompt: 'a cat' });
        expect(
            buildHiggsfieldBody({
                kind: 'image',
                prompt: 'a cat',
                imageUrl: 'https://x/y.png',
                extra: { aspect_ratio: '16:9', prompt: 'override' },
            }),
        ).toEqual({ prompt: 'override', image_url: 'https://x/y.png', aspect_ratio: '16:9' });
    });
});

describe('normalizeHiggsfieldMedia', () => {
    it('reads an image array', () => {
        const result = normalizeHiggsfieldMedia('image', {
            images: [{ url: 'https://cdn/i1.jpg', content_type: 'image/jpeg' }],
            seed: 42,
        });
        expect(result.kind).toBe('image');
        expect(result.items).toHaveLength(1);
        expect(result.items[0].url).toBe('https://cdn/i1.jpg');
        expect(result.metadata).toEqual({ seed: 42 });
    });

    it('reads a single video object', () => {
        const result = normalizeHiggsfieldMedia('video', {
            video: { url: 'https://cdn/v.mp4', content_type: 'video/mp4', duration: 5 },
        });
        expect(result.items).toHaveLength(1);
        expect(result.items[0].durationSeconds).toBe(5);
    });

    it('raises when no media can be located', () => {
        expect(() => normalizeHiggsfieldMedia('image', { status: 'completed' })).toThrow(
            MediaGenerationError,
        );
    });

    it('strips async-envelope control fields from metadata (top-level status shape)', () => {
        // The live SOUL status endpoint returns media at the top level alongside the
        // envelope control fields; none of these belong in persisted provenance.
        const result = normalizeHiggsfieldMedia('image', {
            status: 'completed',
            request_id: 'req-1',
            status_url: 'https://api.higgsfield.ai/requests/req-1/status',
            cancel_url: 'https://api.higgsfield.ai/requests/req-1/cancel',
            error: null,
            seed: 7,
            images: [{ url: 'https://cdn/i.png' }],
        });
        expect(result.metadata).toEqual({ seed: 7 });
        expect(result.metadata).not.toHaveProperty('status_url');
        expect(result.metadata).not.toHaveProperty('cancel_url');
        expect(result.metadata).not.toHaveProperty('request_id');
        expect(result.metadata).not.toHaveProperty('status');
    });
});

describe('submitHiggsfieldRequest', () => {
    it('POSTs to the endpoint with Key auth and returns the poll URLs', async () => {
        const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
            expect(url).toBe('https://api.higgsfield.ai/higgsfield-ai/soul/v2/standard');
            expect((init?.headers as Record<string, string>).Authorization).toBe(
                'Key hf-id:hf-secret',
            );
            return jsonResponse(200, {
                status: 'queued',
                request_id: 'req-1',
                status_url: SUBMISSION.statusUrl,
                cancel_url: SUBMISSION.cancelUrl,
            });
        });
        _setFetchFn(fetchMock as unknown as typeof fetch);

        const out = await submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
            kind: 'image',
            prompt: 'a vase',
        });
        expect(out.requestId).toBe('req-1');
        expect(out.statusUrl).toBe(SUBMISSION.statusUrl);
        expect(out.trustedOrigin).toBe('https://api.higgsfield.ai');
        expect(fetchMock).toHaveBeenCalledOnce();
    });

    it('rejects a status_url whose origin differs from the submit base', async () => {
        // A submission response that redirects the credentialed poll to another
        // origin must be refused before any request carries the API key.
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, {
                    status: 'queued',
                    request_id: 'req-1',
                    status_url: 'https://evil.example.com/requests/req-1/status',
                }),
            ) as unknown as typeof fetch,
        );
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
                kind: 'image',
                prompt: 'x',
            }),
        ).rejects.toThrow(/does not match the submission origin/);
    });

    it('accepts status/cancel URLs on a sibling Higgsfield host (observed live)', async () => {
        // Regression: the deployed API accepts submissions on api.higgsfield.ai but
        // returns its status/cancel URLs on platform.higgsfield.ai. An exact-origin
        // guard failed every real generation with "does not match the submission origin".
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, {
                    status: 'queued',
                    request_id: 'req-1',
                    status_url: 'https://platform.higgsfield.ai/requests/req-1/status',
                    cancel_url: 'https://platform.higgsfield.ai/requests/req-1/cancel',
                }),
            ) as unknown as typeof fetch,
        );
        const out = await submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
            kind: 'image',
            prompt: 'x',
        });
        expect(out.statusUrl).toBe('https://platform.higgsfield.ai/requests/req-1/status');
        expect(out.trustedOrigin).toBe('https://api.higgsfield.ai');
    });

    it.each([
        ['a lookalike domain', 'https://evilhiggsfield.ai/requests/req-1/status'],
        ['a suffix trick', 'https://higgsfield.ai.evil.com/requests/req-1/status'],
        ['an http downgrade', 'http://platform.higgsfield.ai/requests/req-1/status'],
        ['a non-default port', 'https://platform.higgsfield.ai:8443/requests/req-1/status'],
    ])('still rejects %s', async (_label, statusUrl) => {
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, { status: 'queued', request_id: 'req-1', status_url: statusUrl }),
            ) as unknown as typeof fetch,
        );
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
                kind: 'image',
                prompt: 'x',
            }),
        ).rejects.toThrow(/does not match the submission origin/);
    });

    it('passes hf_webhook and Idempotency-Key when supplied', async () => {
        const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
            expect(url).toContain('hf_webhook=https%3A%2F%2Fhook.example.com%2Fhf');
            expect((init?.headers as Record<string, string>)['Idempotency-Key']).toBe('idem-1');
            return jsonResponse(200, {
                status: 'queued',
                request_id: 'req-1',
                status_url: SUBMISSION.statusUrl,
            });
        });
        _setFetchFn(fetchMock as unknown as typeof fetch);

        await submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
            kind: 'image',
            prompt: 'x',
            webhookUrl: 'https://hook.example.com/hf',
            idempotencyKey: 'idem-1',
        });
    });

    it('requires an API key', async () => {
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), undefined, {
                kind: 'image',
                prompt: 'x',
            }),
        ).rejects.toThrow(/requires an API key/);
    });

    it('marks a 5xx submit failure retryable', async () => {
        _setFetchFn(
            vi.fn(async () => jsonResponse(503, { detail: 'not ready' })) as unknown as typeof fetch,
        );
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
                kind: 'image',
                prompt: 'x',
            }),
        ).rejects.toMatchObject({ retryable: true, statusCode: 503 });
    });

    it('makes an ambiguous submit failure retryable ONLY with an idempotency key', async () => {
        // Without a key, retrying an ambiguous network failure could create a second
        // paid generation, so it must be non-retryable.
        _setFetchFn(
            vi.fn(async () => {
                throw new Error('socket hang up');
            }) as unknown as typeof fetch,
        );
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
                kind: 'image',
                prompt: 'x',
            }),
        ).rejects.toMatchObject({ retryable: false });

        // With a key, Higgsfield deduplicates, so the retry is safe.
        await expect(
            submitHiggsfieldRequest(model('higgsfield-ai/soul/v2/standard'), CREDS, {
                kind: 'image',
                prompt: 'x',
                idempotencyKey: 'idem-1',
            }),
        ).rejects.toMatchObject({ retryable: true });
    });
});

describe('pollHiggsfieldRequest', () => {
    it('polls the status_url verbatim until completed and normalizes the media', async () => {
        _setSleepFn(async () => {});
        const statuses = [
            jsonResponse(200, { status: 'queued' }),
            jsonResponse(200, { status: 'in_progress' }),
            jsonResponse(200, {
                status: 'completed',
                images: [{ url: 'https://cdn/i.jpg' }],
            }),
        ];
        let call = 0;
        const fetchMock = vi.fn(async (url: string) => {
            expect(url).toBe(SUBMISSION.statusUrl);
            return statuses[call++];
        });
        _setFetchFn(fetchMock as unknown as typeof fetch);

        const result = await pollHiggsfieldRequest(SUBMISSION, CREDS, 'image');
        expect(result.items[0].url).toBe('https://cdn/i.jpg');
        expect(fetchMock).toHaveBeenCalledTimes(3);
    });

    it('reads media nested under the webhook-style payload envelope', async () => {
        _setSleepFn(async () => {});
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, {
                    status: 'completed',
                    payload: { video: { url: 'https://cdn/v.mp4' } },
                }),
            ) as unknown as typeof fetch,
        );
        const result = await pollHiggsfieldRequest(SUBMISSION, CREDS, 'video');
        expect(result.items[0].url).toBe('https://cdn/v.mp4');
    });

    it('falls back to top-level media when the payload envelope is present but empty', async () => {
        _setSleepFn(async () => {});
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, {
                    status: 'completed',
                    payload: {},
                    images: [{ url: 'https://cdn/top.png' }],
                }),
            ) as unknown as typeof fetch,
        );
        const result = await pollHiggsfieldRequest(SUBMISSION, CREDS, 'image');
        expect(result.items[0].url).toBe('https://cdn/top.png');
    });

    it('raises, not-retryable, on a failed terminal state', async () => {
        _setSleepFn(async () => {});
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(200, { status: 'failed', error: 'Generation failed' }),
            ) as unknown as typeof fetch,
        );
        await expect(pollHiggsfieldRequest(SUBMISSION, CREDS, 'image')).rejects.toMatchObject({
            retryable: false,
        });
    });

    it('raises on an nsfw terminal state', async () => {
        _setSleepFn(async () => {});
        _setFetchFn(
            vi.fn(async () => jsonResponse(200, { status: 'nsfw' })) as unknown as typeof fetch,
        );
        await expect(pollHiggsfieldRequest(SUBMISSION, CREDS, 'image')).rejects.toThrow(/nsfw/);
    });

    it('stops on a permanent 404 from the status endpoint', async () => {
        _setSleepFn(async () => {});
        _setFetchFn(
            vi.fn(async () =>
                jsonResponse(404, { detail: 'not found' }),
            ) as unknown as typeof fetch,
        );
        await expect(pollHiggsfieldRequest(SUBMISSION, CREDS, 'image')).rejects.toMatchObject({
            statusCode: 404,
            retryable: false,
        });
    });

    it('refuses to poll a status_url on a different origin, without sending a request', async () => {
        const fetchMock = vi.fn(async () => jsonResponse(200, { status: 'completed' }));
        _setFetchFn(fetchMock as unknown as typeof fetch);
        const crossOrigin = {
            ...SUBMISSION,
            statusUrl: 'https://evil.example.com/requests/req-1/status',
        };
        await expect(pollHiggsfieldRequest(crossOrigin, CREDS, 'image')).rejects.toThrow(
            /does not match the submission origin/,
        );
        // The credential must never leave the process for the foreign origin.
        expect(fetchMock).not.toHaveBeenCalled();
    });
});

describe('generateHiggsfieldMedia', () => {
    it('submits then polls to completion', async () => {
        _setSleepFn(async () => {});
        let call = 0;
        const fetchMock = vi.fn(async (url: string) => {
            call++;
            if (call === 1) {
                expect(url).toBe('https://api.higgsfield.ai/bytedance/seedance-2.5/text-to-video');
                return jsonResponse(200, {
                    status: 'queued',
                    request_id: 'req-9',
                    status_url: 'https://api.higgsfield.ai/requests/req-9/status',
                });
            }
            expect(url).toBe('https://api.higgsfield.ai/requests/req-9/status');
            return jsonResponse(200, {
                status: 'completed',
                video: { url: 'https://cdn/out.mp4' },
            });
        });
        _setFetchFn(fetchMock as unknown as typeof fetch);

        const result = await generateHiggsfieldMedia(
            model('bytedance/seedance-2.5/text-to-video'),
            CREDS,
            { kind: 'video', prompt: 'a dog running' },
        );
        expect(result.kind).toBe('video');
        expect(result.items[0].url).toBe('https://cdn/out.mp4');
    });
});
