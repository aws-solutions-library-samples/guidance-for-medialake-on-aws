/**
 * Unit tests for the extracted invocation pipeline.
 *
 * `__tests__/routes/invoke.test.ts` remains the parity gate for the HTTP
 * behaviour and is deliberately untouched. This suite covers what that one
 * cannot: the pipeline called DIRECTLY, the way the async job worker calls it —
 * with no HTTP event, and asserting the structured outcome rather than a
 * serialized response body.
 *
 * Two contracts matter most here, because the async path depends on both:
 *   - failures are THROWN, never rendered, and never announced (publishing
 *     `ModelInvocationFailed` belongs to the caller, so the worker can pair it
 *     with `ModelJobCompleted` without double-publishing);
 *   - `mode` reaches the invocation record, so async spend is distinguishable
 *     from sync spend.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockResolveTarget = vi.fn();
const mockValidateModelPolicy = vi.fn();
const mockGetModelPolicy = vi.fn();
const mockCalculateCost = vi.fn();
const mockToAiSdkModel = vi.fn();
const mockWriteInvocationRecord = vi.fn();
const mockPublishEvent = vi.fn();
const mockGenerateText = vi.fn();
const mockTranscribe = vi.fn();
const mockInvokePegasus = vi.fn();
const mockSubmitPegasusTask = vi.fn();
const mockGetPegasusTask = vi.fn();
const mockGetProvider = vi.fn();
const mockBedrockSend = vi.fn();

vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: (r: unknown) =>
        typeof r === 'string' ? r : ((r as Record<string, string>)?.id ?? 'model'),
}));

vi.mock('../../domain/policy-checker.js', () => ({
    validateModelPolicy: (...args: unknown[]) => mockValidateModelPolicy(...args),
}));

vi.mock('../../domain/cost-calculator.js', () => ({
    calculateCost: (...args: unknown[]) => mockCalculateCost(...args),
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
    getProvider: (...args: unknown[]) => mockGetProvider(...args),
}));

vi.mock('../../infra/provider-adapters.js', async () => {
    // The real routing decision, so the image path is tested against it.
    const { selectInferenceTarget } = await import('../../domain/inference-profile.js');
    return {
        toAiSdkModel: (...args: unknown[]) => mockToAiSdkModel(...args),
        toBedrockInvocationId: (m: Parameters<typeof selectInferenceTarget>[0]) =>
            selectInferenceTarget(m).id,
        withCallerSampling: (model: unknown) => model,
    };
});

vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: (...args: unknown[]) => mockWriteInvocationRecord(...args),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...args: unknown[]) => mockPublishEvent(...args),
}));

vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: vi.fn().mockResolvedValue({
        credentials: { apiKey: 'k' },
    }),
}));

vi.mock('../../infra/transcription-adapters.js', () => ({
    transcribe: (...args: unknown[]) => mockTranscribe(...args),
}));

vi.mock('../../infra/pegasus-adapter.js', () => ({
    invokePegasus: (...args: unknown[]) => mockInvokePegasus(...args),
    submitPegasusTask: (...args: unknown[]) => mockSubmitPegasusTask(...args),
    getPegasusTask: (...args: unknown[]) => mockGetPegasusTask(...args),
    analysisModeOf: (req: { segmentDefinitions?: unknown[] }) =>
        req.segmentDefinitions?.length ? 'segments' : 'general',
    PegasusError: class PegasusError extends Error {
        constructor(
            message: string,
            readonly statusCode: number,
            readonly retryable: boolean,
            readonly code = 'PEGASUS_ERROR',
        ) {
            super(message);
            this.name = 'PegasusError';
        }
    },
}));

vi.mock('@aws-sdk/client-bedrock-runtime', () => ({
    BedrockRuntimeClient: class {
        send = (...args: unknown[]) => mockBedrockSend(...args);
    },
    InvokeModelCommand: class {
        constructor(readonly input: unknown) {}
    },
}));

const mockInvokeBedrockPegasus = vi.fn();
vi.mock('../../infra/bedrock-pegasus-adapter.js', () => ({
    BEDROCK_PEGASUS_MAX_SECONDS: 7200,
    invokeBedrockPegasus: (...args: unknown[]) => mockInvokeBedrockPegasus(...args),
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

const { executeInvocation, describeModelReference, ProviderTaskPendingSignal } = await import(
    '../../application/execute-invocation.js'
);
const { InvocationInputError, MissingCredentialsError, ModelRemovedError } = await import(
    '../../application/errors.js'
);

// ── Helpers ───────────────────────────────────────────────────────────

const ctx = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'corr-1',
};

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
        inputModalities: ['text'],
        outputModalities: ['text'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'u',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    };
}

/** A minimal already-validated request, as the transports would supply. */
function makeRequest(overrides: Record<string, unknown> = {}) {
    return {
        model: 'my-model',
        mode: 'chat',
        stream: false,
        input: { messages: [{ role: 'user', content: 'Hello' }] },
        metadata: {},
        ...overrides,
    } as never;
}

function baseArgs(overrides: Record<string, unknown> = {}) {
    return {
        request: makeRequest(),
        ctx,
        caller: { sourceService: 'pipeline-node' },
        invocationId: 'inv-1',
        mode: 'sync' as const,
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockGetModelPolicy.mockResolvedValue(null);
    mockValidateModelPolicy.mockReturnValue(undefined);
    mockResolveTarget.mockResolvedValue(makeResolvedModel());
    mockToAiSdkModel.mockReturnValue({ modelId: 'sdk' });
    mockCalculateCost.mockReturnValue({ totalCost: 0.01, currency: 'USD' });
    mockWriteInvocationRecord.mockResolvedValue(undefined);
    mockPublishEvent.mockResolvedValue(undefined);
    mockGetProvider.mockResolvedValue({ credentialRef: 'ref' });
});

// ── Chat ──────────────────────────────────────────────────────────────

describe('executeInvocation — chat', () => {
    beforeEach(() => {
        mockGenerateText.mockResolvedValue({
            text: 'Hi there',
            usage: { inputTokens: 10, outputTokens: 5, raw: { inputTokens: 10, outputTokens: 5 } },
            toolCalls: [],
            finishReason: 'stop',
        });
    });

    it('returns a structured outcome rather than an HTTP response', async () => {
        const outcome = await executeInvocation(baseArgs());

        expect(outcome.invocationType).toBe('chat');
        expect(outcome.invocationId).toBe('inv-1');
        expect(outcome.usage).toEqual({ inputTokens: 10, outputTokens: 5 });
        expect(outcome.cost).toEqual({ totalCost: 0.01, currency: 'USD' });
        expect(outcome.resolvedModel).toEqual({
            modelId: 'my-model',
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-3-5-sonnet',
            region: 'us-east-1',
        });
        expect(outcome.aliasId).toBeNull();
        // No statusCode/body anywhere — rendering belongs to the transport.
        expect(outcome).not.toHaveProperty('statusCode');
    });

    it('bills a cached Bedrock prompt once: uncached input apart from cache read and write', async () => {
        // AI SDK 7's normalized `inputTokens` (2400) includes the 2000 cache-read and
        // 300 cache-write tokens, which are priced at their own rates. Billing on it
        // would charge those 2300 tokens twice.
        mockGenerateText.mockResolvedValue({
            text: 'Hi there',
            usage: {
                inputTokens: 2400,
                outputTokens: 50,
                totalTokens: 2450,
                inputTokenDetails: { noCacheTokens: 100, cacheReadTokens: 2000, cacheWriteTokens: 300 },
                raw: {
                    inputTokens: 100,
                    outputTokens: 50,
                    totalTokens: 2450,
                    cacheReadInputTokens: 2000,
                    cacheWriteInputTokens: 300,
                },
            },
            toolCalls: [],
            finishReason: 'stop',
        });

        const outcome = await executeInvocation(baseArgs());

        const billed = {
            inputTokens: 100,
            outputTokens: 50,
            cacheReadTokens: 2000,
            cacheWriteTokens: 300,
        };
        expect(outcome.usage).toEqual(billed);
        expect(mockCalculateCost).toHaveBeenCalledWith(expect.anything(), billed, {
            expected: ['inputTokens', 'outputTokens', 'cacheReadTokens', 'cacheWriteTokens'],
        });
    });

    it('keeps system messages in the conversation and maps tool-call input', async () => {
        mockGenerateText.mockResolvedValue({
            text: '',
            usage: { inputTokens: 5, outputTokens: 2, raw: { inputTokens: 5, outputTokens: 2 } },
            toolCalls: [{ toolCallId: 'c-1', toolName: 'lookup', input: { q: 'cats' } }],
            finishReason: 'tool-calls',
        });

        const outcome = await executeInvocation(baseArgs());

        // AI SDK 7 rejects a system message inside `messages` unless allowed.
        expect(mockGenerateText.mock.calls[0]![0]).toMatchObject({ allowSystemInMessages: true });
        expect((outcome.response as { output: { toolCalls: unknown } }).output.toolCalls).toEqual([
            { id: 'c-1', name: 'lookup', arguments: { q: 'cats' } },
        ]);
    });

    it('sends an ad-hoc image ref with its media type, so the SDK keeps the hint', async () => {
        // AI SDK 7 reads `mediaType`; the v4 name `mimeType` is silently ignored.
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({ inputModalities: ['text', 'image'] }),
        );
        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    input: {
                        messages: [
                            {
                                role: 'user',
                                content: [
                                    { type: 'text', text: 'What is this?' },
                                    {
                                        type: 'media',
                                        mediaType: 'image',
                                        ref: { kind: 'url', url: 'https://cdn.example.test/a.png' },
                                    },
                                ],
                            },
                        ],
                    },
                }),
            }),
        );
        const sent = mockGenerateText.mock.calls[0]![0] as {
            messages: { content: Record<string, unknown>[] }[];
        };
        const image = sent.messages[0]!.content[1]!;
        expect(image).toMatchObject({ type: 'image', mediaType: 'image/png' });
        expect(image).not.toHaveProperty('mimeType');
    });

    it('carries the response body the sync route returns verbatim', async () => {
        const outcome = await executeInvocation(baseArgs());
        const response = outcome.response as Record<string, never>;

        expect((response.output as Record<string, never>).messages).toEqual([
            { role: 'assistant', content: 'Hi there' },
        ]);
        expect((response.diagnostics as Record<string, never>).invocationId).toBe('inv-1');
    });

    it('records mode async so queued spend is distinguishable from inline spend', async () => {
        await executeInvocation(baseArgs({ mode: 'async' }));

        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ mode: 'async', status: 'success' }),
        );
    });

    it('records mode sync for an inline call', async () => {
        await executeInvocation(baseArgs());

        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ mode: 'sync' }),
        );
    });

    it('publishes ModelInvoked itself, because both transports want it identical', async () => {
        await executeInvocation(baseArgs());

        expect(mockPublishEvent).toHaveBeenCalledWith(
            expect.objectContaining({ detailType: 'ModelInvoked' }),
        );
    });

    it('returns, records and announces the same generation snapshot', async () => {
        // The provenance snapshot (what was called, as it was at that moment) is
        // built once and shared by the response, the ledger row and ModelInvoked,
        // so a writer, the cost ledger and the lineage graph can never disagree.
        const outcome = await executeInvocation(baseArgs());
        const response = outcome.response as Record<string, unknown>;
        const generation = response.generation as Record<string, unknown>;

        expect(generation).toMatchObject({
            invocationId: 'inv-1',
            model: {
                kind: 'model',
                id: 'my-model',
                coordinate: 'bedrock/anthropic.claude-3-5-sonnet',
                nameAtWrite: 'Test Model',
            },
        });
        expect(generation.prompt).toBeUndefined();
        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({ generation }),
        );
        expect(mockPublishEvent).toHaveBeenCalledWith(
            expect.objectContaining({ detailType: 'ModelInvoked', generation }),
        );
    });

    it('measures latency from the caller-supplied start time', async () => {
        // The worker starts timing when it picks the job up, so passing its own
        // start would otherwise report queue wait as provider latency.
        const outcome = await executeInvocation(
            baseArgs({ startTime: Date.now() - 5_000 }),
        );
        expect(outcome.latencyMs).toBeGreaterThanOrEqual(5_000);
    });

    it('attaches caller attribution to the record', async () => {
        await executeInvocation(
            baseArgs({
                caller: { sourceService: 'agents-runtime', callerContext: { agentId: 'a-1' } },
            }),
        );

        expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
            expect.objectContaining({
                sourceService: 'agents-runtime',
                callerContext: { agentId: 'a-1' },
            }),
        );
    });
});

// ── Audio transcription ───────────────────────────────────────────────

describe('executeInvocation — audio-transcribe', () => {
    it('returns segments and bills audio seconds rather than tokens', async () => {
        mockTranscribe.mockResolvedValue({
            text: 'hello world',
            language: 'en',
            segments: [{ text: 'hello world' }],
            durationSeconds: 12.5,
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: { audioUrl: 'https://example.com/a.mp3' },
                }),
            }),
        );

        expect(outcome.invocationType).toBe('audio_transcription');
        // Audio duration is the WHOLE of the usage. No token fields: speech-to-text
        // consumes none, and `inputTokens: 0` reads as a measurement of nothing that a
        // token-priced model would multiply out to exactly $0 — indistinguishable from
        // free. Declaring `audioSeconds` expected is what makes a provider that stops
        // reporting timings price as unknown instead.
        expect(outcome.usage).toEqual({ audioSeconds: 12.5 });
    });

    it('forwards the quality block to the caller when the provider reports one', async () => {
        // The adapter carrying `quality` is only half of it: this envelope is
        // hand-built, so an omission here loses the signals just as completely. A
        // consumer (the lyrics-collect node) reads `output.quality`, and the whole
        // point of the block is that `probableLoop` is filterable — a transcript that
        // collapsed into repetition has to be distinguishable from a clean one without
        // anyone reading the text.
        mockTranscribe.mockResolvedValue({
            text: 'Bye! Bye! Bye!',
            language: 'en',
            segments: [{ text: 'Bye! Bye! Bye!' }],
            durationSeconds: 9,
            quality: {
                score: 0.26,
                avgLogprob: -1.34,
                noSpeechProb: 0.02,
                compressionRatio: 3.37,
                probableLoop: true,
            },
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: { audioUrl: 'https://example.com/a.mp3' },
                }),
            }),
        );

        const output = (outcome.response as { output: Record<string, unknown> }).output;
        expect(output.quality).toEqual({
            score: 0.26,
            avgLogprob: -1.34,
            noSpeechProb: 0.02,
            compressionRatio: 3.37,
            probableLoop: true,
        });
    });

    it('forwards a detected language confidence, for the same two-place reason', async () => {
        // Found exactly as the quality omission was, and the note above is why it should not
        // have been: the adapter copying `languageConfidence` was half of it, and this
        // hand-built envelope had to forward it too. Until it did, the ASR detected the
        // language, logged `confidence=1.000`, and the node still read absent — so the
        // diarization document could only answer with a fabricated 0.0.
        mockTranscribe.mockResolvedValue({
            text: 'all right, here we are',
            language: 'en',
            segments: [{ text: 'all right, here we are' }],
            durationSeconds: 65.016,
            languageConfidence: 0.9999,
            languageDetection: { method: 'whisper_majority_vote', probesUsed: 2 },
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: { audioUrl: 'https://example.com/a.mp3' },
                }),
            }),
        );

        const output = (outcome.response as { output: Record<string, unknown> }).output;
        expect(output.languageConfidence).toBeCloseTo(0.9999);
        expect(output.languageDetection).toEqual({
            method: 'whisper_majority_vote',
            probesUsed: 2,
        });
    });

    it('omits the confidence when the caller supplied the language', async () => {
        // Nothing to be confident ABOUT. Emitting a number here would be the service
        // asserting the caller was right, which is the fabricated 0.0 in reverse.
        mockTranscribe.mockResolvedValue({
            text: 'hi',
            language: 'en',
            segments: [{ text: 'hi' }],
            durationSeconds: 1,
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: { audioUrl: 'https://example.com/a.mp3', language: 'en' },
                }),
            }),
        );

        const output = (outcome.response as { output: Record<string, unknown> }).output;
        expect('languageConfidence' in output).toBe(false);
        expect('languageDetection' in output).toBe(false);
    });

    it('omits quality entirely for a provider that does not report it', async () => {
        // Absent, not null: null would claim the provider measured and found nothing.
        mockTranscribe.mockResolvedValue({
            text: 'hello world',
            language: 'en',
            segments: [{ text: 'hello world' }],
            durationSeconds: 12.5,
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: { audioUrl: 'https://example.com/a.mp3' },
                }),
            }),
        );

        const output = (outcome.response as { output: Record<string, unknown> }).output;
        expect(output).not.toHaveProperty('quality');
    });

    it('throws when the mode requires an audio URL that was not supplied', async () => {
        await expect(
            executeInvocation(
                baseArgs({ request: makeRequest({ mode: 'audio-transcribe', input: {} }) }),
            ),
        ).rejects.toThrow(InvocationInputError);

        expect(mockTranscribe).not.toHaveBeenCalled();
    });

    it('forwards every transcription input the adapters honour', async () => {
        // THE REGRESSION, and it is a wiring bug rather than a logic one: each of these
        // is declared on the request schema and consumed by an adapter, and this call
        // site forwarded only three of them. The two symptoms were different and both
        // misleading.
        //
        // `audioS3Uri` — the internal transport reads the object under its own role and
        // requires it, so a dropped field made the adapter answer "the internal
        // transcription transport needs `audioS3Uri`" about a value the caller had
        // sent. The fault reads as the caller's.
        //
        // `diarize` / `maxSpeakers` — honoured by the fal adapter, unforwarded since
        // diarization was added, so asking for diarization did nothing and the
        // adapter's "requested but not delivered" warning could never fire.
        //
        // `regions` — only a cropping transport honours it, and dropping it would
        // transcribe whole files for a feature whose point is to process only the music.
        mockTranscribe.mockResolvedValue({
            text: 'sung words',
            language: 'en',
            segments: [{ text: 'sung words' }],
            durationSeconds: 4,
        });

        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'audio-transcribe',
                    input: {
                        audioUrl: 'https://example.com/a.wav',
                        audioS3Uri: 's3://bucket/key.wav',
                        regions: [{ startMs: 1000, endMs: 5000 }],
                        language: 'en',
                        translate: true,
                        diarize: true,
                        maxSpeakers: 3,
                    },
                }),
            }),
        );

        expect(mockTranscribe).toHaveBeenCalledTimes(1);
        // The third argument only: the first two are the resolved model and the
        // credentials, and `expect.anything()` does not match an absent credential
        // record — which is the normal case for an IAM-authenticated transport.
        expect(mockTranscribe.mock.calls[0][2]).toEqual({
            audioUrl: 'https://example.com/a.wav',
            audioS3Uri: 's3://bucket/key.wav',
            regions: [{ startMs: 1000, endMs: 5000 }],
            language: 'en',
            translate: true,
            diarize: true,
            maxSpeakers: 3,
        });
    });
});

// ── Audio analysis (async-only) ───────────────────────────────────────

describe('executeInvocation — audio-separate / audio-structure', () => {
    it.each(['audio-separate', 'audio-structure'] as const)(
        'refuses %s inline and says what to do instead',
        async (mode) => {
            // Async-only, refused on the synchronous path — the same treatment
            // `aws-transcribe` gets. Source separation is minutes of GPU wall
            // clock, so a synchronous answer is impossible rather than slow, and
            // a request that dies on API Gateway's 29-second ceiling leaves the
            // caller nothing to read.
            await expect(
                executeInvocation(
                    baseArgs({
                        request: makeRequest({
                            mode,
                            input: { audioUri: 's3://bucket/normalized.wav' },
                        }),
                    }),
                ),
            ).rejects.toThrow(/async=true/);
        },
    );

    it('refuses before touching the model, so nothing is billed', async () => {
        await expect(
            executeInvocation(
                baseArgs({
                    request: makeRequest({
                        mode: 'audio-separate',
                        input: { audioUri: 's3://bucket/normalized.wav' },
                    }),
                }),
            ),
        ).rejects.toThrow(InvocationInputError);
        expect(mockTranscribe).not.toHaveBeenCalled();
    });

    it.each(['audio-separate', 'audio-structure'] as const)(
        'refuses %s even when the internal provider has no credential record',
        async (mode) => {
            // The condition in a real deployment, and the reason the two tests above
            // did not catch this: they let getProvider return a credentialRef, so
            // resolution succeeded and the refusal was reached. In the account there
            // is no `internal` provider record at all — it needs no secret — so
            // credential resolution threw FIRST and the caller got "Provider
            // 'internal' has no credentialRef configured": a message about a missing
            // secret, for a request whose real problem is that it can never be
            // answered inline.
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({
                    providerId: 'internal',
                    providerModelId: 'audio-stub-echo',
                    transport: 'internal-sagemaker',
                }),
            );
            mockGetProvider.mockResolvedValue(undefined);

            await expect(
                executeInvocation(
                    baseArgs({
                        request: makeRequest({
                            mode,
                            input: { audioUri: 's3://bucket/normalized.wav' },
                        }),
                    }),
                ),
            ).rejects.toThrow(/async=true/);
        },
    );

    it('does not demand a stored credential for an IAM-authenticated transport', async () => {
        // Separate from the refusal above: `internal` covers BOTH an OpenAI-compatible
        // HTTP endpoint that does carry a key and an in-account endpoint that never
        // will, so the exemption has to key on the transport. Asserted through a mode
        // that is NOT refused, or the refusal would mask whether the credential gate
        // was even reached.
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({
                providerId: 'internal',
                providerModelId: 'audio-stub-echo',
                transport: 'internal-sagemaker',
            }),
        );
        mockGetProvider.mockResolvedValue(undefined);

        const result = await executeInvocation(
            baseArgs({ request: makeRequest({ mode: 'chat' }) }),
        ).catch((e: unknown) => e);

        expect(result).not.toBeInstanceOf(MissingCredentialsError);
    });
});

// ── AudioShake analysis (async-only) ──────────────────────────────────

describe('executeInvocation — audio-diarize / audio-detect-music / audio-identify-music', () => {
    const MODEL_OF = {
        'audio-diarize': 'diarization',
        'audio-detect-music': 'music_detection',
        'audio-identify-music': 'music_identification',
        // The lyric models: refused as AudioShake tasks, not with the internal
        // aligner's message or batch transcription's.
        'audio-transcribe': 'transcription',
        'audio-align': 'alignment',
    } as const;

    it.each(Object.keys(MODEL_OF) as Array<keyof typeof MODEL_OF>)(
        'refuses %s inline as async-only, naming the fix, before credentials or any provider call',
        async (mode) => {
            // As `audio-separate` on AudioShake: one task, submitted and then polled, so
            // there is no answer to wait for inline. The provider record is deliberately
            // absent, so a refusal that came after credential resolution would read as
            // MissingCredentialsError instead.
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({ providerId: 'audioshake', providerModelId: MODEL_OF[mode] }),
            );
            mockGetProvider.mockResolvedValue(undefined);

            const error = await executeInvocation(
                baseArgs({
                    request: makeRequest({ mode, input: { audioUri: 's3://bucket/normalized.wav' } }),
                }),
            ).catch((e: unknown) => e);

            expect(error).toBeInstanceOf(InvocationInputError);
            expect((error as Error).message).toContain(`mode '${mode}' runs as an AudioShake task`);
            expect((error as Error).message).toMatch(/\?async=true/);
            expect(mockGetProvider).not.toHaveBeenCalled();
            expect(mockTranscribe).not.toHaveBeenCalled();
            expect(mockGenerateText).not.toHaveBeenCalled();
        },
    );
});

// ── Chat requests a model cannot answer (post-deploy QA, 2026-11-19) ──

describe('executeInvocation — chat requests refused with a 422', () => {
    it('refuses a chat with no messages and no prompt as input, not a 500', async () => {
        const error = await executeInvocation(
            baseArgs({ request: makeRequest({ input: {} }) }),
        ).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(InvocationInputError);
        expect((error as Error).message).toMatch(/input\.messages/);
        expect(mockGenerateText).not.toHaveBeenCalled();
    });

    it('refuses chat to a vision model, pointing at /models/vision', async () => {
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({
                providerId: 'internal',
                providerModelId: 'huggingface/onnx-community/swin#default',
                transport: 'internal-lambda',
                inputModalities: ['image'],
                outputModalities: ['labels'],
                capabilities: ['vision'],
            }),
        );
        const error = await executeInvocation(baseArgs()).catch((e: unknown) => e);
        expect((error as Error).name).toBe('CapabilityNotDeclaredError');
        expect((error as { statusCode: number }).statusCode).toBe(422);
        expect((error as Error).message).toMatch(/models\/vision/);
        expect(mockGenerateText).not.toHaveBeenCalled();
    });
});

// ── Self-hosted LLM on SageMaker async (vllm-async) ─────────

describe('executeInvocation — a self-hosted SageMaker LLM', () => {
    it('refuses chat inline, naming async, before credentials or any provider call', async () => {
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({
                providerId: 'internal',
                providerModelId: 'huggingface/Qwen/Qwen2.5-7B-Instruct#default',
                transport: 'internal-sagemaker',
                inputModalities: ['text'],
                outputModalities: ['text'],
            }),
        );
        mockGetProvider.mockResolvedValue(undefined);

        const error = await executeInvocation(baseArgs()).catch((e: unknown) => e);

        expect(error).toBeInstanceOf(InvocationInputError);
        expect((error as Error).message).toMatch(/asynchronous endpoint/);
        expect((error as Error).message).toMatch(/\?async=true/);
        expect(mockGetProvider).not.toHaveBeenCalled();
        expect(mockGenerateText).not.toHaveBeenCalled();
    });
});

// ── Video analysis ────────────────────────────────────────────────────

describe('executeInvocation — video-analyze', () => {
    it('returns text and time-coded segments from Pegasus', async () => {
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({ providerId: 'twelvelabs', providerModelId: 'pegasus1.2' }),
        );
        mockGetProvider.mockResolvedValue({ credentialRef: 'ref' });
        mockInvokePegasus.mockResolvedValue({
            text: 'a cat',
            segments: [{ text: 'a cat' }],
            usage: { promptTokens: 3, completionTokens: 4 },
            passCount: 2,
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: { videoUrl: 'https://example.com/v.mp4' },
                }),
            }),
        );

        expect(outcome.invocationType).toBe('video_analysis');
        expect(outcome.usage).toEqual({ inputTokens: 3, outputTokens: 4 });
        expect((outcome.response.output as Record<string, never>).text).toBe('a cat');
    });

    it('throws when no video reference is present anywhere', async () => {
        mockResolveTarget.mockResolvedValue(makeResolvedModel({ providerId: 'twelvelabs' }));

        await expect(
            executeInvocation(
                baseArgs({ request: makeRequest({ mode: 'video-analyze', input: {} }) }),
            ),
        ).rejects.toThrow(InvocationInputError);

        expect(mockInvokePegasus).not.toHaveBeenCalled();
    });

    it('prefers videoS3Uri and forwards the analysis window to the adapter', async () => {
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({ providerId: 'twelvelabs', providerModelId: 'pegasus1.5' }),
        );
        mockInvokePegasus.mockResolvedValue({
            text: 'ok',
            segments: [],
            usage: { promptTokens: 0, completionTokens: 1 },
            passCount: 1,
            finishReason: 'stop',
        });

        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: {
                        videoS3Uri: 's3://news/clip.mp4',
                        videoUrl: 'https://example.com/other.mp4',
                        analysisStartSec: 5,
                        analysisEndSec: 50,
                        messages: [{ role: 'user', content: 'Summarize' }],
                    },
                }),
            }),
        );

        const sent = mockInvokePegasus.mock.calls[0][0];
        expect(sent.mediaSources[0]).toEqual({ name: 'main', url: 's3://news/clip.mp4', type: 'video' });
        expect(sent.startTime).toBe(5);
        expect(sent.endTime).toBe(50);
    });

    describe('as a provider task (async worker)', () => {
        const request = () =>
            makeRequest({
                mode: 'video-analyze',
                input: {
                    videoS3Uri: 's3://news/clip.mp4',
                    messages: [{ role: 'user', content: 'Summarize' }],
                },
            });

        beforeEach(() => {
            mockResolveTarget.mockResolvedValue(
                makeResolvedModel({ providerId: 'twelvelabs', providerModelId: 'pegasus1.5' }),
            );
        });

        it('submits on the first pickup and signals pending without recording anything', async () => {
            mockSubmitPegasusTask.mockResolvedValue({ taskId: 'task-9', status: 'pending', passCount: 1 });

            const error = await executeInvocation(
                baseArgs({
                    request: request(),
                    mode: 'async',
                    providerTask: { handles: [], idempotencyKey: 'job-1' },
                }),
            ).catch((e: unknown) => e);

            expect(error).toBeInstanceOf(ProviderTaskPendingSignal);
            expect((error as InstanceType<typeof ProviderTaskPendingSignal>).handles[0]).toMatchObject({
                invocationArn: 'task-9',
                status: 'InProgress',
            });
            expect(mockSubmitPegasusTask.mock.calls[0][1]).toBe('job-1');
            expect(mockInvokePegasus).not.toHaveBeenCalled();
        });

        it('polls the recorded task and finishes the invocation when it is ready', async () => {
            mockGetPegasusTask.mockResolvedValue({
                taskId: 'task-9',
                status: 'ready',
                result: {
                    text: '',
                    segments: [{ startSeconds: 0, endSeconds: 9, definitionName: 'story', fields: {} }],
                    usage: { promptTokens: 0, completionTokens: 12, totalTokens: 12 },
                    passCount: 1,
                    finishReason: 'stop',
                    raw: {},
                },
            });

            const outcome = await executeInvocation(
                baseArgs({
                    request: request(),
                    mode: 'async',
                    providerTask: {
                        handles: [
                            {
                                itemIndex: 0,
                                itemId: 'video',
                                invocationArn: 'task-9',
                                outputS3Uri: 'twelvelabs-analyze:general',
                                status: 'InProgress',
                            },
                        ],
                        idempotencyKey: 'job-1',
                    },
                }),
            );

            expect(mockSubmitPegasusTask).not.toHaveBeenCalled();
            expect(outcome.invocationType).toBe('video_analysis');
            const diagnostics = outcome.response.diagnostics as Record<string, unknown>;
            expect(diagnostics.providerTaskId).toBe('task-9');
            expect((outcome.response.output as { segments: unknown[] }).segments).toHaveLength(1);
        });

        it('keeps signalling pending while the task runs', async () => {
            mockGetPegasusTask.mockResolvedValue({ taskId: 'task-9', status: 'processing' });
            const handle = {
                itemIndex: 0,
                itemId: 'video',
                invocationArn: 'task-9',
                outputS3Uri: 'twelvelabs-analyze:general',
                status: 'InProgress' as const,
            };
            await expect(
                executeInvocation(
                    baseArgs({
                        request: request(),
                        mode: 'async',
                        providerTask: { handles: [handle], idempotencyKey: 'job-1' },
                    }),
                ),
            ).rejects.toBeInstanceOf(ProviderTaskPendingSignal);
        });

        it('fails non-retryably with the provider reason when the task failed', async () => {
            mockGetPegasusTask.mockResolvedValue({
                taskId: 'task-9',
                status: 'failed',
                failureMessage: 'reached max_tokens',
            });
            await expect(
                executeInvocation(
                    baseArgs({
                        request: request(),
                        mode: 'async',
                        providerTask: {
                            handles: [
                                {
                                    itemIndex: 0,
                                    itemId: 'video',
                                    invocationArn: 'task-9',
                                    outputS3Uri: '',
                                    status: 'InProgress',
                                },
                            ],
                            idempotencyKey: 'job-1',
                        },
                    }),
                ),
            ).rejects.toMatchObject({ code: 'PEGASUS_TASK_FAILED', retryable: false });
        });
    });

    it('does not drive a non-TwelveLabs model as a TwelveLabs task', async () => {
        // An alias re-pointed between enqueue and execution, at a model that is not a
        // Pegasus destination at all. It used to be sent to the TwelveLabs SaaS
        // adapter, which answered "TwelveLabs API key is not configured" — a
        // misleading refusal for a model that has nothing to do with TwelveLabs.
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({ providerId: 'fal', providerModelId: 'some-video-model' }),
        );
        await expect(
            executeInvocation(
                baseArgs({
                    request: makeRequest({
                        mode: 'video-analyze',
                        input: { videoS3Uri: 's3://news/clip.mp4', messages: [{ role: 'user', content: 'x' }] },
                    }),
                    mode: 'async',
                    providerTask: { handles: [], idempotencyKey: 'job-1' },
                }),
            ),
        ).rejects.toThrow(/needs a TwelveLabs Pegasus destination/);
        expect(mockSubmitPegasusTask).not.toHaveBeenCalled();
        expect(mockGetPegasusTask).not.toHaveBeenCalled();
        expect(mockInvokePegasus).not.toHaveBeenCalled();
    });

    it('does not route a TwelveLabs EMBEDDING model into video analysis', async () => {
        mockResolveTarget.mockResolvedValue(
            makeResolvedModel({
                providerId: 'twelvelabs',
                providerModelId: 'marengo3.5',
                outputModalities: ['embedding'],
            }),
        );
        await executeInvocation(baseArgs()).catch(() => undefined);
        expect(mockInvokePegasus).not.toHaveBeenCalled();
        expect(mockSubmitPegasusTask).not.toHaveBeenCalled();
    });
});

// ── Pegasus on Amazon Bedrock ─────────────────────────────────────────

describe('executeInvocation — Pegasus on Amazon Bedrock', () => {
    const bedrockPegasus = () =>
        makeResolvedModel({
            providerId: 'bedrock',
            providerModelId: 'twelvelabs.pegasus-1-5-v1:0',
            inputModalities: ['TEXT', 'VIDEO'],
            outputModalities: ['TEXT'],
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
        });
    const answer = (overrides: Record<string, unknown> = {}) => ({
        text: 'A market update.',
        segments: [],
        usage: { promptTokens: 420, completionTokens: 111, totalTokens: 531 },
        passCount: 1,
        finishReason: 'stop',
        raw: {},
        invokedModelId: 'us.twelvelabs.pegasus-1-5-v1:0',
        inferenceRoute: 'geo',
        inputTokensMeasured: true,
        outputTokensMeasured: true,
        ...overrides,
    });

    beforeEach(() => {
        process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID = '111122223333';
    });

    it('takes the Bedrock transport, streamed, against the worker deadline', async () => {
        mockResolveTarget.mockResolvedValue(bedrockPegasus());
        mockInvokeBedrockPegasus.mockResolvedValue(answer());
        const deadlineAt = Date.now() + 600_000;

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: {
                        videoS3Uri: 's3://m2-dev-derived/proxy.mp4',
                        mediaDurationSec: 1432.5,
                        messages: [{ role: 'user', content: 'Summarize' }],
                    },
                }),
                mode: 'async',
                providerTask: { handles: [], idempotencyKey: 'job-1' },
                deadlineAt,
            }),
        );

        expect(mockInvokeBedrockPegasus).toHaveBeenCalledWith(
            expect.objectContaining({
                stream: true,
                deadlineAt,
                bucketOwner: '111122223333',
                mediaDurationSec: 1432.5,
                request: expect.objectContaining({
                    prompt: 'Summarize',
                    mediaSources: [{ name: 'main', url: 's3://m2-dev-derived/proxy.mp4', type: 'video' }],
                }),
            }),
        );
        // Never the TwelveLabs SaaS adapter, inline or as a task.
        expect(mockInvokePegasus).not.toHaveBeenCalled();
        expect(mockSubmitPegasusTask).not.toHaveBeenCalled();
        expect(outcome.invocationType).toBe('video_analysis');
        // Billed per video second (one pass here) plus output tokens.
        expect(outcome.usage).toEqual({ inputTokens: 420, outputTokens: 111, videoSeconds: 1432.5 });
        expect(mockCalculateCost).toHaveBeenCalledWith(expect.anything(), outcome.usage, {
            expected: ['videoSeconds', 'outputTokens'],
        });
        const diagnostics = outcome.response.diagnostics as Record<string, unknown>;
        expect(diagnostics.inferenceProfileId).toBe('us.twelvelabs.pegasus-1-5-v1:0');
        expect(diagnostics.inferenceRoute).toBe('geo');
    });

    it('multiplies the video seconds by the passes billed', async () => {
        mockResolveTarget.mockResolvedValue(bedrockPegasus());
        mockInvokeBedrockPegasus.mockResolvedValue(answer({ passCount: 3 }));

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: {
                        videoS3Uri: 's3://m2-dev-derived/proxy.mp4',
                        analysisStartSec: 60,
                        analysisEndSec: 660,
                        messages: [{ role: 'user', content: 'x' }],
                    },
                }),
                mode: 'async',
            }),
        );
        expect(outcome.usage.videoSeconds).toBe(1800);
    });

    it('leaves unmeasured quantities absent rather than zero', async () => {
        mockResolveTarget.mockResolvedValue(bedrockPegasus());
        mockInvokeBedrockPegasus.mockResolvedValue(
            answer({ inputTokensMeasured: false, outputTokensMeasured: false }),
        );

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: { videoS3Uri: 's3://b/k.mp4', messages: [{ role: 'user', content: 'x' }] },
                }),
            }),
        );
        expect(outcome.usage).toEqual({});
    });

    it('runs a synchronous call against the API Gateway budget, not streamed', async () => {
        mockResolveTarget.mockResolvedValue(bedrockPegasus());
        mockInvokeBedrockPegasus.mockResolvedValue(answer());
        const before = Date.now();

        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'video-analyze',
                    input: { videoS3Uri: 's3://b/k.mp4', messages: [{ role: 'user', content: 'x' }] },
                }),
            }),
        );
        const call = mockInvokeBedrockPegasus.mock.calls[0][0] as { stream: boolean; deadlineAt: number };
        expect(call.stream).toBe(false);
        expect(call.deadlineAt - before).toBeGreaterThan(20_000);
        expect(call.deadlineAt - before).toBeLessThan(29_000);
    });

    it('routes a Bedrock Pegasus to video analysis even without mode video-analyze', async () => {
        // The chat path would send it through Converse, which cannot carry a video.
        mockResolveTarget.mockResolvedValue(bedrockPegasus());
        mockInvokeBedrockPegasus.mockResolvedValue(answer());

        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'chat',
                    input: { videoS3Uri: 's3://b/k.mp4', messages: [{ role: 'user', content: 'x' }] },
                }),
            }),
        );
        expect(mockInvokeBedrockPegasus).toHaveBeenCalled();
        expect(mockGenerateText).not.toHaveBeenCalled();
    });
});

// ── Image processing ──────────────────────────────────────────────────

describe('executeInvocation — image-process', () => {
    it('returns the raw provider payload and bills the images it produced', async () => {
        mockBedrockSend.mockResolvedValue({
            body: new TextEncoder().encode(JSON.stringify({ images: ['b64'] })),
        });

        const outcome = await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'image-process',
                    input: { messages: [{ role: 'user', content: '{"image":"b64"}' }] },
                }),
            }),
        );

        expect(outcome.invocationType).toBe('image_process');
        // Images, not tokens. An image model bills per image (and sometimes per
        // megapixel or step); recording zero tokens would let a token-priced card
        // multiply out to $0 and read as free rather than as unpriced.
        expect(outcome.usage).toEqual({ images: 1 });
        expect((outcome.response.output as Record<string, never>).raw).toEqual({
            images: ['b64'],
        });
    });

    const STABILITY = 'stability.stable-image-remove-background-v1:0';

    async function invokedModelId(model: Record<string, unknown>): Promise<string> {
        mockResolveTarget.mockResolvedValue(makeResolvedModel(model));
        mockBedrockSend.mockResolvedValue({
            body: new TextEncoder().encode(JSON.stringify({ images: ['b64'] })),
        });
        await executeInvocation(
            baseArgs({
                request: makeRequest({
                    mode: 'image-process',
                    input: { messages: [{ role: 'user', content: '{"image":"b64"}' }] },
                }),
            }),
        );
        const command = mockBedrockSend.mock.calls.at(-1)?.[0] as { input: { modelId: string } };
        return command.input.modelId;
    }

    it('invokes Stability through the US profile from a US Region', async () => {
        expect(await invokedModelId({ providerModelId: STABILITY, region: 'us-east-1' })).toBe(
            `us.${STABILITY}`,
        );
    });

    it('invokes Stability through the EU profile from an EU Region', async () => {
        // The hard-coded `us.` prefix sent EU deployments to a profile that does
        // not exist from eu-west-1.
        expect(await invokedModelId({ providerModelId: STABILITY, region: 'eu-west-1' })).toBe(
            `eu.${STABILITY}`,
        );
    });

    it('prefers the geographic profile discovered for the Region', async () => {
        // Tokyo derives `apac.`; the discovered in-country `jp.` profile wins.
        expect(
            await invokedModelId({
                providerModelId: STABILITY,
                region: 'ap-northeast-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
                geoInferenceProfileId: `jp.${STABILITY}`,
                globalInferenceProfileId: `global.${STABILITY}`,
                inferenceProfileRegion: 'ap-northeast-1',
            }),
        ).toBe(`jp.${STABILITY}`);
    });
});

// ── Failure contract ──────────────────────────────────────────────────

describe('executeInvocation — failure contract', () => {
    it('throws for a removed model instead of returning a 410', async () => {
        mockResolveTarget.mockResolvedValue(makeResolvedModel({ status: 'removed' }));

        await expect(executeInvocation(baseArgs())).rejects.toThrow(ModelRemovedError);
    });

    it('throws when a key-based provider has no credentialRef', async () => {
        mockResolveTarget.mockResolvedValue(makeResolvedModel({ providerId: 'fireworks' }));
        mockGetProvider.mockResolvedValue({ credentialRef: '' });

        await expect(executeInvocation(baseArgs())).rejects.toThrow(MissingCredentialsError);
    });

    it('does NOT publish a failure event — that is the caller\u2019s job', async () => {
        // The worker must pair ModelInvocationFailed with ModelJobCompleted. If
        // the pipeline announced the failure itself, the worker's publish would
        // be a duplicate and consumers would double-count the failure.
        mockResolveTarget.mockResolvedValue(makeResolvedModel({ status: 'removed' }));

        await expect(executeInvocation(baseArgs())).rejects.toThrow();
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('does not write an invocation record for a failed invocation', async () => {
        mockResolveTarget.mockResolvedValue(makeResolvedModel({ status: 'removed' }));

        await expect(executeInvocation(baseArgs())).rejects.toThrow();
        expect(mockWriteInvocationRecord).not.toHaveBeenCalled();
    });

    it('propagates a policy refusal untouched', async () => {
        const refusal = Object.assign(new Error('MODEL_NOT_ALLOWED'), {
            name: 'ForbiddenError',
            code: 'MODEL_NOT_ALLOWED',
        });
        mockValidateModelPolicy.mockImplementation(() => {
            throw refusal;
        });

        await expect(executeInvocation(baseArgs())).rejects.toBe(refusal);
        expect(mockGenerateText).not.toHaveBeenCalled();
    });
});

// ── Reference description ─────────────────────────────────────────────

describe('describeModelReference', () => {
    it('names an alias reference so a pre-resolution failure is attributable', () => {
        // A failure can happen before resolution, when the reference as supplied
        // is the only identifier that exists to publish.
        expect(describeModelReference({ aliasId: 'a-1' } as never)).toEqual({
            refLabel: 'model',
            reqAliasId: 'a-1',
        });
    });

    it('treats a bare string as an alias id but a provider path as not one', () => {
        expect(describeModelReference('my-alias' as never).reqAliasId).toBe('my-alias');
        expect(describeModelReference('bedrock/some.model' as never).reqAliasId).toBeNull();
    });
});
