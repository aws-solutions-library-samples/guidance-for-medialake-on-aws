/**
 * Training-eligible models: a declared catalog fact, and a policy that refuses it
 * by default.
 *
 * Meta sells the same model twice. `muse-spark-1.3` and `muse-spark-1.3-contributor`
 * answer identically — measured live, both returned "MEDIALAKE_OK" — but the second
 * is ~24x cheaper because the provider may train on what you send it. The cheaper
 * one is the attractive one, the difference is a suffix, and the consequence is
 * unrecoverable, so the platform has to state the fact and enforce a decision about
 * it rather than leave both in a list.
 */

import { describe, it, expect } from 'vitest';
import { validateModelPolicy, trainingEligibilityAllowed } from '../domain/policy-checker.js';
import { isContributorTier } from '../workers/catalog-sync/sync-meta.js';
import { hasChanges } from '../workers/catalog-sync/index.js';
import type { ModelPolicy, ResolvedModel } from '../domain/models.js';

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'meta/muse-spark-1.3',
        type: 'model',
        tenantId: 't1',
        providerId: 'meta',
        providerModelId: 'muse-spark-1.3',
        region: '',
        displayName: 'muse-spark-1.3',
        description: '',
        capabilities: ['chat'],
        inputModalities: ['text'],
        outputModalities: ['text'],
        supportsStreaming: true,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'sync',
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    } as ResolvedModel;
}

function policy(overrides: Partial<ModelPolicy> = {}): ModelPolicy {
    return {
        tenantId: 't1',
        mode: 'open',
        allowedModels: [],
        blockedModels: [],
        allowCustomModels: true,
        allowTrainingEligibleModels: false,
        allowGlobalCrossRegionInference: false,
        updatedBy: 'admin',
        updatedAt: '2026-01-01T00:00:00Z',
        ...overrides,
    };
}


/**
 * Assert a refusal carrying `code`.
 *
 * Checks the CODE rather than the message: the code is the contract a caller
 * branches on, and the message is prose that should be free to improve without
 * breaking tests.
 */
function expectRefusal(fn: () => void, code: string) {
    expect(fn).toThrow();
    try {
        fn();
    } catch (e) {
        expect((e as Error & { code?: string }).code).toBe(code);
    }
}

const trainingModel = model({
    modelId: 'meta/muse-spark-1.3-contributor',
    providerModelId: 'muse-spark-1.3-contributor',
    trainsOnInput: true,
});

// ─── The fact is declared, not pattern-matched at the gate ───────────

describe('contributor tier detection', () => {
    it('recognises the suffix Meta actually uses', () => {
        expect(isContributorTier('muse-spark-1.3-contributor')).toBe(true);
        expect(isContributorTier('muse-spark-1.2-contributor')).toBe(true);
    });

    it('does not catch standard models', () => {
        for (const id of ['muse-spark-1.3', 'muse-image-1.0', 'muse-voice-transcribe-1.0']) {
            expect(isContributorTier(id)).toBe(false);
        }
    });

    it('is anchored, so a model merely mentioning the word is not flagged', () => {
        // The point of anchoring: this must not become a substring search that
        // flags unrelated ids, because a false positive here BLOCKS a model.
        expect(isContributorTier('muse-contributor-notes-1.0')).toBe(false);
        expect(isContributorTier('contributor')).toBe(false);
    });
});

// ─── Enforcement ────────────────────────────────────────────────────

describe('training-eligible models are refused unless permitted', () => {
    it('refuses when the tenant has no policy at all', () => {
        // Fail closed. A tenant that never configured anything has not consented to
        // its prompts becoming training data.
        expectRefusal(() => validateModelPolicy(null, trainingModel), 'MODEL_TRAINS_ON_INPUT');
    });

    it('refuses in open mode, which is the default and would otherwise bypass it', () => {
        // This is the case the check's PLACEMENT exists for: `open` returns early
        // from the mode dispatch, so a check written inside the allowlist/blocklist
        // branches would be unenforced for exactly the tenants who configured least.
        expectRefusal(
            () => validateModelPolicy(policy({ mode: 'open' }), trainingModel),
            'MODEL_TRAINS_ON_INPUT',
        );
    });

    it('refuses when the flag is explicitly false', () => {
        expectRefusal(
            () => validateModelPolicy(policy({ allowTrainingEligibleModels: false }), trainingModel),
            'MODEL_TRAINS_ON_INPUT',
        );
    });

    it('refuses even when an allowlist names the model', () => {
        // Reachability and data handling are independent. Naming a model as reachable
        // is not consent to training on it, so the narrower control must win.
        const p = policy({
            mode: 'allowlist',
            allowedModels: ['meta/muse-spark-1.3-contributor'],
        });
        expectRefusal(() => validateModelPolicy(p, trainingModel), 'MODEL_TRAINS_ON_INPUT');
    });

    it('allows it once the tenant opts in', () => {
        expect(() =>
            validateModelPolicy(policy({ allowTrainingEligibleModels: true }), trainingModel),
        ).not.toThrow();
    });

    it('still applies the reachability rules after opting in', () => {
        // Opting into training eligibility must not become a way around the blocklist.
        const p = policy({
            mode: 'blocklist',
            blockedModels: ['meta/*'],
            allowTrainingEligibleModels: true,
        });
        expectRefusal(() => validateModelPolicy(p, trainingModel), 'MODEL_NOT_ALLOWED');
    });

    it('leaves ordinary models untouched by the new control', () => {
        // The default is deny for TRAINING-ELIGIBLE models only. If this regressed it
        // would deny everything for every tenant with no policy, so it is asserted
        // rather than assumed.
        expect(() => validateModelPolicy(null, model())).not.toThrow();
        expect(() => validateModelPolicy(policy(), model())).not.toThrow();
        expect(() =>
            validateModelPolicy(policy({ allowTrainingEligibleModels: false }), model()),
        ).not.toThrow();
    });

    it('treats a model with the flag absent as not training-eligible', () => {
        // Absent means "no provider declared this", which is every model but Meta's
        // contributor tier. It must not be conflated with `true`.
        expect(() => validateModelPolicy(null, model({ trainsOnInput: undefined }))).not.toThrow();
        expect(() => validateModelPolicy(null, model({ trainsOnInput: false }))).not.toThrow();
    });
});

describe('trainingEligibilityAllowed', () => {
    it('reads absence as declining, not as consent', () => {
        expect(trainingEligibilityAllowed(null)).toBe(false);
        expect(trainingEligibilityAllowed(policy())).toBe(false);
        expect(trainingEligibilityAllowed(policy({ allowTrainingEligibleModels: undefined }))).toBe(
            false,
        );
        expect(trainingEligibilityAllowed(policy({ allowTrainingEligibleModels: true }))).toBe(true);
    });
});

// ─── Change detection must not silently drop new facts ───────────────

describe('sync change detection', () => {
    const base = {
        providerId: 'meta',
        tenantId: 't1',
        providerModelId: 'muse-spark-1.3-contributor',
        modelName: 'muse-spark-1.3-contributor',
        providerName: 'meta',
        region: '',
        inputModalities: ['text'],
        outputModalities: ['text'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active' as const,
        lastSyncedAt: '2026-01-01T00:00:00Z',
    };

    it('detects a newly declared trainsOnInput on an existing row', () => {
        // The defect this replaced: `hasChanges` compared a hand-written subset that
        // omitted this field, so a row synced before the field existed matched on
        // name/modalities/status/streaming, no write happened, and the flag never
        // landed. The policy gate then had nothing to refuse on — and only for
        // tenants who ALREADY had a Meta catalog, since a fresh row takes the
        // `added` path and writes the whole object. It looked correct on a new
        // deployment and was inert on a real one.
        expect(hasChanges(base, { ...base, trainsOnInput: true })).toBe(true);
    });

    it('detects the flag being withdrawn', () => {
        expect(hasChanges({ ...base, trainsOnInput: true }, base)).toBe(true);
    });

    it('still reports no change when nothing meaningful moved', () => {
        expect(hasChanges(base, { ...base })).toBe(false);
    });

    it('ignores lastSyncedAt, so a re-sync does not rewrite every row', () => {
        // This is why the comparison is a subset at all: the timestamp moves every
        // run, and comparing it would turn each sync into a full-table write.
        expect(hasChanges(base, { ...base, lastSyncedAt: '2026-09-09T00:00:00Z' })).toBe(false);
    });

    it('leaves pricing to the pricing step', () => {
        const priced = {
            ...base,
            pricing: { inputPer1kTokens: 1, region: '*', source: 'repository-seed' },
        } as never;
        expect(hasChanges(base, priced)).toBe(false);
    });

    it('compares fields nobody thought to list, which is the point', () => {
        // Guards the inversion rather than any single field: anything the discovery
        // step starts producing is compared by default.
        expect(hasChanges(base, { ...base, inferenceTypesSupported: ['PROVISIONED'] })).toBe(true);
        expect(hasChanges(base, { ...base, region: 'us-east-1' })).toBe(true);
    });
});

describe('the refusal explains itself', () => {
    it('names the model, the reason and the remedy', () => {
        // A bare code tells an operator what happened but not that a tenant setting
        // governs it — the only part they can act on. This is the same standard the
        // provider-error classifier was held to.
        try {
            validateModelPolicy(null, trainingModel);
            throw new Error('expected a refusal');
        } catch (e) {
            const err = e as Error & { code?: string };
            expect(err.code).toBe('MODEL_TRAINS_ON_INPUT');
            expect(err.message).toContain('muse-spark-1.3-contributor');
            expect(err.message).toContain('may train on');
            expect(err.message).toContain('allowTrainingEligibleModels');
        }
    });

    it('leaves the plain reachability refusal unchanged', () => {
        // The optional message must not alter existing call sites, whose message has
        // always been the code itself.
        try {
            validateModelPolicy(
                policy({ mode: 'blocklist', blockedModels: ['meta/*'] }),
                model(),
            );
            throw new Error('expected a refusal');
        } catch (e) {
            expect((e as Error).message).toBe('MODEL_NOT_ALLOWED');
        }
    });
});
