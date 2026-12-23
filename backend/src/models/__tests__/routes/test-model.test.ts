/**
 * Unit tests for POST /models/test — direct model validation.
 *
 * Covers: test-type derivation from modalities, provider-error classification
 * (incl. the Bedrock marketplace-subscription hint), Bedrock image payload
 * selection, request validation, media requirement, chat happy path, and the
 * ok:false verdict on provider failure.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockResolveModelReference = vi.fn();
const mockGetModelPolicy = vi.fn();
const mockGetProvider = vi.fn();
const mockResolveProviderCredentials = vi.fn();
const mockGenerateText = vi.fn();
const mockEmbedMany = vi.fn();
const mockWriteInvocationRecord = vi.fn();
const mockPublishEvent = vi.fn();
const mockTranscribe = vi.fn();
const mockInvokePegasus = vi.fn();

vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../domain/catalog-resolver.js')>();
    return {
        ...actual,
        resolveModelReference: (...args: unknown[]) => mockResolveModelReference(...args),
    };
});

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
    getProvider: (...args: unknown[]) => mockGetProvider(...args),
}));

vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: (...args: unknown[]) => mockResolveProviderCredentials(...args),
}));

vi.mock('ai', async (importOriginal) => ({
    ...(await importOriginal<typeof import('ai')>()),
    generateText: (...args: unknown[]) => mockGenerateText(...args),
    embedMany: (...args: unknown[]) => mockEmbedMany(...args),
}));

vi.mock('../../infra/provider-adapters.js', () => ({
    toAiSdkModel: vi.fn().mockReturnValue({ _model: true }),
    toAiSdkEmbeddingModel: vi.fn().mockReturnValue({ _embedding: true }),
    toBedrockInvocationId: vi.fn((m: { providerModelId: string }) => m.providerModelId),
    // Returns the model untouched when the caller set a temperature, and a
    // marker when it stripped the SDK's injected default — the marker is what
    // the temperature test asserts on.
    withCallerSampling: vi.fn((model: unknown, callerTemp: number | undefined) =>
        callerTemp === undefined ? { ...(model as object), _temperatureStripped: true } : model,
    ),
}));

const mockNativeEmbedText = vi.fn();
const mockNativeRerank = vi.fn();
const mockNativeImageEdit = vi.fn();
const mockInvokeBedrockPegasus = vi.fn();
const mockFetchImageBytes = vi.fn();

vi.mock('../../infra/bedrock-native.js', () => ({
    nativeEmbedText: (...args: unknown[]) => mockNativeEmbedText(...args),
    nativeRerank: (...args: unknown[]) => mockNativeRerank(...args),
    nativeImageEdit: (...args: unknown[]) => mockNativeImageEdit(...args),
    fetchImageBytes: (...args: unknown[]) => mockFetchImageBytes(...args),
}));

vi.mock('../../infra/bedrock-pegasus-adapter.js', () => ({
    invokeBedrockPegasus: (...args: unknown[]) => mockInvokeBedrockPegasus(...args),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: (...args: unknown[]) => mockWriteInvocationRecord(...args),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...args: unknown[]) => mockPublishEvent(...args),
}));

vi.mock('../../infra/transcription-adapters.js', () => ({
    transcribe: (...args: unknown[]) => mockTranscribe(...args),
    TranscriptionError: class extends Error {},
}));

vi.mock('../../infra/pegasus-adapter.js', () => ({
    invokePegasus: (...args: unknown[]) => mockInvokePegasus(...args),
    PegasusError: class extends Error {},
}));

const mockGenerateElevenLabsAudio = vi.fn();
vi.mock('../../infra/elevenlabs-adapter.js', () => ({
    generateElevenLabsAudio: (...args: unknown[]) => mockGenerateElevenLabsAudio(...args),
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { testModel, deriveTestTypes, classifyProviderError, bedrockImagePayload } = await import(
    '../../api/routes/test-model.js'
);

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(body: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/test',
        body: JSON.stringify(body),
        headers: {},
        multiValueHeaders: {},
        isBase64Encoded: false,
        pathParameters: null,
        queryStringParameters: null,
        multiValueQueryStringParameters: null,
        stageVariables: null,
        requestContext: {} as APIGatewayProxyEvent['requestContext'],
        resource: '',
    };
}

function makeResolvedModel(overrides: Record<string, unknown> = {}) {
    return {
        modelId: 'bedrock/anthropic.claude-3-haiku',
        type: 'model',
        tenantId: 'test-tenant',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-haiku',
        region: 'us-east-1',
        displayName: 'Claude 3 Haiku',
        description: '',
        capabilities: ['chat'],
        inputModalities: ['text', 'image'],
        outputModalities: ['text'],
        supportsStreaming: true,
        supportsAsyncJobs: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'sync',
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    };
}

function parseBody(result: { body: string }) {
    return JSON.parse(result.body) as {
        data: {
            ok: boolean;
            testType: string;
            output?: Record<string, unknown>;
            usage?: { inputTokens: number; outputTokens: number };
            error?: { code: string; message: string; hint?: string };
        };
        error?: { code: string };
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockGetModelPolicy.mockResolvedValue(null); // open policy
    mockWriteInvocationRecord.mockResolvedValue(undefined);
    mockPublishEvent.mockResolvedValue(undefined);
});

// ── deriveTestTypes ───────────────────────────────────────────────────

describe('deriveTestTypes', () => {
    it('text→text is chat', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                inputModalities: ['text'],
                outputModalities: ['text'],
            }),
        ).toEqual(['chat']);
    });

    it('image+text→text supports multimodal and chat', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                inputModalities: ['text', 'image'],
                outputModalities: ['text'],
            }),
        ).toEqual(['multimodal', 'chat']);
    });

    it('audio→text is transcribe-first', () => {
        expect(
            deriveTestTypes({
                providerId: 'fal',
                inputModalities: ['audio'],
                outputModalities: ['text'],
            }),
        ).toEqual(['transcribe']);
    });

    it('embedding output is embed-only', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        ).toEqual(['embed']);
    });

    it('text→image is image-generate', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                inputModalities: ['text'],
                outputModalities: ['image'],
            }),
        ).toEqual(['image-generate']);
    });

    it('twelvelabs Marengo is tested as an embedding, not a video analysis', () => {
        expect(
            deriveTestTypes({
                providerId: 'twelvelabs',
                inputModalities: ['text', 'video'],
                outputModalities: ['embedding'],
            }),
        ).toEqual(['embed']);
    });

    it('twelvelabs Pegasus is always video-analyze', () => {
        expect(
            deriveTestTypes({
                providerId: 'twelvelabs',
                inputModalities: ['video'],
                outputModalities: ['text'],
            }),
        ).toEqual(['video-analyze']);
    });

    it('no declared modalities falls back to chat', () => {
        expect(
            deriveTestTypes({ providerId: 'custom', inputModalities: [], outputModalities: [] }),
        ).toEqual(['chat']);
    });
});

// ── classifyProviderError ─────────────────────────────────────────────

describe('classifyProviderError', () => {
    it('maps a marketplace-subscription AccessDenied to MODEL_ACCESS_DENIED with a hint', () => {
        const err = Object.assign(
            new Error(
                'AccessDeniedException: Your account is not authorized to invoke this model. ' +
                    'Ensure you have an active AWS Marketplace subscription for this model.',
            ),
            { name: 'AccessDeniedException' },
        );
        const classified = classifyProviderError(err);
        expect(classified.code).toBe('MODEL_ACCESS_DENIED');
        expect(classified.hint).toContain('aws-marketplace:Subscribe');
    });

    it('maps a plain AccessDenied to ACCESS_DENIED', () => {
        const err = Object.assign(new Error('User is not authorized to perform this action'), {
            name: 'AccessDeniedException',
        });
        expect(classifyProviderError(err).code).toBe('ACCESS_DENIED');
    });

    it('maps on-demand throughput errors to INFERENCE_PROFILE_REQUIRED', () => {
        const err = Object.assign(
            new Error(
                "Invocation of model ID anthropic.claude-sonnet-4 with on-demand throughput isn't supported.",
            ),
            { name: 'ValidationException' },
        );
        expect(classifyProviderError(err).code).toBe('INFERENCE_PROFILE_REQUIRED');
    });

    it('maps throttles and bad API keys', () => {
        expect(classifyProviderError(new Error('ThrottlingException: slow down')).code).toBe(
            'THROTTLED',
        );
        expect(classifyProviderError(new Error('401 invalid api key')).code).toBe(
            'INVALID_CREDENTIALS',
        );
    });

    it('everything else is PROVIDER_ERROR', () => {
        expect(classifyProviderError(new Error('boom')).code).toBe('PROVIDER_ERROR');
    });
});

// ── bedrockImagePayload ───────────────────────────────────────────────

describe('bedrockImagePayload', () => {
    it('builds the Titan/Nova TEXT_IMAGE payload', () => {
        const payload = bedrockImagePayload('amazon.nova-canvas-v1:0', 'a cat') as Record<
            string,
            unknown
        >;
        expect(payload.taskType).toBe('TEXT_IMAGE');
    });

    it('builds the SDXL text_prompts payload', () => {
        const payload = bedrockImagePayload('stability.stable-diffusion-xl-v1', 'a cat') as Record<
            string,
            unknown
        >;
        expect(payload.text_prompts).toEqual([{ text: 'a cat' }]);
    });

    it('builds the SD3 prompt payload', () => {
        const payload = bedrockImagePayload('stability.sd3-5-large-v1:0', 'a cat') as Record<
            string,
            unknown
        >;
        expect(payload.prompt).toBe('a cat');
    });

    it('returns null for unknown families', () => {
        expect(bedrockImagePayload('someone.else-v1', 'a cat')).toBeNull();
    });
});

// ── POST /models/test route ───────────────────────────────────────────

describe('POST /models/test', () => {
    it('403s a signed pipeline-node caller before reading the body', async () => {
        const nodeCtx = {
            ...ctx,
            rawClaims: { principalType: 'service', principalId: 'pipeline-node' },
        } as unknown as RequestContext;
        const result = await testModel(makeEvent({ providerId: 'bogus' }), nodeCtx, {});
        expect(result.statusCode).toBe(403);
        expect(JSON.parse(result.body).error?.code ?? JSON.parse(result.body).code).toBe('NOT_FOR_PIPELINES');
    });

    it('422s on an invalid body', async () => {
        const result = await testModel(makeEvent({ providerId: 'bogus' }), ctx, {});
        expect(result.statusCode).toBe(422);
    });

    it('runs a chat test and returns ok with a preview + usage', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'I am operational.',
            usage: { inputTokens: 12, outputTokens: 6, raw: { inputTokens: 12, outputTokens: 6 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        const result = await testModel(
            makeEvent({ providerId: 'bedrock', providerModelId: 'anthropic.claude-3-haiku' }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(200);
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);
        // multimodal is the most specific supported type, but with no media
        // supplied the default is the runnable one: chat.
        expect(body.data.testType).toBe('chat');
    });

    it('honours an explicit testType when the model supports it', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'hello',
            usage: { inputTokens: 1, outputTokens: 1, raw: { inputTokens: 1, outputTokens: 1 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'chat',
                prompt: 'ping',
            }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('chat');
        expect(body.data.usage).toEqual({ inputTokens: 1, outputTokens: 1 });
        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ status: 'success', invocationType: 'chat' }),
        );
    });

    it('422s for a testType the model does not support', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({ inputModalities: ['text'], outputModalities: ['text'] }),
        );
        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'transcribe',
            }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.code).toBe('UNSUPPORTED_TEST_TYPE');
    });

    it('422s MEDIA_REQUIRED when a multimodal test has no media', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'multimodal',
            }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.code).toBe('MEDIA_REQUIRED');
    });

    it('sends the resolved asset URL as a media part on a multimodal test', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'A picture of a cat.',
            usage: { inputTokens: 100, outputTokens: 8, raw: { inputTokens: 100, outputTokens: 8 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'multimodal',
                media: {
                    url: 'https://example.com/signed/cat.jpg?sig=abc',
                    mediaType: 'image',
                    assetId: 'asset-1',
                },
            }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);

        const callArgs = mockGenerateText.mock.calls[0][0] as {
            messages: Array<{ content: Array<{ type: string }> }>;
        };
        const parts = callArgs.messages[0].content;
        expect(parts.some((p) => p.type === 'image')).toBe(true);
    });

    it('downloads the caller media URL through the safe AI SDK downloader', async () => {
        const { safeAiSdkDownload } = await import('../../infra/ai-sdk-download.js');
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'ok',
            usage: { inputTokens: 1, outputTokens: 1, raw: { inputTokens: 1, outputTokens: 1 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'multimodal',
                media: { url: 'https://example.com/cat.jpg', mediaType: 'image', assetId: 'asset-1' },
            }),
            ctx,
            {},
        );

        expect(mockGenerateText.mock.calls[0][0]).toMatchObject({ experimental_download: safeAiSdkDownload });
    });

    it('returns 200 ok:false with a marketplace hint when Bedrock denies access', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockRejectedValue(
            Object.assign(
                new Error('AccessDeniedException: no marketplace subscription for this model'),
                { name: 'AccessDeniedException' },
            ),
        );

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'chat',
            }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(200);
        const body = parseBody(result);
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('MODEL_ACCESS_DENIED');
        expect(body.data.error?.hint).toContain('aws-marketplace:Subscribe');
        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ status: 'error', errorCode: 'MODEL_ACCESS_DENIED' }),
        );
        // Failed tests never publish ModelInvoked (nothing was billed as usage).
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('resolves Integration Service credentials for non-Bedrock providers', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerId: 'fal',
                providerModelId: 'fal-ai/wizper',
                inputModalities: ['audio'],
                outputModalities: ['text'],
            }),
        );
        mockGetProvider.mockResolvedValue({ providerId: 'fal', credentialRef: 'int-1' });
        mockResolveProviderCredentials.mockResolvedValue({ credentials: { apiKey: 'key' } });
        mockTranscribe.mockResolvedValue({
            text: 'hello world',
            language: 'en',
            segments: [],
            durationSeconds: 2,
        });

        const result = await testModel(
            makeEvent({
                providerId: 'fal',
                providerModelId: 'fal-ai/wizper',
                media: { url: 'https://example.com/audio.mp3', mediaType: 'audio' },
            }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('transcribe');
        expect(mockResolveProviderCredentials).toHaveBeenCalledWith('int-1', 'test-tenant');
    });

    it('422s MISSING_CREDENTIALS when a non-Bedrock provider has no credentialRef', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({ providerId: 'fireworks', providerModelId: 'llama-v3' }),
        );
        mockGetProvider.mockResolvedValue({ providerId: 'fireworks', credentialRef: '' });

        const result = await testModel(
            makeEvent({ providerId: 'fireworks', providerModelId: 'llama-v3', testType: 'chat' }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.code).toBe('MISSING_CREDENTIALS');
    });

    it('runs an embed test and reports the vector dimensions', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'amazon.titan-embed-text-v2',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        );
        mockEmbedMany.mockResolvedValue({
            embeddings: [new Array(1024).fill(0)],
            usage: { tokens: 6 },
        });

        const result = await testModel(
            makeEvent({ providerId: 'bedrock', providerModelId: 'amazon.titan-embed-text-v2' }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('embed');
        expect(body.data.output?.embeddingDimensions).toBe(1024);
    });

    it('410s a removed model', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel({ status: 'removed' }));
        const result = await testModel(
            makeEvent({ providerId: 'bedrock', providerModelId: 'anthropic.claude-3-haiku' }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(410);
    });

    it('verdicts a PROVISIONED-only context-window variant as NOT_ON_DEMAND without invoking', async () => {
        // The :200k/:48k variants have inferenceTypesSupported=[PROVISIONED];
        // invoking them directly gets a Bedrock "Model not found", which reads
        // like a catalog bug. The preflight explains it and points at the base id.
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0:200k',
                inferenceTypesSupported: ['PROVISIONED'],
            }),
        );

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0:200k',
                testType: 'chat',
            }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(200);
        const body = parseBody(result);
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('NOT_ON_DEMAND');
        expect(body.data.error?.hint).toContain("anthropic.claude-3-haiku-20240307-v1:0'");
        expect(mockGenerateText).not.toHaveBeenCalled();
        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ status: 'error', errorCode: 'NOT_ON_DEMAND' }),
        );
    });

    it('still invokes models with INFERENCE_PROFILE or empty inference types', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({ inferenceTypesSupported: [] }),
        );
        mockGenerateText.mockResolvedValue({
            text: 'ok',
            usage: { inputTokens: 1, outputTokens: 1, raw: { inputTokens: 1, outputTokens: 1 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'chat',
            }),
            ctx,
            {},
        );
        expect(parseBody(result).data.ok).toBe(true);
        expect(mockGenerateText).toHaveBeenCalled();
    });

    it('classifies a raw Bedrock "Model not found" as MODEL_NOT_INVOCABLE with a hint', async () => {
        mockResolveModelReference.mockResolvedValue(
            // Catalog data can lag: no declared inference types, so the
            // preflight passes and Bedrock itself rejects the invoke.
            makeResolvedModel({ inferenceTypesSupported: [] }),
        );
        mockGenerateText.mockRejectedValue(
            Object.assign(new Error('Model not found.'), { name: 'ResourceNotFoundException' }),
        );

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0:200k',
                testType: 'chat',
            }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('MODEL_NOT_INVOCABLE');
        expect(body.data.error?.hint).toContain('on-demand');
    });
});


// ─── Native Bedrock families ──────────────────────────────────────────
//
// Each of these previously failed against live Bedrock with a schema error
// because the AI SDK can only speak chat + Titan-shaped embeddings.

describe('POST /models/test — native Bedrock families', () => {
    it('embeds via the native path for Cohere (AI SDK embed shape is rejected by it)', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'cohere.embed-english-v3',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        );
        mockNativeEmbedText.mockResolvedValue({ dimensions: 1024 });

        const result = await testModel(
            makeEvent({ providerId: 'bedrock', providerModelId: 'cohere.embed-english-v3' }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('embed');
        expect(body.data.output?.embeddingDimensions).toBe(1024);
        expect(mockNativeEmbedText).toHaveBeenCalled();
        expect(mockEmbedMany).not.toHaveBeenCalled();
    });

    it('keeps Titan embeddings on the AI SDK path', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'amazon.titan-embed-text-v2:0',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        );
        mockEmbedMany.mockResolvedValue({
            embeddings: [new Array(1024).fill(0)],
            usage: { tokens: 4 },
        });

        const result = await testModel(
            makeEvent({ providerId: 'bedrock', providerModelId: 'amazon.titan-embed-text-v2:0' }),
            ctx,
            {},
        );
        expect(parseBody(result).data.ok).toBe(true);
        expect(mockEmbedMany).toHaveBeenCalled();
        expect(mockNativeEmbedText).not.toHaveBeenCalled();
    });

    it('reports an empty embedding vector as a failure rather than a pass', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'cohere.embed-v4:0',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        );
        mockNativeEmbedText.mockResolvedValue({ dimensions: 0 });

        const body = parseBody(
            await testModel(
                makeEvent({ providerId: 'bedrock', providerModelId: 'cohere.embed-v4:0' }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('EMPTY_RESPONSE');
    });

    it('runs a rerank test for a reranker instead of a chat completion', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'cohere.rerank-v3-5:0',
                inputModalities: ['text'],
                outputModalities: ['text'],
            }),
        );
        mockNativeRerank.mockResolvedValue({ resultCount: 3, topScore: 0.854 });

        const body = parseBody(
            await testModel(
                makeEvent({ providerId: 'bedrock', providerModelId: 'cohere.rerank-v3-5:0' }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('rerank');
        expect(body.data.output?.textPreview).toContain('0.8540');
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('runs an image-edit test with the referenced asset BYTES (not its URL)', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'stability.stable-image-inpaint-v1:0',
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
            }),
        );
        const bytes = new Uint8Array([1, 2, 3]);
        mockFetchImageBytes.mockResolvedValue(bytes);
        mockNativeImageEdit.mockResolvedValue({ imageGenerated: true, finishReason: 'SUCCESS' });

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'stability.stable-image-inpaint-v1:0',
                    media: { url: 'https://example.com/signed/photo.png', mediaType: 'image' },
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('image-edit');
        expect(body.data.output?.imageGenerated).toBe(true);
        expect(mockFetchImageBytes).toHaveBeenCalledWith('https://example.com/signed/photo.png');
        expect(mockNativeImageEdit).toHaveBeenCalledWith(
            expect.anything(),
            bytes,
            expect.any(String),
            // The smoke test opts in to standing the source image in for a mask or
            // style image; the generation path deliberately does not.
            { allowSelfCompanion: true },
        );
    });

    it('requires media for an image-edit test', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'stability.stable-fast-upscale-v1:0',
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
            }),
        );

        const result = await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'stability.stable-fast-upscale-v1:0',
            }),
            ctx,
            {},
        );
        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.code).toBe('MEDIA_REQUIRED');
    });

    it('uses the S3 location for Bedrock-hosted Pegasus (it cannot fetch a presigned URL)', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                inputModalities: ['text', 'video'],
                outputModalities: ['text'],
            }),
        );
        mockInvokeBedrockPegasus.mockResolvedValue({
            text: 'A person walks across a room.',
            segments: [],
            usage: { promptTokens: 400, completionTokens: 9, totalTokens: 409 },
            passCount: 1,
            finishReason: 'stop',
            raw: {},
            invokedModelId: 'us.twelvelabs.pegasus-1-2-v1:0',
            inferenceRoute: 'geo',
            inputTokensMeasured: true,
            outputTokensMeasured: true,
        });

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                    media: {
                        url: 'https://example.com/signed/clip.mp4',
                        mediaType: 'video',
                        s3Uri: 's3://bucket/clip.mp4',
                    },
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('video-analyze');
        expect(mockInvokeBedrockPegasus).toHaveBeenCalledWith(
            expect.objectContaining({
                stream: false,
                request: expect.objectContaining({
                    mediaSources: [{ name: 'main', url: 's3://bucket/clip.mp4', type: 'video' }],
                }),
            }),
        );
        // The id actually invoked is what the test reports, and only the measured
        // output tokens are recorded (the video seconds are unknown to a test).
        const data = body.data as typeof body.data & { provider: { modelId: string } };
        expect(data.provider.modelId).toBe('us.twelvelabs.pegasus-1-2-v1:0');
        expect(body.data.usage).toEqual({ outputTokens: 9 });
        // The SaaS Pegasus adapter must NOT be used for a Bedrock-hosted model.
        expect(mockInvokePegasus).not.toHaveBeenCalled();
        // Pegasus 1.2 refuses `start_time` / `end_time` (extra_forbidden), so it is sent none.
        const sent = mockInvokeBedrockPegasus.mock.calls[0]?.[0] as {
            request: Record<string, unknown>;
        };
        expect(sent.request).not.toHaveProperty('startTime');
        expect(sent.request).not.toHaveProperty('endTime');
    });

    it('bounds a Pegasus 1.5 test to a window so a long asset answers inside the gateway limit', async () => {
        // Whole-programme analysis of a 19-minute news video exceeded the 22 s test
        // budget (PEGASUS_TIMEOUT); the first 60 s answers in about 12 s.
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'twelvelabs.pegasus-1-5-v1:0',
                inputModalities: ['text', 'video'],
                outputModalities: ['text'],
            }),
        );
        mockInvokeBedrockPegasus.mockResolvedValue({
            text: 'A news programme.',
            segments: [],
            usage: { promptTokens: 400, completionTokens: 9, totalTokens: 409 },
            passCount: 1,
            finishReason: 'stop',
            raw: {},
            invokedModelId: 'us.twelvelabs.pegasus-1-5-v1:0',
            inferenceRoute: 'geo',
            inputTokensMeasured: true,
            outputTokensMeasured: true,
        });

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'twelvelabs.pegasus-1-5-v1:0',
                    media: {
                        url: 'https://example.com/signed/programme.mp4',
                        mediaType: 'video',
                        s3Uri: 's3://bucket/programme.mp4',
                    },
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(true);
        expect(mockInvokeBedrockPegasus).toHaveBeenCalledWith(
            expect.objectContaining({
                request: expect.objectContaining({ startTime: 0, endTime: 60 }),
            }),
        );
    });

    it('explains when a Pegasus test has no S3 location to hand the model', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                inputModalities: ['text', 'video'],
                outputModalities: ['text'],
            }),
        );

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                    media: { url: 'https://example.com/signed/clip.mp4', mediaType: 'video' },
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('S3_URI_REQUIRED');
    });
});

// ─── Transport-constrained models ─────────────────────────────────────

describe('POST /models/test — transport-constrained models', () => {
    it('verdicts a speech-to-speech model as BIDIRECTIONAL_ONLY without invoking', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'amazon.nova-sonic-v1:0',
                inputModalities: ['speech'],
                outputModalities: ['speech', 'text'],
                inferenceTypesSupported: ['ON_DEMAND'],
            }),
        );

        const body = parseBody(
            await testModel(
                makeEvent({ providerId: 'bedrock', providerModelId: 'amazon.nova-sonic-v1:0' }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('BIDIRECTIONAL_ONLY');
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('verdicts a video-generation model as ASYNC_ONLY without invoking', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'amazon.nova-reel-v1:1',
                inputModalities: ['text', 'image'],
                outputModalities: ['video'],
                inferenceTypesSupported: ['ON_DEMAND'],
            }),
        );

        const body = parseBody(
            await testModel(
                makeEvent({ providerId: 'bedrock', providerModelId: 'amazon.nova-reel-v1:1' }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('ASYNC_ONLY');
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('verdicts a variant id whose declared inference types are EMPTY', async () => {
        // amazon.nova-premier-v1:0:mm reports no inference types at all, so the
        // declared-types check cannot catch it — the id pattern must.
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'amazon.nova-premier-v1:0:mm',
                inferenceTypesSupported: [],
            }),
        );

        const body = parseBody(
            await testModel(
                makeEvent({ providerId: 'bedrock', providerModelId: 'amazon.nova-premier-v1:0:mm' }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('NOT_ON_DEMAND');
        expect(body.data.error?.hint).toContain('amazon.nova-premier-v1:0');
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('maps a data-retention rejection to an actionable verdict', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockRejectedValue(
            new Error("data retention mode 'default' is not available for this model"),
        );

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'anthropic.claude-3-haiku',
                    testType: 'chat',
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('MODEL_ACCESS_DENIED');
        expect(body.data.error?.hint).toContain('data-retention');
    });
});

// ─── Sampling parameters ──────────────────────────────────────────────

describe('POST /models/test — sampling parameters', () => {
    it('strips the SDK-injected temperature when the caller set none', async () => {
        // Newer Anthropic models reject `temperature` outright; the AI SDK
        // injects 0 whenever it is unset, so every call to them failed on a
        // value nobody asked for.
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'ok',
            usage: { inputTokens: 1, outputTokens: 1, raw: { inputTokens: 1, outputTokens: 1 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-opus-4-7',
                testType: 'chat',
            }),
            ctx,
            {},
        );

        const call = mockGenerateText.mock.calls.at(-1)![0] as {
            model: Record<string, unknown>;
            temperature?: number;
        };
        expect(call.model._temperatureStripped).toBe(true);
        expect(call.temperature).toBeUndefined();
    });

    it('passes an explicit caller temperature through untouched', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockResolvedValue({
            text: 'ok',
            usage: { inputTokens: 1, outputTokens: 1, raw: { inputTokens: 1, outputTokens: 1 } },
            finishReason: 'stop',
            toolCalls: [],
        });

        await testModel(
            makeEvent({
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-haiku',
                testType: 'chat',
                temperature: 0.7,
            }),
            ctx,
            {},
        );

        const call = mockGenerateText.mock.calls.at(-1)![0] as {
            model: Record<string, unknown>;
            temperature?: number;
        };
        expect(call.model._temperatureStripped).toBeUndefined();
        expect(call.temperature).toBe(0.7);
    });
});


describe('POST /models/test — slow and retired models', () => {
    it('bounds the invocation and reports TIMEOUT rather than letting the gateway 504', async () => {
        mockResolveModelReference.mockResolvedValue(makeResolvedModel());
        mockGenerateText.mockRejectedValue(
            Object.assign(new Error('The operation was aborted'), { name: 'AbortError' }),
        );

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'nvidia.nemotron-nano-9b-v2',
                    testType: 'chat',
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('TIMEOUT');
        // An abort signal must be supplied, or the request runs past the
        // 29s API Gateway cap and the caller gets no verdict at all.
        const call = mockGenerateText.mock.calls.at(-1)![0] as { abortSignal?: AbortSignal };
        expect(call.abortSignal).toBeInstanceOf(AbortSignal);
    });

    it('classifies a provider-retired (LEGACY) model as DEPRECATED_MODEL', async () => {
        mockResolveModelReference.mockResolvedValue(
            makeResolvedModel({
                providerModelId: 'twelvelabs.marengo-embed-2-7-v1:0',
                inputModalities: ['text'],
                outputModalities: ['embedding'],
            }),
        );
        mockNativeEmbedText.mockRejectedValue(
            new Error(
                'Access denied. This Model is marked by provider as Legacy and you have not been actively using the model in the last 30 days. Please upgrade to an active model on Amazon Bedrock',
            ),
        );

        const body = parseBody(
            await testModel(
                makeEvent({
                    providerId: 'bedrock',
                    providerModelId: 'twelvelabs.marengo-embed-2-7-v1:0',
                }),
                ctx,
                {},
            ),
        );
        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('DEPRECATED_MODEL');
        expect(body.data.error?.hint).toContain('retired');
    });
});


// ─── Malformed request body ───────────────────────────────────────────

describe('POST /models/test — malformed body', () => {
    /** An event whose body is not valid JSON (makeEvent always stringifies). */
    function rawBodyEvent(raw: string | null): APIGatewayProxyEvent {
        return { ...makeEvent({}), body: raw };
    }

    it('answers 400 for a body that is not valid JSON', async () => {
        // apiMiddleware's onError only clears the request context, so an
        // uncaught SyntaxError escapes the Lambda and API Gateway returns an
        // opaque 502 with no error code the caller can act on.
        const result = await testModel(rawBodyEvent('{"providerId": '), ctx, {});
        expect(result.statusCode).toBe(400);
        expect(JSON.parse(result.body).error.code).toBe('INVALID_JSON');
    });

    it('still treats an absent body as an empty object (a validation error)', async () => {
        const result = await testModel(rawBodyEvent(null), ctx, {});
        expect(result.statusCode).toBe(422);
    });
});


// ─── ElevenLabs: not-invocable gate and audio-generate ────────────────

describe('POST /models/test — ElevenLabs', () => {
    function elevenModel(overrides: Record<string, unknown> = {}) {
        return makeResolvedModel({
            modelId: 'elevenlabs/eleven_flash_v2_5',
            providerId: 'elevenlabs',
            providerModelId: 'eleven_flash_v2_5',
            region: 'global',
            inputModalities: ['text'],
            outputModalities: ['audio'],
            inferenceTypesSupported: [],
            ...overrides,
        });
    }

    beforeEach(() => {
        mockGetProvider.mockResolvedValue({ providerId: 'elevenlabs', credentialRef: 'int-el' });
        mockResolveProviderCredentials.mockResolvedValue({ credentials: { apiKey: 'k' } });
    });

    it('text-to-speech models are offered audio-generate, not chat', () => {
        expect(
            deriveTestTypes({
                providerId: 'elevenlabs',
                providerModelId: 'eleven_flash_v2_5',
                inputModalities: ['text'],
                outputModalities: ['audio'],
            }),
        ).toEqual(['audio-generate']);
    });

    it('runs a short, billed-by-character audio-generate test', async () => {
        mockResolveModelReference.mockResolvedValue(elevenModel());
        mockGenerateElevenLabsAudio.mockResolvedValue({
            kind: 'tts',
            bytes: Buffer.from([1, 2, 3, 4]),
            contentType: 'audio/mpeg',
            characters: 16,
            durationSeconds: null,
        });

        const result = await testModel(
            makeEvent({ providerId: 'elevenlabs', providerModelId: 'eleven_flash_v2_5' }),
            ctx,
            {},
        );
        const body = parseBody(result);

        expect(result.statusCode).toBe(200);
        expect(body.data.ok).toBe(true);
        expect(body.data.testType).toBe('audio-generate');
        expect(body.data.output).toEqual({ audioBytes: 4, contentType: 'audio/mpeg' });
        expect(body.data.usage).toEqual({ characters: 16 });
        expect(mockGenerateElevenLabsAudio).toHaveBeenCalledTimes(1);
        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ invocationType: 'audio_generation' }),
        );
    });

    it('refuses a not-invocable model before any provider call', async () => {
        mockResolveModelReference.mockResolvedValue(
            elevenModel({
                providerModelId: 'eleven_multilingual_sts_v2',
                inputModalities: ['audio'],
                unsupportedReason: 'voice changer (speech-to-speech) is not supported yet',
            }),
        );

        const result = await testModel(
            makeEvent({ providerId: 'elevenlabs', providerModelId: 'eleven_multilingual_sts_v2' }),
            ctx,
            {},
        );
        const body = parseBody(result);

        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('MODEL_NOT_INVOCABLE');
        expect(body.data.error?.message).toContain('voice changer');
        expect(mockGenerateElevenLabsAudio).not.toHaveBeenCalled();
        expect(mockGenerateText).not.toHaveBeenCalled();
        expect(mockResolveProviderCredentials).not.toHaveBeenCalled();
    });

    it('refuses music (cannot finish inside a synchronous request)', async () => {
        mockResolveModelReference.mockResolvedValue(elevenModel({ providerModelId: 'music_v2' }));
        const result = await testModel(
            makeEvent({ providerId: 'elevenlabs', providerModelId: 'music_v2' }),
            ctx,
            {},
        );
        expect(parseBody(result).data.error?.code).toBe('EXCEEDS_SYNC_BUDGET');
        expect(mockGenerateElevenLabsAudio).not.toHaveBeenCalled();
    });
});

// ─── AudioShake: async-only, and gated models ─────────────────────────

describe('POST /models/test — AudioShake', () => {
    function audioShakeModel(overrides: Record<string, unknown> = {}) {
        return makeResolvedModel({
            modelId: 'audioshake/vocals',
            providerId: 'audioshake',
            providerModelId: 'vocals',
            region: '',
            capabilities: [],
            inputModalities: ['audio', 'video'],
            outputModalities: ['audio'],
            supportsStreaming: false,
            supportsAsyncJobs: true,
            inferenceTypesSupported: ['ASYNC'],
            ...overrides,
        });
    }

    beforeEach(() => {
        mockGetProvider.mockResolvedValue({ providerId: 'audioshake', credentialRef: 'int-as' });
        mockResolveProviderCredentials.mockResolvedValue({ credentials: { apiKey: 'k' } });
    });

    it('refuses every AudioShake model as ASYNC_ONLY, before any credential or provider call', async () => {
        // A test cannot wait for an AudioShake task, and every run spends credits.
        mockResolveModelReference.mockResolvedValue(audioShakeModel());

        const body = parseBody(
            await testModel(makeEvent({ providerId: 'audioshake', providerModelId: 'vocals' }), ctx, {}),
        );

        expect(body.data.ok).toBe(false);
        expect(body.data.error).toEqual({
            code: 'ASYNC_ONLY',
            message: "'vocals' runs as an asynchronous AudioShake task, not a synchronous request",
            hint: 'Run it from a pipeline (async job). A direct test cannot wait for the task, and every AudioShake run is billed in credits.',
        });
        expect(mockResolveProviderCredentials).not.toHaveBeenCalled();
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('refuses a gated model as MODEL_ACCESS_REQUIRED, pointing at the provider account', async () => {
        mockResolveModelReference.mockResolvedValue(
            audioShakeModel({ providerModelId: 'music', access: 'request_access' }),
        );

        const body = parseBody(
            await testModel(makeEvent({ providerId: 'audioshake', providerModelId: 'music' }), ctx, {}),
        );

        expect(body.data.ok).toBe(false);
        expect(body.data.error?.code).toBe('MODEL_ACCESS_REQUIRED');
        expect(body.data.error?.hint).toBe(
            'Request access in the provider account, then run Sync models on the provider.',
        );
        expect(mockResolveProviderCredentials).not.toHaveBeenCalled();
    });

    it('reports a Media Lake gap before the access state', async () => {
        mockResolveModelReference.mockResolvedValue(
            audioShakeModel({
                providerModelId: 'smart_mute',
                access: 'request_access',
                unsupportedReason: 'no documented request contract',
            }),
        );

        const body = parseBody(
            await testModel(makeEvent({ providerId: 'audioshake', providerModelId: 'smart_mute' }), ctx, {}),
        );

        expect(body.data.error?.code).toBe('MODEL_NOT_INVOCABLE');
    });
});
