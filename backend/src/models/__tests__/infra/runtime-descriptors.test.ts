/**
 * The shared `models-runtime` reader.
 *
 * Parsed from the Python-generated fixture, so the snake_case → camelCase mapping is
 * checked against what the real `RuntimeTable` and `sagemaker-async` driver store, not
 * against a hand-written guess. Also pins the read pattern (`SOURCE#` GetItem, partition
 * Query, `location-index` Query — never a Scan) and the ≤ 60 s cache keyed by
 * `providerModelId` and `installationId`.
 */

import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';
import {
    MAX_DESCRIPTOR_CACHE_TTL_MS,
    RuntimeDescriptorClient,
    RuntimeDescriptorError,
    catalogRow,
    parseDeployment,
    parsePartition,
    parseTargetDescriptor,
    sourceKeyForProviderModelId,
    sourcePk,
} from '../../infra/runtime-descriptors.js';
import { deploymentItem, fixtureReader, fromItem, loadFixture, modelItem } from './runtime-fixture.js';

describe('the fixture', () => {
    it('plain items are exactly the decoded DynamoDB wire form (what a DocumentClient returns)', () => {
        const fx = loadFixture();
        expect(fromItem(fx.raw.source)).toEqual(fx.items.source);
        expect(fx.raw.partition.map(fromItem)).toEqual(fx.items.partition);
        expect(fx.raw.locationIndexHomeDeployments.map(fromItem)).toEqual(
            fx.items.locationIndexHomeDeployments,
        );
    });
});

describe('parsing the stored items', () => {
    it('maps the Model item and its snake_case descriptor to camelCase', () => {
        const fx = loadFixture();
        const view = parsePartition(fx.items.partition)!;
        expect(view.model).toMatchObject({
            installationId: fx.installationId,
            sourceKey: 'package:moss-transcribe-diarize-0-9b#default',
            providerModelId: 'moss-transcribe-diarize-0-9b',
            desiredVersion: '1.0.0',
            aggregateStatus: 'ready',
            placement: {
                policyVersion: 1,
                strategy: 'single',
                minReady: 1,
                members: [
                    {
                        locationId: 'home',
                        profile: 'package',
                        driver: 'sagemaker-async',
                        imageKey: 'sagemaker-serving-v1#amd64',
                    },
                ],
            },
        });
        expect(view.model.descriptor).toEqual({
            installationId: fx.installationId,
            sourceKey: fx.sourceKey,
            providerModelId: fx.providerModelId,
            modelId: 'moss-transcribe-diarize-0-9b',
            desiredVersion: '1.0.0',
            capability: 'transcribe',
            catalog: {
                displayName: 'MOSS-Transcribe-Diarize 0.9B',
                license: 'Apache-2.0',
                modalities: { in: ['audio'], out: ['text'] },
                speech: {
                    segmentTimestamps: true,
                    wordTimestamps: false,
                    diarization: 'native',
                    maxSpeakers: null,
                    languages: ['en'],
                    maxSinglePassSeconds: 1800,
                },
                limits: { maxInputDurationSeconds: 21600 },
                billing: { basis: 'instance_hour' },
                embedding: null,
                vision: null,
                text: null,
                segmentation: null,
                upscale: null,
                trust: 'tested',
                // A shipped package: no test-set evidence and no Hub source.
                trustEvidence: null,
                source: null,
                locations: ['home'],
            },
            placement: { strategy: 'single', minReady: 1 },
            reusesOutputsFrom: [],
        });
    });

    it('maps the ready Deployment and the driver-built target descriptor', () => {
        const fx = loadFixture();
        const [d] = parsePartition(fx.items.partition)!.deployments;
        const endpoint = (deploymentItem(fx).physical_names as Record<string, string>).endpointName;
        expect(d).toMatchObject({
            deploymentId: fx.deploymentId,
            locationId: 'home',
            driverId: 'sagemaker-async',
            driverVersion: '1.0.0',
            imageKey: 'sagemaker-serving-v1#amd64',
            currentVersion: '1.0.0',
            desiredVersion: '1.0.0',
            status: 'ready',
        });
        expect(d!.targetDescriptor).toEqual({
            deploymentId: fx.deploymentId,
            locationId: 'home',
            driverId: 'sagemaker-async',
            driverVersion: '1.0.0',
            profile: 'package',
            version: '1.0.0',
            mode: 'async',
            // `{contract, architecture}` in storage, flattened to the Deployment's form.
            imageKey: 'sagemaker-serving-v1#amd64',
            endpointName: endpoint,
            functionAliasArn: null,
            gateway: null,
            io: {
                bucket: 'ml-dev-pipeline-data',
                inputPrefix: 'audio-models/moss-transcribe-diarize-0-9b/async-input',
                outputPrefix: 'audio-models/moss-transcribe-diarize-0-9b/async-output',
                failurePrefix: 'audio-models/moss-transcribe-diarize-0-9b/async-failure',
            },
            invocationTimeoutSeconds: 3600,
            billing: {
                basis: 'instance_hour',
                instanceType: 'ml.g5.xlarge',
                // A pooled install: the full ordered list rides along.
                instanceTypes: 'ml.g5.xlarge,ml.g6.xlarge',
                instancePoolFacts:
                    '{"ml.g5.xlarge":{"gpuCount":1,"vramBytes":24000000000,"hostMemoryBytes":0},"ml.g6.xlarge":{"gpuCount":1,"vramBytes":24000000000,"hostMemoryBytes":0}}',
                region: 'eu-west-1',
                accountId: '123456789012',
            },
        });
    });

    it('ignores the partition items that are not the Model or a Deployment', () => {
        const fx = loadFixture();
        const kinds = new Set(fx.items.partition.map((i) => i.item_kind));
        expect(kinds).toEqual(new Set(['model', 'version', 'artifact_set', 'rollout', 'deployment']));
        expect(parsePartition(fx.items.partition)!.deployments).toHaveLength(1);
    });

    it('a Deployment not yet ready has no target descriptor, and that is not an error', () => {
        const fx = loadFixture();
        const item = { ...deploymentItem(fx), status: 'provisioning' };
        delete (item as Record<string, unknown>).target_descriptor;
        expect(parseDeployment(item).targetDescriptor).toBeNull();
    });

    it('refuses a malformed item as a wiring fault naming the field', () => {
        const fx = loadFixture();
        const target = structuredClone(deploymentItem(fx).target_descriptor) as Record<string, unknown>;
        delete (target.io as Record<string, unknown>).inputPrefix;
        expect(() => parseTargetDescriptor(target)).toThrow(RuntimeDescriptorError);
        expect(() => parseTargetDescriptor(target)).toThrow(/io\.inputPrefix/);
        expect(() => parseDeployment({ ...deploymentItem(fx), status: 'sleeping' })).toThrow(/status/);
        const model = structuredClone(modelItem(fx));
        (model.descriptor as Record<string, unknown>).capability = '';
        expect(() => parsePartition([model])).toThrow(/descriptor\.capability/);
    });
});

describe('keys', () => {
    it('recomputes the revision-free sourceKey from a providerModelId (identity.provider_model_id)', () => {
        expect(sourceKeyForProviderModelId('moss-transcribe-diarize-0-9b')).toBe(
            'package:moss-transcribe-diarize-0-9b#default',
        );
        expect(sourceKeyForProviderModelId('moss-transcribe-diarize-0-9b#fp16')).toBe(
            'package:moss-transcribe-diarize-0-9b#fp16',
        );
        expect(sourceKeyForProviderModelId('huggingface/openai/whisper-large-v3#default')).toBe(
            'hf:openai/whisper-large-v3#default',
        );
        expect(() => sourceKeyForProviderModelId('huggingface/openai/whisper')).toThrow(
            RuntimeDescriptorError,
        );
    });

    it('builds the SOURCE# key the Python writer stored', () => {
        const fx = loadFixture();
        expect(sourcePk(fx.sourceKey)).toBe(fx.items.source.PK);
        expect(fx.items.source.PK).toBe(
            `SOURCE#${createHash('sha256').update(fx.sourceKey).digest('hex')}`,
        );
    });
});

describe('RuntimeDescriptorClient', () => {
    it('reads by providerModelId: SOURCE GetItem, then one consistent partition Query', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        const view = await new RuntimeDescriptorClient(reader).byProviderModelId(fx.providerModelId);
        expect(view!.model.installationId).toBe(fx.installationId);
        expect(reader.calls).toEqual([
            { op: 'get', input: { pk: fx.items.source.PK, sk: 'INSTALLATION' } },
            {
                op: 'query',
                input: {
                    keyCondition: 'PK = :pk',
                    values: { ':pk': `MODEL#${fx.installationId}` },
                    consistentRead: true,
                },
            },
        ]);
    });

    it('answers null for a model that is not installed', async () => {
        const reader = fixtureReader();
        await expect(new RuntimeDescriptorClient(reader).byProviderModelId('not-installed')).resolves.toBeNull();
    });

    it('caches for at most 60 s, keyed by providerModelId AND installationId', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        let now = 1_000_000;
        const client = new RuntimeDescriptorClient(reader, { now: () => now });
        await client.byProviderModelId(fx.providerModelId);
        await client.byProviderModelId(fx.providerModelId);
        // The provider-id read primed the installation-id key too.
        await client.byInstallationId(fx.installationId);
        expect(reader.calls).toHaveLength(2);

        now += MAX_DESCRIPTOR_CACHE_TTL_MS - 1;
        await client.byInstallationId(fx.installationId);
        expect(reader.calls).toHaveLength(2);

        now += 1;
        await client.byInstallationId(fx.installationId);
        expect(reader.calls).toHaveLength(3);
    });

    it('caches a "not installed" answer for the same window', async () => {
        const reader = fixtureReader();
        let now = 0;
        const client = new RuntimeDescriptorClient(reader, { now: () => now });
        await client.byProviderModelId('not-installed');
        await client.byProviderModelId('not-installed');
        expect(reader.calls).toHaveLength(1);
        now += MAX_DESCRIPTOR_CACHE_TTL_MS;
        await client.byProviderModelId('not-installed');
        expect(reader.calls).toHaveLength(2);
    });

    it('clamps a longer TTL to 60 s (the only freshness guarantee)', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        let now = 0;
        const client = new RuntimeDescriptorClient(reader, { ttlMs: 10 * 60_000, now: () => now });
        await client.byInstallationId(fx.installationId);
        now += MAX_DESCRIPTOR_CACHE_TTL_MS;
        await client.byInstallationId(fx.installationId);
        expect(reader.calls).toHaveLength(2);
    });

    it('invalidate drops a cached answer', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        const client = new RuntimeDescriptorClient(reader, { now: () => 0 });
        await client.byInstallationId(fx.installationId);
        client.invalidate({ installationId: fx.installationId });
        await client.byInstallationId(fx.installationId);
        expect(reader.calls).toHaveLength(2);
    });

    it('refuses a SOURCE item that points at another provider model', async () => {
        const fx = loadFixture();
        const m = modelItem(fx);
        m.provider_model_id = 'someone-else';
        (m.descriptor as Record<string, unknown>).provider_model_id = 'someone-else';
        await expect(
            new RuntimeDescriptorClient(fixtureReader(fx)).byProviderModelId(fx.providerModelId),
        ).rejects.toThrow(RuntimeDescriptorError);
    });
});

describe('listHomeCatalog (RuntimeTable.catalog_at)', () => {
    it('queries location-index exactly as catalog_at does, then each partition — never a scan', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        const rows = await new RuntimeDescriptorClient(reader).listHomeCatalog();
        // The satellite locations listing first, then each location's Deployments.
        expect(reader.calls[0]!.input).toEqual({ keyCondition: 'PK = :pk', values: { ':pk': 'LOCATIONS' } });
        expect(reader.calls[1]).toEqual({
            op: 'query',
            input: {
                indexName: 'location-index',
                keyCondition: 'location_id = :l AND item_kind = :k',
                values: { ':l': 'home', ':k': 'deployment' },
            },
        });
        expect(reader.calls.slice(2).map((c) => c.input)).toEqual([
            { keyCondition: 'PK = :pk', values: { ':pk': `MODEL#${fx.installationId}` }, consistentRead: true },
        ]);
        expect(rows).toHaveLength(1);
        // The `state/status.catalog_rows` row shape, camelCased.
        expect(rows[0]).toMatchObject({
            installationId: fx.installationId,
            providerModelId: fx.providerModelId,
            sourceKey: fx.sourceKey,
            version: '1.0.0',
            status: 'ready',
            locations: ['home'],
            deployments: [
                {
                    deploymentId: fx.deploymentId,
                    locationId: 'home',
                    driverId: 'sagemaker-async',
                    imageKey: 'sagemaker-serving-v1#amd64',
                    status: 'ready',
                },
            ],
        });
        expect(rows[0]!.homeDeployments[0]!.targetDescriptor?.endpointName).toBeTruthy();
    });

    it('skips installations whose only home Deployment is a removed tombstone', async () => {
        const fx = loadFixture();
        fx.items.locationIndexHomeDeployments[0]!.status = 'removed';
        const reader = fixtureReader(fx);
        await expect(new RuntimeDescriptorClient(reader).listHomeCatalog()).resolves.toEqual([]);
        expect(reader.calls).toHaveLength(2);
    });

    it('lists a satellite Deployment only when its descriptor names a gateway', () => {
        const fx = loadFixture();
        const view = parsePartition(fx.items.partition)!;
        const d = view.deployments[0]!;
        const away = { ...d, locationId: 'loc-eu' };
        expect(catalogRow({ ...view, deployments: [away] }).homeDeployments).toEqual([]);
        const gateway = {
            functionArn: 'arn:aws:lambda:eu-west-1:111122223333:function:ml-dev-modelctl-gateway',
            region: 'eu-west-1',
        };
        const reachable = { ...away, targetDescriptor: { ...d.targetDescriptor!, gateway } };
        const row = catalogRow({ ...view, deployments: [reachable] });
        expect(row.locations).toEqual(['loc-eu']);
        expect(row.homeDeployments).toHaveLength(1);
    });

    it('lists live home Deployments only, like catalog_rows', () => {
        const fx = loadFixture();
        const view = parsePartition(fx.items.partition)!;
        const removed = { ...view.deployments[0]!, deploymentId: '01JC8ZK0000000000000000009', status: 'removed' as const };
        const row = catalogRow({ ...view, deployments: [...view.deployments, removed] }, 'home');
        expect(row.deployments.map((d) => d.deploymentId)).toEqual([fx.deploymentId]);
    });
});
