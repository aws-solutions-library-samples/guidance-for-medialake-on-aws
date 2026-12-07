/**
 * fal queue transport: submit once, poll the same request, never send the key off
 * queue.fal.run.
 */
import { afterEach, describe, expect, it } from 'vitest';
import {
    FAL_QUEUE_BASE,
    MediaGenerationError,
    _resetFetchFn,
    _setFetchFn,
    falQueueEnabled,
    pollFalMediaRequest,
    submitFalMediaRequest,
} from '../../infra/fal-media-adapter.js';
import type { ResolvedModel } from '../../domain/models.js';

const CREDS = { apiKey: 'fal-id:fal-secret' };
const MODEL = {
    providerModelId: 'fal-ai/kling-video/v2/text-to-video',
} as ResolvedModel;
const REQ = 'req-123';
const STATUS = `${FAL_QUEUE_BASE}/fal-ai/kling-video/requests/${REQ}/status`;
const RESPONSE = `${FAL_QUEUE_BASE}/fal-ai/kling-video/requests/${REQ}`;

interface Call {
    url: string;
    init: RequestInit | undefined;
}

function fake(responses: unknown[]): Call[] {
    const calls: Call[] = [];
    _setFetchFn((async (url: string, init?: RequestInit) => {
        calls.push({ url: String(url), init });
        const next = responses.shift();
        if (next instanceof Response) return next;
        return new Response(JSON.stringify(next), { status: 200 });
    }) as typeof fetch);
    return calls;
}

afterEach(() => {
    _resetFetchFn();
    delete process.env.FAL_QUEUE_MODE;
});

describe('submitFalMediaRequest', () => {
    it('submits to the queue with Key auth and the callback as fal_webhook', async () => {
        const calls = fake([{ request_id: REQ, status_url: STATUS, response_url: RESPONSE }]);
        const handle = await submitFalMediaRequest(
            MODEL,
            CREDS,
            { kind: 'video', prompt: 'a fox' },
            'https://hooks.example.com/hooks/whk_x',
        );
        expect(handle).toEqual({
            requestId: REQ,
            statusUrl: STATUS,
            responseUrl: RESPONSE,
            cancelUrl: null,
        });
        const url = new URL(calls[0].url);
        expect(url.origin + url.pathname).toBe(`${FAL_QUEUE_BASE}/${MODEL.providerModelId}`);
        expect(url.searchParams.get('fal_webhook')).toBe('https://hooks.example.com/hooks/whk_x');
        expect((calls[0].init?.headers as Record<string, string>).Authorization).toBe(
            'Key fal-id:fal-secret',
        );
    });

    it('refuses status/response URLs off queue.fal.run', async () => {
        fake([
            {
                request_id: REQ,
                status_url: 'https://evil.example/status',
                response_url: RESPONSE,
            },
        ]);
        await expect(
            submitFalMediaRequest(MODEL, CREDS, { kind: 'video', prompt: 'x' }),
        ).rejects.toBeInstanceOf(MediaGenerationError);
    });
});

describe('pollFalMediaRequest', () => {
    const handle = { requestId: REQ, statusUrl: STATUS, responseUrl: RESPONSE };

    it('reports pending while queued or running', async () => {
        fake([{ status: 'IN_PROGRESS' }]);
        expect(await pollFalMediaRequest(CREDS, handle, 'video')).toEqual({
            state: 'pending',
            queueStatus: 'IN_PROGRESS',
        });
    });

    it('fetches and normalizes the result once completed', async () => {
        const calls = fake([
            { status: 'COMPLETED' },
            {
                video: {
                    url: 'https://v3.fal.media/out.mp4',
                    content_type: 'video/mp4',
                },
                seed: 7,
            },
        ]);
        const poll = await pollFalMediaRequest(CREDS, handle, 'video');
        expect(poll.state).toBe('done');
        if (poll.state === 'done') {
            expect(poll.result.items[0].url).toBe('https://v3.fal.media/out.mp4');
            expect(poll.result.metadata.seed).toBe(7);
        }
        expect(calls.map((c) => c.url)).toEqual([STATUS, RESPONSE]);
    });

    it('raises the error a failed request completes with', async () => {
        fake([
            {
                status: 'COMPLETED',
                error: 'NSFW content',
                error_type: 'content_policy_violation',
            },
        ]);
        await expect(pollFalMediaRequest(CREDS, handle, 'video')).rejects.toThrow(/NSFW content/);
    });

    it('never follows a stored URL to another host with the key', async () => {
        const calls = fake([]);
        await expect(
            pollFalMediaRequest(CREDS, { ...handle, statusUrl: 'https://evil.example/s' }, 'video'),
        ).rejects.toBeInstanceOf(MediaGenerationError);
        expect(calls).toEqual([]);
    });
});

describe('falQueueEnabled', () => {
    it('is on by default, off for a custom endpoint or when disabled', () => {
        expect(falQueueEnabled(CREDS)).toBe(true);
        expect(falQueueEnabled({ ...CREDS, endpoint: 'https://proxy.example' })).toBe(false);
        process.env.FAL_QUEUE_MODE = 'false';
        expect(falQueueEnabled(CREDS)).toBe(false);
    });
});
