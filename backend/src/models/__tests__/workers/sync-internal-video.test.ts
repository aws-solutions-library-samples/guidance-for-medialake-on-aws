/**
 * Self-hosted video models in the catalog: only an installed `video` Model on
 * `sagemaker-async` is published, with text and image in and video out.
 */

import { describe, expect, it } from 'vitest';

import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import { catalogRow } from '../../infra/runtime-descriptors.js';
import { imageEntriesFromRuntime } from '../../workers/catalog-sync/sync-internal-image.js';
import {
    syncInternalVideoModels,
    videoEntriesFromRuntime,
} from '../../workers/catalog-sync/sync-internal-video.js';
import { fixtureView, modelItem } from '../infra/runtime-fixture.js';

const REPO = 'Wan-AI/Wan2.2-TI2V-5B-Diffusers';
const PMID = `huggingface/${REPO}#default`;
const REV = 'b8fff7315c768468a5333511427288870b2e9635';

function hubRow(capability: 'video' | 'image') {
    const view = fixtureView((fx) => {
        const model = modelItem(fx);
        model.provider_model_id = PMID;
        model.source_key = `hf:${REPO}#default`;
        model.desired_version = REV;
        const descriptor = model.descriptor as Record<string, unknown>;
        descriptor.provider_model_id = PMID;
        descriptor.source_key = `hf:${REPO}#default`;
        descriptor.desired_version = REV;
        descriptor.capability = capability;
        const catalog = descriptor.catalog as Record<string, unknown>;
        catalog.display_name = 'Wan2.2-TI2V-5B-Diffusers';
        catalog.speech = null;
        catalog.trust = 'reviewed';
        catalog.trust_evidence = null;
        catalog.source = {
            type: 'huggingface',
            repo: REPO,
            revision: REV,
            variant: 'default',
            profile: 'diffusers-video-async',
            admin_import: false,
            gated: false,
        };
    });
    return catalogRow(view, 'home');
}

describe('self-hosted video catalog rows', () => {
    it('publishes a video model with text and image in, video out', () => {
        const entries = videoEntriesFromRuntime([hubRow('video')]);
        expect(entries).toHaveLength(1);
        const [model] = syncInternalVideoModels('t-1', entries);
        expect(model).toMatchObject({
            providerId: 'internal',
            providerModelId: PMID,
            inputModalities: ['text', 'image'],
            outputModalities: ['video'],
            transport: 'internal-sagemaker',
            selfHosted: { profile: 'diffusers-video-async', trust: 'reviewed', version: REV },
        });
        expect(deriveCapabilities(model!)).toEqual(['video']);
    });

    it('keeps video and image models apart', () => {
        expect(videoEntriesFromRuntime([hubRow('image')])).toEqual([]);
        expect(imageEntriesFromRuntime([hubRow('video')])).toEqual([]);
    });

    it('publishes nothing without entries', () => {
        expect(syncInternalVideoModels('t-1', [])).toEqual([]);
    });
});
