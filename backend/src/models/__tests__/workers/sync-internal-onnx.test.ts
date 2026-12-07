/**
 * Tests for the ONNX media-embedding catalog.
 *
 * Every entry comes from an installed `embed` Model on `lambda-container`, and its width
 * from the package's reviewed `spec.embedding` — the contract the serving image reads too.
 * The reason is drift: a catalog entry claiming 384 dimensions against an artifact
 * producing something else corrupts an index rather than erroring.
 */

import { describe, it, expect } from 'vitest';
import {
    ONNX_INPUT_MEDIA,
    ONNX_MAX_BATCH,
    loadRuntimeOnnxEntries,
    onnxEntriesFromRuntime,
    onnxEntryFromRuntime,
    syncInternalOnnxModels,
    toMediaEmbeddingSpec,
    type OnnxCatalogEntry,
} from '../../workers/catalog-sync/sync-internal-onnx.js';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import { catalogRow } from '../../infra/runtime-descriptors.js';
import { fixtureView } from '../infra/runtime-fixture.js';
import { lambdaView } from '../infra/runtime-lambda-fixture.js';

const EMBEDDING = {
    input_name: 'pixel_values',
    input_shape: [null, 3, 224, 224],
    output_name: 'cls_embedding',
    output_dim: 384,
};

function dinoRow(opts: Parameters<typeof lambdaView>[1] = {}) {
    return catalogRow(
        lambdaView('dinov2-vits14-reg-cls', {
            capability: 'embed',
            displayName: 'DINOv2 ViT-S/14 (registers, CLS)',
            embedding: EMBEDDING,
            speech: null,
            ...opts,
        }),
        'home',
    );
}

const DINO: OnnxCatalogEntry = {
    modelId: 'dinov2-vits14-reg-cls',
    displayName: 'DINOv2 ViT-S/14 (registers, CLS)',
    version: '1.0.0',
    vectorDim: 384,
    inputMedia: ONNX_INPUT_MEDIA,
    maxBatch: ONNX_MAX_BATCH,
};

describe('onnxEntryFromRuntime', () => {
    it("builds the entry from the descriptor's embedding contract", () => {
        expect(onnxEntryFromRuntime(dinoRow())).toEqual(DINO);
    });

    it('skips a model that is not embed, and one not on lambda-container', () => {
        const sagemaker = fixtureView();
        sagemaker.model.descriptor!.capability = 'embed';
        expect(
            onnxEntriesFromRuntime([
                catalogRow(lambdaView('whisper-small-onnx', { speech: null }), 'home'),
                catalogRow(sagemaker, 'home'),
            ]),
        ).toEqual([]);
    });

    it('refuses an embed model whose contract names no output_dim', () => {
        expect(onnxEntryFromRuntime(dinoRow({ embedding: { ...EMBEDDING, output_dim: 0 } }))).toBeNull();
        expect(onnxEntryFromRuntime(dinoRow({ embedding: null }))).toBeNull();
    });

    it('publishes nothing when no runtime table is wired', async () => {
        await expect(loadRuntimeOnnxEntries(null)).resolves.toEqual([]);
    });
});

describe('toMediaEmbeddingSpec', () => {
    it('maps the entry onto the contract terms, with the installed version', () => {
        expect(toMediaEmbeddingSpec(DINO)).toEqual({
            vectorDim: 384,
            inputMedia: 'image/jpeg',
            maxBatch: 256,
            modelVersion: '1.0.0',
        });
    });
});

describe('syncInternalOnnxModels', () => {
    it('returns nothing when no embedding model is installed', () => {
        expect(syncInternalOnnxModels('t-1', [])).toEqual([]);
    });

    it('declares the internal-lambda transport, image in and embedding out', () => {
        const [model] = syncInternalOnnxModels('t-1', [DINO]);
        expect(model).toMatchObject({
            providerId: 'internal',
            tenantId: 't-1',
            providerModelId: 'dinov2-vits14-reg-cls',
            modelName: 'DINOv2 ViT-S/14 (registers, CLS)',
            transport: 'internal-lambda',
            inputModalities: ['image'],
            outputModalities: ['embedding'],
            responseStreamingSupported: false,
            inferenceTypesSupported: ['ON_DEMAND'],
            region: '',
            mediaEmbedding: toMediaEmbeddingSpec(DINO),
        });
    });

    it('falls back to the model id when no display name is known', () => {
        const [model] = syncInternalOnnxModels('t-1', [{ ...DINO, displayName: undefined }]);
        expect(model!.modelName).toBe('dinov2-vits14-reg-cls');
    });
});

describe('the seeded entry derives the media-embedding capability', () => {
    const pm = () => syncInternalOnnxModels('t-1', [DINO])[0]!;

    it('derives media-embedding from the declared spec', () => {
        expect(deriveCapabilities(pm())).toContain('media-embedding');
    });

    it('also derives embed, since the output modality says so', () => {
        expect(deriveCapabilities(pm())).toContain('embed');
    });

    it('does not derive chat', () => {
        expect(deriveCapabilities(pm())).not.toContain('chat');
    });

    it('does not derive media-embedding for a model without the spec', () => {
        // The declared-not-derived rule: inferring it from "non-text input + embedding
        // output" would catch TwelveLabs Marengo, which is async-only.
        const marengo = {
            ...pm(),
            providerModelId: 'twelvelabs.marengo-embed-3-0',
            mediaEmbedding: undefined,
            inputModalities: ['text', 'image', 'speech', 'video'],
        };
        expect(deriveCapabilities(marengo)).not.toContain('media-embedding');
        expect(deriveCapabilities(marengo)).toContain('embed');
    });
});
