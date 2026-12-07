/**
 * Sparse sweep index and poll-generation writes on the ModelInvocations table.
 *
 * The sweep index holds ONLY unfinished jobs (every job has a deadline), so the stale-job
 * sweeper can Query "due before now" instead of scanning every job. These tests pin
 * the three places the keys move (create, deadline change, terminal), the Query the
 * sweeper issues, and the conditional writes behind the poll generation token.
 *
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import {
    DynamoDBDocumentClient,
    GetCommand,
    PutCommand,
    QueryCommand,
    ScanCommand,
    UpdateCommand,
} from '@aws-sdk/lib-dynamodb';

const ddbMock = mockClient(DynamoDBDocumentClient);
process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';

const repo = await import('../../infra/invocation-repository.js');
const {
    createJob,
    markProcessing,
    markSucceeded,
    markFailed,
    queryDueJobs,
    bumpPollGeneration,
    sweepKeys,
    sweepShard,
    JobTransitionError,
    SWEEP_INDEX_NAME,
    SWEEP_SHARD_COUNT,
} = repo;

const TENANT = 't-1';
const DEADLINE = '2026-11-04T05:00:00.000Z';

function baseJob(overrides: Record<string, unknown> = {}) {
    return {
        tenantId: TENANT,
        jobId: 'job-1',
        userId: 'u',
        logicalModelId: 'm',
        aliasId: null,
        routeIndex: null,
        provider: 'fal',
        providerModelId: 'pm',
        invocationType: 'video_generation',
        status: 'queued',
        requestPayload: {},
        result: null,
        mediaOutputs: null,
        timing: { queuedAt: '2026-11-04T04:00:00.000Z', startedAt: null, completedAt: null },
        cost: null,
        deadlineAt: DEADLINE,
        pollGeneration: 0,
        ...overrides,
    } as never;
}

function ccf(): Error {
    return Object.assign(new Error('conditional'), { name: 'ConditionalCheckFailedException' });
}

beforeEach(() => ddbMock.reset());

// ── Key derivation ────────────────────────────────────────────────────

describe('sweep keys', () => {
    it('shards by a stable hash of the job id within 0..N-1', () => {
        expect(SWEEP_SHARD_COUNT).toBeGreaterThanOrEqual(4);
        expect(SWEEP_SHARD_COUNT).toBeLessThanOrEqual(8);
        const seen = new Set<number>();
        for (let i = 0; i < 200; i++) {
            const shard = sweepShard(`job-${i}`);
            expect(shard).toBe(sweepShard(`job-${i}`));
            expect(shard).toBeGreaterThanOrEqual(0);
            expect(shard).toBeLessThan(SWEEP_SHARD_COUNT);
            seen.add(shard);
        }
        // Every shard is used, so the sweeper's per-shard Query covers real rows.
        expect(seen.size).toBe(SWEEP_SHARD_COUNT);
    });

    it('builds NONTERMINAL#{shard} and {deadlineAt}#{jobId}', () => {
        expect(sweepKeys('job-1', DEADLINE)).toEqual({
            SWEEP_PK: `NONTERMINAL#${sweepShard('job-1')}`,
            SWEEP_SK: `${DEADLINE}#job-1`,
        });
    });

    it('normalises the deadline to a fixed-width UTC form so lexical order is time order', () => {
        expect(sweepKeys('j', '2026-11-04T06:00:00+01:00')?.SWEEP_SK).toBe(
            '2026-11-04T05:00:00.000Z#j',
        );
    });

    it('throws on an unparseable deadline rather than leaving the job unsweepable', () => {
        expect(() => sweepKeys('j', 'not-a-date')).toThrow(/unparseable deadlineAt/);
        expect(() => sweepKeys('j', '')).toThrow(/unparseable deadlineAt/);
    });
});

// ── create / deadline change / terminal ───────────────────────────────

describe('index maintenance', () => {
    it('writes the sweep keys when a job is created unfinished', async () => {
        ddbMock.on(PutCommand).resolves({});
        await createJob(baseJob());
        const item = ddbMock.commandCalls(PutCommand)[0].args[0].input.Item!;
        expect(item.SWEEP_PK).toBe(`NONTERMINAL#${sweepShard('job-1')}`);
        expect(item.SWEEP_SK).toBe(`${DEADLINE}#job-1`);
        expect(item.pollGeneration).toBe(0);
        expect(item).not.toHaveProperty('GSI1PK');
    });

    it('refuses to create a job whose deadline cannot be parsed', async () => {
        ddbMock.on(PutCommand).resolves({});
        await expect(createJob(baseJob({ deadlineAt: 'soon' }))).rejects.toThrow(
            /unparseable deadlineAt/,
        );
        expect(ddbMock.commandCalls(PutCommand)).toHaveLength(0);
    });

    it('moves the sort key when the deadline is extended (heartbeat / park)', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
        const next = '2026-11-04T06:30:00.000Z';
        await markProcessing(TENANT, 'job-1', { deadlineAt: next, lease: 'release' });
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.UpdateExpression).toContain('#sweepPk = :sweepPk, #sweepSk = :sweepSk');
        expect(input.ExpressionAttributeValues?.[':sweepSk']).toBe(`${next}#job-1`);
        expect(input.ExpressionAttributeValues?.[':deadlineAt']).toBe(next);
        expect(input.ExpressionAttributeNames?.['#sweepSk']).toBe('SWEEP_SK');
    });

    it('does not touch the index on a processing write that keeps the deadline', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
        await markProcessing(TENANT, 'job-1', { pollAttempts: 3 });
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.UpdateExpression).not.toContain('sweep');
    });

    it.each([
        ['succeeded', () => markSucceeded(TENANT, 'job-1', { result: { ok: true } })],
        ['failed', () => markFailed(TENANT, 'job-1', { code: 'X', message: 'y' })],
    ])('removes both keys in the same write that records %s', async (_status, write) => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
        await write();
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.UpdateExpression).toMatch(/REMOVE .*#sweepPk, #sweepSk/);
        expect(input.ExpressionAttributeNames?.['#sweepPk']).toBe('SWEEP_PK');
        expect(input.ExpressionAttributeNames?.['#sweepSk']).toBe('SWEEP_SK');
        expect(input.UpdateExpression).not.toContain(':sweepSk');
    });
});

// ── The sweeper's Query ───────────────────────────────────────────────

describe('queryDueJobs', () => {
    const NOW = '2026-11-04T05:00:00.000Z';

    it('queries every shard of the sparse index, due-before-now, oldest first; never scans', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [], ScannedCount: 0 });
        await queryDueJobs(NOW, { limit: 40 });

        const calls = ddbMock.commandCalls(QueryCommand).map((c) => c.args[0].input);
        expect(calls).toHaveLength(SWEEP_SHARD_COUNT);
        expect(new Set(calls.map((c) => c.ExpressionAttributeValues?.[':spk']))).toEqual(
            new Set(Array.from({ length: SWEEP_SHARD_COUNT }, (_, i) => `NONTERMINAL#${i}`)),
        );
        for (const input of calls) {
            expect(input.IndexName).toBe(SWEEP_INDEX_NAME);
            expect(input.KeyConditionExpression).toBe('#spk = :spk AND #ssk < :now');
            expect(input.ExpressionAttributeNames).toMatchObject({
                '#spk': 'SWEEP_PK',
                '#ssk': 'SWEEP_SK',
            });
            // The bare timestamp: `{now}#{anyJobId}` sorts above it, so a deadline
            // equal to now is excluded for every job id alike (deadline < now).
            expect(input.ExpressionAttributeValues?.[':now']).toBe(NOW);
            expect(input.ScanIndexForward).toBe(true);
            expect(input.Limit).toBe(40 / SWEEP_SHARD_COUNT);
            expect(input.FilterExpression).toContain('#lease < :now');
        }
        expect(ddbMock.commandCalls(ScanCommand)).toHaveLength(0);
    });

    it('excludes equal-time deadlines and includes earlier ones, by key order', () => {
        const due = `2026-11-04T04:59:59.999Z#zzzz`;
        const equal = `${NOW}#aaaa`;
        expect(due < NOW).toBe(true);
        expect(equal < NOW).toBe(false);
    });

    it('pages a shard until its share is filled, carrying the start key', async () => {
        const page1 = [{ jobId: 'a', deadlineAt: '2026-11-04T01:00:00.000Z' }];
        const page2 = [{ jobId: 'b', deadlineAt: '2026-11-04T02:00:00.000Z' }];
        let shard0Calls = 0;
        ddbMock.on(QueryCommand).callsFake((input: { ExpressionAttributeValues: Record<string, string> }) => {
            if (input.ExpressionAttributeValues[':spk'] !== 'NONTERMINAL#0') {
                return { Items: [], ScannedCount: 0 };
            }
            shard0Calls += 1;
            return shard0Calls === 1
                ? { Items: page1, ScannedCount: 3, LastEvaluatedKey: { k: 1 } }
                : { Items: page2, ScannedCount: 1 };
        });

        const result = await queryDueJobs(NOW, { limit: 20 });

        const shard0 = ddbMock
            .commandCalls(QueryCommand)
            .map((c) => c.args[0].input)
            .filter((i) => i.ExpressionAttributeValues?.[':spk'] === 'NONTERMINAL#0');
        expect(shard0).toHaveLength(2);
        expect(shard0[1].ExclusiveStartKey).toEqual({ k: 1 });
        // The second page asks only for what is left of the shard's share.
        expect(shard0[1].Limit).toBe(20 / SWEEP_SHARD_COUNT - 1);
        expect(result.jobs.map((j) => j.jobId)).toEqual(['a', 'b']);
        // Two rows read but filtered out by a live lease.
        expect(result.leasedSkipped).toBe(2);
    });

    it('stops paging a shard at its page bound', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [], ScannedCount: 5, LastEvaluatedKey: { k: 1 } });
        await queryDueJobs(NOW, { limit: 40, maxPagesPerShard: 3 });
        expect(ddbMock.commandCalls(QueryCommand)).toHaveLength(3 * SWEEP_SHARD_COUNT);
    });

    it('gives each shard its own budget, so one backlogged shard cannot starve another', async () => {
        // The hot shard holds 40 due rows; it honours ExclusiveStartKey as an offset.
        const hot = Array.from({ length: 40 }, (_, i) => ({
            jobId: `hot-${String(i).padStart(2, '0')}`,
            deadlineAt: `2026-11-04T00:${String(i).padStart(2, '0')}:00.000Z`,
        }));
        ddbMock.on(QueryCommand).callsFake(
            (input: {
                ExpressionAttributeValues: Record<string, string>;
                Limit: number;
                ExclusiveStartKey?: { offset: number };
            }) => {
                const shard = input.ExpressionAttributeValues[':spk'];
                if (shard === 'NONTERMINAL#0') {
                    const from = input.ExclusiveStartKey?.offset ?? 0;
                    const items = hot.slice(from, from + input.Limit);
                    const next = from + items.length;
                    return {
                        Items: items,
                        ScannedCount: items.length,
                        LastEvaluatedKey: next < hot.length ? { offset: next } : undefined,
                    };
                }
                if (shard === 'NONTERMINAL#1') {
                    // Due, but with the LATEST deadline of all: a strict global
                    // oldest-first read with a small budget would never reach it.
                    return { Items: [{ jobId: 'cold', deadlineAt: '2026-11-04T04:30:00.000Z' }], ScannedCount: 1 };
                }
                return { Items: [], ScannedCount: 0 };
            },
        );

        const result = await queryDueJobs(NOW, { limit: 8 });
        const ids = result.jobs.map((j) => j.jobId);

        expect(ids).toContain('cold');
        expect(ids).toHaveLength(8);
        expect(new Set(ids).size).toBe(8);
        // The budget the quiet shards left unused went to the hot shard, oldest first.
        expect(ids.filter((id) => id.startsWith('hot-'))).toEqual(hot.slice(0, 7).map((j) => j.jobId));
    });

    it('redistributes unused shard budget to a backlogged shard, under the page bound', async () => {
        let hotPages = 0;
        ddbMock.on(QueryCommand).callsFake(
            (input: { ExpressionAttributeValues: Record<string, string>; Limit: number; ExclusiveStartKey?: { offset: number } }) => {
                if (input.ExpressionAttributeValues[':spk'] !== 'NONTERMINAL#2') return { Items: [], ScannedCount: 0 };
                hotPages += 1;
                const from = input.ExclusiveStartKey?.offset ?? 0;
                const items = Array.from({ length: input.Limit }, (_, i) => ({
                    jobId: `j-${from + i}`,
                    deadlineAt: '2026-11-04T00:00:00.000Z',
                }));
                return { Items: items, ScannedCount: items.length, LastEvaluatedKey: { offset: from + items.length } };
            },
        );

        const filled = await queryDueJobs(NOW, { limit: 200 });
        expect(filled.jobs).toHaveLength(200);

        hotPages = 0;
        ddbMock.reset();
        ddbMock.on(QueryCommand).callsFake((input: { ExpressionAttributeValues: Record<string, string>; Limit: number }) => {
            if (input.ExpressionAttributeValues[':spk'] !== 'NONTERMINAL#2') return { Items: [], ScannedCount: 0 };
            hotPages += 1;
            // Every row leased: nothing returned, but always more to read.
            return { Items: [], ScannedCount: input.Limit, LastEvaluatedKey: { offset: 1 } };
        });
        const bounded = await queryDueJobs(NOW, { limit: 200, maxPagesPerShard: 3 });
        expect(bounded.jobs).toHaveLength(0);
        expect(hotPages).toBe(3);
    });

    it('returns the merged set oldest deadline first, bounded by the limit', async () => {
        ddbMock.on(QueryCommand).callsFake((input: { ExpressionAttributeValues: Record<string, string> }) => {
            const shard = Number(input.ExpressionAttributeValues[':spk'].split('#')[1]);
            return {
                Items: [{ jobId: `s${shard}`, deadlineAt: `2026-11-04T0${4 - shard}:00:00.000Z` }],
                ScannedCount: 1,
            };
        });
        const result = await queryDueJobs(NOW, { limit: 200 });
        const deadlines = result.jobs.map((j) => j.deadlineAt);
        expect(deadlines).toEqual([...deadlines].sort());
    });
});

// ── Poll generation ───────────────────────────────────────────────────

describe('poll generation', () => {
    it('adds the generation check to the lease condition when the message carries one', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
        await markProcessing(TENANT, 'job-1', {
            lease: { acquireUntil: '2026-11-04T05:10:00.000Z' },
            payloadGeneration: 3,
        });
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.ConditionExpression).toContain('#pollGeneration <= :payloadGen');
        expect(input.ConditionExpression).not.toContain('attribute_not_exists(#pollGeneration)');
        expect(input.ConditionExpression).toContain('#leaseUntil < :leaseNow');
        expect(input.ExpressionAttributeValues?.[':payloadGen']).toBe(3);
    });

    it('omits the generation check for a message with no generation (initial enqueue)', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
        await markProcessing(TENANT, 'job-1', { lease: { acquireUntil: '2026-11-04T05:10:00.000Z' } });
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.ConditionExpression).not.toContain('pollGeneration');
    });

    it('reports a refused pickup with a newer record generation as `superseded`', async () => {
        ddbMock.on(UpdateCommand).rejects(ccf());
        ddbMock.on(GetCommand).resolves({ Item: { status: 'processing', pollGeneration: 4 } });
        const error = await markProcessing(TENANT, 'job-1', {
            lease: { acquireUntil: '2026-11-04T05:10:00.000Z' },
            payloadGeneration: 2,
        }).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(JobTransitionError);
        expect((error as InstanceType<typeof JobTransitionError>).reason).toBe('superseded');
    });

    it('still reports `leased` when the generation is current', async () => {
        ddbMock.on(UpdateCommand).rejects(ccf());
        ddbMock.on(GetCommand).resolves({
            Item: { status: 'processing', pollGeneration: 2, leaseUntil: '2099-01-01T00:00:00.000Z' },
        });
        const error = await markProcessing(TENANT, 'job-1', {
            lease: { acquireUntil: '2026-11-04T05:10:00.000Z' },
            payloadGeneration: 2,
        }).catch((e: unknown) => e);
        expect((error as InstanceType<typeof JobTransitionError>).reason).toBe('leased');
        // The holder's expiry rides on the error so the worker can defer, not drop.
        expect((error as InstanceType<typeof JobTransitionError>).leaseUntil).toBe(
            '2099-01-01T00:00:00.000Z',
        );
    });

    it('bumps to max(current, next) only on an unfinished job', async () => {
        ddbMock.on(UpdateCommand).resolves({});
        expect(await bumpPollGeneration(TENANT, 'job-1', 5)).toBe(true);
        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.UpdateExpression).toBe('SET #pg = :next');
        expect(input.ConditionExpression).toContain('#pg < :next');
        expect(input.ConditionExpression).not.toContain('attribute_not_exists(#pg)');
        expect(input.ConditionExpression).toContain('NOT #status IN (:term0, :term1)');
        expect(input.ExpressionAttributeValues).toMatchObject({
            ':next': 5,
            ':term0': 'succeeded',
            ':term1': 'failed',
        });
    });

    it('returns false when refused (terminal job, or already at/above next)', async () => {
        ddbMock.on(UpdateCommand).rejects(ccf());
        expect(await bumpPollGeneration(TENANT, 'job-1', 5)).toBe(false);
    });

    it('propagates a non-conditional fault', async () => {
        ddbMock.on(UpdateCommand).rejects(new Error('throttled'));
        await expect(bumpPollGeneration(TENANT, 'job-1', 5)).rejects.toThrow('throttled');
    });
});
