/**
 * Which id a Bedrock model is invoked with — discovered profiles before the
 * Region-derived guess, geographic before global.
 *
 */

import { describe, expect, it } from 'vitest';
import {
    classifyProfileForRegion,
    geoProfilePreference,
    isInferenceProfileId,
    pinnedRegionApplies,
    routesGlobally,
    selectInferenceTarget,
    stripInferenceProfilePrefix,
} from '../../domain/inference-profile.js';

const PEGASUS = 'twelvelabs.pegasus-1-5-v1:0';

describe('selectInferenceTarget', () => {
    it('invokes an on-demand model by its own id', () => {
        expect(
            selectInferenceTarget({
                providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
                region: 'us-east-1',
                inferenceTypesSupported: ['ON_DEMAND', 'INFERENCE_PROFILE'],
            }),
        ).toEqual({ id: 'anthropic.claude-3-haiku-20240307-v1:0', route: 'model' });
    });

    it('uses the discovered geographic profile', () => {
        expect(
            selectInferenceTarget({
                providerModelId: PEGASUS,
                region: 'us-east-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
                geoInferenceProfileId: `us.${PEGASUS}`,
                globalInferenceProfileId: `global.${PEGASUS}`,
                inferenceProfileRegion: 'us-east-1',
            }),
        ).toEqual({ id: `us.${PEGASUS}`, route: 'geo' });
    });

    it('falls back to the discovered global profile when the geography has none (Pegasus 1.5 in eu-west-1)', () => {
        const facts = {
            providerModelId: PEGASUS,
            region: 'eu-west-1',
            inferenceTypesSupported: ['INFERENCE_PROFILE'],
            globalInferenceProfileId: `global.${PEGASUS}`,
            inferenceProfileRegion: 'eu-west-1',
        };
        // The Region-derived prefix would be `eu.twelvelabs.pegasus-1-5-v1:0`, which
        // Bedrock refuses: "The provided model identifier is invalid."
        expect(selectInferenceTarget(facts)).toEqual({ id: `global.${PEGASUS}`, route: 'global' });
        expect(routesGlobally(facts)).toBe(true);
    });

    it('derives the prefix from the Region when the row records no discovery', () => {
        // Discovery failed for the sync (the listing errored), so nothing was recorded.
        expect(
            selectInferenceTarget({
                providerModelId: 'anthropic.claude-sonnet-4-20250514-v1:0',
                region: 'eu-west-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
            }),
        ).toEqual({ id: 'eu.anthropic.claude-sonnet-4-20250514-v1:0', route: 'derived' });
    });

    it('derives the prefix when discovery ran but found no profile for the model', () => {
        expect(
            selectInferenceTarget({
                providerModelId: 'anthropic.claude-sonnet-4-20250514-v1:0',
                region: 'eu-west-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
                inferenceProfileRegion: 'eu-west-1',
            }),
        ).toEqual({ id: 'eu.anthropic.claude-sonnet-4-20250514-v1:0', route: 'derived' });
    });

    it('ignores profiles discovered for another Region than the call', () => {
        expect(
            selectInferenceTarget({
                providerModelId: PEGASUS,
                region: 'us-west-2',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
                globalInferenceProfileId: `global.${PEGASUS}`,
                inferenceProfileRegion: 'eu-west-1',
            }),
        ).toEqual({ id: `us.${PEGASUS}`, route: 'derived' });
    });

    it('never double-prefixes a profile id, and reports a named global id as global', () => {
        expect(
            selectInferenceTarget({
                providerModelId: `us.${PEGASUS}`,
                region: 'us-east-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
            }),
        ).toEqual({ id: `us.${PEGASUS}`, route: 'profile-id' });
        expect(
            selectInferenceTarget({
                providerModelId: `global.${PEGASUS}`,
                region: 'us-east-1',
                inferenceTypesSupported: ['INFERENCE_PROFILE'],
            }),
        ).toEqual({ id: `global.${PEGASUS}`, route: 'global' });
    });
});

describe('profile helpers', () => {
    it('recognizes and strips every system-defined prefix', () => {
        for (const prefix of ['us', 'us-gov', 'eu', 'apac', 'jp', 'au', 'ca', 'in', 'global']) {
            expect(isInferenceProfileId(`${prefix}.${PEGASUS}`)).toBe(true);
            expect(stripInferenceProfilePrefix(`${prefix}.${PEGASUS}`)).toBe(PEGASUS);
        }
        expect(isInferenceProfileId(PEGASUS)).toBe(false);
        expect(stripInferenceProfilePrefix('arn:aws:bedrock:us-east-1:1:inference-profile/x')).toBe(
            'arn:aws:bedrock:us-east-1:1:inference-profile/x',
        );
    });

    it('prefers the most local geography a Region belongs to', () => {
        expect(geoProfilePreference('ca-central-1')).toEqual(['ca', 'us']);
        expect(geoProfilePreference('ap-northeast-1')).toEqual(['jp', 'apac']);
        expect(geoProfilePreference('ap-southeast-2')).toEqual(['au', 'apac']);
        expect(geoProfilePreference('ap-south-1')).toEqual(['in', 'apac']);
        expect(geoProfilePreference('ap-south-2')).toEqual(['in', 'apac']);
        expect(geoProfilePreference('sa-east-1')).toEqual([]);
    });

    it('classifies a Region\'s profiles, refusing another geography\'s', () => {
        expect(classifyProfileForRegion(`global.${PEGASUS}`, 'eu-west-1')).toEqual({
            modelId: PEGASUS,
            scope: 'global',
            prefix: 'global',
        });
        expect(classifyProfileForRegion(`us.${PEGASUS}`, 'us-west-2')).toEqual({
            modelId: PEGASUS,
            scope: 'geo',
            prefix: 'us',
        });
        // Mumbai keeps Sonnet 5 in India (the profile the infra resolver seeds there).
        expect(classifyProfileForRegion('in.anthropic.claude-sonnet-5', 'ap-south-1')).toEqual({
            modelId: 'anthropic.claude-sonnet-5',
            scope: 'geo',
            prefix: 'in',
        });
        // A São Paulo deployment must not drift into the US geography unasked.
        expect(classifyProfileForRegion(`us.${PEGASUS}`, 'sa-east-1')).toBeNull();
    });
});

describe('pinnedRegionApplies', () => {
    it('applies when either Region is missing', () => {
        expect(pinnedRegionApplies(undefined, 'eu-west-1')).toBe(true);
        expect(pinnedRegionApplies('us-east-1', undefined)).toBe(true);
        expect(pinnedRegionApplies('', 'eu-west-1')).toBe(true);
    });

    it('applies within one geography and not across two', () => {
        expect(pinnedRegionApplies('us-west-2', 'us-east-1')).toBe(true);
        expect(pinnedRegionApplies('eu-central-1', 'eu-west-1')).toBe(true);
        expect(pinnedRegionApplies('us-east-1', 'eu-west-1')).toBe(false);
        expect(pinnedRegionApplies('eu-west-1', 'ap-southeast-2')).toBe(false);
    });

    it('treats Canada as its own geography, not the US one', () => {
        expect(pinnedRegionApplies('us-east-1', 'ca-central-1')).toBe(false);
        expect(pinnedRegionApplies('ca-central-1', 'us-east-1')).toBe(false);
        expect(pinnedRegionApplies('ca-central-1', 'ca-central-1')).toBe(true);
        expect(pinnedRegionApplies('ca-west-1', 'ca-central-1')).toBe(true);
    });

    it('treats Regions without a derivable geography as the same only when equal', () => {
        expect(pinnedRegionApplies('sa-east-1', 'sa-east-1')).toBe(true);
        expect(pinnedRegionApplies('sa-east-1', 'me-south-1')).toBe(false);
        expect(pinnedRegionApplies('sa-east-1', 'us-east-1')).toBe(false);
    });
});
