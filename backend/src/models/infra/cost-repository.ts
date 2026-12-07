/**
 * DynamoDB adapter for durable cost aggregates (lives in the ModelInvocations
 * table alongside invocation records, distinguished by SK prefix).
 *
 * Design goals (efficiency / point-in-time / correctness):
 *   - ONE item per (period, providerModelId), incremented in place via atomic
 *     ADD — we never write a new row per invocation or per day. A period with
 *     no activity simply has no item.
 *   - Monthly aggregates never expire (no `ttl`) → durable historical spend.
 *     Daily aggregates carry a bounded TTL so per-day detail self-prunes.
 *   - Cost is accumulated as integer micro-dollars (round(USD * 1e6)) so
 *     summation is exact (no floating-point drift across many invocations).
 *   - Exactly-once: a single TransactWrite atomically (a) claims the invocation
 *     via a short-lived conditional DEDUP marker and (b) adds to both the
 *     monthly and daily aggregates. EventBridge at-least-once redelivery is a
 *     no-op (the conditional claim cancels the whole transaction).
 *
 * Keys (PK = TENANT#{tenantId}):
 *   COST#MONTH#{yyyy-MM}#{providerModelId}   (no TTL)
 *   COST#DAY#{yyyy-MM-dd}#{providerModelId}  (TTL ~400d)
 *   DEDUP#{invocationId}                     (TTL ~2d)
 */

import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import { USAGE_UNITS, measuredUnits } from '../domain/cost-units.js';
import type { UsageQuantities, UsageUnit } from '../domain/models.js';
import {
    DynamoDBDocumentClient,
    QueryCommand,
    TransactWriteCommand,
} from '@aws-sdk/lib-dynamodb';

const dynamo = new DynamoDBClient({});
const client = DynamoDBDocumentClient.from(dynamo, {
    marshallOptions: { removeUndefinedValues: true },
});

/**
 * A second document client used ONLY to read cost aggregates, with
 * `wrapNumbers` on so DynamoDB numbers arrive as exact strings.
 *
 * Needed because an accumulated pico total passes `Number.MAX_SAFE_INTEGER` at
 * roughly $9,007, and the default unmarshaller would coerce it to a lossy JS
 * `number` before this code ever saw it. DynamoDB itself accumulates the `ADD`
 * server-side at full precision, so the only lossy step is unmarshalling — and
 * this removes it.
 *
 * Scoped to the cost read rather than applied globally because `wrapNumbers`
 * changes EVERY number into an object, which would silently break unrelated
 * readers that do `Number(item.someCount)`.
 */
const costReadClient = DynamoDBDocumentClient.from(dynamo, {
    marshallOptions: { removeUndefinedValues: true },
    unmarshallOptions: { wrapNumbers: true },
});
const TABLE_NAME = process.env.MODELS_INVOCATIONS_TABLE_NAME ?? '';

const DEDUP_TTL_SECONDS = 2 * 24 * 60 * 60; // 2 days — covers EventBridge retries
const DAILY_TTL_SECONDS = 400 * 24 * 60 * 60; // ~13 months of per-day detail

/**
 * Money is stored as integer PICO-dollars (1e-12), matching the scale every other
 * cost tier in this platform uses: the shared `CostFact` contract quantises to 12
 * places, the cold Iceberg column is `decimal(38,12)`, and the Neptune lineage
 * edge carries `cost_pico`.
 *
 * IT WAS MICRO-DOLLARS (1e-6) AND THAT SILENTLY LOST MONEY. A few hundred tokens
 * on a cheap model costs well under 0.5 micro-dollars, so `Math.round(usd * 1e6)`
 * returned ZERO — and because each invocation is rounded before the DynamoDB
 * `ADD`, the loss compounded per call rather than once at the end. Ten thousand
 * cheap invocations aggregated to $0.00 here while the agents and cold tiers
 * recorded the true amount, so the two tiers disagreed by construction and the
 * reconciler could not see it (it compares the COLD tier against the bill).
 *
 * Twelve places holds any realistic per-invocation amount exactly.
 */
const PICOS_PER_USD = 1_000_000_000_000;

const pk = (tenantId: string) => `TENANT#${tenantId}`;

export type CostGranularity = 'month' | 'day';

/** A durable cost aggregate for one period + provider model. */
export interface CostAggregate {
    granularity: CostGranularity;
    /** "yyyy-MM" for month, "yyyy-MM-dd" for day. */
    period: string;
    provider: string;
    providerModelId: string;
    invocationCount: number;
    /**
     * Accumulated quantity per billing unit, keyed by unit name.
     *
     * A map rather than named columns because there are twelve units and a
     * thirteenth would otherwise mean a schema change in four places. A unit is
     * absent until something measured it, so "no images this month" and "images
     * never measured" stay distinguishable in the aggregate exactly as they are on
     * the invocation.
     */
    usage: Partial<Record<UsageUnit, number>>;
    /**
     * Invocations in this period whose cost could not be determined.
     *
     * `totalCost` counts an unpriced invocation as $0 — it has to, since there is
     * no amount to add — so without this counter an aggregate over unpriced media
     * work is a confident, complete-looking total that is simply too low. This is
     * what lets a reader say "this total omits 412 invocations we could not
     * price" instead of quietly under-reporting them.
     */
    unpricedCount: number;
    /**
     * Accumulated cost as an exact decimal STRING in USD.
     *
     * A string rather than a number because a monthly aggregate in picos exceeds
     * `Number.MAX_SAFE_INTEGER` past roughly $9,007, and because every other cost
     * surface in this platform puts decimal strings on the wire. Callers format
     * it; they must not accumulate it.
     */
    totalCost: string;
    currency: string;
    updatedAt: string;
}

/** A single invocation's contribution to the aggregates. */
export interface CostContribution {
    tenantId: string;
    invocationId: string;
    /** ISO-8601 invocation timestamp (UTC); periods are derived from it. */
    timestamp: string;
    provider: string;
    providerModelId: string;
    /**
     * Measured quantities for this invocation. Only the units actually measured
     * are present, and only those advance a counter — a unit defaulted to 0 here
     * would assert a measurement no provider made.
     */
    usage: UsageQuantities;
    /** USD cost for this invocation (null when pricing was unavailable → 0). */
    totalCost: number | null;
    currency: string;
}

const segment = (g: CostGranularity) => (g === 'month' ? 'MONTH' : 'DAY');
const aggregateSk = (g: CostGranularity, period: string, providerModelId: string) =>
    `COST#${segment(g)}#${period}#${providerModelId}`;

/** Derive the "yyyy-MM" / "yyyy-MM-dd" period strings from an ISO timestamp (UTC). */
export function periodsFromTimestamp(isoTimestamp: string): { month: string; day: string } {
    // ISO-8601 is already UTC ("…Z"); slicing avoids timezone drift.
    return { month: isoTimestamp.slice(0, 7), day: isoTimestamp.slice(0, 10) };
}

/**
 * Convert a USD amount to integer pico-dollars.
 *
 * Routed through a fixed-point STRING rather than `Math.round(usd * 1e12)`:
 * multiplying a float by 1e12 pushes the product past `Number.MAX_SAFE_INTEGER`
 * for amounts over ~$9,007 and introduces binary-float error well before that.
 * Taking 12 decimal places from the fixed-point text and reading them as a
 * `BigInt` is exact for every value the caller can supply.
 */
export function usdToPicos(usd: number | null): bigint {
    if (usd === null || !Number.isFinite(usd)) return 0n;
    const negative = usd < 0;
    const magnitude = Math.abs(usd);
    if (magnitude >= 1e21) {
        // `toFixed` abandons fixed-point notation at 1e21 and returns "1e+21",
        // and `BigInt('1e+21')` throws SyntaxError — so the guard above is not
        // enough on its own: a finite-but-huge amount crashed the caller rather
        // than producing a number. Above 2^53 a double carries no fractional
        // digits anyway, so the integer part IS the whole value and converting it
        // directly is both exact and total.
        const picos = BigInt(Math.trunc(magnitude)) * BigInt(PICOS_PER_USD);
        return negative ? -picos : picos;
    }
    const [whole, fraction = ''] = magnitude.toFixed(12).split('.');
    const picos = BigInt(whole) * BigInt(PICOS_PER_USD) + BigInt(fraction.padEnd(12, '0'));
    return negative ? -picos : picos;
}

/**
 * Render integer pico-dollars as an exact USD decimal string.
 *
 * Never divides in floating point. Trailing zeros are trimmed so a whole-cent
 * amount reads as "0.01" rather than "0.010000000000", but a genuine zero still
 * renders as "0".
 */
export function picosToUsdString(picos: bigint): string {
    const negative = picos < 0n;
    const absolute = negative ? -picos : picos;
    const whole = absolute / BigInt(PICOS_PER_USD);
    const fraction = (absolute % BigInt(PICOS_PER_USD)).toString().padStart(12, '0').replace(/0+$/, '');
    const text = fraction ? `${whole}.${fraction}` : `${whole}`;
    return negative ? `-${text}` : text;
}

/**
 * Parse an exact USD decimal string into integer pico-dollars.
 *
 * The inverse of :func:`picosToUsdString`, and the way callers re-accumulate a
 * total without ever touching a float. Fraction digits beyond 12 are truncated
 * rather than rounded, because 12 places is the platform's storage precision and
 * a 13th digit is not information this system ever had.
 */
export function usdStringToPicos(usd: string | null | undefined): bigint {
    if (!usd) return 0n;
    const text = usd.trim();
    const negative = text.startsWith('-');
    const [whole = '0', fraction = ''] = (negative ? text.slice(1) : text).split('.');
    try {
        const picos =
            BigInt(whole || '0') * BigInt(PICOS_PER_USD) +
            BigInt(fraction.slice(0, 12).padEnd(12, '0') || '0');
        return negative ? -picos : picos;
    } catch {
        // A non-numeric amount is a bug upstream; contributing zero keeps the
        // rest of the total readable instead of failing the whole request.
        return 0n;
    }
}

/**
 * Read a stored pico attribute exactly.
 *
 * Reads through the string form, which is lossless at any magnitude. The cost
 * reader uses a `wrapNumbers` client so that string is DynamoDB's own digits
 * rather than a float that has already lost them.
 *
 * PLAIN DIGITS ONLY. `String(value).split('.')[0]` assumed them, and a plain JS
 * number large enough to render exponentially breaks that assumption in the worst
 * possible way. JS switches to exponential form at 1e21, and from there
 * `String(9.9e21)` is `"9.9e+21"`: the split leaves `"9"`, and `BigInt("9")`
 * SUCCEEDS — returning 9 picos for a total 21 orders of magnitude larger,
 * silently. (A round power of ten threw and already read as 0, which is how this
 * stayed hidden.) An exponential-form STRING has no magnitude floor at all:
 * `"2.3e6"` read as 2.
 *
 * The `wrapNumbers` client keeps numbers off the current read path, but this is
 * exported and documents no such precondition, so it is enforced here instead.
 *
 * A value that is not plain digits reads as absent (0) rather than as a wrong
 * number: a missing total is visibly missing, and this is money.
 */
export function picosFromAttribute(value: unknown): bigint {
    if (value == null) return 0n;
    if (typeof value === 'bigint') return value;
    const text = String(value).trim();
    const match = /^(-?\d+)(?:\.\d+)?$/.exec(text);
    if (!match) return 0n;
    try {
        return BigInt(match[1]);
    } catch {
        return 0n;
    }
}

/** Build the ADD/SET Update for one aggregate item, used inside the transaction. */
function aggregateUpdate(
    contribution: CostContribution,
    picos: bigint,
    now: string,
    granularity: CostGranularity,
    period: string,
    ttlSeconds: number | null,
) {
    const values: Record<string, unknown> = {
        ':one': 1,
        ':picos': picos,
        // An unpriceable invocation adds nothing to the total, so it is counted
        // instead — otherwise the aggregate cannot distinguish "cheap month" from
        // "month we could not price".
        ':unp': contribution.totalCost === null ? 1 : 0,
        ':et': 'CostAggregate',
        ':g': granularity,
        ':p': period,
        ':pmid': contribution.providerModelId,
        ':prov': contribution.provider || 'unknown',
        ':cur': contribution.currency || 'USD',
        ':now': now,
    };
    const names: Record<string, string> = { '#period': 'period' };
    let setClause =
        'entityType = :et, granularity = :g, #period = :p, providerModelId = :pmid, ' +
        'provider = :prov, currency = :cur, updatedAt = :now';

    // One ADD term per MEASURED unit. Only measured units appear: a unit defaulted
    // to 0 would create a counter asserting a measurement nobody made, and ADD
    // creates the attribute on first use anyway, so nothing needs pre-seeding.
    //
    // Counters are TOP-LEVEL attributes named for the unit, not members of a
    // `usage` map: DynamoDB's ADD works only on top-level attributes, and the
    // alternative (SET with if_not_exists arithmetic on a nested path) cannot
    // create the parent map in the same expression that writes into it. The read
    // path reassembles them into the `usage` map the public shape exposes.
    const addTerms = ['invocationCount :one', 'unpricedCount :unp', 'totalCostPicos :picos'];
    let unitIndex = 0;
    for (const unit of measuredUnits(contribution.usage)) {
        const nameKey = `#u${unitIndex}`;
        const valueKey = `:u${unitIndex}`;
        names[nameKey] = unit;
        values[valueKey] = contribution.usage[unit];
        addTerms.push(`${nameKey} ${valueKey}`);
        unitIndex += 1;
    }

    if (ttlSeconds !== null) {
        values[':ttl'] = Math.floor(Date.now() / 1000) + ttlSeconds;
        names['#ttl'] = 'ttl';
        setClause += ', #ttl = :ttl';
    }
    return {
        Update: {
            TableName: TABLE_NAME,
            Key: { PK: pk(contribution.tenantId), SK: aggregateSk(granularity, period, contribution.providerModelId) },
            UpdateExpression: `ADD ${addTerms.join(', ')} SET ${setClause}`,
            ExpressionAttributeNames: names,
            ExpressionAttributeValues: values,
        },
    };
}

/**
 * Record one invocation into the monthly + daily aggregates exactly once.
 *
 * Atomic across a conditional DEDUP claim and both aggregate ADDs, so a
 * redelivered event is a no-op. Returns true when recorded, false when the
 * invocation was already aggregated (duplicate).
 */
export async function recordCostOnce(contribution: CostContribution): Promise<boolean> {
    const { month, day } = periodsFromTimestamp(contribution.timestamp);
    const now = new Date().toISOString();
    const picos = usdToPicos(contribution.totalCost);
    const dedupTtl = Math.floor(Date.now() / 1000) + DEDUP_TTL_SECONDS;

    try {
        await client.send(
            new TransactWriteCommand({
                TransactItems: [
                    {
                        Put: {
                            TableName: TABLE_NAME,
                            Item: {
                                PK: pk(contribution.tenantId),
                                SK: `DEDUP#${contribution.invocationId}`,
                                entityType: 'CostDedup',
                                ttl: dedupTtl,
                            },
                            ConditionExpression: 'attribute_not_exists(PK)',
                        },
                    },
                    aggregateUpdate(contribution, picos, now, 'month', month, null),
                    aggregateUpdate(contribution, picos, now, 'day', day, DAILY_TTL_SECONDS),
                ],
            }),
        );
        return true;
    } catch (error) {
        // The only conditional item is the DEDUP claim; a cancellation whose
        // first reason is ConditionalCheckFailed means this invocation was
        // already aggregated → treat as a no-op. Anything else is a real error.
        const reasons = (error as { CancellationReasons?: { Code?: string }[] }).CancellationReasons;
        if (
            error instanceof Error &&
            error.name === 'TransactionCanceledException' &&
            reasons?.[0]?.Code === 'ConditionalCheckFailed'
        ) {
            return false;
        }
        throw error;
    }
}

/** Read a wrapped-or-plain DynamoDB number as a JS count. Counts are small. */
function countFrom(value: unknown): number {
    if (value == null) return 0;
    const parsed = Number(String(value));
    return Number.isFinite(parsed) ? parsed : 0;
}

/** Map a raw aggregate item to the public shape. */
function toCostAggregate(item: Record<string, unknown>): CostAggregate {
    return {
        granularity: item.granularity as CostGranularity,
        period: item.period as string,
        provider: (item.provider as string) ?? '',
        providerModelId: (item.providerModelId as string) ?? '',
        // Via String(): the cost read client wraps numbers, so Number() applied
        // straight to a wrapped value yields NaN.
        invocationCount: countFrom(item.invocationCount),
        // Assembled from the flat per-unit counters. A unit the period never
        // measured stays ABSENT rather than reading as 0, so the aggregate keeps
        // the same measured/unmeasured distinction the invocation records carry.
        usage: Object.fromEntries(
            USAGE_UNITS.filter((unit) => item[unit] !== undefined).map((unit) => [
                unit,
                countFrom(item[unit]),
            ]),
        ),
        unpricedCount: countFrom(item.unpricedCount),
        totalCost: picosToUsdString(picosFromAttribute(item.totalCostPicos)),
        currency: (item.currency as string) ?? 'USD',
        updatedAt: (item.updatedAt as string) ?? '',
    };
}

/**
 * List cost aggregates for a granularity, optionally bounded to a period range
 * (inclusive). Periods are "yyyy-MM" (month) or "yyyy-MM-dd" (day).
 */
export async function listCostAggregates(
    tenantId: string,
    granularity: CostGranularity,
    fromPeriod?: string,
    toPeriod?: string,
): Promise<CostAggregate[]> {
    const base = `COST#${segment(granularity)}#`;
    const useRange = Boolean(fromPeriod && toPeriod);

    const result = await costReadClient.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: useRange
                ? 'PK = :pk AND SK BETWEEN :lo AND :hi'
                : 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: useRange
                ? {
                    ':pk': pk(tenantId),
                    ':lo': `${base}${fromPeriod}`,
                    // "\uffff" makes the upper bound inclusive of all providerModelIds in toPeriod
                    ':hi': `${base}${toPeriod}\uffff`,
                }
                : { ':pk': pk(tenantId), ':prefix': base },
        }),
    );

    return ((result.Items as Record<string, unknown>[]) ?? []).map(toCostAggregate);
}
