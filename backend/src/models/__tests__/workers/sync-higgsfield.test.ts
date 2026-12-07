/**
 * Unit tests for the curated Higgsfield catalog sync:
 * workers/catalog-sync/sync-higgsfield.ts
 *
 * Higgsfield publishes no list-models API, so the "sync" reads a declared list.
 * These tests pin the properties that matter for a curated catalog: the endpoint
 * path is carried through as the `providerModelId` verbatim (a typo there is a 404
 * at submit time), every row is attributed to the `higgsfield` provider, streaming
 * is off (generation is async), and both image and video families are present with
 * the right modality pairs so `deriveCapabilities` classifies them downstream.
 */
import { describe, it, expect } from 'vitest';
import {
    syncHiggsfieldModels,
    HIGGSFIELD_MODELS,
} from '../../workers/catalog-sync/sync-higgsfield.js';

describe('syncHiggsfieldModels', () => {
    it('maps every curated definition to a higgsfield provider row', async () => {
        const models = await syncHiggsfieldModels('tenant-1');
        expect(models).toHaveLength(HIGGSFIELD_MODELS.length);
        expect(models.every((m) => m.providerId === 'higgsfield')).toBe(true);
        expect(models.every((m) => m.tenantId === 'tenant-1')).toBe(true);
    });

    it('carries the endpoint path through as the providerModelId', async () => {
        const models = await syncHiggsfieldModels('tenant-1');
        const soul = models.find((m) => m.modelName === 'SOUL V2 (Standard)');
        expect(soul?.providerModelId).toBe('higgsfield-ai/soul/v2/standard');
        const seedance = models.find((m) => m.providerModelId === 'bytedance/seedance-2.5/text-to-video');
        expect(seedance).toBeDefined();
    });

    it('marks generation models non-streaming and on-demand', async () => {
        const models = await syncHiggsfieldModels('tenant-1');
        expect(models.every((m) => m.responseStreamingSupported === false)).toBe(true);
        expect(models.every((m) => m.inferenceTypesSupported.includes('ON_DEMAND'))).toBe(true);
        expect(models.every((m) => m.status === 'active')).toBe(true);
    });

    it('includes both image and video families with correct modalities', async () => {
        const models = await syncHiggsfieldModels('tenant-1');
        const image = models.filter((m) => m.outputModalities.includes('image'));
        const video = models.filter((m) => m.outputModalities.includes('video'));
        expect(image.length).toBeGreaterThan(0);
        expect(video.length).toBeGreaterThan(0);
        // Every image model takes text; every video model outputs video.
        expect(image.every((m) => m.inputModalities.includes('text'))).toBe(true);
        expect(video.every((m) => m.outputModalities.includes('video'))).toBe(true);
    });

    it('ignores the api key (curated catalog needs none)', async () => {
        const withKey = await syncHiggsfieldModels('tenant-1', 'some-key');
        const withoutKey = await syncHiggsfieldModels('tenant-1');
        expect(withKey.map((m) => m.providerModelId)).toEqual(
            withoutKey.map((m) => m.providerModelId),
        );
    });

    it('has no duplicate endpoint ids', () => {
        const ids = HIGGSFIELD_MODELS.map((m) => m.endpoint);
        expect(new Set(ids).size).toBe(ids.length);
    });
});
