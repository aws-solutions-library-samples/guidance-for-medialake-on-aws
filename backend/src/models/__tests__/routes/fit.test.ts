/**
 * POST /models/fit — the fit check without the call.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

const mockResolvePrompt = vi.fn();
const mockResolveTarget = vi.fn();

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
    PromptNotFoundError: class PromptNotFoundError extends Error {
        code = 'PROMPT_NOT_FOUND';
        statusCode = 400;
        constructor(name: string) {
            super(`Prompt not found: ${name}`);
            this.name = 'PromptNotFoundError';
        }
    },
}));
vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/catalog-resolver.js')>()),
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        info() {}
        warn() {}
        error() {}
        debug() {}
    },
}));

const { fit } = await import('../../api/routes/fit.js');

const ctx = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
    permissions: ['models:read', 'prompts:execute'],
} as unknown as RequestContext;

function event(body: unknown): APIGatewayProxyEvent {
    return { body: JSON.stringify(body), headers: {} } as unknown as APIGatewayProxyEvent;
}

function model(overrides: Record<string, unknown> = {}) {
    return {
        modelId: 'default-vision',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-sonnet',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['chat'],
        inputModalities: ['text', 'image'],
        outputModalities: ['text'],
        supportsStreaming: true,
        source: { kind: 'alias', aliasId: 'default-vision', routeIndex: 0 },
        metadata: {
            family: 'claude',
            capabilities: {
                structuredOutput: true,
                settings: ['temperature', 'maxTokens'],
                mediaInputs: [{ purpose: 'context', type: 'image', min: 0, max: 20 }],
            },
        },
        ...overrides,
    };
}

function compiled(overrides: Record<string, unknown> = {}) {
    return normalizeCompileResult({
        promptId: 'p-1',
        version: '1.2.0',
        ir: { messages: [{ role: 'user', parts: [{ type: 'text', text: 'Describe' }] }] },
        needs: { inputModalities: ['text'], mediaByPurpose: {}, jsonOutput: false, passCount: 1 },
        settings: { temperature: 0.2, topP: 0.9 },
        ...overrides,
    } as never);
}

const body = {
    prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1' }, variables: {} },
    model: 'default-vision',
};

beforeEach(() => {
    vi.clearAllMocks();
});

describe('POST /models/fit', () => {
    it('answers the verdict, adaptations and dropped settings without invoking', async () => {
        mockResolvePrompt.mockResolvedValue(compiled());
        mockResolveTarget.mockResolvedValue(model());

        const res = await fit(event(body), ctx, {});

        expect(res.statusCode).toBe(200);
        const data = JSON.parse(res.body).data;
        expect(data.verdict).toBe('works_with_adaptations');
        expect(data.droppedSettings).toEqual(['topP']);
        expect(data.model).toEqual({
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-sonnet',
            aliasId: 'default-vision',
        });
        expect(data.prompt).toEqual({ promptId: 'p-1', version: '1.2.0', draft: false });
        // The person asking is forwarded on the compile (a draft needs their permission).
        expect(mockResolvePrompt.mock.calls[0][1]).toMatchObject({
            tenantId: 't-1',
            onBehalfOf: { userId: 'u-1', permissions: ['models:read', 'prompts:execute'] },
        });
    });

    it('reports a needs-gate refusal as cannot_run with the gate message, as a 200', async () => {
        mockResolvePrompt.mockResolvedValue(
            compiled({ needs: { inputModalities: ['text', 'video'], mediaByPurpose: { source: 1 }, jsonOutput: false, passCount: 1 } }),
        );
        mockResolveTarget.mockResolvedValue(model());

        const res = await fit(event(body), ctx, {});

        expect(res.statusCode).toBe(200);
        const data = JSON.parse(res.body).data;
        expect(data.verdict).toBe('cannot_run');
        expect(data.reason).toMatch(/video/i);
    });

    it('rejects a body that names neither a prompt nor a model', async () => {
        const res = await fit(event({ model: 'x' }), ctx, {});
        expect(res.statusCode).toBe(422);
        expect(mockResolvePrompt).not.toHaveBeenCalled();
    });

    it('maps an unknown prompt to the resolver error', async () => {
        const { PromptNotFoundError } = await import('../../infra/prompt-resolver.js');
        mockResolvePrompt.mockRejectedValue(new PromptNotFoundError('p-1', 'latest'));
        mockResolveTarget.mockResolvedValue(model());

        const res = await fit(event(body), ctx, {});
        expect(res.statusCode).toBe(400);
        expect(JSON.parse(res.body).error.code).toBe('PROMPT_NOT_FOUND');
    });
});
