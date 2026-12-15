/**
 * The catalog row of an installed SeedVR2 model: an `upscale` spec (the `upscale` capability),
 * the async SageMaker transport, and nothing for a model on another profile.
 */

import { describe, expect, it } from 'vitest';

import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import type { HomeCatalogRow } from '../../infra/runtime-descriptors.js';
import {
    syncInternalUpscaleModels,
    upscaleEntriesFromRuntime,
} from '../../workers/catalog-sync/sync-internal-upscale.js';
import { fixtureView } from '../infra/runtime-fixture.js';

const REV = 'a31b4bb015e3c4c5e0f518cfbe071c808e3929ce';
const ID = 'huggingface/Comfy-Org/SeedVR2#3b';

function row(
    overrides: { profile?: string; upscale?: unknown; variant?: string } = {},
): HomeCatalogRow {
    const variant = overrides.variant ?? '3b';
    const id = `huggingface/Comfy-Org/SeedVR2#${variant}`;
    const base = fixtureView();
    const descriptor = base.model.descriptor!;
    return {
        providerModelId: id,
        model: {
            ...base.model,
            providerModelId: id,
            desiredVersion: REV,
            descriptor: {
                ...descriptor,
                capability: 'upscale',
                catalog: {
                    ...descriptor.catalog,
                    displayName: `SeedVR2 (${variant})`,
                    source: {
                        type: 'huggingface',
                        repo: 'Comfy-Org/SeedVR2',
                        revision: REV,
                        variant,
                        profile: overrides.profile ?? 'seedvr-async',
                        adminImport: false,
                        gated: false,
                    },
                    upscale:
                        'upscale' in overrides
                            ? (overrides.upscale as Record<string, unknown> | null)
                            : {
                                  family: 'seedvr2',
                                  tasks: ['video-upscale', 'image-upscale'],
                                  max_frames: 240,
                                  max_scale: 4,
                              },
                },
            },
        },
        homeDeployments: base.deployments.map((d) => ({ ...d, driverId: 'sagemaker-async' })),
        locations: ['home'],
    } as unknown as HomeCatalogRow;
}

describe('sync-internal-upscale', () => {
    it.each(['7b', '7b-sharp'])('publishes the %s variant like the 3b', (variant) => {
        const [pm] = syncInternalUpscaleModels('t-1', upscaleEntriesFromRuntime([row({ variant })]));
        expect(pm).toMatchObject({
            providerModelId: `huggingface/Comfy-Org/SeedVR2#${variant}`,
            modelName: `SeedVR2 (${variant})`,
            transport: 'internal-sagemaker',
            upscale: { family: 'seedvr2', maxFrames: 240, maxScale: 4 },
        });
    });

    it('publishes an upscale row on the async SageMaker transport', () => {
        const entries = upscaleEntriesFromRuntime([row()]);
        expect(entries).toHaveLength(1);
        const [pm] = syncInternalUpscaleModels('t-1', entries);
        expect(pm).toMatchObject({
            providerId: 'internal',
            providerModelId: ID,
            providerName: 'Hugging Face (self-hosted)',
            inputModalities: ['video', 'image'],
            outputModalities: ['video', 'image'],
            transport: 'internal-sagemaker',
            upscale: {
                family: 'seedvr2',
                tasks: ['video-upscale', 'image-upscale'],
                maxFrames: 240,
                maxScale: 4,
                modelVersion: REV,
            },
        });
        const caps = deriveCapabilities(pm!);
        expect(caps).toContain('upscale');
        expect(caps).not.toContain('chat');
    });

    it('skips a model on another profile, or one with no usable contract', () => {
        expect(upscaleEntriesFromRuntime([row({ profile: 'sam-async' })])).toEqual([]);
        expect(upscaleEntriesFromRuntime([row({ upscale: null })])).toEqual([]);
        expect(
            upscaleEntriesFromRuntime([
                row({ upscale: { family: 'seedvr2', tasks: [], max_frames: 240, max_scale: 4 } }),
            ]),
        ).toEqual([]);
        expect(
            upscaleEntriesFromRuntime([
                row({
                    upscale: { family: 'other', tasks: ['video-upscale'], max_frames: 1, max_scale: 1 },
                }),
            ]),
        ).toEqual([]);
    });

    it('drops task names it does not know', () => {
        const [entry] = upscaleEntriesFromRuntime([
            row({
                upscale: {
                    family: 'seedvr2',
                    tasks: ['video-upscale', 'text-to-video'],
                    max_frames: 10,
                    max_scale: 2,
                },
            }),
        ]);
        expect(entry!.upscale.tasks).toEqual(['video-upscale']);
    });
});
