/**
 * Unit tests for infra/twelvelabs-embed.ts — Marengo 3.5 on the TwelveLabs SaaS API.
 *
 * Pins the request shapes that differ from Bedrock Marengo 3.0 (and so are the
 * ones a copy-paste gets wrong): `multi_input` for sync, the nested `temporal`
 * segmentation, no `transcription` family, and media by presigned URL.
 *
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    buildEmbedTaskBody,
    createTwelveLabsEmbedTask,
    embedSyncWithTwelveLabs,
    getTwelveLabsEmbedTask,
    isTwelveLabsSaasMarengo,
    taskInputTokens,
} from '../../infra/twelvelabs-embed.js';
import {
    _resetTwelveLabsFetchFn,
    _resetTwelveLabsPresignFn,
    _setTwelveLabsFetchFn,
    _setTwelveLabsPresignFn,
    TwelveLabsApiError,
} from '../../infra/twelvelabs-client.js';
import type { EmbedItem } from '../../domain/models.js';
import { normalizeItemEmbeddings } from '../../domain/embed-normalizer.js';

const CREDENTIALS = { apiKey: 'tl-key' };

function stubFetch(body: unknown, status = 200) {
    const calls: { url: string; init: RequestInit }[] = [];
    _setTwelveLabsFetchFn((async (url: unknown, init: unknown) => {
        calls.push({ url: String(url), init: init as RequestInit });
        return {
            ok: status >= 200 && status < 300,
            status,
            statusText: 'stub',
            json: async () => body,
            text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
        } as unknown as Response;
    }) as unknown as typeof globalThis.fetch);
    return calls;
}

const sent = (calls: { init: RequestInit }[]) => JSON.parse(String(calls[0].init.body));

const video: EmbedItem = { id: 'v', modality: 'video', content: { s3Uri: 's3://media/news.mp4' } };

afterEach(() => {
    _resetTwelveLabsFetchFn();
    _resetTwelveLabsPresignFn();
});

describe('isTwelveLabsSaasMarengo', () => {
    it('recognises SaaS ids and not Bedrock ones', () => {
        expect(isTwelveLabsSaasMarengo('marengo3.5')).toBe(true);
        expect(isTwelveLabsSaasMarengo('twelvelabs.marengo-embed-3-0-v1:0')).toBe(false);
    });
});

describe('embedSyncWithTwelveLabs', () => {
    it('embeds a text query through multi_input and reports tokens', async () => {
        const calls = stubFetch({
            data: [{ embedding: [0.1, 0.2, 0.3] }],
            usage: { input_tokens: { text: 27 }, truncated: false },
        });
        const result = await embedSyncWithTwelveLabs({
            credentials: CREDENTIALS,
            providerModelId: 'marengo3.5',
            item: { id: 'q', modality: 'text', content: { text: 'anchor at a desk' } },
        });
        expect(calls[0].url).toBe('https://api.twelvelabs.io/v1.3/embed-v2');
        expect(sent(calls)).toEqual({
            input_type: 'multi_input',
            model_name: 'marengo3.5',
            multi_input: { input_text: 'anchor at a desk' },
            auto_truncate: true,
        });
        expect(result.vector).toEqual([0.1, 0.2, 0.3]);
        expect(result.inputTokens).toBe(27);
    });

    it('refuses video synchronously rather than sending a 30-second-capped request', async () => {
        const calls = stubFetch({});
        await expect(
            embedSyncWithTwelveLabs({ credentials: CREDENTIALS, providerModelId: 'marengo3.5', item: video }),
        ).rejects.toMatchObject({ code: 'SYNC_MODALITY_UNSUPPORTED' });
        expect(calls).toHaveLength(0);
    });

    it('marks an empty answer retryable instead of returning a zero vector', async () => {
        stubFetch({ data: [] });
        await expect(
            embedSyncWithTwelveLabs({
                credentials: CREDENTIALS,
                providerModelId: 'marengo3.5',
                item: { id: 'q', modality: 'text', content: { text: 'x' } },
            }),
        ).rejects.toMatchObject({ retryable: true });
    });

    it('refuses without a key and never calls out', async () => {
        const calls = stubFetch({});
        await expect(
            embedSyncWithTwelveLabs({
                credentials: {},
                providerModelId: 'marengo3.5',
                item: { id: 'q', modality: 'text', content: { text: 'x' } },
            }),
        ).rejects.toMatchObject({ code: 'MISSING_CREDENTIALS' });
        expect(calls).toHaveLength(0);
    });
});

describe('buildEmbedTaskBody', () => {
    // The body builder presigns the media reference BEFORE validating options, so
    // every case that reaches the validation must stub the presigner. Without it the
    // real S3 presigner runs and, on a CI runner with no AWS credentials, throws a
    // CredentialsProviderError that masks the assertion under test.
    beforeEach(() => {
        _setTwelveLabsPresignFn(async (uri) => `https://signed/${uri.slice(5)}`);
    });

    it('builds the Marengo 3.5 video task with presigned media and nested temporal segmentation', async () => {
        const body = await buildEmbedTaskBody('marengo3.5', video, {
            embeddingOptions: ['visual', 'audio'],
            segmentation: { method: 'dynamic', minDurationSec: 3 },
        });
        expect(body).toEqual({
            input_type: 'video',
            model_name: 'marengo3.5',
            video: {
                media_source: { url: 'https://signed/media/news.mp4' },
                embedding_option: ['visual', 'audio'],
                embedding_scope: ['clip'],
                segmentation: { temporal: { strategy: 'dynamic', dynamic: { min_duration_sec: 3 } } },
            },
        });
    });

    it('builds fixed segmentation in the 3.5 shape', async () => {
        const body = await buildEmbedTaskBody(
            'marengo3.5',
            { id: 'v', modality: 'video', content: { url: 'https://x/v.mp4' } },
            { segmentation: { method: 'fixed', durationSec: 5 } },
        );
        expect((body.video as Record<string, unknown>).segmentation).toEqual({
            temporal: { strategy: 'fixed', fixed: { duration_sec: 5 } },
        });
    });

    it('refuses the transcription family by name — it is Marengo 3.0 only', async () => {
        await expect(
            buildEmbedTaskBody('marengo3.5', video, { embeddingOptions: ['visual', 'transcription'] }),
        ).rejects.toThrow(/transcription is Marengo 3.0 only/);
    });

    it('refuses fused embeddings, which 3.5 accepts only with time-based metadata', async () => {
        await expect(buildEmbedTaskBody('marengo3.5', video, { fused: true })).rejects.toBeInstanceOf(
            TwelveLabsApiError,
        );
    });

    it('refuses an audio request whose families leave nothing to embed', async () => {
        await expect(
            buildEmbedTaskBody(
                'marengo3.5',
                { id: 'a', modality: 'audio', content: { url: 'https://x/a.wav' } },
                { embeddingOptions: ['visual'] },
            ),
        ).rejects.toMatchObject({ code: 'EMBED_OPTION_UNSUPPORTED' });
    });

    it('narrows audio input to the audio family', async () => {
        const body = await buildEmbedTaskBody(
            'marengo3.5',
            { id: 'a', modality: 'audio', content: { url: 'https://x/a.wav' } },
            { embeddingOptions: ['visual', 'audio'] },
        );
        expect((body.audio as Record<string, unknown>).embedding_option).toEqual(['audio']);
    });
});

describe('embedding tasks', () => {
    it('submits a task with an idempotency key and returns its id', async () => {
        const calls = stubFetch({ _id: 'emb-1', status: 'processing' });
        const task = await createTwelveLabsEmbedTask({
            credentials: CREDENTIALS,
            providerModelId: 'marengo3.5',
            item: { id: 'v', modality: 'video', content: { url: 'https://x/v.mp4' } },
            options: {},
            idempotencyKey: 'job-1-0',
        });
        expect(calls[0].url).toBe('https://api.twelvelabs.io/v1.3/embed-v2/tasks');
        expect((calls[0].init.headers as Record<string, string>)['Idempotency-Key']).toBe('job-1-0');
        expect(task.taskId).toBe('emb-1');
    });

    it('returns a ready task body the shared normalizer turns into time-coded clips', async () => {
        stubFetch({
            _id: 'emb-1',
            status: 'ready',
            data: [
                { embedding: [0.1, 0.2], embedding_option: 'visual', embedding_scope: 'clip', start_sec: 0, end_sec: 4.2 },
                { embedding: [0.3, 0.4], embedding_option: 'audio', embedding_scope: 'clip', start_sec: 0, end_sec: 4.2 },
            ],
            usage: { input_tokens: { video: 900, audio: 300 }, truncated: false },
        });
        const state = await getTwelveLabsEmbedTask({ credentials: CREDENTIALS, taskId: 'emb-1' });
        expect(state.status).toBe('ready');
        expect(taskInputTokens(state.body)).toBe(1200);

        const results = normalizeItemEmbeddings(video, state.body);
        expect(results).toHaveLength(2);
        expect(results[0].metadata).toMatchObject({
            scope: 'clip',
            startMs: 0,
            endMs: 4200,
            embeddingOption: 'visual',
        });
        expect(results[1].metadata?.embeddingOption).toBe('audio');
    });

    it('reports a failed task with the provider reason', async () => {
        stubFetch({ _id: 'e', status: 'failed', data: null, error: { message: 'video too short' } });
        const state = await getTwelveLabsEmbedTask({ credentials: CREDENTIALS, taskId: 'e' });
        expect(state).toMatchObject({ status: 'failed', failureMessage: 'video too short' });
    });

    it('marks a 429 retryable — rate limiting is backpressure, not failure', async () => {
        stubFetch('', 429);
        await expect(
            getTwelveLabsEmbedTask({ credentials: CREDENTIALS, taskId: 'e' }),
        ).rejects.toMatchObject({ retryable: true, statusCode: 503 });
    });
});

describe('transport', () => {
    it('refuses a media reference TwelveLabs cannot fetch', async () => {
        await expect(
            buildEmbedTaskBody('marengo3.5', { id: 'v', modality: 'video', content: { uri: 'file:///x.mp4' } }, {}),
        ).rejects.toMatchObject({ code: 'MEDIA_REFERENCE_UNSUPPORTED' });
    });

    it('surfaces the provider error code in the message', async () => {
        stubFetch({ code: 'parameter_invalid', message: 'model_name invalid' }, 400);
        const err = await getTwelveLabsEmbedTask({ credentials: CREDENTIALS, taskId: 'e' }).catch((e) => e);
        expect(err).toBeInstanceOf(TwelveLabsApiError);
        expect(err.providerCode).toBe('parameter_invalid');
        expect(err.message).toMatch(/400 \(parameter_invalid\): model_name invalid/);
    });
});

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        info() {}
        warn() {}
        error() {}
    },
}));
