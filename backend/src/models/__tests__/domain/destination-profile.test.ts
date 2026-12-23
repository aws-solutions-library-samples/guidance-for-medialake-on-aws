/**
 * Unit tests for domain/destination-profile.ts — the needs, integration and cost
 * gates, enforcement from `strict`, and the composite with the fit check.
 *
 */

import { describe, it, expect, afterEach } from 'vitest';
import {
    applyGates,
    buildDestinationProfile,
    checkCostGate,
    checkIntegrationGate,
    checkNeedsGate,
    DEFAULT_MAX_PASS_COUNT,
    findUnmetNeeds,
    GateError,
    maxPassCount,
    resolveEnforcement,
} from '../../domain/destination-profile.js';
import type { ResolvedModel } from '../../domain/models.js';
import type { CompileResult, PromptNeeds } from '../../domain/prompt-ir.js';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

// ── Fixtures ──────────────────────────────────────────────────────────

export function makeModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'claude-sonnet',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-5-sonnet-20241022-v2:0',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['chat'],
        inputModalities: ['text', 'image'],
        outputModalities: ['text'],
        supportsStreaming: true,
        ...overrides,
    } as ResolvedModel;
}

export function makeNeeds(overrides: Partial<PromptNeeds> = {}): PromptNeeds {
    return {
        inputModalities: ['text'],
        mediaByPurpose: {},
        inlineReferences: false,
        jsonOutput: false,
        roles: false,
        segmentation: false,
        passCount: 0,
        libraryKinds: [],
        ...overrides,
    };
}

export function makeCompiled(overrides: Partial<CompileResult> = {}): CompileResult {
    return normalizeCompileResult({
        promptId: 'p-1',
        version: '1.0.0',
        name: 'Test',
        slug: 'test',
        ir: { messages: [{ role: 'user', parts: [{ type: 'text', text: 'Hi', cacheBoundary: true }] }] },
        needs: makeNeeds(),
        ...overrides,
    });
}

// ── Profiles ──────────────────────────────────────────────────────────

describe('buildDestinationProfile', () => {
    it('gives Bedrock roles, tools, and prompt caching', () => {
        const profile = buildDestinationProfile(makeModel());
        expect(profile.providerId).toBe('bedrock');
        expect(profile.supportsRoles).toBe(true);
        expect(profile.supportsToolUse).toBe(true);
        expect(profile.supportsPromptCaching).toBe(true);
        expect(profile.requiresCredentials).toBe(false);
    });

    it('gives TwelveLabs entity anchors and time ranges but no roles', () => {
        const profile = buildDestinationProfile(
            makeModel({ providerId: 'twelvelabs', providerModelId: 'pegasus-1.2', inputModalities: ['video'] }),
        );
        expect(profile.supportsRoles).toBe(false);
        expect(profile.supportsTimeBasedSegmentation).toBe(true);
        expect(profile.supportedEnforcementModes).toContain('segment_definition_array');
    });

    it('derives multimodality from the synced catalog, not the provider', () => {
        expect(buildDestinationProfile(makeModel({ inputModalities: ['text'] })).supportsMultimodal).toBe(false);
        expect(buildDestinationProfile(makeModel({ inputModalities: ['text', 'image'] })).supportsMultimodal).toBe(true);
    });

    it('fails open for an under-described catalog entry', () => {
        expect(buildDestinationProfile(makeModel({ inputModalities: [] })).supportsMultimodal).toBe(true);
    });
});

// ── Needs gate ────────────────────────────────────────────────────────

describe('needs gate', () => {
    it('passes when nothing is required', () => {
        const profile = buildDestinationProfile(makeModel());
        expect(() => checkNeedsGate(makeNeeds(), profile)).not.toThrow();
    });

    it('refuses a role-separated prompt on a role-less destination', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'twelvelabs', inputModalities: ['video'] }));
        expect(() => checkNeedsGate(makeNeeds({ roles: true }), profile)).toThrow(GateError);
    });

    it('refuses image input on a text-only model', () => {
        const profile = buildDestinationProfile(makeModel({ inputModalities: ['text'] }));
        const unmet = findUnmetNeeds(makeNeeds({ inputModalities: ['text', 'image'] }), profile);
        expect(unmet.map((u) => u.need)).toEqual(['inputModalities']);
    });

    it('lets a transcript segmentation prompt run on a chat model', () => {
        const profile = buildDestinationProfile(makeModel());
        expect(findUnmetNeeds(makeNeeds({ segmentation: true, passCount: 2 }), profile)).toEqual([]);
    });

    it('refuses segmentation on a destination with neither Pegasus nor roles', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'elevenlabs', inputModalities: ['text'] }));
        expect(findUnmetNeeds(makeNeeds({ segmentation: true, passCount: 1 }), profile).map((u) => u.need)).toEqual([
            'segmentation',
        ]);
    });
});

// ── Integration gate ──────────────────────────────────────────────────

describe('integration gate', () => {
    it('lets Bedrock through without credentials', () => {
        expect(() => checkIntegrationGate(buildDestinationProfile(makeModel()), undefined)).not.toThrow();
    });

    it('refuses a credential-requiring provider with nothing configured', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'fal' }));
        expect(() => checkIntegrationGate(profile, undefined)).toThrow(/Integration Service/);
    });

    it('accepts either an api key or an endpoint', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'fal' }));
        expect(() => checkIntegrationGate(profile, { apiKey: 'k' })).not.toThrow();
        expect(() => checkIntegrationGate(profile, { endpoint: 'https://x' })).not.toThrow();
    });
});

// ── Cost gate ─────────────────────────────────────────────────────────

describe('cost gate', () => {
    afterEach(() => {
        delete process.env.MAX_PROMPT_PASS_COUNT;
    });

    it('defaults to ten passes', () => {
        expect(DEFAULT_MAX_PASS_COUNT).toBe(10);
        expect(() => checkCostGate(10)).not.toThrow();
    });

    it('refuses a pass count above the ceiling', () => {
        expect(() => checkCostGate(11)).toThrow(GateError);
        try {
            checkCostGate(11);
        } catch (e) {
            expect((e as GateError).code).toBe('PROMPT_COST_GATE');
            expect((e as GateError).details).toMatchObject({ passCount: 11, threshold: 10 });
        }
    });

    it('reads the ceiling from the environment', () => {
        process.env.MAX_PROMPT_PASS_COUNT = '3';
        expect(maxPassCount()).toBe(3);
        process.env.MAX_PROMPT_PASS_COUNT = 'nope';
        expect(maxPassCount()).toBe(DEFAULT_MAX_PASS_COUNT);
    });
});

// ── Enforcement ───────────────────────────────────────────────────────

describe('resolveEnforcement', () => {
    const bedrock = buildDestinationProfile(makeModel());
    const elevenlabs = buildDestinationProfile(makeModel({ providerId: 'elevenlabs' }));

    it('is native when the model has native structured output', () => {
        const r = resolveEnforcement({ strict: false, nativeStructuredOutput: true, segmentation: false }, bedrock);
        expect(r).toMatchObject({ mode: 'native_structured_output', degraded: false });
    });

    it('falls back to validate-and-retry under best effort', () => {
        const r = resolveEnforcement({ strict: false, nativeStructuredOutput: false, segmentation: false }, bedrock);
        expect(r).toMatchObject({ mode: 'post_hoc_validate', degraded: true, retryOnViolation: true });
    });

    it('refuses under strict without native output', () => {
        expect(() =>
            resolveEnforcement({ strict: true, nativeStructuredOutput: false, segmentation: false }, elevenlabs),
        ).toThrow(/strict/);
    });

    it('chooses segment definitions on a Pegasus destination', () => {
        const pegasus = buildDestinationProfile(
            makeModel({ providerId: 'twelvelabs', providerModelId: 'pegasus-1.2', inputModalities: ['video'] }),
        );
        expect(
            resolveEnforcement({ strict: false, nativeStructuredOutput: false, segmentation: true }, pegasus).mode,
        ).toBe('segment_definition_array');
    });
});

// ── Composite ─────────────────────────────────────────────────────────

describe('applyGates', () => {
    it('returns the profile, the fit and null enforcement for a text prompt', () => {
        const outcome = applyGates(makeCompiled(), makeModel(), undefined);
        expect(outcome.enforcement).toBeNull();
        expect(outcome.fit.verdict).toBe('works');
        expect(outcome.fit.useCacheBoundaries).toBe(true);
    });

    it('resolves enforcement when the prompt produces json', () => {
        const compiled = makeCompiled({
            produces: 'json',
            needs: makeNeeds({ jsonOutput: true }),
            output: { resolvedSchema: { type: 'object' }, strict: false },
        });
        const outcome = applyGates(compiled, makeModel(), undefined);
        expect(outcome.enforcement?.mode).toBe('native_structured_output');
    });

    it('refuses strict output on a model declared without native structured output', () => {
        const compiled = makeCompiled({
            produces: 'json',
            needs: makeNeeds({ jsonOutput: true }),
            output: { resolvedSchema: { type: 'object' }, strict: true },
        });
        const model = makeModel({ metadata: { capabilities: { structuredOutput: false } } });
        expect(() => applyGates(compiled, model, undefined)).toThrow(/strict/);
    });

    it('runs the needs gate before cost', () => {
        const compiled = makeCompiled({ needs: makeNeeds({ roles: true, segmentation: true, passCount: 99 }) });
        const roleless = makeModel({ providerId: 'elevenlabs', inputModalities: ['text'] });
        try {
            applyGates(compiled, roleless, { apiKey: 'k' });
            throw new Error('expected a refusal');
        } catch (e) {
            expect((e as GateError).code).toBe('PROMPT_CAPABILITY_UNSUPPORTED');
        }
    });

    it('surfaces a cannot-run fit verdict as a gate error', () => {
        const compiled = makeCompiled({
            produces: 'image',
            needs: makeNeeds({ inputModalities: ['text'] }),
        });
        expect(() => applyGates(compiled, makeModel(), undefined)).toThrow(/cannot produce image/);
    });
});
