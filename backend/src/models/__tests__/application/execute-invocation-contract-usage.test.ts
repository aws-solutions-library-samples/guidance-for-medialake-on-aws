/**
 * ML-022: a contracted chat call bills its cache tokens.
 *
 * The plain `generateText` path already priced cache-read and cache-write tokens
 * at their own rates; the output-contract path took only the prompt and completion
 * counts from `executeWithContract`, so every cached contracted prompt was billed
 * as if nothing had been cached. This drives the contract branch of the pipeline
 * with the executor's real result shape and asserts what reaches the calculator.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockResolveTarget = vi.fn();
const mockCalculateCost = vi.fn();
const mockExecuteWithContract = vi.fn();
const mockResolvePrompt = vi.fn();
const mockApplyGates = vi.fn();

vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: () => 'model',
}));
vi.mock('../../domain/policy-checker.js', () => ({ validateModelPolicy: vi.fn() }));
vi.mock('../../domain/cost-calculator.js', () => ({
    calculateCost: (...args: unknown[]) => mockCalculateCost(...args),
}));
vi.mock('../../domain/destination-profile.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/destination-profile.js')>()),
    applyGates: (...args: unknown[]) => mockApplyGates(...args),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: vi.fn().mockResolvedValue(null),
    getProvider: vi.fn().mockResolvedValue({ credentialRef: 'ref' }),
}));
vi.mock('../../infra/provider-adapters.js', () => ({
    toAiSdkModel: vi.fn().mockReturnValue({ modelId: 'sdk' }),
    withCallerSampling: (model: unknown) => model,
}));
vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: vi.fn().mockResolvedValue({ credentials: { apiKey: 'k' } }),
}));
vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
}));
vi.mock('../../infra/contract-executor.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/contract-executor.js')>()),
    executeWithContract: (...args: unknown[]) => mockExecuteWithContract(...args),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
        debug = vi.fn();
    },
}));

const { executeInvocation } = await import('../../application/execute-invocation.js');
const { normalizeCompileResult } = await import('../../domain/prompt-ir.js');
type ContractExecutionResult = import('../../infra/contract-executor.js').ContractExecutionResult;

const schema = { type: 'object', properties: { answer: { type: 'string' } } };

function compiled() {
    return normalizeCompileResult({
        promptId: 'p-1',
        version: '1.0.0',
        name: 'Prompt',
        slug: 'prompt',
        produces: 'json',
        needs: { inputModalities: ['text'], jsonOutput: true } as never,
        output: { resolvedSchema: schema, strict: false },
    });
}

function contractResult(usage: ContractExecutionResult['usage']): ContractExecutionResult {
    return {
        object: { answer: 'yes' },
        text: '{"answer":"yes"}',
        usage,
        finishReason: 'stop',
        enforcementApplied: 'post_hoc_validate',
        violations: [],
        attempts: 1,
        toolCalls: [],
    };
}

function args() {
    return {
        request: {
            model: 'my-model',
            mode: 'chat',
            stream: false,
            prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1' } },
            input: {},
            metadata: {},
        } as never,
        ctx: { tenantId: 'test-tenant', userId: 'u', correlationId: 'c' },
        caller: { sourceService: 'pipeline-node' },
        invocationId: 'inv-1',
        mode: 'sync' as const,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockResolveTarget.mockResolvedValue({
        modelId: 'my-model',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-5-sonnet',
        region: 'us-east-1',
        capabilities: ['chat'],
        inputModalities: ['text'],
        outputModalities: ['text'],
        status: 'active',
        metadata: {},
    });
    mockCalculateCost.mockReturnValue({ totalCost: 0.01, currency: 'USD' });
    mockResolvePrompt.mockResolvedValue(compiled());
    mockApplyGates.mockReturnValue({
        enforcement: { mode: 'post_hoc_validate' },
        fit: {
            verdict: 'works',
            adaptations: [],
            warnings: [],
            settings: {},
            droppedSettings: [],
            useCacheBoundaries: false,
            nativeStructuredOutput: false,
        },
    });
});

describe('executeInvocation — contracted chat usage (ML-022)', () => {
    it('prices the cache tokens the contract executor reported', async () => {
        mockExecuteWithContract.mockResolvedValue(
            contractResult({
                promptTokens: 100,
                completionTokens: 50,
                totalTokens: 2450,
                cacheReadTokens: 2000,
                cacheWriteTokens: 300,
            }),
        );

        const outcome = await executeInvocation(args());

        expect(mockExecuteWithContract).toHaveBeenCalledOnce();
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

    it('declares no cache unit when the provider reported none', async () => {
        mockExecuteWithContract.mockResolvedValue(
            contractResult({ promptTokens: 10, completionTokens: 5, totalTokens: 15 }),
        );

        const outcome = await executeInvocation(args());

        expect(outcome.usage).toEqual({ inputTokens: 10, outputTokens: 5 });
        expect(mockCalculateCost).toHaveBeenCalledWith(
            expect.anything(),
            { inputTokens: 10, outputTokens: 5 },
            { expected: ['inputTokens', 'outputTokens'] },
        );
    });
});
