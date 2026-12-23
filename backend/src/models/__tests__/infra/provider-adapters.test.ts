/**
 * Unit tests for the Bedrock inference-profile mapping in provider-adapters.
 *
 * INFERENCE_PROFILE-only models (Claude 3.5+/4) must be invoked via a regional
 * system-defined inference profile (e.g. `us.anthropic.claude-...`) rather than
 * the bare foundation-model id. ON_DEMAND-capable models are left untouched.
 */

import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import { embedMany, generateText } from 'ai';
import {
    toAiSdkEmbeddingModel,
    toAiSdkImageModel,
    toAiSdkModel,
    toBedrockInvocationId,
} from '../../infra/provider-adapters.js';
import { AudioShakeApiError } from '../../infra/audioshake-client.js';
import type { ResolvedModel } from '../../domain/models.js';

function model(overrides: Partial<ResolvedModel>): ResolvedModel {
    return {
        modelId: 'bedrock/test',
        type: 'model',
        tenantId: 't-1',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
        region: 'us-east-1',
        displayName: 'Test',
        description: '',
        capabilities: ['chat'],
        supportsStreaming: true,
        supportsAsyncJobs: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active' as ResolvedModel['status'],
        tags: [],
        metadata: {} as ResolvedModel['metadata'],
        deprecation: null,
        createdBy: 'u-1',
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    } as ResolvedModel;
}

describe('toBedrockInvocationId', () => {
    it('leaves ON_DEMAND-capable models with the bare id', () => {
        expect(toBedrockInvocationId(model({}))).toBe('anthropic.claude-3-haiku-20240307-v1:0');
    });

    it('maps an INFERENCE_PROFILE-only model to the us. profile in us-east-1', () => {
        const m = model({
            providerModelId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
            region: 'us-east-1',
        });
        expect(toBedrockInvocationId(m)).toBe('us.anthropic.claude-sonnet-4-5-20250929-v1:0');
    });

    it('uses the eu. prefix for eu regions', () => {
        const m = model({
            providerModelId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
            region: 'eu-west-1',
        });
        expect(toBedrockInvocationId(m)).toBe('eu.anthropic.claude-sonnet-4-5-20250929-v1:0');
    });

    it('uses the apac. prefix for ap regions', () => {
        const m = model({
            providerModelId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
            region: 'ap-southeast-2',
        });
        expect(toBedrockInvocationId(m)).toBe('apac.anthropic.claude-sonnet-4-5-20250929-v1:0');
    });

    it('does not remap when the model also supports ON_DEMAND', () => {
        const m = model({
            providerModelId: 'anthropic.claude-3-5-sonnet-20240620-v1:0',
            inferenceTypesSupported: ['ON_DEMAND', 'INFERENCE_PROFILE'],
        });
        expect(toBedrockInvocationId(m)).toBe('anthropic.claude-3-5-sonnet-20240620-v1:0');
    });

    it('never double-prefixes an id that is already a profile id', () => {
        const m = model({
            providerModelId: 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
        });
        expect(toBedrockInvocationId(m)).toBe('us.anthropic.claude-sonnet-4-5-20250929-v1:0');
    });

    it('leaves an explicit inference-profile ARN untouched', () => {
        const m = model({
            providerModelId:
                'arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
        });
        expect(toBedrockInvocationId(m)).toBe(m.providerModelId);
    });

    it('falls back to the bare id when no region group is known and profile is required', () => {
        const m = model({
            providerModelId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
            region: 'me-central-1',
        });
        expect(toBedrockInvocationId(m)).toBe('anthropic.claude-sonnet-4-5-20250929-v1:0');
    });
});



describe('toAiSdkEmbeddingModel', () => {
    // Regression: the sync embed path passed the CHAT model into `embedMany`,
    // which calls `doEmbed()`. Every real embedding call failed inside the SDK
    // with `t.doEmbed is not a function` (found live on the first Bedrock
    // embedding run). A chat model and an embedding model are different
    // objects implementing different interfaces.
    it('returns an object implementing the embedding interface for Bedrock', () => {
        const embedding = toAiSdkEmbeddingModel(
            model({
                providerModelId: 'amazon.titan-embed-text-v2:0',
                capabilities: ['embed'],
            }),
        );

        expect(typeof embedding.doEmbed).toBe('function');
        expect(embedding.specificationVersion).toBe('v4');
    });

    it('does NOT return the chat model (the shape that broke embedMany)', () => {
        const embedModel = model({
            providerModelId: 'amazon.titan-embed-text-v2:0',
            capabilities: ['embed'],
        });

        const embedding = toAiSdkEmbeddingModel(embedModel);
        const chat = toAiSdkModel(embedModel);

        expect(typeof embedding.doEmbed).toBe('function');
        // The chat model is what used to be handed to embedMany — it has no
        // doEmbed at all, which is exactly the runtime failure.
        expect('doEmbed' in chat).toBe(false);
    });

    it('applies the same inference-profile mapping as the chat path', () => {
        const embedding = toAiSdkEmbeddingModel(
            model({
                providerModelId: 'some.profile-only-embed-v1:0',
                capabilities: ['embed'],
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
                region: 'us-east-1',
            }),
        );

        expect(embedding.modelId).toBe('us.some.profile-only-embed-v1:0');
    });

    it('rejects TwelveLabs with an actionable message instead of failing in the SDK', () => {
        expect(() =>
            toAiSdkEmbeddingModel(
                model({
                    providerId: 'twelvelabs',
                    providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
                    capabilities: ['embed'],
                }),
            ),
        ).toThrow(/no synchronous embedding API/);
    });

    it('requires a credential for an OpenAI-compatible provider', () => {
        expect(() =>
            toAiSdkEmbeddingModel(
                model({ providerId: 'fireworks', capabilities: ['embed'] }),
                undefined,
            ),
        ).toThrow(/requires an API key/);
    });

    it('builds an embedding model for an OpenAI-compatible provider', () => {
        const embedding = toAiSdkEmbeddingModel(
            model({
                providerId: 'fireworks',
                providerModelId: 'nomic-ai/nomic-embed-text-v1.5',
                capabilities: ['embed'],
            }),
            { apiKey: 'k-test' } as never,
        );

        expect(typeof embedding.doEmbed).toBe('function');
    });
});

describe('AudioShake has no chat, embedding or image surface', () => {
    // Named arms rather than the `default` fall-through, and TYPED: an AudioShake call
    // reaches these only from a misrouted request, often a queued one, and a plain
    // Error is a retryable 500 to the worker — it would re-drive a call that can
    // never succeed. A non-retryable 422 fails once and names the model.
    const audioshake = model({
        providerId: 'audioshake',
        providerModelId: 'vocals',
        region: '',
        capabilities: [],
        inferenceTypesSupported: ['ASYNC'],
    });

    it.each([
        ['chat', () => toAiSdkModel(audioshake, { apiKey: 'k' }), /cannot be invoked as a chat completion/],
        ['embedding', () => toAiSdkEmbeddingModel(audioshake, { apiKey: 'k' }), /no embedding surface/],
        ['image', () => toAiSdkImageModel(audioshake), /no image-generation surface/],
    ])('refuses the %s surface with a typed, non-retryable 422', (_surface, build, message) => {
        let thrown: unknown;
        try {
            build();
        } catch (error) {
            thrown = error;
        }
        expect(thrown).toBeInstanceOf(AudioShakeApiError);
        expect(thrown).toMatchObject({
            statusCode: 422,
            retryable: false,
            code: 'AUDIOSHAKE_SURFACE_UNSUPPORTED',
        });
        expect((thrown as Error).message).toMatch(message);
        expect((thrown as Error).message).toContain("AudioShake model 'vocals'");
    });

    it('points a chat caller at the asynchronous audio modes', () => {
        expect(() => toAiSdkModel(audioshake)).toThrow(/audio-separate/);
    });
});

describe('toAiSdkModel — OpenAI-compatible providers', () => {
    // Since AI SDK 5 an `@ai-sdk/openai` provider's default model speaks OpenAI's
    // Responses API (`/responses`), which Fireworks, Meta, fal and the internal
    // service do not serve. Every one of them must still be called on Chat
    // Completions, with its own auth scheme and any system message kept in place.
    const reply = {
        id: 'r-1',
        object: 'chat.completion',
        created: 0,
        model: 'm',
        choices: [{ index: 0, message: { role: 'assistant', content: 'hi' }, finish_reason: 'stop' }],
        usage: { prompt_tokens: 7, completion_tokens: 1, total_tokens: 8 },
    };
    let calls: { url: string; headers: Headers; body: Record<string, unknown> }[];

    beforeEach(() => {
        calls = [];
        vi.stubGlobal(
            'fetch',
            vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
                calls.push({
                    url: String(input),
                    headers: new Headers(init?.headers),
                    body: JSON.parse(String(init?.body)) as Record<string, unknown>,
                });
                return new Response(JSON.stringify(reply), {
                    status: 200,
                    headers: { 'content-type': 'application/json' },
                });
            }),
        );
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    async function chat(providerId: ResolvedModel['providerId'], apiKey = 'k-test') {
        const result = await generateText({
            model: toAiSdkModel(model({ providerId, providerModelId: 'vendor/model-1' }), {
                apiKey,
                endpoint: 'https://llm.example.test/v1',
            }),
            messages: [
                { role: 'system', content: 'Be brief.' },
                { role: 'user', content: 'Hello' },
            ],
            allowSystemInMessages: true,
            maxOutputTokens: 16,
        });
        return { result, call: calls[0]! };
    }

    it.each(['fireworks', 'meta', 'fal', 'custom', 'internal'] as const)(
        '%s is called on Chat Completions with the system message in place',
        async (providerId) => {
            const { result, call } = await chat(providerId);
            expect(call.url).toBe('https://llm.example.test/v1/chat/completions');
            expect(call.body.model).toBe('vendor/model-1');
            expect(call.body.messages).toEqual([
                { role: 'system', content: 'Be brief.' },
                { role: 'user', content: 'Hello' },
            ]);
            expect(call.body.max_tokens).toBe(16);
            expect(result.text).toBe('hi');
            // The provider's own counts survive for billing (see infra/ai-usage.ts).
            expect(result.usage.raw).toMatchObject({ prompt_tokens: 7, completion_tokens: 1 });
        },
    );

    it('fal authenticates with its `Key` scheme, not a bearer token', async () => {
        const { call } = await chat('fal', 'fal-key');
        expect(call.headers.get('authorization')).toBe('Key fal-key');
    });

    it('fireworks authenticates with a bearer token', async () => {
        const { call } = await chat('fireworks', 'fw-key');
        expect(call.headers.get('authorization')).toBe('Bearer fw-key');
    });
});

describe('embedMany `dimensions` reaches the provider', () => {
    // The route passes the requested width to `embedMany`; the installed SDK puts it in
    // each provider's request body. Pinned on the wire so an SDK change that stops doing
    // so fails here instead of silently returning the model's default width.
    const fireworksEmbed = model({
        providerId: 'fireworks',
        providerModelId: 'nomic-ai/nomic-embed-text-v1.5',
        capabilities: ['embed'],
    });
    const sent: Record<string, unknown>[] = [];

    beforeEach(() => {
        sent.length = 0;
        vi.stubGlobal(
            'fetch',
            vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
                sent.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
                return new Response(
                    JSON.stringify({ data: [{ embedding: [0.1, 0.2] }], usage: { prompt_tokens: 1 } }),
                    { status: 200, headers: { 'content-type': 'application/json' } },
                );
            }),
        );
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('sends an OpenAI-compatible provider the requested width', async () => {
        await embedMany({
            model: toAiSdkEmbeddingModel(fireworksEmbed, { apiKey: 'k-test' }),
            values: ['harbour'],
            dimensions: 256,
        });
        expect(sent[0]).toMatchObject({ input: ['harbour'], dimensions: 256 });
    });

    it('sends no width when none is requested', async () => {
        await embedMany({
            model: toAiSdkEmbeddingModel(fireworksEmbed, { apiKey: 'k-test' }),
            values: ['harbour'],
        });
        expect(sent[0]).not.toHaveProperty('dimensions');
    });
});
