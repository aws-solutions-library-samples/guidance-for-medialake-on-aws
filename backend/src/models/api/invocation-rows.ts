/**
 * The one row shape `GET /models/invocations` returns, on every tier.
 *
 * WHY THIS EXISTS
 * ---------------
 * The Usage grid renders a single row type, but each tier returns its own storage
 * shape: the hot tier the stored DynamoDB record (`logicalModelId`, a nested `cost`),
 * the recent tier the index document (snake_case, `scope_id`), the archive the cold
 * reader's camelCase item (`modelId`). Passed through as-is, only the shape the grid
 * was written against rendered — and it was none of them once the endpoint that
 * flattened the hot record was retired, so the per-row cost read `totalCost` from a
 * row that only had `cost.totalCost` and every invocation showed as unpriced.
 *
 * Mapping here, server-side, means a client never has to know which tier answered to
 * read a row; the tier stays visible only as metadata.
 */
import type { InvocationRecord } from '../infra/invocation-repository.js';

/** The row a client receives. Mirrors the frontend's `ModelInvocationRecord`. */
export interface InvocationRow {
    invocationId: string;
    modelId: string;
    aliasId: string | null;
    routeIndex: number | null;
    provider: string;
    providerModelId: string;
    region: string;
    invocationType: string;
    mode: string;
    sourceService?: string;
    status: string;
    errorCode: string | null;
    usage: Record<string, unknown>;
    /** `null` is UNPRICED, never free. */
    totalCost: number | null;
    currency: string;
    unpricedReason?: string;
    unpricedUnits?: string[];
    pricingSource?: string;
    latencyMs: number;
    executedAt: string;
}

/** The conformed `cost.status` for a complete amount; anything else is the reason. */
const COST_PRICED = 'PRICED';

/** A hot-tier record, flattened. `status` is conformed by the caller. */
export function fromStoredRecord(record: InvocationRecord): InvocationRow {
    return {
        invocationId: record.invocationId,
        modelId: record.logicalModelId,
        aliasId: record.aliasId ?? null,
        routeIndex: record.routeIndex ?? null,
        provider: record.provider,
        providerModelId: record.providerModelId,
        region: record.region,
        invocationType: record.invocationType,
        mode: record.mode,
        // Left absent rather than defaulted: inventing "unattributed" here would make an
        // absent header look like a recorded value.
        sourceService: record.sourceService,
        status: record.status,
        errorCode: record.errorCode ?? null,
        usage: { ...(record.usage ?? {}) },
        totalCost: toAmount(record.cost?.totalCost),
        currency: record.cost?.currency ?? 'USD',
        unpricedReason: record.cost?.reason,
        unpricedUnits: record.cost?.unpricedUnits,
        pricingSource: record.cost?.pricingSource,
        latencyMs: record.latencyMs,
        executedAt: record.executedAt,
    };
}

/**
 * A recent- or archive-tier row. Accepts either spelling because the two deeper tiers
 * differ only in case — the fields are the same conformed contract.
 */
export function fromConformedRow(row: Record<string, unknown>): InvocationRow {
    const pick = (snake: string, camel: string): unknown => row[snake] ?? row[camel];
    const attributes = asRecord(row.attributes);
    const cost = asRecord(row.cost);
    const status = typeof cost.status === 'string' ? cost.status : '';
    const startedAt = String(pick('started_at', 'startedAt') ?? '');
    const completedAt = pick('completed_at', 'completedAt');

    return {
        invocationId: String(pick('invocation_id', 'invocationId') ?? ''),
        modelId: String(pick('scope_id', 'modelId') ?? ''),
        aliasId: asString(attributes.aliasId) ?? null,
        routeIndex: typeof attributes.routeIndex === 'number' ? attributes.routeIndex : null,
        provider: asString(attributes.provider) ?? '',
        providerModelId: asString(attributes.providerModelId) ?? '',
        region: asString(attributes.region) ?? '',
        invocationType: asString(attributes.invocationType) ?? '',
        mode: asString(attributes.mode) ?? 'sync',
        sourceService: asString(pick('source_service', 'sourceService')),
        status: String(row.status ?? ''),
        errorCode: asString(pick('error_code', 'errorCode')) ?? null,
        usage: toUsageSpelling(asRecord(row.usage)),
        totalCost: toAmount(cost.total_cost),
        currency: asString(cost.currency) ?? 'USD',
        // A missing cost is reported as such, so the cell can say "unpriced" with a
        // reason rather than leave the reader to guess.
        unpricedReason:
            status && status !== COST_PRICED
                ? status
                : cost.total_cost === undefined
                  ? 'PRICING_UNAVAILABLE'
                  : undefined,
        pricingSource: asString(attributes.pricingSource),
        latencyMs: Number(pick('duration_ms', 'durationMs') ?? 0),
        // The stored record keys a call by when it was RECORDED, which is completion.
        executedAt: String(completedAt ?? startedAt),
    };
}

/**
 * Conformed usage keys back to this domain's spelling (`input_tokens` → `inputTokens`).
 * The conformed names are exactly this domain's camelCase units snake_cased, so the
 * inverse is mechanical and covers every unit without a second table to keep in step.
 */
function toUsageSpelling(usage: Record<string, unknown>): Record<string, unknown> {
    return Object.fromEntries(
        Object.entries(usage).map(([key, value]) => [
            key.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase()),
            value,
        ]),
    );
}

function toAmount(value: unknown): number | null {
    if (value === null || value === undefined || value === '') return null;
    const amount = Number(value);
    return Number.isFinite(amount) ? amount : null;
}

function asRecord(value: unknown): Record<string, unknown> {
    return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

function asString(value: unknown): string | undefined {
    return typeof value === 'string' && value !== '' ? value : undefined;
}
