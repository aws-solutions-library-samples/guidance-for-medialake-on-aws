/**
 * The Strands Decider's catalog row and the /decide route's tenant boundary.
 *
 * - a `decide` registry entry becomes a row with text+image in, metadata out, and a
 *   `decision` spec — never `audioAnalysis`, which would mis-declare it as reading sound;
 * - `deriveCapabilities` reads `decide` from that spec's presence, like media-embedding;
 * - the route's image guard accepts only s3 references under the caller's tenant prefix
 *   in the derived or pipeline bucket, and refuses everything else BEFORE invocation.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

describe('decide catalog row', () => {
    it('renders a decide entry with a decision spec and no audioAnalysis', async () => {
        const { syncInternalAudioModels } = await import('../../workers/catalog-sync/sync-internal-audio.js');
        const rows = syncInternalAudioModels('tenant-a', [
            {
                modelId: 'strands-decider-2b-v21-onnx-q8',
                version: '1.0.0',
                capability: 'decide',
                transport: 'internal-lambda',
                maxDurationSeconds: 1,
            },
            {
                modelId: 'whisper-large-v3-turbo-ct2',
                version: '1.0.0',
                capability: 'transcribe',
                transport: 'internal-lambda',
                maxDurationSeconds: 7200,
            },
        ]);
        const decider = rows.find((r) => r.providerModelId === 'strands-decider-2b-v21-onnx-q8');
        expect(decider).toBeDefined();
        expect(decider?.inputModalities).toEqual(['text', 'image']);
        expect(decider?.outputModalities).toEqual(['metadata']);
        expect(decider?.decision).toEqual({ modelVersion: '1.0.0', maxImages: 4, maxLength: 4096 });
        expect(decider?.audioAnalysis).toBeUndefined();
        expect(decider?.transport).toBe('internal-lambda');
        const whisper = rows.find((r) => r.providerModelId === 'whisper-large-v3-turbo-ct2');
        expect(whisper?.inputModalities).toEqual(['audio']);
        expect(whisper?.decision).toBeUndefined();
    });

    it('derives the decide capability from the decision spec and nothing else', async () => {
        const { deriveCapabilities } = await import('../../domain/catalog-resolver.js');
        const base = {
            providerId: 'internal',
            tenantId: 't',
            providerModelId: 'm',
            modelName: 'm',
            providerName: 'Media Lake (Self-hosted)',
            region: '',
            inputModalities: ['text', 'image'],
            outputModalities: ['metadata'],
            responseStreamingSupported: false,
            inferenceTypesSupported: ['ON_DEMAND'],
            status: 'active' as const,
            lastSyncedAt: new Date().toISOString(),
            transport: 'internal-lambda' as const,
        };
        expect(deriveCapabilities({ ...base, decision: { modelVersion: '1', maxImages: 4, maxLength: 4096 } })).toContain('decide');
        expect(deriveCapabilities(base)).not.toContain('decide');
    });
});

describe('/decide image boundary', () => {
    beforeEach(() => {
        vi.resetModules();
        process.env.DERIVED_BUCKET = 'derived-bucket';
        process.env.PIPELINE_BUCKET = 'pipeline-bucket';
    });

    it('allows the caller tenant prefixes in both buckets and refuses the rest', async () => {
        const { allowedImagePrefixes, assertImagesAllowed, ImageReferenceNotAllowedError } = await import(
            '../../api/routes/decide.js'
        );
        const prefixes = allowedImagePrefixes('acme');
        expect(prefixes).toEqual([
            's3://derived-bucket/tenant/acme/',
            's3://pipeline-bucket/tenants/acme/',
        ]);
        expect(() =>
            assertImagesAllowed(
                ['s3://derived-bucket/tenant/acme/assets/a/representations/r/v1/f.jpg'],
                prefixes,
            ),
        ).not.toThrow();
        // another tenant, the wrong bucket, an https URL, and a prefix-only key
        for (const bad of [
            's3://derived-bucket/tenant/other/assets/a/f.jpg',
            's3://some-other-bucket/tenant/acme/f.jpg',
            'https://derived-bucket.s3.amazonaws.com/tenant/acme/f.jpg',
            's3://derived-bucket/tenant/acme/',
        ]) {
            expect(() => assertImagesAllowed([bad], prefixes)).toThrow(ImageReferenceNotAllowedError);
        }
    });
});
