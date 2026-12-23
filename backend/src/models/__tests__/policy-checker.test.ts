/**
 * Unit tests for domain/policy-checker.ts — Policy enforcement with glob matching.
 *
 * Tests allowlist/blocklist/open mode, glob wildcard matching,
 * null policy handling, and ForbiddenError on violation.
 *
 */

import { describe, it, expect } from 'vitest';
import {
    globMatch,
    validateModelPolicy,
    policyRefusal,
    isAllowedByPolicy,
    ForbiddenError,
} from '../domain/policy-checker.js';
import type { ModelPolicy, ResolvedModel } from '../domain/models.js';

// ─── Helpers ──────────────────────────────────────────────────────────

function makeResolvedModel(
    providerId: string,
    providerModelId: string,
): ResolvedModel {
    return {
        modelId: 'test-model',
        type: 'model',
        tenantId: 'tenant-1',
        providerId: providerId as ResolvedModel['providerId'],
        providerModelId,
        region: 'us-east-1',
        displayName: 'Test Model',
        description: 'A test model',
        capabilities: ['chat'],
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
    };
}

function makePolicy(
    mode: ModelPolicy['mode'],
    opts: { allowed?: string[]; blocked?: string[] } = {},
): ModelPolicy {
    return {
        tenantId: 'tenant-1',
        mode,
        allowedModels: opts.allowed ?? [],
        blockedModels: opts.blocked ?? [],
        allowCustomModels: true,
        allowTrainingEligibleModels: false,
        allowGlobalCrossRegionInference: false,
        updatedBy: 'admin',
        updatedAt: '2025-01-01T00:00:00Z',
    };
}

// ─── globMatch ────────────────────────────────────────────────────────

describe('globMatch', () => {
    it('matches exact strings', () => {
        expect(globMatch('bedrock/claude-3', 'bedrock/claude-3')).toBe(true);
    });

    it('does not match different strings', () => {
        expect(globMatch('bedrock/claude-3', 'bedrock/claude-4')).toBe(false);
    });

    it('matches trailing wildcard', () => {
        expect(globMatch('bedrock/anthropic.claude-3-5-sonnet', 'bedrock/*')).toBe(true);
        expect(globMatch('bedrock/anything', 'bedrock/*')).toBe(true);
    });

    it('matches prefix wildcard', () => {
        expect(globMatch('bedrock/anthropic.claude-3', '*/anthropic.claude-3')).toBe(true);
    });

    it('matches middle wildcard', () => {
        expect(globMatch('bedrock/claude-3-5-sonnet', 'bedrock/claude-*-sonnet')).toBe(true);
    });

    it('matches multiple wildcards', () => {
        expect(globMatch('bedrock/anthropic.claude-3-5-sonnet', '*/*claude*')).toBe(true);
    });

    it('wildcard matches empty string', () => {
        expect(globMatch('bedrock/', 'bedrock/*')).toBe(true);
    });

    it('handles dots in model IDs (regex special chars)', () => {
        expect(globMatch('bedrock/anthropic.claude-3', 'bedrock/anthropic.claude-*')).toBe(true);
        // Dot should be literal, not regex any-char
        expect(globMatch('bedrock/anthropicXclaude-3', 'bedrock/anthropic.claude-*')).toBe(false);
    });

    it('handles plus signs in patterns', () => {
        expect(globMatch('custom/model+v2', 'custom/model+*')).toBe(true);
    });

    it('full wildcard matches anything', () => {
        expect(globMatch('fireworks/llama-3', '*')).toBe(true);
        expect(globMatch('bedrock/claude', '*/*')).toBe(true);
    });
});

// ─── validateModelPolicy ──────────────────────────────────────────────

describe('validateModelPolicy', () => {
    const bedrockClaude = makeResolvedModel('bedrock', 'anthropic.claude-3-5-sonnet');
    const fireworksLlama = makeResolvedModel('fireworks', 'llama-3-70b');

    describe('null policy', () => {
        it('allows any model when policy is null', () => {
            expect(() => validateModelPolicy(null, bedrockClaude)).not.toThrow();
        });
    });

    describe('open mode', () => {
        it('allows any model', () => {
            const policy = makePolicy('open');
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
            expect(() => validateModelPolicy(policy, fireworksLlama)).not.toThrow();
        });
    });

    describe('allowlist mode', () => {
        it('allows model matching a pattern', () => {
            const policy = makePolicy('allowlist', { allowed: ['bedrock/*'] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
        });

        it('allows model matching an exact pattern', () => {
            const policy = makePolicy('allowlist', {
                allowed: ['bedrock/anthropic.claude-3-5-sonnet'],
            });
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
        });

        it('throws ForbiddenError when model does not match any pattern', () => {
            const policy = makePolicy('allowlist', { allowed: ['fireworks/*'] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).toThrow(ForbiddenError);
        });

        it('thrown error has code MODEL_NOT_ALLOWED', () => {
            const policy = makePolicy('allowlist', { allowed: ['fireworks/*'] });
            try {
                validateModelPolicy(policy, bedrockClaude);
                expect.fail('Should have thrown');
            } catch (err) {
                expect(err).toBeInstanceOf(ForbiddenError);
                expect((err as ForbiddenError).code).toBe('MODEL_NOT_ALLOWED');
                expect((err as ForbiddenError).statusCode).toBe(403);
            }
        });

        it('allows if any pattern matches (multiple patterns)', () => {
            const policy = makePolicy('allowlist', {
                allowed: ['fireworks/*', 'bedrock/anthropic.claude-*'],
            });
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
        });

        it('throws when empty allowlist', () => {
            const policy = makePolicy('allowlist', { allowed: [] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).toThrow(ForbiddenError);
        });
    });

    describe('blocklist mode', () => {
        it('blocks model matching a pattern', () => {
            const policy = makePolicy('blocklist', { blocked: ['bedrock/*'] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).toThrow(ForbiddenError);
        });

        it('allows model not matching any blocked pattern', () => {
            const policy = makePolicy('blocklist', { blocked: ['fireworks/*'] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
        });

        it('blocks on exact match', () => {
            const policy = makePolicy('blocklist', {
                blocked: ['bedrock/anthropic.claude-3-5-sonnet'],
            });
            expect(() => validateModelPolicy(policy, bedrockClaude)).toThrow(ForbiddenError);
        });

        it('allows when blocklist is empty', () => {
            const policy = makePolicy('blocklist', { blocked: [] });
            expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
        });

        it('blocks if any pattern matches (multiple patterns)', () => {
            const policy = makePolicy('blocklist', {
                blocked: ['fireworks/*', 'bedrock/anthropic.claude-*'],
            });
            expect(() => validateModelPolicy(policy, bedrockClaude)).toThrow(ForbiddenError);
        });
    });

    describe('consistency (Property 3)', () => {
        it('same model + same policy always produces the same result', () => {
            const policy = makePolicy('allowlist', { allowed: ['bedrock/*'] });
            // Run multiple times — pure function should be deterministic
            for (let i = 0; i < 10; i++) {
                expect(() => validateModelPolicy(policy, bedrockClaude)).not.toThrow();
            }

            const blockPolicy = makePolicy('blocklist', { blocked: ['bedrock/*'] });
            for (let i = 0; i < 10; i++) {
                expect(() => validateModelPolicy(blockPolicy, bedrockClaude)).toThrow(ForbiddenError);
            }
        });
    });
    describe('policyRefusal / isAllowedByPolicy (non-throwing twin)', () => {
        it('returns null for an allowed model and never throws', () => {
            const policy = makePolicy('allowlist', { allowed: ['bedrock/*'] });
            expect(policyRefusal(policy, bedrockClaude)).toBeNull();
            expect(isAllowedByPolicy(policy, bedrockClaude)).toBe(true);
        });

        it('names the reason for an allowlist miss', () => {
            const policy = makePolicy('allowlist', { allowed: ['fireworks/*'] });
            expect(policyRefusal(policy, bedrockClaude)).toBe('MODEL_NOT_ALLOWED');
            expect(isAllowedByPolicy(policy, bedrockClaude)).toBe(false);
        });

        it('names the reason for a blocklist hit', () => {
            const policy = makePolicy('blocklist', { blocked: ['bedrock/anthropic.*'] });
            expect(policyRefusal(policy, bedrockClaude)).toBe('MODEL_NOT_ALLOWED');
        });

        it('refuses training-eligible models before the open-mode shortcut', () => {
            const subject = { ...bedrockClaude, trainsOnInput: true };
            expect(policyRefusal(null, subject)).toBe('MODEL_TRAINS_ON_INPUT');
            expect(policyRefusal(makePolicy('open'), subject)).toBe('MODEL_TRAINS_ON_INPUT');
            const consenting = { ...makePolicy('open'), allowTrainingEligibleModels: true };
            expect(policyRefusal(consenting, subject)).toBeNull();
        });

        it('agrees with validateModelPolicy on every mode', () => {
            const cases: Array<[ModelPolicy | null, ResolvedModel]> = [
                [null, bedrockClaude],
                [makePolicy('open'), bedrockClaude],
                [makePolicy('allowlist', { allowed: ['bedrock/*'] }), bedrockClaude],
                [makePolicy('allowlist', { allowed: ['fireworks/*'] }), bedrockClaude],
                [makePolicy('blocklist', { blocked: ['bedrock/*'] }), bedrockClaude],
                [makePolicy('blocklist', { blocked: ['fireworks/*'] }), bedrockClaude],
                [null, { ...bedrockClaude, trainsOnInput: true }],
            ];
            for (const [policy, model] of cases) {
                let threw = false;
                try {
                    validateModelPolicy(policy, model);
                } catch {
                    threw = true;
                }
                expect(isAllowedByPolicy(policy, model)).toBe(!threw);
            }
        });
    });
    describe('requireNamedAlias governance flag', () => {
        const direct: ResolvedModel = { ...bedrockClaude, source: { kind: 'direct' } };
        const viaAlias: ResolvedModel = {
            ...bedrockClaude,
            source: { kind: 'alias', aliasId: 'default-chat', routeIndex: 0 },
        };
        const governed: ModelPolicy = { ...makePolicy('open'), requireNamedAlias: true };

        it('is off by default', () => {
            expect(policyRefusal(makePolicy('open'), direct)).toBeNull();
            expect(policyRefusal(null, direct)).toBeNull();
        });

        it('refuses a direct reference even in open mode when set', () => {
            expect(policyRefusal(governed, direct)).toBe('DIRECT_REFERENCE_NOT_ALLOWED');
            expect(() => validateModelPolicy(governed, direct)).toThrow(ForbiddenError);
            try {
                validateModelPolicy(governed, direct);
            } catch (e) {
                expect((e as ForbiddenError).code).toBe('DIRECT_REFERENCE_NOT_ALLOWED');
                expect((e as ForbiddenError).statusCode).toBe(403);
            }
        });

        it('allows the same model when reached through an alias', () => {
            expect(policyRefusal(governed, viaAlias)).toBeNull();
        });

        it('treats an absent source as direct (the picker feed case)', () => {
            expect(policyRefusal(governed, bedrockClaude)).toBe('DIRECT_REFERENCE_NOT_ALLOWED');
        });

        it('reports a blocklist hit ahead of the governance refusal', () => {
            const both: ModelPolicy = {
                ...makePolicy('blocklist', { blocked: ['bedrock/*'] }),
                requireNamedAlias: true,
            };
            expect(policyRefusal(both, direct)).toBe('MODEL_NOT_ALLOWED');
        });

        it('allowDirectReference exempts ONLY the governance check', () => {
            expect(() =>
                validateModelPolicy(governed, direct, { allowDirectReference: true }),
            ).not.toThrow();
            const blocked: ModelPolicy = {
                ...makePolicy('blocklist', { blocked: ['bedrock/*'] }),
                requireNamedAlias: true,
            };
            expect(() =>
                validateModelPolicy(blocked, direct, { allowDirectReference: true }),
            ).toThrow(ForbiddenError);
        });
    });
});
