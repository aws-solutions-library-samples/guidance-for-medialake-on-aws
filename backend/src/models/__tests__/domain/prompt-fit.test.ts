/**
 * Table-driven tests for the fit check, one per row of design §9a.
 *
 */

import { describe, expect, it } from 'vitest';
import type { ResolvedModel } from '../../domain/models.js';
import { checkFit, countSuppliedMedia, mergeSettings } from '../../domain/prompt-fit.js';
import type { CompileResult } from '../../domain/prompt-ir.js';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

const OPTS = { maxPassCount: 10 };

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'm',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-sonnet',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['chat'],
        inputModalities: ['text', 'image'],
        outputModalities: ['text'],
        supportsStreaming: true,
        metadata: {
            family: 'claude',
            capabilities: {
                structuredOutput: true,
                promptCaching: { supported: true, minPrefixTokens: 1024 },
                toolUse: true,
                reasoningEffort: false,
                settings: ['temperature', 'maxTokens'],
                mediaInputs: [{ purpose: 'context', type: 'image', min: 0, max: 20 }],
                limits: { maxTokens: 8192 },
            },
        },
        ...overrides,
    } as ResolvedModel;
}

function compiled(overrides: Partial<CompileResult> = {}, media: { purpose: string; n: number }[] = []): CompileResult {
    const parts = [
        { type: 'text' as const, text: 'x'.repeat(8000), cacheBoundary: true },
        ...media.flatMap((m) =>
            Array.from({ length: m.n }, () => ({
                type: 'image' as const,
                name: 'p',
                purpose: m.purpose as 'context',
                ref: { kind: 'asset' as const, assetId: 'a' },
            })),
        ),
    ];
    return normalizeCompileResult({
        promptId: 'p',
        version: '1.0.0',
        ir: { messages: [{ role: 'user', parts }] },
        needs: {
            inputModalities: ['text', ...(media.length ? ['image' as const] : [])],
            mediaByPurpose: Object.fromEntries(media.map((m) => [m.purpose, m.n])),
            inlineReferences: false,
            jsonOutput: false,
            roles: false,
            segmentation: false,
            passCount: 0,
            libraryKinds: [],
        },
        estimatedTokens: 2000,
        ...overrides,
    });
}

describe('cannot run', () => {
    it.each([
        ['missing input modality', compiled({ needs: { ...compiled().needs, inputModalities: ['text', 'video'] } }), model(), /video input/],
        ['cannot produce', compiled({ produces: 'image' }), model(), /cannot produce image/],
        ['too many passes', compiled({ promptType: 'segmentation', needs: { ...compiled().needs, segmentation: true, passCount: 11 } }), model(), /ceiling is 10/],
        ['strict without native output', compiled({ output: { resolvedSchema: {}, strict: true }, needs: { ...compiled().needs, jsonOutput: true } }), model({ metadata: { capabilities: { structuredOutput: false } } }), /strict structured output/],
        ['too much media of a purpose', compiled({}, [{ purpose: 'context', n: 3 }]), model({ metadata: { capabilities: { mediaInputs: [{ purpose: 'context', type: 'image', min: 0, max: 2 }] } } }), /at most 2/],
        ['too little media of a purpose', compiled({}, [{ purpose: 'subject', n: 1 }]), model({ metadata: { capabilities: { mediaInputs: [{ purpose: 'subject', type: 'image', min: 2, max: 4 }] } } }), /at least 2/],
        ['unknown purpose for the model', compiled({}, [{ purpose: 'mask', n: 1 }]), model(), /does not take mask/],
    ])('%s', (_name, c, m, reason) => {
        const result = checkFit(c, m, OPTS);
        expect(result.verdict).toBe('cannot_run');
        expect(result.reason).toMatch(reason);
    });

    it('names a missing library resource', () => {
        const result = checkFit(compiled(), model(), { ...OPTS, missingLibraryResources: ['voice "Anna"'] });
        expect(result.reason).toMatch(/prepare voice "Anna" for bedrock first/);
    });
});

describe('adaptations', () => {
    it('drops an unsupported setting and records it', () => {
        const result = checkFit(compiled({ settings: { temperature: 0.2, negativePrompt: 'x' } }), model(), OPTS);
        expect(result.verdict).toBe('works_with_adaptations');
        expect(result.droppedSettings).toEqual(['negativePrompt']);
        expect(result.settings).toEqual({ temperature: 0.2 });
        expect(result.adaptations[0]).toMatchObject({ kind: 'setting_dropped', field: 'negativePrompt', shown: true });
    });

    it('ignores reasoning effort on a model without it', () => {
        const result = checkFit(compiled({ settings: { reasoningEffort: 'high' } }), model(), OPTS);
        expect(result.adaptations.map((a) => a.kind)).toEqual(['reasoning_effort_ignored']);
    });

    it('clamps a numeric setting to the model limit; media is never clamped', () => {
        const result = checkFit(compiled({ settings: { maxTokens: 100000 } }), model(), OPTS);
        expect(result.settings.maxTokens).toBe(8192);
        expect(result.adaptations[0]).toMatchObject({ kind: 'setting_clamped', value: 8192 });
    });

    it('skips a cache boundary when the prefix is shorter than the minimum', () => {
        const result = checkFit(compiled({ estimatedTokens: 100 }), model(), OPTS);
        expect(result.useCacheBoundaries).toBe(false);
        expect(result.adaptations[0]).toMatchObject({ kind: 'cache_skipped', shown: false });
    });

    it('ignores caching on a model without it', () => {
        const result = checkFit(compiled(), model({ metadata: { capabilities: { promptCaching: { supported: false } } } }), OPTS);
        expect(result.useCacheBoundaries).toBe(false);
        expect(result.adaptations.some((a) => a.kind === 'cache_ignored')).toBe(true);
    });

    it('uses best-effort structured output when not native and not strict', () => {
        const result = checkFit(
            compiled({ output: { resolvedSchema: {}, strict: false }, needs: { ...compiled().needs, jsonOutput: true } }),
            model({ metadata: { capabilities: { structuredOutput: false } } }),
            OPTS,
        );
        expect(result.nativeStructuredOutput).toBe(false);
        expect(result.adaptations.some((a) => a.kind === 'structured_output_best_effort')).toBe(true);
    });

    it('attaches inline references by purpose when the model has none', () => {
        const result = checkFit(
            compiled({ needs: { ...compiled().needs, inlineReferences: true } }, [{ purpose: 'context', n: 1 }]),
            model(),
            OPTS,
        );
        expect(result.adaptations.some((a) => a.kind === 'inline_references_attached')).toBe(true);
    });

    it('hides adaptations within the recommended family', () => {
        const result = checkFit(compiled({ settings: { negativePrompt: 'x' } }), model(), { ...OPTS, recommendedFamily: 'claude' });
        expect(result.adaptations[0].shown).toBe(false);
    });

    it('warns unchecked when the model declares no media limits', () => {
        const result = checkFit(compiled({}, [{ purpose: 'context', n: 2 }]), model({ metadata: {} }), OPTS);
        expect(result.verdict).toBe('works');
        expect(result.warnings[0].code).toBe('unchecked');
    });

    it('works cleanly when everything fits', () => {
        const result = checkFit(compiled({ settings: { temperature: 0.1 } }), model(), OPTS);
        expect(result).toMatchObject({ verdict: 'works', useCacheBoundaries: true, nativeStructuredOutput: true });
    });
});

describe('helpers', () => {
    it('counts supplied media by purpose, including definition reference images', () => {
        const c = compiled({ segmentation: { timeSource: 'video_model', definitions: [{ id: 'd', description: '', coverage: 'sparse', timeRanges: [], referenceImages: ['a', 'b'], fields: [] }] } }, [{ purpose: 'context', n: 2 }]);
        expect(countSuppliedMedia(c)).toEqual({ context: 2, reference: 2 });
    });

    it('merges settings with the caller winning', () => {
        expect(mergeSettings({ temperature: 0.2, maxTokens: 100 }, { temperature: 0.9, maxTokens: undefined })).toEqual({
            temperature: 0.9,
            maxTokens: 100,
        });
    });
});
