/**
 * Tests for the embed sync/async decision and the boundary guards.
 *
 * The decision this module makes cannot be delegated to the caller: whether an
 * embedding is synchronous is a property of the *model*. TwelveLabs Marengo
 * Embed 2.7 / 3.0 on Bedrock expose only `StartAsyncInvoke` — there is no
 * `InvokeModel` for them — so a caller asking for a synchronous video embedding
 * is asking for something that cannot exist. These tests pin that a request for
 * the impossible mode is REJECTED rather than silently upgraded, because a caller
 * that asked for an inline answer and received a job envelope would parse the
 * envelope as an embedding.
 */

import { describe, it, expect } from 'vitest';
import fc from 'fast-check';
import {
    aiSdkEmbedDimensionRefusal,
    assertCanEmbed,
    assertItemsHaveContent,
    assertModeIsPossible,
    decideExecutionMode,
    isAsyncOnlyEmbedModel,
    mediaReferenceOf,
    textOf,
    AsyncRequiredError,
    InvalidEmbedItemError,
    NotEmbeddableError,
} from '../../domain/embed-routing.js';
import type { EmbedItem, ResolvedModel } from '../../domain/models.js';

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'm-1',
        type: 'model',
        tenantId: 't-1',
        providerId: 'bedrock',
        providerModelId: 'amazon.titan-embed-text-v2:0',
        region: 'us-east-1',
        displayName: '',
        description: '',
        capabilities: ['embed'],
        inputModalities: ['text'],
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
        ...overrides,
    } as ResolvedModel;
}

const textItem = (text = 'a field at dusk'): EmbedItem => ({
    id: 'a-1',
    modality: 'text',
    content: { text },
});

const mediaItem = (
    modality: 'image' | 'video' | 'audio' = 'video',
    content: Record<string, unknown> = { s3Uri: 's3://b/p.mp4' },
): EmbedItem => ({ id: 'a-1', modality, content });

describe('isAsyncOnlyEmbedModel', () => {
    it('recognizes Marengo by model id', () => {
        expect(
            isAsyncOnlyEmbedModel(model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' })),
        ).toBe(true);
    });

    it('recognizes a regional inference-profile id too', () => {
        expect(
            isAsyncOnlyEmbedModel(
                model({ providerModelId: 'us.twelvelabs.marengo-embed-2-7-v1:0' }),
            ),
        ).toBe(true);
    });

    it('matches by substring so a NEW Marengo point version is not missed', () => {
        // An exact-id allowlist would route a brand-new Marengo through the sync
        // path, where it fails as "model does not support InvokeModel" — the least
        // actionable error in the whole flow.
        expect(
            isAsyncOnlyEmbedModel(model({ providerModelId: 'twelvelabs.marengo-embed-9-9-v1:0' })),
        ).toBe(true);
    });

    it('honors an explicit catalog marker', () => {
        // `asyncOnly` is a legacy marker the code still reads but ModelMetadata no longer declares.
        const legacy = { asyncOnly: true } as unknown as ResolvedModel['metadata'];
        expect(isAsyncOnlyEmbedModel(model({ metadata: legacy }))).toBe(true);
        expect(isAsyncOnlyEmbedModel(model({ metadata: { invocationMode: 'async' } }))).toBe(true);
    });

    it('does not infer async-only from non-streaming plus async-capable', () => {
        // Plenty of sync models are non-streaming; inferring from those two flags
        // would send ordinary text models down the job path.
        expect(
            isAsyncOnlyEmbedModel(model({ supportsStreaming: false, supportsAsyncJobs: true })),
        ).toBe(false);
    });

    it('treats a plain text embedding model as synchronous', () => {
        expect(isAsyncOnlyEmbedModel(model())).toBe(false);
    });
});

describe('decideExecutionMode', () => {
    it('honors an explicit async request for a sync-capable model', () => {
        // Running a sync model through the job path is always legal — it is how a
        // caller embeds a batch it does not want to wait for.
        expect(decideExecutionMode(model(), true)).toBe('async');
    });

    it('defaults a sync-capable model to inline', () => {
        expect(decideExecutionMode(model(), false)).toBe('sync');
    });

    it('routes an async-only model to async for a media item even without the flag', () => {
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        // `false` is the whole point: with `true` the flag alone decides and the
        // assertion would pass even if the model were never inspected. A VIDEO item
        // is the modality Marengo genuinely cannot serve inline.
        expect(decideExecutionMode(marengo, false, [mediaItem('video')])).toBe('async');
    });

    it('routes an async-only model SYNC for a text item — the query path', () => {
        // Marengo on Bedrock serves TEXT (and IMAGE) through synchronous
        // `InvokeModel`; only VIDEO/AUDIO are async. A search embedding its text
        // query must run inline, not come back as a job id.
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        expect(decideExecutionMode(marengo, false, [textItem()])).toBe('sync');
    });

    it('routes async when a batch MIXES an inline-servable and a media item', () => {
        // A batch is only as sync as its least-servable item: one video part makes
        // the whole call async so the caller gets one coherent job envelope.
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        expect(decideExecutionMode(marengo, false, [textItem(), mediaItem('video')])).toBe(
            'async',
        );
    });
});

describe('assertModeIsPossible', () => {
    it('rejects an inline request for a MEDIA item against an async-only model', () => {
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        expect(() =>
            assertModeIsPossible(marengo, false, 'marengo', [mediaItem('video')]),
        ).toThrow(AsyncRequiredError);
    });

    it('names the remedy in the message', () => {
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        try {
            assertModeIsPossible(marengo, false, 'marengo', [mediaItem('video')]);
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain("'async': true");
            expect((error as Error).message).toContain('marengo');
        }
    });

    it('ALLOWS an inline request for a TEXT item against Marengo — the query path', () => {
        // The regression this pins: a synchronous text-query embed against Marengo
        // used to be rejected ASYNC_REQUIRED, which made semantic search impossible
        // because the query could never be embedded in the request/response cycle.
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        expect(() =>
            assertModeIsPossible(marengo, false, 'marengo', [textItem()]),
        ).not.toThrow();
    });

    it('allows an async request against an async-only model', () => {
        const marengo = model({ providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0' });
        expect(() =>
            assertModeIsPossible(marengo, true, 'marengo', [mediaItem('video')]),
        ).not.toThrow();
    });

    it('allows either mode for a sync-capable model', () => {
        expect(() => assertModeIsPossible(model(), false, 'titan', [textItem()])).not.toThrow();
        expect(() => assertModeIsPossible(model(), true, 'titan', [textItem()])).not.toThrow();
    });
});

describe('assertCanEmbed', () => {
    it('rejects a model without the embed capability', () => {
        // Without this the reference reaches embedMany() and fails with an
        // SDK-internal error that names neither the model nor the mistake.
        const chat = model({ capabilities: ['chat'] });
        expect(() => assertCanEmbed(chat, [textItem()], 'claude')).toThrow(NotEmbeddableError);
    });

    it('lists the capabilities it actually has', () => {
        const chat = model({ capabilities: ['chat', 'image'] });
        try {
            assertCanEmbed(chat, [textItem()], 'claude');
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('chat, image');
        }
    });

    it('rejects a modality the model does not accept', () => {
        const textOnly = model({ inputModalities: ['text'] });
        expect(() => assertCanEmbed(textOnly, [mediaItem('video')], 'titan')).toThrow(
            NotEmbeddableError,
        );
    });

    it('accepts a declared media modality', () => {
        const multimodal = model({
            providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
            inputModalities: ['text', 'image', 'video', 'audio'],
        });
        expect(() => assertCanEmbed(multimodal, [mediaItem('video')], 'marengo')).not.toThrow();
    });

    describe("against Marengo's REAL catalog entry", () => {
        // Verified against `bedrock:ListFoundationModels` in us-east-1:
        //   twelvelabs.marengo-embed-3-0-v1:0
        //   inputModalities = [TEXT, IMAGE, SPEECH, VIDEO]
        // Note SPEECH, not AUDIO. Before the alias map this rejected every audio
        // embed against the only model that can serve one, with the
        // self-contradictory message "accepts [... speech ...], not 'audio'".
        const marengo = model({
            providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
            inputModalities: ['TEXT', 'IMAGE', 'SPEECH', 'VIDEO'],
        });

        it.each(['video', 'image', 'audio'] as const)('accepts %s', (modality) => {
            expect(() => assertCanEmbed(marengo, [mediaItem(modality)], 'marengo')).not.toThrow();
        });

        it('accepts text', () => {
            expect(() => assertCanEmbed(marengo, [textItem()], 'marengo')).not.toThrow();
        });

        it('maps audio onto the provider’s SPEECH declaration', () => {
            // The specific regression: `audio` is nowhere in the declared list.
            expect(marengo.inputModalities?.map((m) => m.toLowerCase())).not.toContain('audio');
            expect(() => assertCanEmbed(marengo, [mediaItem('audio')], 'marengo')).not.toThrow();
        });
    });

    it('still rejects a modality no alias covers', () => {
        // The alias map WIDENS the comparison; it does not disable it. `audio`
        // resolves through the SPEECH alias, but a declared list without any
        // alias for the requested modality must still bite.
        const textOnly = model({ inputModalities: ['text'] });
        expect(() => assertCanEmbed(textOnly, [mediaItem('audio')], 'titan')).toThrow(
            NotEmbeddableError,
        );

        const noVideo = model({ inputModalities: ['TEXT', 'IMAGE'] });
        expect(() => assertCanEmbed(noVideo, [mediaItem('video')], 'some-model')).toThrow(
            NotEmbeddableError,
        );
    });

    it('always allows text regardless of declared modalities', () => {
        const sparse = model({ inputModalities: ['video'] });
        expect(() => assertCanEmbed(sparse, [textItem()], 'x')).not.toThrow();
    });

    it('allows anything through when the catalog declares no modalities', () => {
        // Best-effort: a sparsely-catalogued model is permitted rather than
        // blocked on missing metadata it never advertised.
        //
        // This early-return is precisely why the inline path in
        // `api/routes/embed.ts` needs its own text-only guard: a media item
        // against a sparsely-catalogued, sync-capable model passes here, and
        // `decideExecutionMode` then routes it to the text-only path. The route
        // rejects it with SYNC_TEXT_ONLY rather than handing `null` to the
        // provider SDK.
        const sparse = model({ inputModalities: [] });
        expect(() => assertCanEmbed(sparse, [mediaItem('audio')], 'x')).not.toThrow();
        expect(decideExecutionMode(sparse, false)).toBe('sync');
    });
});

describe('assertItemsHaveContent', () => {
    it('accepts a text item with text', () => {
        expect(() => assertItemsHaveContent([textItem()])).not.toThrow();
    });

    it('accepts a media item with an s3 reference', () => {
        expect(() => assertItemsHaveContent([mediaItem()])).not.toThrow();
    });

    it('rejects an empty text item and names the missing key', () => {
        // An unresolved {{...}} substitution is by far the most common authoring
        // mistake; without this the provider is billed to embed "undefined".
        const item: EmbedItem = { id: 'a-1', modality: 'text', content: {} };
        try {
            assertItemsHaveContent([item]);
            expect.unreachable();
        } catch (error) {
            expect(error).toBeInstanceOf(InvalidEmbedItemError);
            expect((error as Error).message).toContain('content.text');
            expect((error as Error).message).toContain("'a-1'");
        }
    });

    it('rejects a media item with no reference and lists the accepted keys', () => {
        const item: EmbedItem = { id: 'a-2', modality: 'video', content: {} };
        try {
            assertItemsHaveContent([item]);
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('content.s3Uri');
        }
    });

    it('rejects an empty-string text value, not just a missing key', () => {
        const item: EmbedItem = { id: 'a-1', modality: 'text', content: { text: '' } };
        expect(() => assertItemsHaveContent([item])).toThrow(InvalidEmbedItemError);
    });
});

describe('mediaReferenceOf', () => {
    it.each([
        ['s3Uri', 's3://b/k'],
        ['s3_uri', 's3://b/k'],
        ['mediaUrl', 'https://cdn/k'],
        ['media_url', 'https://cdn/k'],
        ['url', 'https://cdn/k'],
        ['uri', 's3://b/k'],
    ])('reads content.%s', (key, value) => {
        expect(mediaReferenceOf({ id: 'a', modality: 'video', content: { [key]: value } })).toBe(
            value,
        );
    });

    it('prefers s3Uri when several keys are present', () => {
        // The upstream resolver emits both `uri` and `url`; the S3 one is the only
        // reference a provider can read.
        const item: EmbedItem = {
            id: 'a',
            modality: 'video',
            content: { url: 'https://cdn/k', s3Uri: 's3://b/k' },
        };
        expect(mediaReferenceOf(item)).toBe('s3://b/k');
    });

    it('returns null when nothing is present', () => {
        expect(mediaReferenceOf({ id: 'a', modality: 'video', content: {} })).toBeNull();
    });

    it('ignores an empty string', () => {
        expect(mediaReferenceOf({ id: 'a', modality: 'video', content: { s3Uri: '' } })).toBeNull();
    });
});

describe('textOf', () => {
    it.each(['text', 'value', 'query'])('reads content.%s', (key) => {
        expect(textOf({ id: 'a', modality: 'text', content: { [key]: 'hello' } })).toBe('hello');
    });

    it('returns null for an empty string', () => {
        expect(textOf({ id: 'a', modality: 'text', content: { text: '' } })).toBeNull();
    });
});

describe('aiSdkEmbedDimensionRefusal', () => {
    // `model()` defaults to Bedrock Titan Text Embeddings V2, the model whose
    // dropped 512 request came back at 1024 and was refused by a 512-wide index.
    const TITAN_WIDTHS = [256, 512, 1024];

    it.each(TITAN_WIDTHS)('lets Titan Text Embeddings V2 be asked for %i', (width) => {
        expect(aiSdkEmbedDimensionRefusal(model(), width)).toBeNull();
    });

    it('refuses a width Titan does not offer, naming the ones it does', () => {
        const reason = aiSdkEmbedDimensionRefusal(model(), 768);
        expect(reason).toContain('256, 512, 1024');
        expect(reason).toContain('options.dimension 768');
    });

    it('refuses exactly the widths Titan does not declare', () => {
        fc.assert(
            fc.property(fc.integer({ min: 1, max: 8192 }), (width) => {
                const refused = aiSdkEmbedDimensionRefusal(model(), width) !== null;
                return refused === !TITAN_WIDTHS.includes(width);
            }),
        );
    });

    it('has nothing to refuse when no width is requested, whatever the model', () => {
        expect(aiSdkEmbedDimensionRefusal(model(), undefined)).toBeNull();
        expect(
            aiSdkEmbedDimensionRefusal(model({ providerModelId: 'amazon.titan-embed-text-v1' }), undefined),
        ).toBeNull();
    });

    it('refuses any width for a Bedrock model that declares none', () => {
        // Titan v1 takes no `dimensions` key, but the SDK's Bedrock body would carry
        // one anyway — so even its native 1536 cannot be sent, only omitted.
        const reason = aiSdkEmbedDimensionRefusal(
            model({ providerModelId: 'amazon.titan-embed-text-v1' }),
            1536,
        );
        expect(reason).toMatch(/no output dimension this service can request/);
        expect(reason).toContain('Omit it');
    });

    it('leaves an undeclared OpenAI-compatible model to its provider', () => {
        const fireworks = model({
            providerId: 'fireworks',
            providerModelId: 'nomic-ai/nomic-embed-text-v1.5',
        });
        expect(aiSdkEmbedDimensionRefusal(fireworks, 384)).toBeNull();
    });
});
