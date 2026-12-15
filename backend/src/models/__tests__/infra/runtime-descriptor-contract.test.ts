/**
 * Contract test: the two-part runtime descriptor
 * carries every field the SageMaker readers took from the environment.
 *
 * Before this slice, three environment variables fed the SageMaker path:
 *
 * * `AUDIO_MODEL_CATALOG` — read by `sync-internal-audio` (catalog row) and by
 *   `compute-pricing` (the `billing` facts that pick a rate);
 * * `SAGEMAKER_ENDPOINT_MAP` — read by `internal-sagemaker` (endpoint, mode, I/O prefix,
 *   timeout, bucket).
 *
 * The MOSS entries below are what CDK rendered for MOSS from
 * `infra/constants/_services/audio_models.py` (`AudioModels.catalog_entries` and the
 * compact `endpoint_map`), parsed by the readers' own parsers where they still exist.
 * The descriptor is the Python-generated fixture. Each reader's input must be fully
 * recoverable from the descriptor, with the same values — so deleting the variables
 * (this slice for the endpoint map; the Lambda half of the catalog is now gone)
 * loses nothing. Home audio Deployments keep the `audio-models/<id>/async-*` prefixes
 * pipeline nodes build paths from.
 */

import { describe, expect, it } from 'vitest';
import {
    ASYNC_IO_SUFFIXES,
    endpointFromTarget,
} from '../../infra/drivers/sagemaker-async.js';
import { billingFromTarget } from '../../infra/compute-pricing.js';
import { catalogRow } from '../../infra/runtime-descriptors.js';
import {
    audioEntryFromRuntime,
    type AudioCatalogEntry,
} from '../../workers/catalog-sync/sync-internal-audio.js';
import { fixtureView, loadFixture } from './runtime-fixture.js';

const MODEL_ID = 'moss-transcribe-diarize-0-9b';

/**
 * `AudioModels.catalog_entries(['moss-transcribe-diarize-0-9b'])`, as the deleted
 * environment parser returned it (both were removed; the values are kept here as the
 * record of what the descriptor had to replace).
 */
const RENDERED_CATALOG_ENTRY = {
    modelId: MODEL_ID,
    version: '1.0.0',
    capability: 'transcribe',
    transport: 'internal-sagemaker',
    maxDurationSeconds: 21600,
    speech: {
        segmentTimestamps: true,
        wordTimestamps: false,
        diarization: 'native',
        maxSpeakers: null,
        languages: ['en'],
        maxSinglePassSeconds: 1800,
    },
    billing: { runtime: 'sagemaker-async', instanceType: 'ml.g5.xlarge' },
} as AudioCatalogEntry;

/** MOSS's compact `SAGEMAKER_ENDPOINT_MAP` entry and the map's bucket. */
const RENDERED_ENDPOINT = {
    b: 'ml-dev-pipeline-data',
    n: '<the endpoint name>',
    m: 'async',
    p: `audio-models/${MODEL_ID}`,
    t: '3600',
};

/**
 * Every defined leaf path of a value, so nested fields (speech.*, billing.*) are checked
 * too. An `undefined` field is one the source did not carry (the env omits displayName).
 */
function leafPaths(value: unknown, prefix = ''): string[] {
    if (value === undefined) return [];
    if (typeof value !== 'object' || value === null || Array.isArray(value)) return [prefix];
    return Object.entries(value).flatMap(([k, v]) => leafPaths(v, prefix ? `${prefix}.${k}` : k));
}

function at(value: unknown, path: string): unknown {
    return path.split('.').reduce<unknown>((v, k) => (v as Record<string, unknown> | undefined)?.[k], value);
}

function runtimeEntry(): AudioCatalogEntry {
    const entry = audioEntryFromRuntime(catalogRow(fixtureView(), 'home'));
    if (!entry) throw new Error('the fixture Model must publish an audio entry');
    return entry;
}

describe('sync-internal-audio: the descriptor carries every AUDIO_MODEL_CATALOG field', () => {
    const fromEnv = RENDERED_CATALOG_ENTRY;
    const fromDescriptor = runtimeEntry();

    it.each(leafPaths(fromEnv))('%s is present, with the same value', (path) => {
        expect(at(fromDescriptor, path)).not.toBeUndefined();
        expect(at(fromDescriptor, path)).toEqual(at(fromEnv, path));
    });

    it('adds only what the env could not carry (displayName, the Deployment region)', () => {
        const extra = leafPaths(fromDescriptor).filter((p) => !leafPaths(fromEnv).includes(p));
        // The pool and its endpoint ride along so the catalog can price a pooled install.
        expect(extra.sort()).toEqual([
            'billing.endpointName',
            'billing.instanceTypes',
            'billing.region',
            'displayName',
        ]);
    });
});

describe('compute-pricing: the Deployment carries the billing facts', () => {
    it('instanceType (what the env named) and region (which it could not) come from the target', () => {
        const fromEnv = RENDERED_CATALOG_ENTRY.billing;
        const fromTarget = billingFromTarget(fixtureView().deployments[0]!.targetDescriptor!);
        expect(fromTarget).toMatchObject(fromEnv!);
        expect(fromTarget).toMatchObject({ region: 'eu-west-1' });
    });
});

describe('internal-sagemaker: the target carries every SAGEMAKER_ENDPOINT_MAP field', () => {
    const target = fixtureView().deployments[0]!.targetDescriptor!;
    const entry = endpointFromTarget(target);
    const deployment = loadFixture().items.partition.find((i) => i.item_kind === 'deployment')!;

    it('n → endpointName: the Deployment\'s own endpoint (physicalNames.endpointName)', () => {
        expect(entry.endpointName).toBe((deployment.physical_names as Record<string, string>).endpointName);
    });

    it('m → mode', () => {
        expect(entry.mode).toBe(RENDERED_ENDPOINT.m);
    });

    it('b + p → the three async URIs', () => {
        const base = `s3://${RENDERED_ENDPOINT.b}/${RENDERED_ENDPOINT.p}`;
        expect(entry.inputPrefix).toBe(`${base}/${ASYNC_IO_SUFFIXES.inputPrefix}/`);
        expect(entry.outputPrefix).toBe(`${base}/${ASYNC_IO_SUFFIXES.outputPrefix}/`);
        expect(entry.failurePrefix).toBe(`${base}/${ASYNC_IO_SUFFIXES.failurePrefix}/`);
    });

    it('t → invocationTimeoutSeconds', () => {
        expect(entry.invocationTimeoutSeconds).toBe(Number(RENDERED_ENDPOINT.t));
    });
});

describe('home audio Deployments keep the audio-models/<id>/async-* prefixes', () => {
    it('io prefixes are audio-models/<modelId>/async-{input,output,failure}', () => {
        const view = fixtureView();
        const io = view.deployments[0]!.targetDescriptor!.io!;
        const id = view.model.descriptor!.modelId;
        expect(view.deployments[0]!.locationId).toBe('home');
        expect(io).toMatchObject({
            inputPrefix: `audio-models/${id}/${ASYNC_IO_SUFFIXES.inputPrefix}`,
            outputPrefix: `audio-models/${id}/${ASYNC_IO_SUFFIXES.outputPrefix}`,
            failurePrefix: `audio-models/${id}/${ASYNC_IO_SUFFIXES.failurePrefix}`,
        });
    });

    it('the <id> is the package model_id the pipeline nodes use, not the installation or Deployment id', () => {
        const view = fixtureView();
        const io = view.deployments[0]!.targetDescriptor!.io!;
        expect(io.inputPrefix).toContain(`/${MODEL_ID}/`);
        expect(io.inputPrefix).not.toContain(view.model.installationId);
        expect(io.inputPrefix).not.toContain(view.deployments[0]!.deploymentId);
    });
});
