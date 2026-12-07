/**
 * Unit tests for the catalog repository (DynamoDB adapter).
 *
 * Uses @aws-sdk/client-mock to mock DynamoDB operations.
 * Tests CRUD operations and tenant key construction.
 *
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { DynamoDBDocumentClient, GetCommand, PutCommand, DeleteCommand, QueryCommand, UpdateCommand } from '@aws-sdk/lib-dynamodb';
import type { Alias, Provider, ProviderModel } from '../domain/models.js';

// ── Mock setup ────────────────────────────────────────────────────────

const ddbMock = mockClient(DynamoDBDocumentClient);

// Set env before importing the module
process.env.MODELS_CATALOG_TABLE_NAME = 'test-catalog-table';

const {
    getAlias,
    putAlias,
    deleteAlias,
    listAliases,
    getProviderModel,
    putProviderModel,
    listProviderModels,
    listProviders,
    listAllProviderModels,
    listCompleteProviderModels,
    ProviderModelReadTruncatedError,
    updateProviderModelPricing,
} = await import('../infra/catalog-repository.js');

// ── Fixtures ──────────────────────────────────────────────────────────

const TENANT_ID = 'tenant-abc';

const sampleAlias: Alias = {
    aliasId: 'media-analysis-default',
    tenantId: TENANT_ID,
    displayName: 'Media Analysis Default',
    routes: [
        {
            target: {
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-3-5-sonnet-20250219-v1:0',
            },
            priority: 1,
        },
    ],
} as unknown as Alias;

const sampleProviderModel: ProviderModel = {
    providerId: 'bedrock',
    tenantId: TENANT_ID,
    providerModelId: 'anthropic.claude-3-5-sonnet-20250219-v1:0',
    modelName: 'Claude 3.5 Sonnet',
    providerName: 'Anthropic',
    region: 'us-east-1',
    inputModalities: ['TEXT'],
    outputModalities: ['TEXT'],
    responseStreamingSupported: true,
    inferenceTypesSupported: ['ON_DEMAND'],
    status: 'active',
    lastSyncedAt: '2026-01-01T00:00:00Z',
} as unknown as ProviderModel;

// ── Tests ─────────────────────────────────────────────────────────────

describe('CatalogRepository', () => {
    beforeEach(() => {
        ddbMock.reset();
    });

    // The getLogicalModel / putLogicalModel / deleteLogicalModel / listRouters
    // suites that were here tested entities the alias-native migration deleted.
    // Replaced with the same assertions against the entities that took their
    // place, because what they were really protecting is the tenant key
    // construction that partitioning depends on.

    describe('getAlias', () => {
        it('returns the alias when found', async () => {
            ddbMock.on(GetCommand).resolves({ Item: sampleAlias });

            const result = await getAlias(TENANT_ID, 'media-analysis-default');
            expect(result?.aliasId).toBe('media-analysis-default');
        });

        it('returns null when the alias is not found', async () => {
            ddbMock.on(GetCommand).resolves({});

            expect(await getAlias(TENANT_ID, 'nope')).toBeNull();
        });

        it('uses correct tenant key construction', async () => {
            ddbMock.on(GetCommand).resolves({ Item: sampleAlias });

            await getAlias(TENANT_ID, 'media-analysis-default');

            const input = ddbMock.commandCalls(GetCommand)[0].args[0].input;
            expect(input.Key).toEqual({
                PK: `TENANT#${TENANT_ID}`,
                SK: 'ALIAS#media-analysis-default',
            });
        });
    });

    describe('putAlias', () => {
        it('writes with correct PK/SK and entityType', async () => {
            ddbMock.on(PutCommand).resolves({});

            await putAlias(sampleAlias);

            const input = ddbMock.commandCalls(PutCommand)[0].args[0].input;
            expect(input.Item?.PK).toBe(`TENANT#${TENANT_ID}`);
            expect(input.Item?.SK).toBe('ALIAS#media-analysis-default');
            expect(input.Item?.entityType).toBe('Alias');
        });
    });

    describe('deleteAlias', () => {
        it('deletes with correct PK/SK', async () => {
            ddbMock.on(DeleteCommand).resolves({});

            await deleteAlias(TENANT_ID, 'media-analysis-default');

            const input = ddbMock.commandCalls(DeleteCommand)[0].args[0].input;
            expect(input.Key).toEqual({
                PK: `TENANT#${TENANT_ID}`,
                SK: 'ALIAS#media-analysis-default',
            });
        });
    });

    describe('listAliases', () => {
        it('queries with begins_with ALIAS# prefix', async () => {
            ddbMock.on(QueryCommand).resolves({ Items: [sampleAlias] });

            const { items } = await listAliases(TENANT_ID);
            expect(items).toHaveLength(1);

            const input = ddbMock.commandCalls(QueryCommand)[0].args[0].input;
            expect(input.KeyConditionExpression).toContain('begins_with(SK, :prefix)');
            expect(input.ExpressionAttributeValues?.[':prefix']).toBe('ALIAS#');
            expect(input.ExpressionAttributeValues?.[':pk']).toBe(`TENANT#${TENANT_ID}`);
        });
    });

    describe('getProviderModel / putProviderModel', () => {
        it('keys a provider model by provider AND model id', async () => {
            // The composite SK is what keeps two providers serving the same
            // published model from colliding on one row.
            ddbMock.on(GetCommand).resolves({ Item: sampleProviderModel });

            await getProviderModel(
                TENANT_ID,
                'bedrock',
                'anthropic.claude-3-5-sonnet-20250219-v1:0',
            );

            const input = ddbMock.commandCalls(GetCommand)[0].args[0].input;
            expect(input.Key).toEqual({
                PK: `TENANT#${TENANT_ID}`,
                SK: 'PROVIDER_MODEL#bedrock#anthropic.claude-3-5-sonnet-20250219-v1:0',
            });
        });

        it('writes with the same composite key', async () => {
            ddbMock.on(PutCommand).resolves({});

            await putProviderModel(sampleProviderModel);

            const input = ddbMock.commandCalls(PutCommand)[0].args[0].input;
            expect(input.Item?.PK).toBe(`TENANT#${TENANT_ID}`);
            expect(input.Item?.SK).toBe(
                'PROVIDER_MODEL#bedrock#anthropic.claude-3-5-sonnet-20250219-v1:0',
            );
        });
    });

    describe('listProviderModels', () => {
        it('queries with the per-provider PROVIDER_MODEL# prefix', async () => {
            ddbMock.on(QueryCommand).resolves({ Items: [sampleProviderModel] });

            const result = await listProviderModels(TENANT_ID, 'bedrock');
            expect(result).toHaveLength(1);

            const input = ddbMock.commandCalls(QueryCommand)[0].args[0].input;
            expect(input.ExpressionAttributeValues?.[':prefix']).toBe('PROVIDER_MODEL#bedrock#');
            expect(input.ExpressionAttributeValues?.[':pk']).toBe(`TENANT#${TENANT_ID}`);
        });
    });

    describe('listProviders', () => {
        it('queries with begins_with PROVIDER# prefix', async () => {
            const providers: Partial<Provider>[] = [
                { providerId: 'bedrock', displayName: 'AWS Bedrock' },
            ];
            ddbMock.on(QueryCommand).resolves({ Items: providers });

            const result = await listProviders(TENANT_ID);
            expect(result).toHaveLength(1);

            const call = ddbMock.commandCalls(QueryCommand)[0];
            const input = call.args[0].input;
            expect(input.ExpressionAttributeValues?.[':prefix']).toBe('PROVIDER#');
            expect(input.ExpressionAttributeValues?.[':pk']).toBe(`TENANT#${TENANT_ID}`);
        });
    });
});

describe('pricing updates', () => {
    beforeEach(() => ddbMock.reset());

    it('a pricing update never creates a row for a model that is not in the catalog', async () => {
        ddbMock.on(UpdateCommand).rejects(
            Object.assign(new Error('The conditional request failed'), {
                name: 'ConditionalCheckFailedException',
            }),
        );
        await expect(
            updateProviderModelPricing('t', 'fal', 'missing/model', {} as never),
        ).resolves.toBeUndefined();
        const sent = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(sent.ConditionExpression).toBe('attribute_exists(SK)');
    });
});

describe('provider namespace', () => {
    beforeEach(() => ddbMock.reset());

    /** DynamoDB's `begins_with`, applied to a partition holding `fal` and `fal-ai`. */
    function partitionWith(rows: { SK: string; providerId: string; providerModelId: string }[]) {
        ddbMock.on(QueryCommand).callsFake((input) => ({
            Items: rows.filter((r) =>
                r.SK.startsWith(input.ExpressionAttributeValues[':prefix'] as string),
            ),
        }));
    }

    const rows = [
        { SK: 'PROVIDER_MODEL#fal#a/b', providerId: 'fal', providerModelId: 'a/b' },
        { SK: 'PROVIDER_MODEL#fal-ai#c/d', providerId: 'fal-ai', providerModelId: 'c/d' },
        { SK: 'PROVIDER_MODEL#falcon#e', providerId: 'falcon', providerModelId: 'e' },
    ];

    it('reads only the exact provider, not one whose id it prefixes', async () => {
        partitionWith(rows);

        expect((await listCompleteProviderModels('t', 'fal')).map((m) => m.providerId)).toEqual([
            'fal',
        ]);
        expect((await listAllProviderModels('t', 'fal')).map((m) => m.providerId)).toEqual([
            'fal',
        ]);
        expect((await listProviderModels('t', 'fal')).map((m) => m.providerId)).toEqual(['fal']);
    });

    it('still reads the longer id on its own', async () => {
        partitionWith(rows);

        expect((await listCompleteProviderModels('t', 'fal-ai')).map((m) => m.providerId)).toEqual(
            ['fal-ai'],
        );
    });

    it('reads every provider when none is named', async () => {
        partitionWith(rows);

        expect(await listAllProviderModels('t')).toHaveLength(3);
    });
});

describe('listCompleteProviderModels', () => {
    beforeEach(() => ddbMock.reset());

    const page = (from: number, count: number) =>
        Array.from({ length: count }, (_, i) => ({
            PK: 'TENANT#t',
            SK: `PROVIDER_MODEL#fal#m-${from + i}`,
            providerId: 'fal',
            providerModelId: `m-${from + i}`,
        }));

    it('follows LastEvaluatedKey across pages and returns every row (250 over 3 pages)', async () => {
        ddbMock
            .on(QueryCommand)
            .resolvesOnce({ Items: page(0, 100), LastEvaluatedKey: { PK: 'TENANT#t', SK: 'a' } })
            .resolvesOnce({ Items: page(100, 100), LastEvaluatedKey: { PK: 'TENANT#t', SK: 'b' } })
            .resolvesOnce({ Items: page(200, 50) });

        const rows = await listCompleteProviderModels('t', 'fal');

        expect(rows).toHaveLength(250);
        expect(rows[249].providerModelId).toBe('m-249');
        // DDB keys are stripped, as for every reader.
        expect((rows[0] as unknown as Record<string, unknown>).PK).toBeUndefined();
        const calls = ddbMock.commandCalls(QueryCommand).map((c) => c.args[0].input);
        expect(calls).toHaveLength(3);
        expect(calls[0].Limit).toBeUndefined();
        expect(calls[0].ExpressionAttributeValues?.[':prefix']).toBe('PROVIDER_MODEL#fal#');
        expect(calls[1].ExclusiveStartKey).toEqual({ PK: 'TENANT#t', SK: 'a' });
        expect(calls[2].ExclusiveStartKey).toEqual({ PK: 'TENANT#t', SK: 'b' });
    });

    it('throws instead of returning a partial set when the ceiling is reached', async () => {
        ddbMock
            .on(QueryCommand)
            .resolves({ Items: page(0, 100), LastEvaluatedKey: { PK: 'TENANT#t', SK: 'x' } });

        await expect(listCompleteProviderModels('t', 'fal', 200)).rejects.toBeInstanceOf(
            ProviderModelReadTruncatedError,
        );
        expect(ddbMock.commandCalls(QueryCommand)).toHaveLength(2);
    });

    it('does not report truncation when the ceiling coincides with the last page', async () => {
        ddbMock
            .on(QueryCommand)
            .resolvesOnce({ Items: page(0, 100), LastEvaluatedKey: { PK: 'TENANT#t', SK: 'x' } })
            .resolvesOnce({ Items: page(100, 100) });

        await expect(listCompleteProviderModels('t', 'fal', 200)).resolves.toHaveLength(200);
    });
});
