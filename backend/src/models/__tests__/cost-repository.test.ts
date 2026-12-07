/**
 * Unit tests for the cost repository (durable cost aggregates).
 *
 * Uses aws-sdk-client-mock. Covers exactly-once recording (TransactWrite),
 * duplicate no-op, micro-dollar conversion, period derivation, and listing.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import {
    DynamoDBDocumentClient,
    TransactWriteCommand,
    QueryCommand,
} from '@aws-sdk/lib-dynamodb';

const ddbMock = mockClient(DynamoDBDocumentClient);

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';

const {
    recordCostOnce,
    listCostAggregates,
    usdToPicos,
    picosToUsdString,
    usdStringToPicos,
    picosFromAttribute,
    periodsFromTimestamp,
} = await import('../infra/cost-repository.js');

const contribution = {
    tenantId: 'tenant-1',
    invocationId: 'inv-1',
    timestamp: '2026-06-28T03:36:31.993Z',
    provider: 'bedrock',
    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
    usage: { inputTokens: 15, outputTokens: 7 },
    totalCost: 0.0000113,
    currency: 'USD',
};

beforeEach(() => {
    ddbMock.reset();
});

describe('usdToPicos', () => {
    it('rounds USD to integer micro-dollars', () => {
        // The whole point of picos: this amount used to round to 11 MICROS,
        // and anything below 0.5 micro-dollars rounded to ZERO and was lost.
        expect(usdToPicos(0.0000113)).toBe(11_300_000n);
        expect(usdToPicos(1.5)).toBe(1_500_000_000_000n);
        expect(usdToPicos(0)).toBe(0n);
    });

    it('keeps sub-micro amounts that the old micro scale rounded to zero', () => {
        // THE REGRESSION. At 1e-6, Math.round(3e-7 * 1e6) === 0, so a cheap
        // invocation contributed nothing and — because each one was rounded
        // BEFORE the DynamoDB ADD — the loss compounded per call. Ten thousand of
        // these aggregated to $0.00 while the agents and cold tiers recorded the
        // real amount, so the two tiers disagreed by construction.
        expect(usdToPicos(0.0000003)).toBe(300_000n);
        expect(usdToPicos(0.000000000001)).toBe(1n);

        const tenThousandCheapCalls = Array.from({ length: 10_000 }).reduce<bigint>(
            (acc) => acc + usdToPicos(0.0000003),
            0n,
        );
        expect(picosToUsdString(tenThousandCheapCalls)).toBe('0.003');
    });

    it('round-trips through the string form without drift', () => {
        for (const amount of ['0.000000000001', '0.1', '1.5', '9999.123456789012', '0']) {
            expect(picosToUsdString(usdStringToPicos(amount))).toBe(amount === '0' ? '0' : amount);
        }
    });

    it('stays exact past the float-safe integer boundary', () => {
        // ~$9,007 in picos exceeds Number.MAX_SAFE_INTEGER, which is why the
        // aggregate is read with wrapNumbers and carried as a string.
        const large = usdStringToPicos('12345.678901234567');
        expect(large > BigInt(Number.MAX_SAFE_INTEGER)).toBe(true);
        expect(picosToUsdString(large)).toBe('12345.678901234567');
    });

    it('truncates past the 12-place storage precision rather than rounding', () => {
        // A 13th digit would round the 12th up; truncation is deliberate, because
        // 12 places is the platform's precision and a 13th digit is not
        // information this system ever had.
        expect(picosToUsdString(usdStringToPicos('12345.6789012345678'))).toBe(
            '12345.678901234567',
        );
        expect(picosToUsdString(usdStringToPicos('0.9999999999999'))).toBe('0.999999999999');
    });

    it('treats null / non-finite as zero', () => {
        expect(usdToPicos(null)).toBe(0n);
        expect(usdToPicos(Number.NaN)).toBe(0n);
    });

    it('does not throw on a finite amount too large for fixed-point notation', () => {
        // `toFixed` abandons fixed-point at 1e21 and returns "1e+21", and
        // `BigInt('1e+21')` throws SyntaxError — so the non-finite guard above was
        // not enough and a huge-but-finite amount crashed the caller rather than
        // producing a number. Absurd as a real cost, but it arrived from a cast
        // over stored data, and crashing the usage aggregate is the wrong answer.
        expect(() => usdToPicos(1e21)).not.toThrow();
        expect(usdToPicos(1e21)).toBe(BigInt(1e21) * 1_000_000_000_000n);
        expect(usdToPicos(-1e21)).toBe(-(BigInt(1e21) * 1_000_000_000_000n));
        expect(() => usdToPicos(Number.MAX_VALUE)).not.toThrow();
    });

    it('is still exact just below the notation switch', () => {
        expect(() => usdToPicos(9.99e20)).not.toThrow();
    });
});

describe('periodsFromTimestamp', () => {
    it('derives UTC month and day from an ISO timestamp', () => {
        expect(periodsFromTimestamp('2026-06-28T03:36:31.993Z')).toEqual({
            month: '2026-06',
            day: '2026-06-28',
        });
    });
});

describe('recordCostOnce', () => {
    it('writes a 3-item transaction (dedup claim + monthly + daily) and returns true', async () => {
        ddbMock.on(TransactWriteCommand).resolves({});

        const result = await recordCostOnce(contribution);

        expect(result).toBe(true);
        const call = ddbMock.commandCalls(TransactWriteCommand)[0];
        const items = call.args[0].input.TransactItems!;
        expect(items).toHaveLength(3);

        // 1) conditional dedup claim
        expect(items[0].Put?.ConditionExpression).toBe('attribute_not_exists(PK)');
        expect(items[0].Put?.Item?.SK).toBe('DEDUP#inv-1');

        // 2) monthly aggregate (no TTL), 3) daily aggregate (TTL set)
        expect(items[1].Update?.Key?.SK).toBe(
            'COST#MONTH#2026-06#anthropic.claude-3-haiku-20240307-v1:0',
        );
        expect(items[2].Update?.Key?.SK).toBe(
            'COST#DAY#2026-06-28#anthropic.claude-3-haiku-20240307-v1:0',
        );
        expect(items[1].Update?.ExpressionAttributeValues?.[':ttl']).toBeUndefined();
        expect(items[2].Update?.ExpressionAttributeValues?.[':ttl']).toBeGreaterThan(0);
        // cost added as integer picos — exact, not rounded away
        expect(items[1].Update?.ExpressionAttributeValues?.[':picos']).toBe(11_300_000n);
    });

    it('returns false (no-op) when the invocation was already aggregated', async () => {
        const cancelled = new Error('Transaction cancelled');
        cancelled.name = 'TransactionCanceledException';
        (cancelled as unknown as { CancellationReasons: { Code: string }[] }).CancellationReasons = [
            { Code: 'ConditionalCheckFailed' },
            { Code: 'None' },
            { Code: 'None' },
        ];
        ddbMock.on(TransactWriteCommand).rejects(cancelled);

        await expect(recordCostOnce(contribution)).resolves.toBe(false);
    });

    it('rethrows non-dedup transaction failures', async () => {
        const cancelled = new Error('throughput');
        cancelled.name = 'TransactionCanceledException';
        (cancelled as unknown as { CancellationReasons: { Code: string }[] }).CancellationReasons = [
            { Code: 'None' },
            { Code: 'TransactionConflict' },
            { Code: 'None' },
        ];
        ddbMock.on(TransactWriteCommand).rejects(cancelled);

        await expect(recordCostOnce(contribution)).rejects.toThrow();
    });

    it('accumulates the media quantities a token counter cannot express', async () => {
        ddbMock.on(TransactWriteCommand).resolves({});

        await recordCostOnce({
            ...contribution,
            usage: { audioSeconds: 90, images: 3 },
        });

        const items = ddbMock.commandCalls(TransactWriteCommand)[0].args[0].input.TransactItems!;
        const monthly = items[1].Update!;
        const names = monthly.ExpressionAttributeNames ?? {};
        const counters = Object.entries(names)
            .filter(([key]) => key.startsWith('#u'))
            .map(([key, unit]) => [unit, monthly.ExpressionAttributeValues?.[key.replace('#', ':')]]);

        expect(Object.fromEntries(counters)).toEqual({ images: 3, audioSeconds: 90 });
        // Only MEASURED units get a counter: a unit defaulted to 0 would assert a
        // measurement nobody made, and no token was consumed by this invocation.
        expect(Object.values(names)).not.toContain('videoSeconds');
        expect(Object.values(names)).not.toContain('inputTokens');
    });

    it('counts an unpriceable invocation instead of hiding it in a $0 total', async () => {
        // The aggregate has no amount to add, so without this counter a month of
        // unpriced media work reads as a complete, confident, too-small total.
        ddbMock.on(TransactWriteCommand).resolves({});

        await recordCostOnce({ ...contribution, totalCost: null });

        const items = ddbMock.commandCalls(TransactWriteCommand)[0].args[0].input.TransactItems!;
        expect(items[1].Update?.ExpressionAttributeValues?.[':unp']).toBe(1);
        expect(items[1].Update?.ExpressionAttributeValues?.[':picos']).toBe(0n);
    });

    it('does not count a priced invocation as unpriced', async () => {
        ddbMock.on(TransactWriteCommand).resolves({});

        await recordCostOnce(contribution);

        const items = ddbMock.commandCalls(TransactWriteCommand)[0].args[0].input.TransactItems!;
        expect(items[1].Update?.ExpressionAttributeValues?.[':unp']).toBe(0);
    });
});

describe('listCostAggregates', () => {
    it('queries a bounded month range and maps items', async () => {
        ddbMock.on(QueryCommand).resolves({
            Items: [
                {
                    granularity: 'month',
                    period: '2026-06',
                    provider: 'bedrock',
                    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
                    invocationCount: 2,
                    inputTokens: 41,
                    outputTokens: 47,
                    images: 3,
                    totalCostPicos: 23_000_000n,
                    currency: 'USD',
                    updatedAt: '2026-06-28T03:36:32.000Z',
                },
            ],
        });

        const result = await listCostAggregates('tenant-1', 'month', '2026-01', '2026-12');

        expect(result).toHaveLength(1);
        expect(result[0].totalCost).toBe('0.000023');
        expect(result[0].invocationCount).toBe(2);
        // Reassembled from the flat per-unit counters, and a unit the period never
        // measured stays absent rather than reading as a measured zero.
        expect(result[0].usage).toEqual({ inputTokens: 41, outputTokens: 47, images: 3 });
        expect(result[0].usage.audioSeconds).toBeUndefined();

        const call = ddbMock.commandCalls(QueryCommand)[0];
        expect(call.args[0].input.KeyConditionExpression).toContain('BETWEEN');
        expect(call.args[0].input.ExpressionAttributeValues?.[':lo']).toBe('COST#MONTH#2026-01');
    });

    it('uses begins_with when no range is supplied', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [] });

        await listCostAggregates('tenant-1', 'day');

        const call = ddbMock.commandCalls(QueryCommand)[0];
        expect(call.args[0].input.KeyConditionExpression).toContain('begins_with');
        expect(call.args[0].input.ExpressionAttributeValues?.[':prefix']).toBe('COST#DAY#');
    });
});

describe('reading the accumulated total', () => {
    const item = (extra: Record<string, unknown>) => ({
        granularity: 'month',
        period: '2026-06',
        provider: 'bedrock',
        providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
        invocationCount: 2,
        inputTokens: 41,
        outputTokens: 47,
        currency: 'USD',
        updatedAt: '2026-06-28T03:36:32.000Z',
        ...extra,
    });

    const readOne = async (extra: Record<string, unknown>) => {
        ddbMock.on(QueryCommand).resolves({ Items: [item(extra)] });
        const [aggregate] = await listCostAggregates('tenant-1', 'month');
        return aggregate.totalCost;
    };

    it('reads totalCostPicos', async () => {
        expect(await readOne({ totalCostPicos: 23_000_000n })).toBe('0.000023');
    });

    it('ignores any attribute other than totalCostPicos', async () => {
        expect(await readOne({ totalCostMicros: 23n })).toBe('0');
    });

    it('reads zero when the attribute is absent', async () => {
        expect(await readOne({})).toBe('0');
    });
});

describe('picosFromAttribute', () => {
    it('reads the exact digits of a plain integer string', () => {
        expect(picosFromAttribute('9007199254740993000')).toBe(9007199254740993000n);
    });

    it('passes a bigint through', () => {
        expect(picosFromAttribute(23n)).toBe(23n);
    });

    it('truncates a fractional part rather than rejecting it', () => {
        expect(picosFromAttribute('42.9')).toBe(42n);
    });

    it('refuses an exponential form instead of reading its first digit', () => {
        // The silent bug, at its REAL threshold. JS renders a number
        // exponentially from 1e21 upward — not from ~9e15, where
        // String(9.007199254740993e15) is still plain digits. Above that,
        // splitting on "." leaves the mantissa's leading digit and BigInt()
        // SUCCEEDS: 9.9e21 read as 9 picos, 21 orders of magnitude low, silently.
        // (A round power of ten like 1e21 threw and already read as 0.)
        expect(picosFromAttribute(9.9e21)).toBe(0n);
        expect(picosFromAttribute(1.5e21)).toBe(0n);
        // An exponential-form STRING has no magnitude floor at all, and this
        // function is exported with no stated precondition on its input.
        expect(picosFromAttribute('2.3e6')).toBe(0n);
        expect(picosFromAttribute('1e6')).toBe(0n);
    });

    it('reads a large plain-digit number that JS does not shorten', () => {
        // The magnitude the review cited: still plain digits, so it always read
        // correctly. Asserted so the guard cannot regress into rejecting it.
        expect(picosFromAttribute(9.007199254740993e15)).toBe(9007199254740992n);
        expect(picosFromAttribute(1e20)).toBe(100000000000000000000n);
    });

    it('reads a plain number that does not render exponentially', () => {
        expect(picosFromAttribute(23000000)).toBe(23000000n);
    });

    it('treats absence and nonsense as zero, never as a number', () => {
        expect(picosFromAttribute(null)).toBe(0n);
        expect(picosFromAttribute(undefined)).toBe(0n);
        expect(picosFromAttribute('not-a-number')).toBe(0n);
        expect(picosFromAttribute('')).toBe(0n);
        expect(picosFromAttribute({})).toBe(0n);
    });

    it('keeps a negative value signed', () => {
        expect(picosFromAttribute('-500')).toBe(-500n);
    });
});
