/**
 * POST /models/estimate — expected cost from the catalog rates.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

const mockResolvePrompt = vi.fn();
const mockResolveTarget = vi.fn();

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
}));
vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/catalog-resolver.js')>()),
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
}));

const { estimate, expectedUsage } = await import('../../api/routes/estimate.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1', permissions: [] } as unknown as RequestContext;
const event = (body: unknown) => ({ body: JSON.stringify(body), headers: {} }) as unknown as APIGatewayProxyEvent;

const model = {
    modelId: 'm',
    providerId: 'bedrock',
    providerModelId: 'anthropic.claude-sonnet',
    region: 'us-east-1',
    status: 'active',
    capabilities: ['chat'],
    inputModalities: ['text'],
    outputModalities: ['text'],
    supportsStreaming: true,
    metadata: { pricing: { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015, currency: 'USD' } },
};

beforeEach(() => vi.clearAllMocks());

describe('expectedUsage', () => {
    it('prices every given quantity and scales tokens by the pass count', () => {
        expect(expectedUsage({ inputTokens: 100, outputTokens: 50, videoSeconds: 30 }, 3)).toEqual({
            usage: { inputTokens: 300, outputTokens: 150, videoSeconds: 30 },
            expected: ['inputTokens', 'outputTokens', 'videoSeconds'],
        });
    });
});

describe('POST /models/estimate', () => {
    it('takes the input tokens from the compile estimate when the caller gives none', async () => {
        mockResolveTarget.mockResolvedValue(model);
        mockResolvePrompt.mockResolvedValue(
            normalizeCompileResult({
                promptId: 'p-1',
                version: '1.0.0',
                ir: { messages: [] },
                needs: { inputModalities: ['text'], mediaByPurpose: {}, jsonOutput: false, passCount: 2 },
                estimatedTokens: 1000,
            } as never),
        );

        const res = await estimate(
            event({
                model: 'default-text',
                prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1' }, variables: {} },
                usage: { outputTokens: 500 },
            }),
            ctx,
            {},
        );

        expect(res.statusCode).toBe(200);
        const data = JSON.parse(res.body).data;
        expect(data.passCount).toBe(2);
        expect(data.usage).toEqual({ outputTokens: 1000, inputTokens: 2000 });
        // 2000 × 0.003/1k + 1000 × 0.015/1k
        expect(data.cost.totalCost).toBeCloseTo(0.021, 6);
        expect(data.prompt).toEqual({ promptId: 'p-1', version: '1.0.0' });
    });

    it('answers an unknown cost, never zero, for a model with no rate', async () => {
        mockResolveTarget.mockResolvedValue({ ...model, metadata: {} });
        const res = await estimate(event({ model: 'x', usage: { inputTokens: 10 } }), ctx, {});
        const data = JSON.parse(res.body).data;
        expect(data.cost.totalCost).toBeNull();
        expect(data.cost.reason).toBe('PRICING_UNAVAILABLE');
        expect(mockResolvePrompt).not.toHaveBeenCalled();
    });

    it('rejects a negative quantity', async () => {
        const res = await estimate(event({ model: 'x', usage: { inputTokens: -1 } }), ctx, {});
        expect(res.statusCode).toBe(422);
    });
});
