/**
 * The published embedding capability surface.
 *
 * These facts exist so that NOTHING has to infer them. Before this, the Marengo
 * family names were hardcoded in three separate places — the provider request
 * builder's default map, the `generate-embeddings` node manifest's dropdown, and the
 * `store-embeddings` routing keys — which meant an encoder with different family
 * names required editing all three, and the first one missed failed at invoke time
 * with a Bedrock `oneOf` error naming every branch of the request schema.
 *
 * The distinction these tests keep sharp is `families` vs `defaultFamilies`. They
 * are different facts and conflating them is what caused the bug this whole surface
 * came out of: the service sent its own narrower default and so suppressed Marengo's
 * transcription family entirely, with nothing anywhere reporting a family had been
 * dropped.
 */

import { describe, it, expect } from 'vitest';
import { embeddingCapabilities, nativeEmbedFamily } from '../../domain/bedrock-families.js';

const MARENGO_3 = 'twelvelabs.marengo-embed-3-0-v1:0';

describe('embeddingCapabilities — Marengo 3.0', () => {
    it('declares all three families', () => {
        expect(embeddingCapabilities(MARENGO_3)?.families).toEqual([
            'visual',
            'audio',
            'transcription',
        ]);
    });

    it('declares all three as the model default too', () => {
        /**
         * Recorded because omitting `embeddingOption` is a REAL request shape with a
         * real meaning, and a UI should be able to show what it produces. The reason
         * it is a separate field from `families` rather than assumed equal: for AUDIO
         * input Marengo's default is `['audio','transcription']`, a strict subset — so
         * "default equals everything" is a Marengo-video fact, not a general one.
         */
        const spec = embeddingCapabilities(MARENGO_3)!;
        expect(spec.defaultFamilies).toEqual(['visual', 'audio', 'transcription']);
        expect(spec.defaultFamilies.every((f) => spec.families.includes(f))).toBe(true);
    });

    it('declares both scopes', () => {
        expect(embeddingCapabilities(MARENGO_3)?.scopes).toEqual(['clip', 'asset']);
    });

    it('declares both segmentation methods', () => {
        expect(embeddingCapabilities(MARENGO_3)?.segmentationMethods).toEqual([
            'dynamic',
            'fixed',
        ]);
    });

    it('declares fusion support', () => {
        expect(embeddingCapabilities(MARENGO_3)?.supportsFused).toBe(true);
    });

    it('does NOT list `fused` as a requestable family', () => {
        /**
         * `fused` comes BACK as an `embeddingOption` value but is asked for through a
         * different parameter (`embeddingType: fused_embedding`). Listing it here would
         * invite sending a value the request schema has no field for — and the two are
         * easy to conflate precisely because the response reuses the option name.
         */
        expect(embeddingCapabilities(MARENGO_3)?.families).not.toContain('fused');
    });

    it('pins the output width as non-negotiable', () => {
        // 3.0 exposes no dimension parameter at all; 2.7 emitted 1024. Published so a
        // UI renders the field read-only rather than letting an author set a number
        // the model silently ignores.
        expect(embeddingCapabilities(MARENGO_3)?.fixedDimension).toBe(512);
    });

    it('applies to every Marengo id, not just the pinned one', () => {
        // The lookup goes through `nativeEmbedFamily`, so a 3.1 or a regional variant
        // inherits the family's declaration rather than silently losing it.
        expect(nativeEmbedFamily('twelvelabs.marengo-embed-3-1-v1:0')).toBe('marengo');
        expect(embeddingCapabilities('twelvelabs.marengo-embed-3-1-v1:0')).not.toBeNull();
    });
});

describe('embeddingCapabilities — models declared to have no option surface', () => {
    it.each([
        ['cohere', 'cohere.embed-english-v3'],
        ['nova-multimodal', 'amazon.nova-2-multimodal-embeddings-v1:0'],
    ])('returns an EMPTY spec for %s, which returns one embedding per input', (_label, id) => {
        /**
         * An empty spec, not `null`, and the distinction is load-bearing:
         *
         *   empty spec = "declared to have no option surface" → every request for a
         *                family, scope, segmentation or fusion is REFUSED, and a UI
         *                hides those controls because the arrays are empty;
         *   null       = "nothing declared / unknown model" → checks are skipped and
         *                the provider decides.
         *
         * Conflating them let a request to FUSE a Cohere embedding through silently,
         * because the `null` lookup skipped the check that should have refused it.
         */
        const spec = embeddingCapabilities(id);
        expect(spec).not.toBeNull();
        expect(spec!.families).toEqual([]);
        expect(spec!.scopes).toEqual([]);
        expect(spec!.segmentationMethods).toEqual([]);
        expect(spec!.supportsFused).toBe(false);
    });

    it('returns null for a model that is not an embedding model at all', () => {
        expect(embeddingCapabilities('anthropic.claude-3-5-sonnet-20241022-v2:0')).toBeNull();
    });

    it('returns null rather than throwing on an empty id', () => {
        // The provider request builder passes `providerModelId ?? ''` when a caller did
        // not supply one, and that must skip the checks rather than crash.
        expect(embeddingCapabilities('')).toBeNull();
    });
});

describe('embeddingCapabilities — the lookup is total', () => {
    it('every native embed family has an explicit entry', () => {
        /**
         * Declared as `Record<NativeEmbedFamily, Spec>` so adding a family to the union
         * without deciding its capabilities is a compile error, not a silent
         * inheritance of Marengo's shape. Asserted at runtime too, because the compile
         * check disappears the moment someone widens the type.
         */
        const ids = {
            cohere: 'cohere.embed-english-v3',
            'nova-multimodal': 'amazon.nova-2-multimodal-embeddings-v1:0',
            marengo: MARENGO_3,
        };
        for (const [family, id] of Object.entries(ids)) {
            expect(nativeEmbedFamily(id), `${family} id no longer classifies`).toBe(family);
            expect(embeddingCapabilities(id), `${family} has no declaration`).not.toBeNull();
        }
    });
});

describe('embeddingCapabilities — Titan Text Embeddings V2', () => {
    const TITAN_V2 = 'amazon.titan-embed-text-v2:0';

    it('declares the three widths the model can be asked for', () => {
        // The declaration the sync text path checks `options.dimension` against, and
        // the one a picker can offer instead of a free number field.
        expect(embeddingCapabilities(TITAN_V2)?.dimensions).toEqual([256, 512, 1024]);
    });

    it('declares a negotiable width, not a fixed one, and an empty option surface', () => {
        const spec = embeddingCapabilities(TITAN_V2)!;
        expect(spec.fixedDimension).toBeUndefined();
        expect(spec.families).toEqual([]);
        expect(spec.scopes).toEqual([]);
        expect(spec.segmentationMethods).toEqual([]);
        expect(spec.supportsFused).toBe(false);
    });

    it('is still not a native family — it embeds through the AI SDK', () => {
        expect(nativeEmbedFamily(TITAN_V2)).toBeNull();
    });

    it('applies to a regional profile id too', () => {
        expect(embeddingCapabilities(`us.${TITAN_V2}`)?.dimensions).toEqual([256, 512, 1024]);
    });

    it('does not extend to Titan Text v1, which has no dimension parameter', () => {
        expect(embeddingCapabilities('amazon.titan-embed-text-v1')).toBeNull();
    });
});
