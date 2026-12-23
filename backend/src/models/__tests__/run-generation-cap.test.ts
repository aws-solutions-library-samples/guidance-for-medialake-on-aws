/**
 * The per-run generation counter and the tenant limit it is held to.
 *
 * The counter is one row per run in the invocations table; the fake below applies
 * each `UpdateItem` atomically, as DynamoDB does, so the parallel test shows that
 * the condition (not a read-then-write) is what holds the cap.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { ConditionalCheckFailedException } from '@aws-sdk/client-dynamodb';
import { DynamoDBDocumentClient, UpdateCommand } from '@aws-sdk/lib-dynamodb';

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations';
process.env.PLATFORM_API_BASE_URL = 'https://api.example.test/v1';

const signPlatformRequest = vi.hoisted(() => vi.fn());
vi.mock('../infra/platform-signing.js', () => ({ signPlatformRequest }));

const ddbMock = mockClient(DynamoDBDocumentClient);

const cap = await import('../application/run-generation-cap.js');
const tenants = await import('../infra/tenants-client.js');

/** In-memory rows keyed `PK|SK`, updated with the condition the code sends. */
const rows = new Map<string, Record<string, unknown>>();

function applyUpdate(input: Record<string, any>) {
    const id = `${input.Key.PK}|${input.Key.SK}`;
    const row = rows.get(id);
    const values = input.ExpressionAttributeValues ?? {};
    const used = row?.used as number | undefined;
    const cond = String(input.ConditionExpression ?? '');
    let ok = true;
    if (cond.includes('attribute_not_exists(used) OR used < :limit')) {
        ok = used === undefined || used < values[':limit'];
    } else if (cond.includes('used > :zero')) {
        ok = used !== undefined && used > values[':zero'];
    }
    if (!ok) {
        throw new ConditionalCheckFailedException({
            message: 'The conditional request failed',
            $metadata: {},
            Item: row ? { used: { N: String(row.used) } } : undefined,
        } as never);
    }
    const next: Record<string, unknown> = { ...(row ?? { PK: input.Key.PK, SK: input.Key.SK }) };
    next.used = (used ?? 0) + (values[':delta'] as number);
    if (values[':ttl'] !== undefined) next.ttl = values[':ttl'];
    if (values[':entityType'] !== undefined) next.entityType = values[':entityType'];
    rows.set(id, next);
    return { Attributes: next };
}

beforeEach(() => {
    ddbMock.reset();
    rows.clear();
    ddbMock.on(UpdateCommand).callsFake(async (input) => applyUpdate(input));
    signPlatformRequest.mockReset();
    signPlatformRequest.mockImplementation(async (request: { headers: Record<string, string> }) => ({
        headers: { ...request.headers, Authorization: 'signed' },
    }));
    tenants.clearTenantSettingsCache();
    vi.unstubAllGlobals();
});

describe('takeGenerationSlot', () => {
    it('writes one row per run: TENANT#{t}, RUNGEN#{execution}, ttl 30 days', async () => {
        const before = Math.floor(Date.now() / 1000);
        const used = await cap.takeGenerationSlot('t-1', 'exec-1', 2);
        expect(used).toBe(1);
        const row = rows.get('TENANT#t-1|RUNGEN#exec-1')!;
        expect(row.used).toBe(1);
        expect(row.ttl as number).toBeGreaterThanOrEqual(before + 30 * 24 * 3600);
        expect(row.ttl as number).toBeLessThanOrEqual(before + 30 * 24 * 3600 + 5);
        const input = ddbMock.commandCalls(UpdateCommand)[0]!.args[0].input;
        expect(input.TableName).toBe('test-invocations');
        expect(input.UpdateExpression).toContain('ADD used :delta');
    });

    it('refuses the call past the limit with 429 RUN_GENERATION_LIMIT, limit and used', async () => {
        await cap.takeGenerationSlot('t-1', 'exec-1', 2);
        await cap.takeGenerationSlot('t-1', 'exec-1', 2);
        const error = await cap.takeGenerationSlot('t-1', 'exec-1', 2).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(cap.RunGenerationLimitError);
        expect(error).toMatchObject({
            name: 'RunGenerationLimitError',
            code: 'RUN_GENERATION_LIMIT',
            statusCode: 429,
            limit: 2,
            used: 2,
            details: { limit: 2, used: 2 },
        });
        expect(rows.get('TENANT#t-1|RUNGEN#exec-1')!.used).toBe(2);
    });

    it('counts each run on its own', async () => {
        await cap.takeGenerationSlot('t-1', 'exec-1', 1);
        await expect(cap.takeGenerationSlot('t-1', 'exec-2', 1)).resolves.toBe(1);
        await expect(cap.takeGenerationSlot('t-2', 'exec-1', 1)).resolves.toBe(1);
    });

    it('never lets parallel calls pass the cap', async () => {
        const results = await Promise.allSettled(
            Array.from({ length: 10 }, () => cap.takeGenerationSlot('t-1', 'exec-p', 3)),
        );
        expect(results.filter((r) => r.status === 'fulfilled')).toHaveLength(3);
        expect(results.filter((r) => r.status === 'rejected')).toHaveLength(7);
        expect(rows.get('TENANT#t-1|RUNGEN#exec-p')!.used).toBe(3);
    });

    it('lets other DynamoDB failures through unchanged', async () => {
        ddbMock.on(UpdateCommand).rejects(new Error('throttled'));
        await expect(cap.takeGenerationSlot('t-1', 'exec-1', 2)).rejects.toThrow('throttled');
    });
});

describe('releaseGenerationSlot', () => {
    it('gives one slot back', async () => {
        await cap.takeGenerationSlot('t-1', 'exec-1', 2);
        await cap.takeGenerationSlot('t-1', 'exec-1', 2);
        await cap.releaseGenerationSlot('t-1', 'exec-1');
        expect(rows.get('TENANT#t-1|RUNGEN#exec-1')!.used).toBe(1);
    });

    it('never goes below zero and does not throw on a missing row', async () => {
        await expect(cap.releaseGenerationSlot('t-1', 'none')).resolves.toBeUndefined();
        expect(rows.has('TENANT#t-1|RUNGEN#none')).toBe(false);
    });

    it('does not throw when the write fails (the slot stays spent)', async () => {
        ddbMock.on(UpdateCommand).rejects(new Error('throttled'));
        await expect(cap.releaseGenerationSlot('t-1', 'exec-1')).resolves.toBeUndefined();
    });
});

describe('isCountedCall', () => {
    const pipelineNode = { type: 'service', id: 'pipeline-node' };

    it('counts audio and video generation from the pipeline-node service principal', () => {
        expect(cap.isCountedCall({ invocationType: 'audio_generation', principal: pipelineNode })).toBe(true);
        expect(cap.isCountedCall({ invocationType: 'video_generation', principal: pipelineNode })).toBe(true);
    });

    it('counts a call that says X-Source-Service: pipeline-node', () => {
        expect(
            cap.isCountedCall({ invocationType: 'audio_generation', sourceService: 'pipeline-node' }),
        ).toBe(true);
    });

    it('does not count a person, another service, or another invocation type', () => {
        expect(
            cap.isCountedCall({ invocationType: 'audio_generation', principal: { type: 'user', id: 'u-1' } }),
        ).toBe(false);
        expect(
            cap.isCountedCall({
                invocationType: 'video_generation',
                principal: { type: 'service', id: 'agents-service' },
            }),
        ).toBe(false);
        expect(
            cap.isCountedCall({ invocationType: 'image_generation', principal: pipelineNode }),
        ).toBe(false);
        expect(cap.isCountedCall({ invocationType: 'chat', sourceService: 'pipeline-node' })).toBe(false);
    });

    it('reads the principal from the authorizer claims', () => {
        expect(cap.principalFrom({ principalType: 'service', principalId: 'pipeline-node' })).toEqual(
            pipelineNode,
        );
        expect(cap.principalFrom({})).toBeUndefined();
        expect(cap.principalFrom(undefined)).toBeUndefined();
    });
});

describe('getMaxGenerationsPerRun', () => {
    function answer(status: number, body: unknown) {
        const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }));
        vi.stubGlobal('fetch', fetchMock);
        return fetchMock;
    }

    it('reads pipelines.maxGenerationsPerRun with a signed call naming the tenant', async () => {
        const fetchMock = answer(200, {
            data: { tenantId: 't-1', pipelines: { maxGenerationsPerRun: 7 } },
        });
        await expect(tenants.getMaxGenerationsPerRun('t-1')).resolves.toBe(7);
        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe('https://api.example.test/v1/tenants/t-1/settings');
        const headers = init.headers as Record<string, string>;
        expect(headers['X-Tenant-ID']).toBe('t-1');
        expect(headers['X-Source-Service']).toBe('models-api');
        expect(headers).not.toHaveProperty('X-On-Behalf-Of-User');
        expect(signPlatformRequest).toHaveBeenCalledTimes(1);
    });

    it('uses the documented default 5 when the key is absent', async () => {
        answer(200, { data: { pipelines: {} } });
        await expect(tenants.getMaxGenerationsPerRun('t-1')).resolves.toBe(5);
    });

    it('refuses a wrong type or a value below 1', async () => {
        answer(200, { data: { pipelines: { maxGenerationsPerRun: '3' } } });
        await expect(tenants.getMaxGenerationsPerRun('t-1')).rejects.toMatchObject({
            name: 'TenantSettingsUnavailableError',
            statusCode: 503,
        });
        tenants.clearTenantSettingsCache();
        answer(200, { data: { pipelines: { maxGenerationsPerRun: 0 } } });
        await expect(tenants.getMaxGenerationsPerRun('t-1')).rejects.toMatchObject({
            code: 'TENANT_SETTINGS_UNAVAILABLE',
        });
    });

    it('fails closed when the Tenants Service refuses', async () => {
        answer(403, { error: { code: 'FORBIDDEN' } });
        await expect(tenants.getMaxGenerationsPerRun('t-1')).rejects.toMatchObject({
            code: 'TENANT_SETTINGS_UNAVAILABLE',
        });
    });

    it('caches the limit for 60 seconds per tenant', async () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        try {
            const fetchMock = answer(200, { data: { pipelines: { maxGenerationsPerRun: 4 } } });
            await tenants.getMaxGenerationsPerRun('t-1');
            await tenants.getMaxGenerationsPerRun('t-1');
            expect(fetchMock).toHaveBeenCalledTimes(1);
            await tenants.getMaxGenerationsPerRun('t-2');
            expect(fetchMock).toHaveBeenCalledTimes(2);
            vi.setSystemTime(Date.now() + 61_000);
            await tenants.getMaxGenerationsPerRun('t-1');
            expect(fetchMock).toHaveBeenCalledTimes(3);
        } finally {
            vi.useRealTimers();
        }
    });
});
