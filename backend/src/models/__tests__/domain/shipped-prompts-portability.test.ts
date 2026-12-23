/**
 * Every shipped prompt fits the default target of the built-in alias it recommends.
 * No live model call: the compile side is the generated fixture
 * (`tools/gen_shipped_prompt_needs.py`, held current by a Python test) and the model
 * side is the Bedrock family table the catalog sync stamps on every row.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { bedrockCapabilities } from '../../domain/bedrock-capabilities.js';
import { buildDestinationProfile, checkNeedsGate, GateError } from '../../domain/destination-profile.js';
import type { ResolvedModel } from '../../domain/models.js';
import { checkFit } from '../../domain/prompt-fit.js';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

interface Fixture {
    aliases: Record<string, { capability: string; targets: Record<string, string> }>;
    prompts: Record<
        string,
        {
            version: string;
            promptType: string;
            produces: string;
            recommended: { alias?: string | null } | null;
            needs: Record<string, unknown>;
            settings: Record<string, unknown>;
            strict: boolean;
        }
    >;
}

const fixture = JSON.parse(
    readFileSync(new URL('../fixtures/shipped-prompt-needs.json', import.meta.url), 'utf8'),
) as Fixture;

/** What Bedrock's listing says each default target takes and gives. */
const MODALITIES: Record<string, { input: string[]; output: string[] }> = {
    'anthropic.claude-sonnet-5-5': { input: ['TEXT', 'IMAGE'], output: ['TEXT'] },
    'twelvelabs.pegasus-1-2-v1:0': { input: ['TEXT', 'VIDEO'], output: ['TEXT'] },
    'amazon.nova-canvas-v1:0': { input: ['TEXT', 'IMAGE'], output: ['IMAGE'] },
    'amazon.nova-reel-v1:1': { input: ['TEXT', 'IMAGE'], output: ['VIDEO'] },
    'amazon.nova-sonic-v1:0': { input: ['SPEECH', 'TEXT'], output: ['SPEECH', 'TEXT'] },
};

function targetModel(aliasId: string): ResolvedModel {
    const alias = fixture.aliases[aliasId];
    if (!alias) throw new Error(`no built-in alias ${aliasId}`);
    const providerModelId = alias.targets['*'];
    const modalities = MODALITIES[providerModelId];
    if (!modalities) throw new Error(`add ${providerModelId} to MODALITIES`);
    const declared = bedrockCapabilities(providerModelId);
    return {
        modelId: aliasId,
        providerId: 'bedrock',
        providerModelId,
        region: 'us-east-1',
        status: 'active',
        capabilities: [alias.capability],
        inputModalities: modalities.input,
        outputModalities: modalities.output,
        supportsStreaming: true,
        source: { kind: 'alias', aliasId, routeIndex: 0 },
        metadata: declared ? { family: declared.family, capabilities: declared.capabilities } : {},
    } as unknown as ResolvedModel;
}

describe('shipped prompts run on their recommended built-in alias', () => {
    const entries = Object.entries(fixture.prompts);

    it('covers every maintained shipped prompt and every target has a declared family', () => {
        expect(entries.length).toBeGreaterThanOrEqual(12);
        for (const alias of Object.values(fixture.aliases)) {
            expect(bedrockCapabilities(alias.targets['*']), alias.targets['*']).toBeDefined();
        }
    });

    it.each(entries)('%s', (_slug, prompt) => {
        const aliasId = prompt.recommended?.alias;
        expect(aliasId, 'a shipped prompt recommends a built-in alias').toBeTruthy();
        const model = targetModel(aliasId!);
        const compiled = normalizeCompileResult({
            promptId: _slug,
            version: prompt.version,
            promptType: prompt.promptType,
            produces: prompt.produces,
            ir: { messages: [] },
            needs: prompt.needs,
            settings: prompt.settings,
            output: prompt.needs.jsonOutput ? { resolvedSchema: { type: 'object' }, strict: prompt.strict } : null,
        } as never);

        let gated: string | null = null;
        try {
            checkNeedsGate(compiled.needs, buildDestinationProfile(model));
        } catch (error) {
            if (!(error instanceof GateError)) throw error;
            gated = error.message;
        }
        expect(gated, `${_slug} on ${model.providerModelId}`).toBeNull();

        const fit = checkFit(compiled, model, {
            maxPassCount: 10,
            suppliedMediaByPurpose: compiled.needs.mediaByPurpose,
            recommendedFamily: model.metadata?.family ?? null,
        });
        expect(fit.verdict, `${_slug} on ${model.providerModelId}: ${fit.reason ?? ''}`).not.toBe('cannot_run');
    });
});
