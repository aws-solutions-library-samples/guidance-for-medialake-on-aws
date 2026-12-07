/**
 * Tests for fal.ai model discovery's modality mapping.
 *
 * Run against `fixtures/fal-models.json`, a page in the `/v1/models` response shape.
 * The defect pinned here: an entry whose category and endpoint id matched none of
 * the rules was filed as text-to-image, so audio-editing endpoints (ACE-Step
 * inpaint/outpaint) were offered in image pickers and sent image requests.
 */

import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import {
    FAL_UNKNOWN_MODALITY_REASON,
    _resetFetchFn,
    _setFetchFn,
    deriveModalities,
    syncFalModels,
} from '../../workers/catalog-sync/sync-fal.js';

const FIXTURE = JSON.parse(
    readFileSync(new URL('../fixtures/fal-models.json', import.meta.url), 'utf8'),
) as { models: { endpoint_id: string }[] };

async function syncFixture() {
    _setFetchFn(
        vi.fn(async () => ({ ok: true, status: 200, json: async () => FIXTURE }) as Response),
    );
    const models = await syncFalModels('t-1', 'key');
    return new Map(models.map((m) => [m.providerModelId, m]));
}

afterEach(() => _resetFetchFn());

describe('fal modality mapping', () => {
    it('maps an audio-to-audio inpaint endpoint to audio in, audio out', async () => {
        const model = (await syncFixture()).get('fal-ai/ace-step/audio-inpaint')!;

        expect(model.inputModalities).toEqual(['text', 'audio']);
        expect(model.outputModalities).toEqual(['audio']);
        expect(model.unsupportedReason).toBeUndefined();
        expect(deriveCapabilities(model)).toEqual(['audio']);
    });

    it('maps an outpaint endpoint with no category from its endpoint id', async () => {
        const model = (await syncFixture()).get('fal-ai/ace-step/audio-outpaint')!;

        expect(model.inputModalities).toEqual(['text', 'audio']);
        expect(model.outputModalities).toEqual(['audio']);
        expect(deriveCapabilities(model)).not.toContain('image');
    });

    it('records an unrecognised endpoint as unknown instead of text-to-image', async () => {
        const model = (await syncFixture()).get('example-org/mystery-endpoint')!;

        expect(model.inputModalities).toEqual([]);
        expect(model.outputModalities).toEqual([]);
        expect(model.unsupportedReason).toBe(FAL_UNKNOWN_MODALITY_REASON);
        expect(deriveCapabilities(model)).not.toContain('image');
        // Still listed, so the catalog shows what fal offers.
        expect(model.status).toBe('active');
    });

    it('leaves a recognised text-to-image endpoint unchanged', async () => {
        const model = (await syncFixture()).get('fal-ai/flux/dev')!;

        expect(model.inputModalities).toEqual(['text']);
        expect(model.outputModalities).toEqual(['image']);
        expect(model.unsupportedReason).toBeUndefined();
    });

    it('does not read an image inpaint endpoint as audio', () => {
        const derived = deriveModalities({
            endpoint_id: 'fal-ai/flux/dev/inpainting',
            metadata: { category: 'image-to-image' },
        });
        expect(derived.outputModalities).toEqual(['image']);
        expect(derived.unknown).toBeUndefined();
    });
});
