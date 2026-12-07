/**
 * Unit tests for domain/destination-profile.ts — the four gates.
 *
 */

import { describe, it, expect, afterEach } from 'vitest';
import {
    applyGates,
    buildDestinationProfile,
    checkBindingGate,
    checkCapabilityGate,
    checkCostGate,
    checkIntegrationGate,
    DEFAULT_MAX_PASS_COUNT,
    findUnmetCapabilities,
    GateError,
    maxPassCount,
    resolveEnforcement,
} from '../../domain/destination-profile.js';
import type { ResolvedModel } from '../../domain/models.js';
import type {
    AwaitingBinding,
    CapabilityRequirements,
    CompileResult,
    OutputContract,
} from '../../domain/prompt-ir.js';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';

// ── Fixtures ──────────────────────────────────────────────────────────

function makeModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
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

function makeRequirements(overrides: Partial<CapabilityRequirements> = {}): CapabilityRequirements {
    return {
        needsRoles: false,
        needsToolUse: false,
        needsMultimodal: false,
        needsStreaming: false,
        needsJsonOutput: false,
        needsTimeBasedSegmentation: false,
        needsEntityAnchor: false,
        ...overrides,
    };
}

function makeContract(overrides: Partial<OutputContract> = {}): OutputContract {
    return {
        schemaRef: null,
        jsonSchema: { type: 'object' },
        enforcementMode: 'native_structured_output',
        onUnsupported: 'reject_destination',
        passCount: 1,
        segmentDefinitions: [],
        ...overrides,
    };
}

function makeBinding(overrides: Partial<AwaitingBinding> = {}): AwaitingBinding {
    return {
        bindingType: 'guardrail',
        placeholder: 'safety',
        substituteInto: null,
        required: true,
        description: 'Attach a guardrail',
        ...overrides,
    };
}

// ── Profiles ──────────────────────────────────────────────────────────

describe('buildDestinationProfile', () => {
    it('gives Bedrock roles, tools, and prompt caching', () => {
        const profile = buildDestinationProfile(makeModel());
        expect(profile.supportsRoles).toBe(true);
        expect(profile.supportsToolUse).toBe(true);
        expect(profile.supportsPromptCaching).toBe(true);
        // Bedrock authenticates with IAM, so no tenant credential is required.
        expect(profile.requiresCredentials).toBe(false);
    });

    it('gives TwelveLabs entity anchors and time ranges but no roles', () => {
        const profile = buildDestinationProfile(
            makeModel({ providerId: 'twelvelabs', providerModelId: 'pegasus1.5' }),
        );
        expect(profile.supportsRoles).toBe(false);
        expect(profile.supportsToolUse).toBe(false);
        expect(profile.supportsEntityAnchor).toBe(true);
        expect(profile.supportsTimeBasedSegmentation).toBe(true);
        expect(profile.supportedEnforcementModes).toContain('segment_definition_array');
    });

    it('gives ElevenLabs no roles, no tools and no enforcement modes', () => {
        // Audio out, or a transcript of audio: no endpoint returns a text document an
        // output contract can be enforced against, and a TTS prompt is spoken rather
        // than obeyed.
        for (const providerModelId of ['eleven_multilingual_v2', 'music_v2_5', 'scribe_v2']) {
            const profile = buildDestinationProfile(
                makeModel({ providerId: 'elevenlabs', providerModelId }),
            );
            expect(profile.supportsRoles).toBe(false);
            expect(profile.supportsToolUse).toBe(false);
            expect(profile.supportedEnforcementModes).toEqual([]);
            expect(profile.requiresCredentials).toBe(true);
        }
    });

    it('gives AudioShake no prompt protocol at all, and requires a credential', () => {
        // A task is a media URL plus model targets: nothing for a role, a tool or an
        // output contract to attach to.
        const profile = buildDestinationProfile(
            makeModel({ providerId: 'audioshake', providerModelId: 'vocals' }),
        );
        expect(profile.supportsRoles).toBe(false);
        expect(profile.supportsToolUse).toBe(false);
        expect(profile.supportsNativeStructuredOutput).toBe(false);
        expect(profile.supportsPromptCaching).toBe(false);
        expect(profile.supportedEnforcementModes).toEqual([]);
        expect(profile.requiresCredentials).toBe(true);
    });

    it('derives multimodality from the synced catalog, not the provider', () => {
        // Bedrock hosts both Claude and Titan Embeddings; a static
        // "bedrock is multimodal" claim would route a vision prompt at a
        // text-only model.
        const textOnly = buildDestinationProfile(makeModel({ inputModalities: ['text'] }));
        expect(textOnly.supportsMultimodal).toBe(false);

        const vision = buildDestinationProfile(makeModel({ inputModalities: ['text', 'image'] }));
        expect(vision.supportsMultimodal).toBe(true);
    });

    it('fails open for an under-described catalog entry', () => {
        // A freshly-synced model with no modality facts must stay usable; the
        // destination's own API will reject media it cannot read.
        const profile = buildDestinationProfile(makeModel({ inputModalities: [] }));
        expect(profile.supportsMultimodal).toBe(true);
    });

    it('falls back to the custom protocol for an unknown provider', () => {
        const profile = buildDestinationProfile(
            makeModel({ providerId: 'nonsense' as ResolvedModel['providerId'] }),
        );
        expect(profile.supportsRoles).toBe(true);
    });
});

// ── Gate 1: capability ────────────────────────────────────────────────

describe('capability gate', () => {
    it('passes when nothing is required', () => {
        const result = checkCapabilityGate(makeRequirements(), buildDestinationProfile(makeModel()));
        expect(result.warnings).toEqual([]);
    });

    it('refuses a role-separated prompt on a role-less destination', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'twelvelabs' }));
        expect(() => checkCapabilityGate(makeRequirements({ needsRoles: true }), profile)).toThrow(
            GateError,
        );
    });

    it('names every unmet requirement, not just the first', () => {
        const profile = buildDestinationProfile(
            makeModel({ providerId: 'fal', inputModalities: ['text'] }),
        );
        const unmet = findUnmetCapabilities(
            makeRequirements({ needsRoles: true, needsToolUse: true, needsMultimodal: true }),
            profile,
        );
        expect(unmet.map((u) => u.requirement).sort()).toEqual([
            'needsMultimodal',
            'needsRoles',
            'needsToolUse',
        ]);
    });

    it('carries the unmet list in the error details', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'fal' }));
        try {
            checkCapabilityGate(makeRequirements({ needsToolUse: true }), profile);
            expect.unreachable('should have thrown');
        } catch (error) {
            expect(error).toBeInstanceOf(GateError);
            const gate = error as GateError;
            expect(gate.code).toBe('PROMPT_CAPABILITY_UNSUPPORTED');
            expect(gate.statusCode).toBe(422);
            expect((gate.details.unmet as unknown[]).length).toBe(1);
        }
    });

    it('warns rather than refuses when streaming is unavailable', () => {
        // A prompt that prefers streaming still produces a correct non-streamed
        // answer; refusing would reject a working pairing over a latency
        // preference.
        const profile = buildDestinationProfile(makeModel({ supportsStreaming: false }));
        const result = checkCapabilityGate(makeRequirements({ needsStreaming: true }), profile);
        expect(result.warnings.map((w) => w.requirement)).toEqual(['needsStreaming']);
    });

    it('refuses an entity-anchor prompt anywhere but TwelveLabs', () => {
        const bedrock = buildDestinationProfile(makeModel());
        expect(() =>
            checkCapabilityGate(makeRequirements({ needsEntityAnchor: true }), bedrock),
        ).toThrow(/named media sources/);

        const pegasus = buildDestinationProfile(makeModel({ providerId: 'twelvelabs' }));
        expect(() =>
            checkCapabilityGate(makeRequirements({ needsEntityAnchor: true }), pegasus),
        ).not.toThrow();
    });

    it('refuses time-based segmentation anywhere but TwelveLabs', () => {
        const bedrock = buildDestinationProfile(makeModel());
        expect(() =>
            checkCapabilityGate(makeRequirements({ needsTimeBasedSegmentation: true }), bedrock),
        ).toThrow(GateError);
    });
});

// ── Gate 2: integration ───────────────────────────────────────────────

describe('integration gate', () => {
    it('lets Bedrock through without credentials', () => {
        expect(() =>
            checkIntegrationGate(buildDestinationProfile(makeModel()), undefined),
        ).not.toThrow();
    });

    it('refuses a credential-requiring provider with nothing configured', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'fireworks' }));
        try {
            checkIntegrationGate(profile, undefined);
            expect.unreachable('should have thrown');
        } catch (error) {
            const gate = error as GateError;
            expect(gate.code).toBe('PROMPT_INTEGRATION_MISSING');
            expect(gate.details.missing).toEqual(['fireworks']);
        }
    });

    it('accepts either an api key or an endpoint', () => {
        const profile = buildDestinationProfile(makeModel({ providerId: 'fireworks' }));
        expect(() => checkIntegrationGate(profile, { apiKey: 'k' })).not.toThrow();
        expect(() => checkIntegrationGate(profile, { endpoint: 'https://x' })).not.toThrow();
    });
});

// ── Gate 3: binding ───────────────────────────────────────────────────

describe('binding gate', () => {
    it('passes with no bindings', () => {
        expect(checkBindingGate([])).toEqual([]);
    });

    it('refuses a required unresolved binding with a 400', () => {
        try {
            checkBindingGate([makeBinding()]);
            expect.unreachable('should have thrown');
        } catch (error) {
            const gate = error as GateError;
            expect(gate.code).toBe('PROMPT_BINDING_REQUIRED');
            // 400, not 422: the prompt is incomplete, not incompatible.
            expect(gate.statusCode).toBe(400);
            expect(gate.details.awaitingBindings).toHaveLength(1);
        }
    });

    it('passes optional bindings through untouched', () => {
        const optional = makeBinding({ required: false });
        expect(checkBindingGate([optional])).toEqual([optional]);
    });
});

// ── Gate 4: cost ──────────────────────────────────────────────────────

describe('cost gate', () => {
    const originalEnv = process.env.MAX_PROMPT_PASS_COUNT;

    afterEach(() => {
        if (originalEnv === undefined) delete process.env.MAX_PROMPT_PASS_COUNT;
        else process.env.MAX_PROMPT_PASS_COUNT = originalEnv;
    });

    it('treats a missing contract as a single pass', () => {
        expect(() => checkCostGate(null)).not.toThrow();
        expect(() => checkCostGate(undefined)).not.toThrow();
    });

    it('allows a pass count at the ceiling', () => {
        expect(() =>
            checkCostGate(makeContract({ passCount: DEFAULT_MAX_PASS_COUNT })),
        ).not.toThrow();
    });

    it('refuses a pass count above the ceiling', () => {
        try {
            checkCostGate(makeContract({ passCount: DEFAULT_MAX_PASS_COUNT + 1 }));
            expect.unreachable('should have thrown');
        } catch (error) {
            const gate = error as GateError;
            expect(gate.code).toBe('PROMPT_COST_GATE');
            expect(gate.details).toEqual({
                passCount: DEFAULT_MAX_PASS_COUNT + 1,
                threshold: DEFAULT_MAX_PASS_COUNT,
            });
        }
    });

    it('reads the tenant ceiling from the environment', () => {
        process.env.MAX_PROMPT_PASS_COUNT = '20';
        expect(maxPassCount()).toBe(20);
        expect(() => checkCostGate(makeContract({ passCount: 12 }))).not.toThrow();
    });

    it('ignores a nonsense or non-positive environment ceiling', () => {
        process.env.MAX_PROMPT_PASS_COUNT = 'lots';
        expect(maxPassCount()).toBe(DEFAULT_MAX_PASS_COUNT);
        process.env.MAX_PROMPT_PASS_COUNT = '0';
        expect(maxPassCount()).toBe(DEFAULT_MAX_PASS_COUNT);
    });
});

// ── Enforcement resolution ────────────────────────────────────────────

describe('resolveEnforcement', () => {
    const bedrock = buildDestinationProfile(makeModel());
    const fal = buildDestinationProfile(makeModel({ providerId: 'fal' }));

    it('keeps a supported mode unchanged', () => {
        const resolved = resolveEnforcement(makeContract(), bedrock);
        expect(resolved).toEqual({
            mode: 'native_structured_output',
            degraded: false,
            requestedMode: 'native_structured_output',
            retryOnViolation: false,
        });
    });

    it('sets retryOnViolation for a natively-supported post_hoc_validate', () => {
        const resolved = resolveEnforcement(
            makeContract({ enforcementMode: 'post_hoc_validate' }),
            bedrock,
        );
        expect(resolved.retryOnViolation).toBe(true);
        expect(resolved.degraded).toBe(false);
    });

    it('refuses under reject_destination', () => {
        try {
            resolveEnforcement(makeContract({ onUnsupported: 'reject_destination' }), fal);
            expect.unreachable('should have thrown');
        } catch (error) {
            const gate = error as GateError;
            expect(gate.code).toBe('PROMPT_ENFORCEMENT_UNSUPPORTED');
            expect(gate.details.requestedMode).toBe('native_structured_output');
        }
    });

    it('degrades to a prompt instruction when the author allowed it', () => {
        const resolved = resolveEnforcement(
            makeContract({ onUnsupported: 'degrade_to_prompt_instruction' }),
            fal,
        );
        expect(resolved.mode).toBe('prompt_instructed');
        expect(resolved.degraded).toBe(true);
        expect(resolved.requestedMode).toBe('native_structured_output');
        expect(resolved.retryOnViolation).toBe(false);
    });

    it('degrades to post-hoc validation with a retry under validate_and_retry', () => {
        const resolved = resolveEnforcement(
            makeContract({ onUnsupported: 'validate_and_retry' }),
            fal,
        );
        expect(resolved.mode).toBe('post_hoc_validate');
        expect(resolved.degraded).toBe(true);
        expect(resolved.retryOnViolation).toBe(true);
    });

    it('accepts segment_definition_array only on TwelveLabs', () => {
        const pegasus = buildDestinationProfile(makeModel({ providerId: 'twelvelabs' }));
        const contract = makeContract({
            enforcementMode: 'segment_definition_array',
            passCount: 3,
            segmentDefinitions: [
                { name: 'a', prompt: 'p', fields: {}, timeRanges: [], maxTokens: null },
            ],
        });
        expect(resolveEnforcement(contract, pegasus).mode).toBe('segment_definition_array');
        expect(() => resolveEnforcement(contract, bedrock)).toThrow(GateError);
    });
});

// ── Composite ─────────────────────────────────────────────────────────

describe('applyGates', () => {
    function makeCompiled(overrides: Partial<CompileResult> = {}): CompileResult {
        return normalizeCompileResult({
            promptId: 'p_x',
            version: 1,
            ir: { messages: [], entityAnchors: [], estimatedTokens: 10 },
            ...overrides,
        });
    }

    it('returns the profile and null enforcement for a contract-free prompt', () => {
        const outcome = applyGates(makeCompiled(), makeModel(), undefined);
        expect(outcome.profile.providerId).toBe('bedrock');
        expect(outcome.enforcement).toBeNull();
        expect(outcome.warnings).toEqual([]);
        expect(outcome.optionalBindings).toEqual([]);
    });

    it('resolves enforcement when a contract is present', () => {
        const outcome = applyGates(
            makeCompiled({ outputContract: makeContract() }),
            makeModel(),
            undefined,
        );
        expect(outcome.enforcement?.mode).toBe('native_structured_output');
    });

    it('runs capability before cost', () => {
        // Both gates would refuse. Capability must win, because "this pairing is
        // impossible" is the more useful message than "it would be expensive".
        const compiled = makeCompiled({
            capabilityRequirements: makeRequirements({ needsToolUse: true }),
            outputContract: makeContract({ passCount: 99 }),
        });
        try {
            applyGates(compiled, makeModel({ providerId: 'fal' }), { apiKey: 'k' });
            expect.unreachable('should have thrown');
        } catch (error) {
            expect((error as GateError).code).toBe('PROMPT_CAPABILITY_UNSUPPORTED');
        }
    });

    it('runs integration before binding', () => {
        const compiled = makeCompiled({ awaitingBindings: [makeBinding()] });
        try {
            applyGates(compiled, makeModel({ providerId: 'fireworks' }), undefined);
            expect.unreachable('should have thrown');
        } catch (error) {
            expect((error as GateError).code).toBe('PROMPT_INTEGRATION_MISSING');
        }
    });

    it('surfaces optional bindings without blocking', () => {
        const optional = makeBinding({ required: false });
        const outcome = applyGates(
            makeCompiled({ awaitingBindings: [optional] }),
            makeModel(),
            undefined,
        );
        expect(outcome.optionalBindings).toEqual([optional]);
    });
});
