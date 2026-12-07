/**
 * Tests for the media-embedding gates on the inline embed path.
 *
 * The change under test replaced a hard-coded `SYNC_TEXT_ONLY` rejection with a
 * capability question. That check was CORRECT for the catalog it was written
 * against — every multimodal model was async-only, so "not text" and "not servable
 * inline" were the same set — and it encoded that coincidence as a rule. With a
 * synchronous image model in the catalog the two come apart, and these tests pin
 * both halves: image opens for a model that declares it can serve it, and stays shut
 * for everything else.
 *
 * The other three gates here all exist to fail BEFORE inference is paid for, which
 * is the only place failing is cheap.
 */

import { describe, it, expect } from 'vitest';
import {
    assertBatchWithinCap,
    assertCanEmbed,
    assertModelVersion,
    assertModeIsPossible,
    assertSyncModalities,
    syncModalitiesFor,
    AsyncRequiredError,
    BatchTooLargeError,
    ModelVersionMismatchError,
    NotEmbeddableError,
    SyncModalityUnsupportedError,
} from '../../domain/embed-routing.js';
import type { EmbedItem, MediaEmbeddingSpec, ResolvedModel } from '../../domain/models.js';

const DINO_SPEC: MediaEmbeddingSpec = {
    vectorDim: 384,
    inputMedia: 'image/jpeg',
    maxBatch: 256,
    modelVersion: '1.0.0',
};

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'dinov2-vits14-reg-cls',
        type: 'model',
        tenantId: 't-1',
        providerId: 'internal',
        providerModelId: 'dinov2-vits14-reg-cls',
        region: '',
        displayName: '',
        description: '',
        capabilities: ['embed', 'media-embedding'],
        inputModalities: ['image'],
        outputModalities: ['embedding'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: '',
        createdAt: '',
        updatedAt: '',
        version: 1,
        transport: 'internal-lambda',
        mediaEmbedding: DINO_SPEC,
        ...overrides,
    };
}

function textModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return model({
        modelId: 'titan-embed',
        providerId: 'bedrock',
        providerModelId: 'amazon.titan-embed-text-v2:0',
        capabilities: ['embed'],
        inputModalities: ['text'],
        transport: undefined,
        mediaEmbedding: undefined,
        ...overrides,
    });
}

function item(id: string, modality: EmbedItem['modality'] = 'image'): EmbedItem {
    return {
        id,
        modality,
        content: modality === 'text' ? { text: 'hello' } : { s3Uri: `s3://pipeline/frames/${id}.jpg` },
    };
}

describe('which modalities the inline path admits', () => {
    it('admits text and image on a media-embedding model', () => {
        expect(syncModalitiesFor(model())).toEqual(['text', 'image']);
    });

    it('admits text only on every other model', () => {
        expect(syncModalitiesFor(textModel())).toEqual(['text']);
    });

    it('does not admit video or audio even on a media-embedding model', () => {
        // Nothing in this repo can serve them synchronously: the only catalogued
        // multimodal family is async-only and the ONNX function takes still frames.
        // A caller sending a video reference wants clip embeddings, which is the
        // async path's job.
        const allowed = syncModalitiesFor(model());
        expect(allowed).not.toContain('video');
        expect(allowed).not.toContain('audio');
    });
});

describe('assertSyncModalities', () => {
    it('accepts an image batch against a media-embedding model', () => {
        expect(() => assertSyncModalities(model(), [item('frame_1'), item('frame_2')])).not.toThrow();
    });

    it('rejects an image against a text embedding model', () => {
        expect(() => assertSyncModalities(textModel(), [item('frame_1')])).toThrow(
            SyncModalityUnsupportedError,
        );
    });

    it('names the offending item and suggests async', () => {
        // The old SYNC_TEXT_ONLY message did both of these and the replacement must
        // not lose them: the id is how a caller finds the item in a 256-item batch,
        // and the retry is the only action that actually works.
        try {
            assertSyncModalities(textModel(), [item('frame_7')]);
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('frame_7');
            expect((error as Error).message).toContain('async');
        }
    });

    it('rejects video on a media-embedding model', () => {
        expect(() => assertSyncModalities(model(), [item('clip', 'video')])).toThrow(
            SyncModalityUnsupportedError,
        );
    });

    it('accepts text on a media-embedding model', () => {
        // The capability widens the set; it does not replace it.
        expect(() => assertSyncModalities(model(), [item('q', 'text')])).not.toThrow();
    });

    it('carries the SYNC_MODALITY_UNSUPPORTED code', () => {
        try {
            assertSyncModalities(textModel(), [item('x')]);
            expect.unreachable();
        } catch (error) {
            expect((error as SyncModalityUnsupportedError).code).toBe('SYNC_MODALITY_UNSUPPORTED');
        }
    });
});

describe('assertCanEmbed accepts either embedding capability', () => {
    it('accepts a model declaring only media-embedding', () => {
        // Requiring `embed` specifically worked only by accident: a media-embedding
        // entry declaring `embedding` output happens to derive `embed` too, and an
        // entry that stopped doing so would fail claiming it cannot embed.
        const m = model({ capabilities: ['media-embedding'] });
        expect(() => assertCanEmbed(m, [item('f')], 'dino')).not.toThrow();
    });

    it('accepts a model declaring only embed', () => {
        expect(() => assertCanEmbed(textModel(), [item('q', 'text')], 'titan')).not.toThrow();
    });

    it('still rejects a chat model', () => {
        const m = model({ capabilities: ['chat'], mediaEmbedding: undefined });
        expect(() => assertCanEmbed(m, [item('q', 'text')], 'claude')).toThrow(NotEmbeddableError);
    });

    it('names both acceptable capabilities in the refusal', () => {
        const m = model({ capabilities: ['chat'], mediaEmbedding: undefined });
        try {
            assertCanEmbed(m, [item('q', 'text')], 'claude');
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('media-embedding');
        }
    });
});

describe('assertBatchWithinCap', () => {
    it('accepts a batch at the cap', () => {
        const items = Array.from({ length: 256 }, (_, i) => item(`f${i}`));
        expect(() => assertBatchWithinCap(model(), items)).not.toThrow();
    });

    it('rejects one item over the cap', () => {
        const items = Array.from({ length: 257 }, (_, i) => item(`f${i}`));
        expect(() => assertBatchWithinCap(model(), items)).toThrow(BatchTooLargeError);
    });

    it('reads the cap from the catalog rather than a route constant', () => {
        // So a future model with a different ceiling needs no route change, and a
        // caller can window correctly by reading the catalog instead of discovering
        // the limit by rejection.
        const m = model({ mediaEmbedding: { ...DINO_SPEC, maxBatch: 8 } });
        const items = Array.from({ length: 9 }, (_, i) => item(`f${i}`));
        expect(() => assertBatchWithinCap(m, items)).toThrow(/cap of 8/);
    });

    it('does not cap a text model', () => {
        // The text path has no cap today; inventing one here would silently break
        // callers already embedding larger text batches.
        const items = Array.from({ length: 5000 }, (_, i) => item(`t${i}`, 'text'));
        expect(() => assertBatchWithinCap(textModel(), items)).not.toThrow();
    });

    it('names both the count and the cap', () => {
        const items = Array.from({ length: 300 }, (_, i) => item(`f${i}`));
        try {
            assertBatchWithinCap(model(), items);
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('300');
            expect((error as Error).message).toContain('256');
        }
    });
});

describe('assertModelVersion', () => {
    it('passes when the caller pins the version the entry serves', () => {
        expect(() => assertModelVersion(model(), '1.0.0')).not.toThrow();
    });

    it('rejects a pin the entry does not serve', () => {
        // Vectors from two artifact versions share a space only by coincidence, and
        // mixing them degrades every neighbour query in a way no read surfaces.
        expect(() => assertModelVersion(model(), '2.0.0')).toThrow(ModelVersionMismatchError);
    });

    it('is silent when the caller pins nothing', () => {
        // Pinning is opt-in; requiring it would break every existing embed caller.
        expect(() => assertModelVersion(model(), undefined)).not.toThrow();
        expect(() => assertModelVersion(textModel(), undefined)).not.toThrow();
    });

    it('reports an unversioned entry rather than claiming a match', () => {
        expect(() => assertModelVersion(textModel(), '1.0.0')).toThrow(/unversioned/);
    });

    it('names both versions so the mismatch is actionable', () => {
        try {
            assertModelVersion(model(), '0.9.0');
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('0.9.0');
            expect((error as Error).message).toContain('1.0.0');
        }
    });
});

describe('a media-embedding model is still not async-only', () => {
    it('stays on the sync path with async: false', () => {
        // The inline path is the POINT of this capability — if the model were
        // classified async-only the whole change would be inert.
        expect(() => assertModeIsPossible(model(), false, 'dino')).not.toThrow();
    });

    it('an async-only model still refuses a sync request for a media item', () => {
        const marengo = model({
            providerModelId: 'us.twelvelabs.marengo-embed-3-0',
            mediaEmbedding: undefined,
            capabilities: ['embed'],
        });
        const videoItem: EmbedItem = {
            id: 'v-1',
            modality: 'video',
            content: { s3Uri: 's3://b/p.mp4' },
        };
        expect(() => assertModeIsPossible(marengo, false, 'marengo', [videoItem])).toThrow(
            AsyncRequiredError,
        );
    });

    it('but SERVES a text query inline against the same async-only model', () => {
        // Marengo TEXT/IMAGE embeds run through synchronous InvokeModel on Bedrock;
        // this is the search query path and must not be rejected ASYNC_REQUIRED.
        const marengo = model({
            providerModelId: 'us.twelvelabs.marengo-embed-3-0',
            mediaEmbedding: undefined,
            capabilities: ['embed'],
        });
        const textQuery: EmbedItem = {
            id: 'q-1',
            modality: 'text',
            content: { text: 'a red car at night' },
        };
        expect(() => assertModeIsPossible(marengo, false, 'marengo', [textQuery])).not.toThrow();
    });
});


describe('an authored media-embedding declaration is believed about text too', () => {
    // `ALWAYS_SUPPORTED` exempts text from the declared-input-modality check, which is
    // right when the declaration is a PROVIDER'S: those lists are frequently sparse or
    // wrong (Marengo declares SPEECH and not AUDIO), and refusing a legitimate text embed
    // over bad metadata is the worse error.
    //
    // A `mediaEmbedding` spec changes who is speaking. It is the one capability that is
    // declared rather than derived, authored in this repo's own ONNX registry, so its
    // `inputModalities` is the contract rather than a guess. DINOv2 declares `['image']`
    // and has no text path at all — the internal models embed frames through a Lambda
    // invoke, with no AI-SDK provider to fall back to.
    //
    // Before this, a text item passed here, passed the per-modality
    // `assertItemsHaveContent` (satisfied by `content.text`), passed
    // `assertSyncModalities` (which returns ['text','image'] for a media-embedding model),
    // and reached `embedMediaInline` — where it resolved to no media reference and shipped
    // `undefined` into a `references: string[]` payload.

    it('rejects a text item against an internal image-only model', () => {
        expect(() => assertCanEmbed(model(), [item('q', 'text')], 'dinov2')).toThrow(
            NotEmbeddableError,
        );
    });

    it('says what the model actually accepts', () => {
        try {
            assertCanEmbed(model(), [item('q', 'text')], 'dinov2');
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toMatch(/input modalities \[image\], not 'text'/);
        }
    });

    it('still accepts the image items it does declare', () => {
        expect(() => assertCanEmbed(model(), [item('f')], 'dinov2')).not.toThrow();
    });

    it('rejects the mixed batch that produced the undefined reference', () => {
        expect(() =>
            assertCanEmbed(model(), [item('f'), item('caption', 'text')], 'dinov2'),
        ).toThrow(NotEmbeddableError);
    });

    it('leaves a PROVIDER-derived narrow declaration permissive for text', () => {
        // The permissiveness bias is preserved exactly where it was aimed: no
        // `mediaEmbedding` spec means the modality list came from a provider and may be
        // incomplete, so text stays exempt. This is the case
        // `embed-routing.test.ts`'s "always allows text regardless of declared
        // modalities" row covers, and it must keep passing.
        const providerNarrow = model({
            providerId: 'bedrock',
            capabilities: ['embed'],
            inputModalities: ['video'],
            transport: undefined,
            mediaEmbedding: undefined,
        });
        expect(() => assertCanEmbed(providerNarrow, [item('q', 'text')], 'x')).not.toThrow();
    });

    it('still allows anything when the catalog declares no modalities at all', () => {
        // The `declared.length === 0` early return is untouched: a sparsely-catalogued
        // entry is permitted rather than blocked on metadata it never advertised.
        const undescribed = model({ inputModalities: [] });
        expect(() => assertCanEmbed(undescribed, [item('q', 'text')], 'x')).not.toThrow();
    });
});
