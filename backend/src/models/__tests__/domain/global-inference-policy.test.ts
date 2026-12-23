/**
 * The tenant opt-in for Bedrock's global cross-Region inference profile.
 *
 * Deny-by-default, like training eligibility: a model that offers no profile inside
 * the deployment's geography (TwelveLabs Pegasus 1.5 from eu-west-1) may only be
 * routed through `global.` — which can process the request in any commercial
 * Region — when the tenant said so.
 *
 */

import { describe, expect, it } from 'vitest';
import {
    ForbiddenError,
    globalInferenceAllowed,
    isAllowedByPolicy,
    policyRefusal,
    validateModelPolicy,
} from '../../domain/policy-checker.js';
import type { ModelPolicy, ResolvedModel } from '../../domain/models.js';

const PEGASUS = 'twelvelabs.pegasus-1-5-v1:0';

function policy(overrides: Partial<ModelPolicy> = {}): ModelPolicy {
    return {
        tenantId: 't',
        mode: 'open',
        allowedModels: [],
        blockedModels: [],
        allowCustomModels: true,
        allowTrainingEligibleModels: false,
        allowGlobalCrossRegionInference: false,
        updatedBy: 'u',
        updatedAt: '2026-10-09T00:00:00Z',
        ...overrides,
    };
}

/** Pegasus 1.5 as the catalog sync records it in eu-west-1: global profile only. */
const euPegasus = {
    providerId: 'bedrock',
    providerModelId: PEGASUS,
    region: 'eu-west-1',
    inferenceTypesSupported: ['INFERENCE_PROFILE'],
    globalInferenceProfileId: `global.${PEGASUS}`,
    inferenceProfileRegion: 'eu-west-1',
};

/** The same model in us-east-1, where a geographic `us.` profile exists. */
const usPegasus = {
    ...euPegasus,
    region: 'us-east-1',
    geoInferenceProfileId: `us.${PEGASUS}`,
    inferenceProfileRegion: 'us-east-1',
};

describe('global cross-Region inference policy', () => {
    it('refuses a global-only route when no policy exists (absence is deny)', () => {
        expect(globalInferenceAllowed(null)).toBe(false);
        expect(policyRefusal(null, euPegasus)).toBe('GLOBAL_INFERENCE_NOT_ALLOWED');
    });

    it('refuses it under an open policy that never opted in', () => {
        expect(policyRefusal(policy(), euPegasus)).toBe('GLOBAL_INFERENCE_NOT_ALLOWED');
    });

    it('allows it once the tenant opts in', () => {
        expect(policyRefusal(policy({ allowGlobalCrossRegionInference: true }), euPegasus)).toBeNull();
    });

    it('never applies where a geographic profile exists', () => {
        expect(policyRefusal(null, usPegasus)).toBeNull();
    });

    it('never applies to a model invoked on demand, or to another provider', () => {
        expect(
            policyRefusal(null, { ...euPegasus, inferenceTypesSupported: ['ON_DEMAND', 'INFERENCE_PROFILE'] }),
        ).toBeNull();
        expect(policyRefusal(null, { ...euPegasus, providerId: 'twelvelabs' })).toBeNull();
    });

    it('treats a directly named global profile id as a global route', () => {
        expect(
            policyRefusal(null, { providerId: 'bedrock', providerModelId: `global.${PEGASUS}`, region: 'us-east-1' }),
        ).toBe('GLOBAL_INFERENCE_NOT_ALLOWED');
    });

    it('keeps the training check first', () => {
        expect(policyRefusal(null, { ...euPegasus, trainsOnInput: true })).toBe('MODEL_TRAINS_ON_INPUT');
    });

    it('still applies the allow/block lists after the opt-in', () => {
        expect(
            policyRefusal(
                policy({ allowGlobalCrossRegionInference: true, mode: 'blocklist', blockedModels: ['bedrock/*'] }),
                euPegasus,
            ),
        ).toBe('MODEL_NOT_ALLOWED');
    });

    it('surfaces the refusal to the picker feed', () => {
        expect(isAllowedByPolicy(null, euPegasus)).toBe(false);
        expect(isAllowedByPolicy(policy({ allowGlobalCrossRegionInference: true }), euPegasus)).toBe(true);
    });

    it('throws a 403 that names the setting an administrator can change', () => {
        let thrown: unknown;
        try {
            validateModelPolicy(null, euPegasus as unknown as ResolvedModel);
        } catch (error) {
            thrown = error;
        }
        expect(thrown).toBeInstanceOf(ForbiddenError);
        expect((thrown as ForbiddenError).code).toBe('GLOBAL_INFERENCE_NOT_ALLOWED');
        expect((thrown as ForbiddenError).statusCode).toBe(403);
        expect((thrown as Error).message).toContain('allowGlobalCrossRegionInference');
    });
});
