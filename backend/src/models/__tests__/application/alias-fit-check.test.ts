/**
 * An alias change is fit-checked against everything that follows it.
 */
import { describe, expect, it, vi } from 'vitest';
import type { ResolvedModel } from '../../domain/models.js';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';
import { checkAliasFollowers, FOLLOWER_CAP } from '../../application/alias-fit-check.js';

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        info() {}
        warn() {}
        error() {}
    },
}));

const textModel = {
    modelId: 'm',
    providerId: 'bedrock',
    providerModelId: 'text-only',
    region: 'us-east-1',
    status: 'active',
    capabilities: ['chat'],
    inputModalities: ['TEXT'],
    outputModalities: ['TEXT'],
    supportsStreaming: true,
    metadata: { capabilities: { structuredOutput: true, settings: ['temperature', 'maxTokens'], mediaInputs: [] } },
} as unknown as ResolvedModel;
const visionModel = { ...textModel, providerModelId: 'vision', inputModalities: ['TEXT', 'IMAGE'], metadata: { capabilities: { structuredOutput: true, settings: ['temperature'], mediaInputs: [{ purpose: 'source', type: 'image', min: 0, max: 4 }] } } } as unknown as ResolvedModel;

const compiledFor = (promptId: string) =>
    normalizeCompileResult({
        promptId,
        version: '1.0.0',
        produces: 'json',
        ir: { messages: [{ role: 'user', parts: promptId === 'vision-prompt' ? [{ type: 'image', name: 'photo', purpose: 'source', ref: { kind: 'asset', assetId: 'a' } }] : [{ type: 'text', text: 'x' }] }] },
        needs: promptId === 'vision-prompt'
            ? { inputModalities: ['text', 'image'], mediaByPurpose: { source: 1 }, jsonOutput: true, passCount: 1 }
            : { inputModalities: ['text'], mediaByPurpose: {}, jsonOutput: true, passCount: 1 },
        settings: { temperature: 0.1, maxTokens: 100 },
        output: { resolvedSchema: { type: 'object' }, strict: false },
    } as never);

const alias = {
    aliasId: 'default-vision',
    tenantId: 't-1',
    routes: [
        { target: { providerId: 'bedrock' as const, providerModelId: 'text-only' }, enabled: true },
        { target: { providerId: 'bedrock' as const, providerModelId: 'vision' }, enabled: true },
        { target: { providerId: 'bedrock' as const, providerModelId: 'off' }, enabled: false },
    ],
};

describe('checkAliasFollowers', () => {
    it('classifies every follower against every enabled route and counts cannot_run', async () => {
        const result = await checkAliasFollowers(alias, {
            followers: async () => ({
                prompts: [{ promptId: 'vision-prompt', version: '1.0.0' }],
                bindings: [{ promptId: 'text-prompt', pipelineId: 'pipe', nodeId: 'n1', range: '^1' }],
            }),
            compile: async (ref) => compiledFor(ref.promptRef!.promptId),
            hydrate: async (route) => (route.target.providerModelId === 'vision' ? visionModel : textModel),
        });

        expect(result.followers).toBe(2);
        expect(result.checked).toBe(2);
        expect(result.unchecked).toBe(0);
        expect(result.cannotRun).toBe(1);
        const [prompt, binding] = result.verdicts;
        expect(prompt.kind).toBe('prompt');
        expect(prompt.routes.map((r) => [r.providerModelId, r.verdict])).toEqual([
            ['text-only', 'cannot_run'],
            ['vision', 'works_with_adaptations'],
        ]);
        expect(prompt.routes[0].reason).toMatch(/cannot/i);
        expect(binding).toMatchObject({ kind: 'binding', pipelineId: 'pipe', nodeId: 'n1', promptVersion: '1.0.0' });
        expect(binding.routes.every((r) => r.verdict !== 'cannot_run')).toBe(true);
    });

    it('reports followers past the cap and uncompilable prompts as unchecked, never skipped', async () => {
        const many = Array.from({ length: FOLLOWER_CAP + 2 }, (_, i) => ({ promptId: `p-${i}` }));
        const result = await checkAliasFollowers(alias, {
            followers: async () => ({ prompts: many, bindings: [] }),
            compile: async (ref) => {
                if (ref.promptRef!.promptId === 'p-0') throw new Error('gone');
                return compiledFor(ref.promptRef!.promptId);
            },
            hydrate: async () => textModel,
        });
        expect(result.unchecked).toBe(2);
        expect(result.verdicts[0].routes[0]).toMatchObject({ verdict: 'unchecked', reason: 'could not compile: gone' });
        expect(result.verdicts.at(-1)!.routes[0].verdict).toBe('unchecked');
    });
});
