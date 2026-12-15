/**
 * Tests for internal audio-model catalog seeding (audio-intelligence).
 *
 * Every entry comes from the runtime table: the Model descriptor's `catalog` and the home
 * Deployment's driver (`sagemaker-async` → `internal-sagemaker`, `lambda-container` →
 * `internal-lambda`) and billing. There is no environment catalog any more.
 */

import { describe, it, expect } from 'vitest';
import {
    audioEntriesFromRuntime,
    audioEntryFromRuntime,
    loadRuntimeAudioEntries,
    syncInternalAudioModels,
    type AudioCatalogEntry,
} from '../../workers/catalog-sync/sync-internal-audio.js';
import { RuntimeDescriptorClient, catalogRow } from '../../infra/runtime-descriptors.js';
import { fixtureReader, fixtureView, loadFixture } from '../infra/runtime-fixture.js';
import { lambdaView } from '../infra/runtime-lambda-fixture.js';

const SEPARATION = {
    modelId: 'demucs-htdemucs',
    displayName: 'Demucs (htdemucs)',
    version: '1.0.0',
    capability: 'audio',
    transport: 'internal-sagemaker',
    maxDurationSeconds: 7200,
};

const LYRICS = {
    modelId: 'whisper-onnx-large-v3',
    version: '1.0.0',
    capability: 'transcribe',
    transport: 'internal-lambda',
    maxDurationSeconds: 3600,
};

describe('syncInternalAudioModels', () => {
    it('returns nothing when the deployment publishes no audio models', () => {
        expect(syncInternalAudioModels('t-1', [])).toEqual([]);
    });

    it('registers the entry under the internal provider with its declared transport', () => {
        const [model] = syncInternalAudioModels('t-1', [SEPARATION as AudioCatalogEntry]);
        expect(model).toMatchObject({
            providerId: 'internal',
            tenantId: 't-1',
            providerModelId: 'demucs-htdemucs',
            modelName: 'Demucs (htdemucs)',
            transport: 'internal-sagemaker',
            status: 'active',
            inputModalities: ['audio'],
        });
    });

    it('declares the audio-analysis contract terms, mirroring mediaEmbedding', () => {
        const [model] = syncInternalAudioModels('t-1', [SEPARATION as AudioCatalogEntry]);
        expect(model!.audioAnalysis).toEqual({ modelVersion: '1.0.0', maxDurationSeconds: 7200 });
    });

    it('a transcribe model answers with text; analysis answers with references', () => {
        const [separation, lyrics] = syncInternalAudioModels('t-1', [SEPARATION as AudioCatalogEntry, LYRICS as AudioCatalogEntry]);
        expect(separation!.outputModalities).toEqual(['metadata']);
        expect(lyrics!.outputModalities).toEqual(['text']);
        expect(lyrics!.transport).toBe('internal-lambda');
    });

    it('leaves the region empty rather than guessing it', () => {
        const [model] = syncInternalAudioModels('t-1', [SEPARATION as AudioCatalogEntry]);
        expect(model!.region).toBe('');
    });

    it('falls back to the model id when no display name is rendered', () => {
        const [model] = syncInternalAudioModels('t-1', [LYRICS as AudioCatalogEntry]);
        expect(model!.modelName).toBe('whisper-onnx-large-v3');
    });
});

// ── Speech capability descriptor (self-hosted speech models) ──────────

const MOSS_SPEECH = {
    segmentTimestamps: true,
    wordTimestamps: false,
    diarization: 'native',
    maxSpeakers: null,
    languages: ['en'],
    maxSinglePassSeconds: 5400,
};

const MOSS = {
    modelId: 'moss-transcribe-diarize-0-9b',
    version: '1.0.0',
    capability: 'transcribe',
    transport: 'internal-sagemaker',
    maxDurationSeconds: 21600,
    speech: MOSS_SPEECH,
};

describe('syncInternalAudioModels — speech descriptor', () => {
    it('carries the parsed speech descriptor onto the ProviderModel', () => {
        const [model] = syncInternalAudioModels('t-1', [MOSS as AudioCatalogEntry]);
        expect(model!.speech).toEqual(MOSS_SPEECH);
        // and MOSS is a transcription model answering with text
        expect(model!.outputModalities).toEqual(['text']);
        expect(model!.transport).toBe('internal-sagemaker');
    });

    it('a non-speech entry carries no speech on the row', () => {
        const [model] = syncInternalAudioModels('t-1', [SEPARATION as AudioCatalogEntry]);
        expect(model!.speech).toBeUndefined();
    });
});

describe('SageMaker entries from the runtime descriptor (fixture)', () => {
    it('builds the MOSS entry from descriptor.catalog and the home Deployment billing', async () => {
        const client = new RuntimeDescriptorClient(fixtureReader());
        const entries = await loadRuntimeAudioEntries(client);
        expect(entries).toEqual([
            {
                modelId: 'moss-transcribe-diarize-0-9b',
                displayName: 'MOSS-Transcribe-Diarize 0.9B',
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
                billing: {
                    runtime: 'sagemaker-async',
                    instanceType: 'ml.g5.xlarge',
                    region: 'eu-west-1',
                    instanceTypes: ['ml.g5.xlarge', 'ml.g6.xlarge'],
                    endpointName: 'ml-dev-model-moss-transcribe-diariz-aa7eedbc90',
                },
            },
        ]);
    });

    it('becomes the same ProviderModel row the environment entry produced', async () => {
        const entries = await loadRuntimeAudioEntries(new RuntimeDescriptorClient(fixtureReader()));
        const [row] = syncInternalAudioModels('t-1', entries);
        expect(row).toMatchObject({
            providerId: 'internal',
            providerModelId: 'moss-transcribe-diarize-0-9b',
            modelName: 'MOSS-Transcribe-Diarize 0.9B',
            transport: 'internal-sagemaker',
            inputModalities: ['audio'],
            outputModalities: ['text'],
            audioAnalysis: { modelVersion: '1.0.0', maxDurationSeconds: 21600 },
            speech: { diarization: 'native', maxSinglePassSeconds: 1800 },
        });
    });

    it('publishes a model whose Deployment is not ready yet, without billing', () => {
        const view = fixtureView();
        view.deployments[0]!.status = 'provisioning';
        view.deployments[0]!.targetDescriptor = null;
        const entry = audioEntryFromRuntime(catalogRow(view, 'home'));
        expect(entry).toMatchObject({ modelId: 'moss-transcribe-diarize-0-9b' });
        expect(entry!.billing).toBeUndefined();
    });

    it('skips a model with no descriptor, and one on a driver with no transport', () => {
        const noDescriptor = fixtureView();
        noDescriptor.model.descriptor = null;
        const other = fixtureView();
        other.deployments[0]!.driverId = 'fake-local';
        expect(audioEntriesFromRuntime([catalogRow(noDescriptor, 'home'), catalogRow(other, 'home')])).toEqual([]);
    });

    it('skips a non-audio capability', () => {
        const view = fixtureView();
        view.model.descriptor!.capability = 'embed';
        expect(audioEntryFromRuntime(catalogRow(view, 'home'))).toBeNull();
    });

    it('publishes nothing from the table when none is wired, and propagates a read failure', async () => {
        await expect(loadRuntimeAudioEntries(null)).resolves.toEqual([]);
        const fx = loadFixture();
        const broken = { ...fixtureReader(fx), query: async () => Promise.reject(new Error('DynamoDB down')) };
        await expect(loadRuntimeAudioEntries(new RuntimeDescriptorClient(broken))).rejects.toThrow(
            'DynamoDB down',
        );
    });
});

describe('Lambda entries from the runtime descriptor', () => {
    it('publishes a lambda-container model on internal-lambda, priced by memory and architecture', () => {
        const entry = audioEntryFromRuntime(
            catalogRow(lambdaView('whisper-small-onnx', { speech: null, memoryMb: 4096 }), 'home'),
        );
        expect(entry).toEqual({
            modelId: 'whisper-small-onnx',
            displayName: 'whisper-small-onnx',
            version: '1.0.0',
            capability: 'transcribe',
            transport: 'internal-lambda',
            maxDurationSeconds: 1200,
            billing: { runtime: 'lambda', memoryMb: 4096, architecture: 'arm64' },
        });
    });

    it('renders a decide model as a decision row, not an audio one', () => {
        const entries = audioEntriesFromRuntime([
            catalogRow(lambdaView('strands-decider-2b-v21-onnx-q8', { capability: 'decide', speech: null }), 'home'),
        ]);
        const [row] = syncInternalAudioModels('t-1', entries);
        expect(row).toMatchObject({ transport: 'internal-lambda', inputModalities: ['text', 'image'] });
        expect(row!.decision).toBeDefined();
        expect(row!.audioAnalysis).toBeUndefined();
    });

    it('does not publish the search intent router (capability text)', () => {
        const view = lambdaView('qwen25-05b-search-intent', { capability: 'text', speech: null });
        expect(audioEntryFromRuntime(catalogRow(view, 'home'))).toBeNull();
    });
});
