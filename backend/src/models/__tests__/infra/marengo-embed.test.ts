/**
 * Tests for the Marengo request builder.
 *
 * This module is the single place the Marengo wire format is expressed, and it is
 * the one part of the async embedding path whose exact shape is set by the
 * provider rather than by us. Isolating it means a provider-side change is a
 * one-file edit with a one-file test — these tests are that file's contract.
 *
 * The wire shape asserted here is Marengo **3.0**: every modality-specific field
 * is NESTED inside an object named after the `inputType`. The 2.7 flat shape
 * (`mediaSource` at the top level) is rejected by Bedrock's schema validator —
 * that exact rejection is how the flat builder failed on its first live run.
 *
 * The other load-bearing assertion is the S3-only rule. Marengo reads the media
 * object itself, which is what lets a multi-gigabyte video be embedded at all.
 * Accepting an https URL and downloading it in the Lambda would reintroduce a
 * size ceiling invisibly, so an https reference is REJECTED with an explanation
 * rather than quietly fetched.
 */

import { describe, it, expect } from 'vitest';
import {
    buildMarengoModelInput,
    buildMarengoModelInputs,
    isMarengoModel,
    MarengoInputError,
} from '../../infra/marengo-embed.js';
import type { EmbedItem } from '../../domain/models.js';

const media = (
    modality: 'video' | 'audio' | 'image',
    content: Record<string, unknown> = { s3Uri: 's3://bucket/tenants/t-1/proxy.mp4' },
): EmbedItem => ({ id: 'a-1', modality, content });

const text = (value = 'a field at dusk'): EmbedItem => ({
    id: 'a-1',
    modality: 'text',
    content: { text: value },
});

/** The nested modality object of a built input (`input.video`, `input.image`, …). */
const nested = (input: Record<string, unknown>): Record<string, unknown> =>
    input[input.inputType as string] as Record<string, unknown>;

/**
 * Build a media input with a bucket owner already supplied.
 *
 * Bedrock requires `mediaSource.s3Location.bucketOwner` for every S3 media source
 * — verified against the live model, which rejects its absence outright — so the
 * builder refuses to construct a request without one. Every test below that is
 * about something else (families, scopes, fusion, segmentation) goes through this
 * helper so the owner requirement does not have to be restated 16 times. The
 * requirement itself is asserted explicitly in its own test.
 */
const OWNER = '123456789012';
const MODEL = 'twelvelabs.marengo-embed-3-0-v1:0';
const build = (
    item: EmbedItem,
    options: Partial<Parameters<typeof buildMarengoModelInput>[1]> = {},
): Record<string, unknown> =>
    buildMarengoModelInput(item, { bucketOwner: OWNER, providerModelId: MODEL, ...options });

describe('isMarengoModel', () => {
    it.each([
        'twelvelabs.marengo-embed-3-0-v1:0',
        'twelvelabs.marengo-embed-2-7-v1:0',
        'us.twelvelabs.marengo-embed-3-0-v1:0',
        'TwelveLabs.Marengo-Embed-3-0',
    ])('recognizes %s', (id) => {
        expect(isMarengoModel(id)).toBe(true);
    });

    it('does not match a non-Marengo model', () => {
        expect(isMarengoModel('amazon.titan-embed-text-v2:0')).toBe(false);
    });
});

describe('buildMarengoModelInput — media', () => {
    it('nests the media source under the inputType key (3.0 shape)', () => {
        const input = build(media('video'));
        expect(input.inputType).toBe('video');
        // Flat `mediaSource` is the 2.7 shape; Bedrock's 3.0 schema rejects it.
        expect(input).not.toHaveProperty('mediaSource');
        expect(nested(input).mediaSource).toEqual({
            s3Location: { uri: 's3://bucket/tenants/t-1/proxy.mp4', bucketOwner: OWNER },
        });
        // No base64, no bytes — a size ceiling would otherwise be introduced here.
        expect(JSON.stringify(input)).not.toContain('base64');
    });

    it('rejects an https reference instead of downloading it', () => {
        const item = media('video', { url: 'https://cdn.example.com/proxy.mp4' });
        expect(() => buildMarengoModelInput(item, { providerModelId: MODEL })).toThrow(MarengoInputError);
    });

    it('explains how to fix an https reference', () => {
        const item = media('image', { mediaUrl: 'https://cdn/x.jpg' });
        try {
            buildMarengoModelInput(item, { providerModelId: MODEL });
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('s3:// URI');
            expect((error as Error).message).toContain('presigned');
        }
    });

    it('rejects a media item with no reference at all', () => {
        expect(() => build(media('audio', {}))).toThrow(MarengoInputError);
    });

    it('sends NO embeddingOption for video, so the model applies its own default', () => {
        // The bug this replaces: the builder pinned video to `['visual','audio']`,
        // which is NARROWER than Marengo 3.0's own default of
        // `['visual','audio','transcription']` — so every video embed silently
        // suppressed the transcription family. Nothing in the request or the
        // response indicated a family had been dropped; the only symptom was that
        // transcript search did not exist.
        //
        // Asserted as ABSENT rather than as the three-element list: sending the
        // provider default back to the provider would re-freeze it here, and AWS
        // can change it. Omitting the field is what makes "the model's default"
        // actually mean that.
        const input = build(media('video'));
        expect(nested(input)).not.toHaveProperty('embeddingOption');
    });

    it('sends NO embeddingOption for audio either, so both its families come back', () => {
        // The same suppression as the video case above, one modality over: this used
        // to narrow audio to `['audio']` against a model default of
        // `['audio','transcription']`, so an audio asset's transcript was never
        // embedded. Fixing one modality and not the other would have been arbitrary.
        expect(nested(build(media('audio')))).not.toHaveProperty(
            'embeddingOption',
        );
    });

    it('sends no embeddingOption for an image — the model rejects it', () => {
        // Image input returns a single embedding; embeddingOption is only
        // legal for video and audio per the 3.0 schema.
        expect(nested(build(media('image')))).not.toHaveProperty(
            'embeddingOption',
        );
    });

    it('honors an explicit embedding-option override', () => {
        const input = build(media('video'), {
            embeddingOptions: ['transcription'],
        });
        expect(nested(input).embeddingOption).toEqual(['transcription']);
    });

    it('adds the bucket owner when supplied', () => {
        const input = build(media('video'), { bucketOwner: '123456789012' });
        expect(nested(input).mediaSource).toEqual({
            s3Location: {
                uri: 's3://bucket/tenants/t-1/proxy.mp4',
                bucketOwner: '123456789012',
            },
        });
    });

    it('refuses a media request with no bucket owner, naming the field', () => {
        // Bedrock REQUIRES bucketOwner for every S3 media source. Verified live:
        //   $.video.mediaSource.s3Location: required property 'bucketOwner' not found
        // This test previously asserted the OPPOSITE — that the field is simply
        // omitted when unknown — which let the builder construct a request Bedrock
        // always rejects, reported as a schema error naming no field at all.
        expect(() => buildMarengoModelInput(media('video'), { providerModelId: MODEL })).toThrow(/bucketOwner/);
    });
});

describe('buildMarengoModelInput — text', () => {
    it('nests text under the text key (3.0 shape)', () => {
        const input = buildMarengoModelInput(text('a field at dusk'), { providerModelId: MODEL });
        expect(input).toEqual({ inputType: 'text', text: { inputText: 'a field at dusk' } });
    });

    it('rejects an empty text item', () => {
        expect(() => buildMarengoModelInput(text(''), { providerModelId: MODEL })).toThrow(MarengoInputError);
    });

    it('never adds a media source for text', () => {
        expect(JSON.stringify(buildMarengoModelInput(text(), { providerModelId: MODEL }))).not.toContain('mediaSource');
    });
});

describe('buildMarengoModelInput — dimension', () => {
    it('never sends a dimension — Marengo 3.0 has no such parameter (fixed 512)', () => {
        // 3.0 reduced the output dimension from 1024 to 512 and exposes no
        // request knob for it; an unknown field fails schema validation.
        const input = build(media('video'), { dimension: 1024 });
        expect(JSON.stringify(input)).not.toContain('imension');
    });
});

describe('buildMarengoModelInputs', () => {
    it('produces one input per item, in request order', () => {
        // Order preservation is structural rather than something the job worker
        // has to remember: the index of each input is the index of its item.
        const items = [
            media('video', { s3Uri: 's3://b/1.mp4' }),
            media('image', { s3Uri: 's3://b/2.jpg' }),
            text('caption'),
        ];
        const inputs = buildMarengoModelInputs(items, { bucketOwner: OWNER, providerModelId: MODEL });
        expect(inputs).toHaveLength(3);
        expect(inputs.map((i) => i.inputType)).toEqual(['video', 'image', 'text']);
        expect(
            (nested(inputs[0]!).mediaSource as { s3Location: { uri: string } }).s3Location.uri,
        ).toBe('s3://b/1.mp4');
    });

    it('fails the whole batch when one item is unusable', () => {
        const items = [media('video'), media('audio', {})];
        expect(() => buildMarengoModelInputs(items, { providerModelId: MODEL })).toThrow(MarengoInputError);
    });
});



// ---------------------------------------------------------------------------
// The catalog drives the request, not this builder
// ---------------------------------------------------------------------------

describe('buildMarengoModelInput — capabilities come from the catalog', () => {
    const MARENGO = 'twelvelabs.marengo-embed-3-0-v1:0';

    /**
     * The property all of these protect: what a model can be ASKED for is DECLARED
     * in the catalog (`bedrock-families.embeddingCapabilities`), and this builder
     * validates against that declaration rather than against a list of its own.
     *
     * Before this, the family names lived in three places — this builder's default
     * map, the node manifest's dropdown, and the store node's routing keys — so an
     * encoder with different family names meant editing all three, and the first one
     * missed would fail at invoke time with a Bedrock `oneOf` error naming every
     * branch of the request schema.
     */
    it('accepts every family the model declares', () => {
        const input = build(media('video'), {
            embeddingOptions: ['visual', 'audio', 'transcription'],
            providerModelId: MARENGO,
        });
        expect(nested(input).embeddingOption).toEqual(['visual', 'audio', 'transcription']);
    });

    it('refuses a family the model does not declare, naming both sides', () => {
        expect(() =>
            build(media('video'), {
                embeddingOptions: ['visual', 'hologram'],
                providerModelId: MARENGO,
            }),
        ).toThrow(/hologram/);
    });

    it('refuses a scope the model does not declare', () => {
        expect(() =>
            build(media('video'), {
                embeddingScopes: ['shot'],
                providerModelId: MARENGO,
            }),
        ).toThrow(/shot/);
    });

    it('refuses a segmentation method the model does not declare', () => {
        expect(() =>
            build(media('video'), {
                segmentation: { method: 'sliding' as unknown as 'dynamic' },
                providerModelId: MARENGO,
            }),
        ).toThrow(/sliding/);
    });

    // The four assertions below are transcribed from live StartAsyncInvoke probes
    // against twelvelabs.marengo-embed-3-0-v1:0, not from documentation. `segmentation`
    // is a oneOf whose BOTH branches require `method` AND that method's own object,
    // with the duration inside it also required. Observed rejections:
    //   {"method":"dynamic"}              -> required property 'dynamic' not found
    //   {"dynamic":{"minDurationSec":4}}  -> required property 'method' not found
    //   {"method":"dynamic","dynamic":{}} -> required property 'minDurationSec' not found
    // Observed acceptances: the two shapes asserted here.
    it('emits dynamic segmentation as method plus its own object', () => {
        const input = build(media('video'), {
            segmentation: { method: 'dynamic', minDurationSec: 4 },
            providerModelId: MARENGO,
        });
        expect(nested(input).segmentation).toEqual({
            method: 'dynamic',
            dynamic: { minDurationSec: 4 },
        });
    });

    it('emits fixed segmentation as method plus its own object', () => {
        const input = build(media('video'), {
            segmentation: { method: 'fixed', durationSec: 6 },
            providerModelId: MARENGO,
        });
        expect(nested(input).segmentation).toEqual({
            method: 'fixed',
            fixed: { durationSec: 6 },
        });
    });

    it('refuses a segmentation method with no duration, naming the missing field', () => {
        // This is the exact request the shipped node manifest produced — it exposes
        // `segmentationMethod` and no duration — and it failed the first live run
        // with a oneOf error naming every branch and no field.
        expect(() =>
            build(media('video'), {
                segmentation: { method: 'dynamic' },
                providerModelId: MARENGO,
            }),
        ).toThrow(/minDurationSec/);
        expect(() =>
            build(media('video'), {
                segmentation: { method: 'fixed' },
                providerModelId: MARENGO,
            }),
        ).toThrow(/durationSec/);
    });

    it('omits segmentation entirely when none is requested', () => {
        // Verified ACCEPTED live: with no `segmentation` key the model applies its
        // own default. That is the only valid way to say "segment it sensibly".
        const input = build(media('video'), { providerModelId: MARENGO });
        expect(nested(input)).not.toHaveProperty('segmentation');
    });

    it('accepts fused for a model that declares fusion support', () => {
        const input = build(media('video'), {
            embeddingOptions: ['visual', 'audio'],
            fused: true,
            providerModelId: MARENGO,
        });
        // ADDITIVE: dropping `separate_embedding` would lose the per-family vectors
        // the pipeline actually indexes and return only the fused one.
        expect(nested(input).embeddingType).toEqual(['separate_embedding', 'fused_embedding']);
    });

    it('refuses a family request for a model declared to have no option surface', () => {
        /**
         * Cohere returns one embedding per input and is declared with an EMPTY family
         * list, so this refuses at the families check — earlier and with a better
         * message than the fused check below, because naming the unsupported families
         * is what tells the author what is actually wrong.
         */
        expect(() =>
            build(media('video'), {
                embeddingOptions: ['visual', 'audio'],
                fused: true,
                providerModelId: 'cohere.embed-english-v3',
            }),
        ).toThrow(/does not declare/);
    });

    it('refuses fusion alone for a model that declares no fusion support', () => {
        /**
         * The fused check in isolation: no families are narrowed, so the families check
         * has nothing to reject and this reaches the fusion gate. Both paths matter —
         * asking for fusion without naming families is the shape a "just turn fused on"
         * config produces.
         */
        expect(() =>
            build(media('video'), {
                fused: true,
                providerModelId: 'cohere.embed-english-v3',
            }),
        ).toThrow(/does not declare fusion support/);
    });

    it('skips the capability checks for a model that declares no capabilities', () => {
        // An unknown model is not second-guessed: the provider still validates, and
        // inventing a restriction for a model we know nothing about would break a
        // legitimate new encoder.
        const input = build(media('video'), {
            providerModelId: 'vendor.some-future-encoder-v1:0',
            embeddingOptions: ['some-future-family'],
        });
        expect(nested(input).embeddingOption).toEqual(['some-future-family']);
    });
});
