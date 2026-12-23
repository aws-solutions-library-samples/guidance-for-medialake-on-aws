/**
 * Integration tests for POST /models/invoke with mocked providers.
 *
 * Tests: full invocation flow (200), model removed (410), deprecated (200 + warn),
 * policy violation (403), all routes failed (503), validation error (422),
 * cost tracking, tool calling response.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockResolveTarget = vi.fn();
const mockValidateModelPolicy = vi.fn();
const mockResolvePrompt = vi.fn();
const mockCalculateCost = vi.fn();
const mockToAiSdkModel = vi.fn();
const mockGetModelPolicy = vi.fn();
const mockWriteInvocationRecord = vi.fn();
const mockPublishEvent = vi.fn();
const mockGenerateText = vi.fn();

vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: (r: unknown) =>
        typeof r === 'string'
            ? r
            : ((r as Record<string, string>)?.aliasId ?? (r as Record<string, string>)?.id ?? 'model'),
    NotFoundError: class NotFoundError extends Error {
        code = 'NOT_FOUND';
        statusCode = 404;
        constructor(id: string) {
            super(`Model or router '${id}' not found`);
            this.name = 'NotFoundError';
        }
    },
    AllRoutesFailedError: class AllRoutesFailedError extends Error {
        code = 'ALL_ROUTES_FAILED';
        statusCode = 503;
        routesTried: { modelId: string; error: string }[];
        constructor(routerId: string, routesTried: { modelId: string; error: string }[]) {
            super(`All routes failed for router '${routerId}'`);
            this.name = 'AllRoutesFailedError';
            this.routesTried = routesTried;
        }
    },
}));

vi.mock('../../domain/policy-checker.js', () => ({
    validateModelPolicy: (...args: unknown[]) => mockValidateModelPolicy(...args),
    ForbiddenError: class ForbiddenError extends Error {
        code: string;
        statusCode = 403;
        constructor(code = 'MODEL_NOT_ALLOWED', message?: string) {
            super(message ?? code);
            this.code = code;
            this.name = 'ForbiddenError';
        }
    },
}));

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
    PromptNotFoundError: class PromptNotFoundError extends Error {
        code = 'PROMPT_NOT_FOUND';
        statusCode = 400;
        constructor(name: string, alias: string) {
            super(`Prompt not found: ${name}@${alias}`);
            this.name = 'PromptNotFoundError';
        }
    },
    PromptVariableError: class PromptVariableError extends Error {
        code = 'PROMPT_VARIABLE_ERROR';
        statusCode = 400;
        constructor(msg: string) {
            super(msg);
            this.name = 'PromptVariableError';
        }
    },
}));

vi.mock('../../domain/cost-calculator.js', () => ({
    calculateCost: (...args: unknown[]) => mockCalculateCost(...args),
}));

vi.mock('../../infra/provider-adapters.js', () => ({
    toAiSdkModel: (...args: unknown[]) => mockToAiSdkModel(...args),
    // Passes the model through; the temperature-stripping behaviour itself is
    // covered in provider-adapters + test-model tests.
    withCallerSampling: (model: unknown) => model,
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
    getProvider: vi.fn().mockResolvedValue(null),
}));

vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: vi.fn().mockResolvedValue({
        integrationId: 'test-integration',
        provider: 'fireworks',
        credentials: { apiKey: 'test-api-key' },
    }),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: (...args: unknown[]) => mockWriteInvocationRecord(...args),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...args: unknown[]) => mockPublishEvent(...args),
}));

vi.mock('ai', async (importOriginal) => ({
    ...(await importOriginal<typeof import('ai')>()),
    generateText: (...args: unknown[]) => mockGenerateText(...args),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { invoke } = await import('../../api/routes/invoke.js');
const { NotFoundError, AllRoutesFailedError } = await import(
    '../../domain/catalog-resolver.js'
);
const { ForbiddenError } = await import('../../domain/policy-checker.js');
const { CheckedInvokeRequestSchema } = await import('../../api/models.js');

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(body?: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/invoke',
        body: body ? JSON.stringify(body) : null,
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

function validInvokeBody(overrides: Record<string, unknown> = {}) {
    return {
        model: 'my-model',
        mode: 'chat',
        stream: false,
        input: {
            messages: [{ role: 'user', content: 'Hello' }],
            temperature: 0.7,
            maxTokens: 1024,
        },
        metadata: {},
        ...overrides,
    };
}

function makeResolvedModel(overrides: Record<string, unknown> = {}) {
    return {
        modelId: 'my-model',
        type: 'model',
        tenantId: 'test-tenant',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-5-sonnet',
        region: 'us-east-1',
        displayName: 'Test Model',
        description: '',
        capabilities: ['chat'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {
            pricing: { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015, currency: 'USD' },
        },
        deprecation: null,
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    };
}

function setupSuccessfulInvocation() {
    const resolved = makeResolvedModel();
    mockResolveTarget.mockResolvedValue(resolved);
    mockGetModelPolicy.mockResolvedValue(null);
    mockValidateModelPolicy.mockReturnValue(undefined);
    mockToAiSdkModel.mockReturnValue({ modelId: 'mock-sdk-model' });
    mockCalculateCost.mockReturnValue({ totalCost: 0.0081, currency: 'USD' });
    mockWriteInvocationRecord.mockResolvedValue(undefined);
    mockPublishEvent.mockResolvedValue(undefined);
    mockGenerateText.mockResolvedValue({
        text: 'Hello! How can I help?',
        usage: { inputTokens: 100, outputTokens: 50, raw: { inputTokens: 100, outputTokens: 50 } },
        toolCalls: [],
    });
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('POST /models/invoke', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    // ── Successful invocation (200) ───────────────────────────────────

    describe('successful invocation', () => {
        it('returns 200 with output, usage, cost, provider, and diagnostics', async () => {
            setupSuccessfulInvocation();

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.output.messages).toHaveLength(1);
            expect(body.data.output.messages[0].role).toBe('assistant');
            expect(body.data.usage.inputTokens).toBe(100);
            expect(body.data.usage.outputTokens).toBe(50);
            expect(body.data.cost.totalCost).toBe(0.0081);
            expect(body.data.cost.currency).toBe('USD');
            expect(body.data.provider.id).toBe('bedrock');
            expect(body.data.provider.modelId).toBe('anthropic.claude-3-5-sonnet');
            expect(body.data.diagnostics.invocationId).toBeDefined();
            expect(body.data.diagnostics.latencyMs).toBeGreaterThanOrEqual(0);
        });

        it('writes invocation record on success', async () => {
            setupSuccessfulInvocation();

            await invoke(makeEvent(validInvokeBody()), ctx, {});

            // writeInvocationRecord is called non-blocking (.catch), give it a tick
            await new Promise((r) => setTimeout(r, 10));
            expect(mockWriteInvocationRecord).toHaveBeenCalledOnce();
            expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
                expect.objectContaining({
                    tenantId: 'test-tenant',
                    logicalModelId: 'my-model',
                    provider: 'bedrock',
                    status: 'success',
                }),
            );
        });

        it('publishes ModelInvoked event on success', async () => {
            setupSuccessfulInvocation();

            await invoke(makeEvent(validInvokeBody()), ctx, {});

            await new Promise((r) => setTimeout(r, 10));
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    source: 'media-lake.models',
                    detailType: 'ModelInvoked',
                    tenantId: 'test-tenant',
                    logicalModelId: 'my-model',
                }),
            );
        });
    });

    // ── Model removed (410) ───────────────────────────────────────────

    describe('model removed', () => {
        it('returns 410 MODEL_REMOVED when model status is removed', async () => {
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({
                    status: 'removed',
                    deprecation: { migrationTarget: 'new-model', reason: 'EOL', effectiveDate: '2025-06-01' },
                }),
            );

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(410);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('MODEL_REMOVED');
        });
    });

    // ── Listed but not invocable (422) ────────────────────────────────

    describe('model not invocable by this service', () => {
        it('returns 422 MODEL_NOT_INVOCABLE with the catalog reason, before any provider call', async () => {
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({
                    providerId: 'elevenlabs',
                    unsupportedReason: 'realtime model served only over a WebSocket',
                }),
            );

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('MODEL_NOT_INVOCABLE');
            expect(body.error.message).toContain('WebSocket');
            expect(mockGenerateText).not.toHaveBeenCalled();
            expect(mockToAiSdkModel).not.toHaveBeenCalled();
        });
    });

    // ── Listed, invocable, but not entitled for the account (422) ─────

    describe('model the provider account has no access to', () => {
        it('returns 422 MODEL_ACCESS_REQUIRED naming the fix, before any provider call', async () => {
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({ providerId: 'audioshake', access: 'request_access' }),
            );

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('MODEL_ACCESS_REQUIRED');
            expect(body.error.message).toContain("provider 'audioshake'");
            expect(body.error.message).toContain('Request access in the provider account');
            expect(mockGenerateText).not.toHaveBeenCalled();
            expect(mockToAiSdkModel).not.toHaveBeenCalled();
        });

        it('reports a Media Lake gap first when the model is not invocable either', async () => {
            // Requesting access would not make it usable, so the catalog's own reason wins.
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({
                    providerId: 'audioshake',
                    access: 'request_access',
                    unsupportedReason: 'no request contract',
                }),
            );

            const body = JSON.parse((await invoke(makeEvent(validInvokeBody()), ctx, {})).body);
            expect(body.error.code).toBe('MODEL_NOT_INVOCABLE');
        });
    });

    // ── AudioShake analysis modes are async-only (422) ────────────────

    describe('AudioShake analysis modes, inline', () => {
        it.each([
            ['audio-diarize', 'diarization'],
            ['audio-detect-music', 'music_detection'],
            ['audio-identify-music', 'music_identification'],
        ])('accepts %s on the schema, then answers 422 naming ?async=true', async (mode, model) => {
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({ providerId: 'audioshake', providerModelId: model }),
            );
            mockGetModelPolicy.mockResolvedValue(null);
            mockValidateModelPolicy.mockReturnValue(undefined);
            const request = {
                model: { providerId: 'audioshake', providerModelId: model },
                mode,
                input: { audioUri: 's3://bucket/tenant/asset/normalized.wav' },
            };
            // A schema refusal would be the wrong answer: the mode is valid, just not inline.
            expect(CheckedInvokeRequestSchema.safeParse(request).success).toBe(true);

            const result = await invoke(makeEvent(request), ctx, {});

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('VALIDATION_ERROR');
            expect(body.error.message).toContain(`mode '${mode}' runs as an AudioShake task`);
            expect(body.error.message).toContain('?async=true');
            expect(mockGenerateText).not.toHaveBeenCalled();
            expect(mockWriteInvocationRecord).not.toHaveBeenCalled();
        });
    });

    // ── Deprecated model (200 with warning) ───────────────────────────

    describe('deprecated model', () => {
        it('returns 200 and proceeds when model is deprecated', async () => {
            const resolved = makeResolvedModel({
                status: 'deprecated',
                deprecation: { migrationTarget: 'new-model', reason: 'EOL', effectiveDate: '2025-06-01' },
            });
            mockResolveTarget.mockResolvedValue(resolved);
            mockGetModelPolicy.mockResolvedValue(null);
            mockValidateModelPolicy.mockReturnValue(undefined);
            mockToAiSdkModel.mockReturnValue({ modelId: 'mock' });
            mockCalculateCost.mockReturnValue({ totalCost: 0.01, currency: 'USD' });
            mockWriteInvocationRecord.mockResolvedValue(undefined);
            mockPublishEvent.mockResolvedValue(undefined);
            mockGenerateText.mockResolvedValue({
                text: 'Response from deprecated model',
                usage: { inputTokens: 50, outputTokens: 20, raw: { inputTokens: 50, outputTokens: 20 } },
                toolCalls: [],
            });

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.output.messages[0].content).toBe('Response from deprecated model');
        });
    });

    // ── Policy violation (403) ────────────────────────────────────────

    describe('policy violation', () => {
        it('returns 403 MODEL_NOT_ALLOWED when policy check fails', async () => {
            mockResolveTarget.mockResolvedValue(makeResolvedModel());
            mockGetModelPolicy.mockResolvedValue({ mode: 'blocklist' });
            mockValidateModelPolicy.mockImplementation(() => {
                throw new ForbiddenError('MODEL_NOT_ALLOWED');
            });

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(403);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('MODEL_NOT_ALLOWED');
            // Should not invoke the provider
            expect(mockGenerateText).not.toHaveBeenCalled();
        });
    });

    // ── A provider refusal is a failed invocation ─────────────────────

    describe('provider refusal', () => {
        it('records the failure on the ledger, announces it, and answers the provider reason', async () => {
            setupSuccessfulInvocation();
            const { APICallError } = await import('ai');
            mockGenerateText.mockRejectedValue(
                new APICallError({
                    message: 'Forbidden',
                    url: 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse',
                    requestBodyValues: {},
                    statusCode: 403,
                    responseBody: JSON.stringify({ Message: 'explicit deny in a service control policy' }),
                }),
            );

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode, result.body).toBe(502);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('PROVIDER_AUTH_FAILED');
            expect(body.error.message).toContain('explicit deny in a service control policy');
            // Before this, a recognised provider failure wrote no row and published
            // nothing, so the Models Service showed only successes.
            expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
                expect.objectContaining({
                    status: 'error',
                    errorCode: 'PROVIDER_AUTH_FAILED',
                    invocationType: 'chat',
                    mode: 'sync',
                    usage: {},
                }),
            );
            await new Promise((r) => setTimeout(r, 10));
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    detailType: 'ModelInvocationFailed',
                    error: expect.objectContaining({ code: 'PROVIDER_AUTH_FAILED' }),
                }),
            );
        });

        it('records nothing for a request refused before any provider call', async () => {
            setupSuccessfulInvocation();
            mockResolveTarget.mockRejectedValue(new NotFoundError('nonexistent'));

            await invoke(makeEvent(validInvokeBody()), ctx, {});

            await new Promise((r) => setTimeout(r, 10));
            expect(mockWriteInvocationRecord).not.toHaveBeenCalled();
            expect(mockPublishEvent).not.toHaveBeenCalledWith(
                expect.objectContaining({ detailType: 'ModelInvocationFailed' }),
            );
        });
    });

    // ── All routes failed (503) ───────────────────────────────────────

    describe('all routes failed', () => {
        it('returns 503 ALL_ROUTES_FAILED when router exhausts all routes', async () => {
            mockResolveTarget.mockRejectedValue(
                new AllRoutesFailedError('my-router', [
                    { modelId: 'model-a', error: 'model_not_active' },
                    { modelId: 'model-b', error: 'model_not_found' },
                ]),
            );

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(503);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('ALL_ROUTES_FAILED');
        });

        it('publishes ModelInvocationFailed event on all routes failed', async () => {
            mockResolveTarget.mockRejectedValue(
                new AllRoutesFailedError('my-router', [
                    { modelId: 'model-a', error: 'timeout' },
                ]),
            );

            await invoke(makeEvent(validInvokeBody()), ctx, {});

            await new Promise((r) => setTimeout(r, 10));
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    detailType: 'ModelInvocationFailed',
                    tenantId: 'test-tenant',
                }),
            );
        });
    });

    // ── Validation error (422) ────────────────────────────────────────

    describe('validation error', () => {
        it('returns 422 when body is missing', async () => {
            const result = await invoke(makeEvent(), ctx, {});

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('VALIDATION_ERROR');
        });

        it('returns 422 when model reference is an invalid shape', async () => {
            const result = await invoke(
                makeEvent(validInvokeBody({ model: {} })),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
        });

        it('returns 422 when model.id is missing', async () => {
            const result = await invoke(
                makeEvent({ input: { messages: [{ role: 'user', content: 'hi' }] } }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
        });
    });

    // ── Prompt-ref request shape ─────────────────────────────────────

    describe('prompt-ref request shape', () => {
        it('rejects `slots` on a prompt ref as an unrecognized key (v3 takes variables)', async () => {
            const result = await invoke(
                makeEvent(
                    validInvokeBody({
                        input: {},
                        prompt: {
                            type: 'prompt_service',
                            promptRef: { promptId: 'p-1' },
                            slots: { topic: 'otters' },
                        },
                    }),
                ),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            // Rejected in the schema, so nothing was fetched or spent.
            expect(mockResolvePrompt).not.toHaveBeenCalled();
            expect(mockGenerateText).not.toHaveBeenCalled();
        });

        it('names `prompt.history` when input.messages accompanies a prompt ref', async () => {
            const result = await invoke(
                makeEvent(
                    validInvokeBody({
                        prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1' } },
                    }),
                ),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.details).toEqual(
                expect.arrayContaining([
                    expect.objectContaining({
                        field: 'input.messages',
                        message: expect.stringContaining("'prompt.history'"),
                    }),
                ]),
            );
            expect(mockResolvePrompt).not.toHaveBeenCalled();
            expect(mockGenerateText).not.toHaveBeenCalled();
        });

        it('accepts a prompt ref with variables and no input.messages', () => {
            // Asserted on the schema rather than through the route: the guard is a
            // schema rule, and this is the over-rejection half of it — the two
            // rejections above are worthless if the valid shape also fails.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    input: { temperature: 0.7 },
                    prompt: {
                        type: 'prompt_service',
                        promptRef: { promptId: 'p-1', range: '^1' },
                        variables: { topic: 'otters' },
                    },
                }),
            );

            expect(parsed.success).toBe(true);
        });

        it('does not strip audioS3Uri from an audio-transcribe request', () => {
            // Zod strips unknown keys, so an undeclared field is DISCARDED SILENTLY at
            // the boundary rather than rejected. That is what made this hard to see: the
            // middleware sent `audioS3Uri`, the schema dropped it, and the internal
            // adapter then reported the field missing — a message about the caller for a
            // fault in the contract between them. Asserted on the schema because that is
            // where the loss happened; a route-level test would only see the symptom.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        audioS3Uri: 's3://bucket/tenant/asset/asr-16k-mono.wav',
                    },
                }),
            );

            expect(parsed.success).toBe(true);
            expect(parsed.success && parsed.data.input.audioS3Uri).toBe(
                's3://bucket/tenant/asset/asr-16k-mono.wav',
            );
        });

        it('does not strip transcriptSpans from an audio-align request', () => {
            // Same defect class as audioS3Uri above, and the one that makes long-audio
            // alignment possible at all. Stripped, the image receives no spans, aligns the
            // whole asset in one pass, and is OOM-killed at the 10240 MB Lambda maximum —
            // which the node middleware classifies as retryable, so it is paid for once per
            // attempt with no error naming the cause.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-align',
                    input: {
                        audioUri: 's3://bucket/tenant/asset/asr-16k-mono.wav',
                        transcript: 'welcome to the three big questions',
                        transcriptSpans: [
                            { start: 0, end: 60, transcript: 'welcome to the' },
                            { start: 60, end: 118, transcript: 'three big questions' },
                        ],
                    },
                }),
            );

            expect(parsed.success).toBe(true);
            expect(parsed.success && parsed.data.input.transcriptSpans).toHaveLength(2);
            expect(parsed.success && parsed.data.input.transcriptSpans?.[1]).toEqual({
                start: 60,
                end: 118,
                transcript: 'three big questions',
            });
        });

        it('rejects a transcriptSpans entry with no transcript', () => {
            // A span with no text has nothing to place. The image refuses it too, but that
            // refusal costs a cold start plus a 355 MB model download to discover.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-align',
                    input: {
                        audioUri: 's3://bucket/tenant/asset/asr-16k-mono.wav',
                        transcript: 'welcome',
                        transcriptSpans: [{ start: 0, end: 60 }],
                    },
                }),
            );

            expect(parsed.success).toBe(false);
        });

        it('rejects an empty transcriptSpans list rather than treating it as absent', () => {
            // Absent means "one pass over the whole buffer"; empty means "align these zero
            // spans". Accepting the empty list would make a caller bug look like a request
            // for the default.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-align',
                    input: {
                        audioUri: 's3://bucket/tenant/asset/asr-16k-mono.wav',
                        transcript: 'welcome',
                        transcriptSpans: [],
                    },
                }),
            );

            expect(parsed.success).toBe(false);
        });

        it('does not strip beamSize from an audio-transcribe request', () => {
            // The fifth field on this branch to need declaring here after audioS3Uri,
            // text, transcriptSpans and languageConfidence. Stripped, the ASR image never
            // sees the width and silently decodes greedily — a transcript that is merely
            // worse, with nothing anywhere saying the request was ignored.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        audioS3Uri: 's3://bucket/tenant/asset/asr-16k-mono.wav',
                        beamSize: 2,
                    },
                }),
            );

            expect(parsed.success).toBe(true);
            expect(parsed.success && parsed.data.input.beamSize).toBe(2);
        });

        it('bounds beamSize to the range m2cv6 validates', () => {
            // 1..5, the same range m2cv6 enforces, so a caller is not told a different
            // limit depending on which side rejects first. Unbounded, a wide beam turns a
            // 900 s worker wall into a timeout that reports only 'Task timed out'.
            for (const beamSize of [0, 6, 2.5]) {
                const parsed = CheckedInvokeRequestSchema.safeParse(
                    validInvokeBody({
                        mode: 'audio-transcribe',
                        input: { audioUrl: 'https://example.com/a.wav', beamSize },
                    }),
                );
                expect(parsed.success).toBe(false);
            }
        });

        it('does not strip initialPrompt from an audio-transcribe request', () => {
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        initialPrompt: 'Media Lake, Alex Bartholomew',
                    },
                }),
            );

            expect(parsed.success).toBe(true);
            expect(parsed.success && parsed.data.input.initialPrompt).toBe(
                'Media Lake, Alex Bartholomew',
            );
        });

        it('bounds initialPrompt so it cannot crowd out the transcript', () => {
            // The prompt shares the decoder's positional budget with the transcript, so an
            // unbounded one leaves no room to transcribe.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        initialPrompt: 'x'.repeat(1001),
                    },
                }),
            );

            expect(parsed.success).toBe(false);
        });

        it('rejects an audioS3Uri that is not an s3 URI', () => {
            // The over-rejection guard's partner: a presigned https URL in this field
            // would reach the internal adapter, which would hand it to the runner as an
            // S3 location and fail on a read rather than on validation.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        audioS3Uri: 'https://example.com/a.wav',
                    },
                }),
            );

            expect(parsed.success).toBe(false);
        });

        it('does not strip stems or outputFormat from an audio-separate request', () => {
            // Same defect class as audioS3Uri above. Stripped, every AudioShake job would
            // separate only the referenced model, whatever stems the caller asked for.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-separate',
                    input: {
                        audioUri: 's3://bucket/tenant/asset/normalized.wav',
                        stems: [
                            'vocals',
                            { id: 'drums', residual: true },
                            { id: 'multi_voice', numSpeakers: 2 },
                        ],
                        outputFormat: 'wav',
                    },
                }),
            );

            expect(parsed.success).toBe(true);
            expect(parsed.success && parsed.data.input.stems).toEqual([
                'vocals',
                { id: 'drums', residual: true },
                { id: 'multi_voice', numSpeakers: 2 },
            ]);
            expect(parsed.success && parsed.data.input.outputFormat).toBe('wav');
        });

        it.each([
            ['an empty list', []],
            ['more than 20 targets', Array.from({ length: 21 }, (_, i) => `stem${i}`)],
            ['an id that is not a model id', ['../vocals']],
            ['an id over 64 characters', ['a'.repeat(65)]],
            ['an unknown target option', [{ id: 'vocals', format: 'mp3' }]],
            ['numSpeakers of zero', [{ id: 'multi_voice', numSpeakers: 0 }]],
            ['numSpeakers over 32', [{ id: 'multi_voice', numSpeakers: 33 }]],
            ['a fractional numSpeakers', [{ id: 'multi_voice', numSpeakers: 1.5 }]],
            ['a non-boolean residual', [{ id: 'vocals', residual: 'yes' }]],
        ])('rejects stems with %s', (_label, stems) => {
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-separate',
                    input: { audioUri: 's3://bucket/k.wav', stems },
                }),
            );

            expect(parsed.success).toBe(false);
        });

        it('accepts stems at the bounds themselves', () => {
            // The over-rejection half: the limits above are worthless if the largest
            // valid request fails too — 20 targets, and a speaker count of 1 or 32.
            for (const stems of [
                Array.from({ length: 20 }, (_, i) => `stem${i}`),
                [{ id: 'multi_voice', numSpeakers: 1 }],
                [{ id: 'multi_voice', numSpeakers: 32 }],
                ['other-x-guitar', 'vocals_lead', 'music_fx'],
            ]) {
                const parsed = CheckedInvokeRequestSchema.safeParse(
                    validInvokeBody({
                        mode: 'audio-separate',
                        input: { audioUri: 's3://bucket/k.wav', stems },
                    }),
                );
                expect(parsed.success, JSON.stringify(stems)).toBe(true);
            }
        });

        it('rejects a stem listed twice, naming it, in either form', () => {
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-separate',
                    input: { audioUri: 's3://bucket/k.wav', stems: ['vocals', { id: 'vocals' }] },
                }),
            );

            expect(parsed.success).toBe(false);
            expect(parsed.success ? [] : parsed.error.issues).toEqual([
                expect.objectContaining({
                    path: ['input', 'stems', 1],
                    message: "stems must be unique by id; 'vocals' is listed more than once",
                }),
            ]);
        });

        it('rejects an outputFormat other than wav', () => {
            // stem-register registers every stem as audio/wav.
            const parsed = CheckedInvokeRequestSchema.safeParse(
                validInvokeBody({
                    mode: 'audio-separate',
                    input: { audioUri: 's3://bucket/k.wav', outputFormat: 'mp3' },
                }),
            );

            expect(parsed.success).toBe(false);
        });
    });

    // ── Cost tracking ─────────────────────────────────────────────────

    describe('cost tracking', () => {
        it('includes cost in response from calculateCost', async () => {
            setupSuccessfulInvocation();
            mockCalculateCost.mockReturnValue({ totalCost: 0.042, currency: 'USD' });

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            const body = JSON.parse(result.body);
            expect(body.data.cost.totalCost).toBe(0.042);
            expect(body.data.cost.currency).toBe('USD');
        });

        it('handles null cost when pricing unavailable', async () => {
            setupSuccessfulInvocation();
            mockCalculateCost.mockReturnValue({
                totalCost: null,
                currency: 'USD',
                reason: 'PRICING_UNAVAILABLE',
            });

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            const body = JSON.parse(result.body);
            expect(body.data.cost.totalCost).toBeNull();
            expect(body.data.cost.reason).toBe('PRICING_UNAVAILABLE');
        });
    });

    // ── Tool calling ──────────────────────────────────────────────────

    describe('tool calling', () => {
        it('returns tool calls in response when model requests tools', async () => {
            setupSuccessfulInvocation();
            mockGenerateText.mockResolvedValue({
                text: '',
                usage: { inputTokens: 200, outputTokens: 30, raw: { inputTokens: 200, outputTokens: 30 } },
                toolCalls: [
                    {
                        toolCallId: 'call-1',
                        toolName: 'getAssetMetadata',
                        input: { assetId: 'abc123' },
                    },
                ],
            });

            const bodyWithTools = validInvokeBody({
                input: {
                    messages: [{ role: 'user', content: 'Get metadata for asset abc123' }],
                    tools: [
                        {
                            name: 'getAssetMetadata',
                            description: 'Fetch metadata for a media asset',
                            argumentsSchema: { type: 'object', properties: { assetId: { type: 'string' } } },
                        },
                    ],
                    toolChoice: 'auto',
                },
            });

            const result = await invoke(makeEvent(bodyWithTools), ctx, {});

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.output.toolCalls).toHaveLength(1);
            expect(body.data.output.toolCalls[0].name).toBe('getAssetMetadata');
            expect(body.data.output.toolCalls[0].arguments).toEqual({ assetId: 'abc123' });
            expect(body.data.output.toolCalls[0].id).toBe('call-1');
        });
    });

    // ── Not found (404) ───────────────────────────────────────────────

    describe('model not found', () => {
        it('returns 404 when model/router not found', async () => {
            mockResolveTarget.mockRejectedValue(new NotFoundError('nonexistent'));

            const result = await invoke(makeEvent(validInvokeBody()), ctx, {});

            expect(result.statusCode).toBe(404);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('NOT_FOUND');
        });
    });
});

// ── The person and the source behind a call ──────────

describe('onBehalfOfFrom', () => {
    it('forwards the acting user and their permissions', async () => {
        const { onBehalfOfFrom } = await import('../../api/routes/invoke.js');
        expect(
            onBehalfOfFrom({ userId: 'u-1', permissions: ['prompts:execute'] } as unknown as RequestContext),
        ).toEqual({ userId: 'u-1', permissions: ['prompts:execute'] });
    });

    it('forwards nobody for a service acting as itself', async () => {
        const { onBehalfOfFrom } = await import('../../api/routes/invoke.js');
        // The authorizer emits an empty userId for a service principal with no
        // on-behalf-of actor (a pipeline run), so there is no person to forward.
        expect(
            onBehalfOfFrom({ userId: '', permissions: ['models:invoke'] } as unknown as RequestContext),
        ).toBeUndefined();
    });
});

describe('executionSourceFrom', () => {
    it('names the surface the call came from', async () => {
        const { executionSourceFrom } = await import('../../api/routes/invoke.js');
        expect(executionSourceFrom({ sourceService: 'pipeline-node' }, undefined)).toBe('pipeline');
        expect(executionSourceFrom({ sourceService: 'agents-runtime' }, { source: 'interface-agent' })).toBe('chat');
        expect(executionSourceFrom({ sourceService: 'agents-runtime' }, undefined)).toBe('agent');
        expect(executionSourceFrom({}, undefined)).toBe('models_service');
    });

    it('is carried into the resolution context with the request tags', async () => {
        setupSuccessfulInvocation();
        const event = makeEvent({
            ...validInvokeBody(),
            metadata: { tags: ['batch-tier'], source: 'interface-agent' },
        });
        event.headers = { 'X-Source-Service': 'agents-runtime' };
        await invoke(event, { ...ctx, permissions: ['models:invoke'] } as RequestContext, {});

        const [, resolutionCtx] = mockResolveTarget.mock.calls[0];
        expect(resolutionCtx).toMatchObject({
            tenantId: 'test-tenant',
            tags: ['batch-tier'],
            onBehalfOf: { userId: 'test-user', permissions: ['models:invoke'] },
            executionSource: 'chat',
        });
    });
});

describe('the safety checker', () => {
    it('refuses to turn it off without models:disable_safety', async () => {
        setupSuccessfulInvocation();
        const event = makeEvent({ ...validInvokeBody(), metadata: { safetyChecker: false } });
        const res = await invoke(event, { ...ctx, permissions: ['models:invoke'] } as RequestContext, {});
        expect(res.statusCode).toBe(403);
        expect(JSON.parse(res.body).error.code).toBe('SAFETY_CHECKER_REQUIRED');
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('records the decision on the invocation when the caller may', async () => {
        setupSuccessfulInvocation();
        const event = makeEvent({ ...validInvokeBody(), metadata: { safetyChecker: false } });
        const res = await invoke(
            event,
            { ...ctx, permissions: ['models:invoke', 'models:disable_safety'] } as RequestContext,
            {},
        );
        expect(res.statusCode).toBe(200);
        await new Promise((r) => setTimeout(r, 10));
        expect(mockWriteInvocationRecord.mock.calls[0][0]).toMatchObject({ safetyChecker: false });
    });

    it('records nothing when the default is left alone', async () => {
        setupSuccessfulInvocation();
        await invoke(makeEvent(validInvokeBody()), ctx, {});
        await new Promise((r) => setTimeout(r, 10));
        expect(mockWriteInvocationRecord.mock.calls[0][0]).not.toHaveProperty('safetyChecker');
    });
});
