/**
 * DynamoDB adapter for the ModelCatalog table (single-table design).
 *
 * All entities share PK=TENANT#{tenantId} with entity-specific SK prefixes.
 * AWS SDK adapters live in infra/ — domain/ stays pure TypeScript.
 *
 */

import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import {
    DynamoDBDocumentClient,
    GetCommand,
    PutCommand,
    UpdateCommand,
    DeleteCommand,
    QueryCommand,
} from '@aws-sdk/lib-dynamodb';
import type {
    Alias,
    Provider,
    ProviderModel,
    ModelPolicy,
    ModelPricing,
    BudgetConfig,
    ModelStatus,
} from '../domain/models.js';
import { RATE_FIELDS, type PriceOverride } from '../domain/pricing.js';
import type { SeededPrice } from '../domain/price-seed.js';
import type { InfraRateRow } from '../domain/infra-rates.js';

// ─── Client Setup ─────────────────────────────────────────────────────

const client = DynamoDBDocumentClient.from(new DynamoDBClient({}), {
    marshallOptions: { removeUndefinedValues: true },
});
const TABLE_NAME = process.env.MODELS_CATALOG_TABLE_NAME ?? '';

// ─── Key Helpers ──────────────────────────────────────────────────────

const pk = (tenantId: string) => `TENANT#${tenantId}`;
const aliasSk = (aliasId: string) => `ALIAS#${aliasId}`;
const providerSk = (providerId: string) => `PROVIDER#${providerId}`;
const providerModelSk = (providerId: string, modelId: string) =>
    `PROVIDER_MODEL#${providerId}#${modelId}`;
/**
 * Query prefix for ONE provider's models. The trailing `#` is load-bearing:
 * without it `begins_with` on `PROVIDER_MODEL#fal` also matches every
 * `PROVIDER_MODEL#fal-ai#…` row, so one provider's reconcile would read, and could
 * withdraw, another provider's catalog.
 */
const providerModelPrefix = (providerId: string) => `PROVIDER_MODEL#${providerId}#`;
const priceHistorySk = (providerId: string, modelId: string, effectiveFrom: string) =>
    `PRICE_HISTORY#${providerId}#${modelId}#${effectiveFrom}`;
const priceHistoryPrefix = (providerId: string, modelId: string) =>
    `PRICE_HISTORY#${providerId}#${modelId}#`;
const priceOverrideSk = (region: string, providerModelId: string) =>
    `PRICE_OVERRIDE#${region}#${providerModelId}`;
const PRICE_OVERRIDE_PREFIX = 'PRICE_OVERRIDE#';
/**
 * Seeded prices live under their OWN prefix, never mixed with operator overrides.
 *
 * Two reasons. A shared key would let reseeding overwrite a row a human wrote,
 * which is the one thing a last-resort fallback must never do. And the resolver has
 * to tell them apart: an operator override outranks the provider API, a seed loses
 * to it.
 */
const priceSeedSk = (region: string, providerModelId: string) =>
    `PRICE_SEED#${region}#${providerModelId}`;
const PRICE_SEED_PREFIX = 'PRICE_SEED#';
const INFRA_RATE_PREFIX = 'INFRA_RATE#';
const infraRateSk = (dimension: string, region: string) =>
    `${INFRA_RATE_PREFIX}${dimension}#${region}`;
const MODEL_POLICY_SK = 'MODEL_POLICY';
const BUDGET_CONFIG_SK = 'BUDGET_CONFIG';

// ─── DynamoDB Key Stripping ───────────────────────────────────────────

/** Internal DynamoDB attributes that must not leak into API responses. */
const DDB_INTERNAL_KEYS = new Set(['PK', 'SK', 'entityType']);

/** Strip internal DynamoDB attributes from an item. */
function stripDdbKeys<T>(item: T): T {
    if (!item || typeof item !== 'object') return item;
    const clean = { ...item } as Record<string, unknown>;
    for (const key of DDB_INTERNAL_KEYS) {
        delete clean[key];
    }
    return clean as T;
}

/** Strip internal DynamoDB attributes from an array of items. */
function stripDdbKeysArray<T>(items: T[]): T[] {
    return items.map(stripDdbKeys);
}

// ─── Alias Operations (unified router/alias) ──────────────────────────

export async function getAlias(tenantId: string, aliasId: string): Promise<Alias | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: aliasSk(aliasId) },
        }),
    );
    return result.Item ? stripDdbKeys(result.Item as Alias) : null;
}

export async function putAlias(alias: Alias): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(alias.tenantId),
                SK: aliasSk(alias.aliasId),
                entityType: 'Alias',
                ...alias,
            },
        }),
    );
}

export async function updateAlias(
    tenantId: string,
    aliasId: string,
    updates: Partial<Omit<Alias, 'aliasId' | 'tenantId' | 'type'>>,
): Promise<Alias | null> {
    const entries = Object.entries(updates).filter(([, v]) => v !== undefined);
    if (entries.length === 0) return getAlias(tenantId, aliasId);

    const exprParts: string[] = [];
    const names: Record<string, string> = {};
    const values: Record<string, unknown> = {};

    for (const [key, val] of entries) {
        const attr = `#${key}`;
        const placeholder = `:${key}`;
        names[attr] = key;
        values[placeholder] = val;
        exprParts.push(`${attr} = ${placeholder}`);
    }

    const result = await client.send(
        new UpdateCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: aliasSk(aliasId) },
            UpdateExpression: `SET ${exprParts.join(', ')}`,
            ExpressionAttributeNames: names,
            ExpressionAttributeValues: values,
            ReturnValues: 'ALL_NEW',
        }),
    );
    return result.Attributes ? stripDdbKeys(result.Attributes as Alias) : null;
}

export async function deleteAlias(tenantId: string, aliasId: string): Promise<void> {
    await client.send(
        new DeleteCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: aliasSk(aliasId) },
        }),
    );
}

export async function listAliases(
    tenantId: string,
    limit = 20,
    cursor?: string,
): Promise<PaginatedResult<Alias>> {
    const exclusiveStartKey = cursor
        ? (JSON.parse(Buffer.from(cursor, 'base64url').toString()) as Record<string, unknown>)
        : undefined;

    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: { ':pk': pk(tenantId), ':prefix': 'ALIAS#' },
            Limit: limit,
            ExclusiveStartKey: exclusiveStartKey,
        }),
    );

    const nextCursor = result.LastEvaluatedKey
        ? Buffer.from(JSON.stringify(result.LastEvaluatedKey)).toString('base64url')
        : null;

    return { items: stripDdbKeysArray((result.Items as Alias[]) ?? []), cursor: nextCursor };
}

// ─── Provider Operations ──────────────────────────────────────────────

export async function getProvider(tenantId: string, providerId: string): Promise<Provider | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: providerSk(providerId) },
        }),
    );
    return result.Item ? stripDdbKeys(result.Item as Provider) : null;
}

export async function putProvider(provider: Provider): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(provider.tenantId),
                SK: providerSk(provider.providerId),
                entityType: 'Provider',
                ...provider,
            },
        }),
    );
}

export async function updateProvider(
    tenantId: string,
    providerId: string,
    updates: Partial<Omit<Provider, 'providerId' | 'tenantId'>>,
): Promise<Provider | null> {
    const entries = Object.entries(updates).filter(([, v]) => v !== undefined);
    if (entries.length === 0) return getProvider(tenantId, providerId);

    const exprParts: string[] = [];
    const names: Record<string, string> = {};
    const values: Record<string, unknown> = {};

    for (const [key, val] of entries) {
        const alias = `#${key}`;
        const placeholder = `:${key}`;
        names[alias] = key;
        values[placeholder] = val;
        exprParts.push(`${alias} = ${placeholder}`);
    }

    const result = await client.send(
        new UpdateCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: providerSk(providerId) },
            UpdateExpression: `SET ${exprParts.join(', ')}`,
            ExpressionAttributeNames: names,
            ExpressionAttributeValues: values,
            ReturnValues: 'ALL_NEW',
        }),
    );
    return (result.Attributes as Provider) ?? null;
}

export async function deleteProvider(tenantId: string, providerId: string): Promise<void> {
    await client.send(
        new DeleteCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: providerSk(providerId) },
        }),
    );
}

// ─── Policy & Budget Operations ───────────────────────────────────────

export async function getModelPolicy(tenantId: string): Promise<ModelPolicy | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: MODEL_POLICY_SK },
        }),
    );
    return result.Item ? stripDdbKeys(result.Item as ModelPolicy) : null;
}

export async function putModelPolicy(policy: ModelPolicy): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(policy.tenantId),
                SK: MODEL_POLICY_SK,
                entityType: 'ModelPolicy',
                ...policy,
            },
        }),
    );
}

export async function getBudgetConfig(tenantId: string): Promise<BudgetConfig | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: BUDGET_CONFIG_SK },
        }),
    );
    return result.Item ? stripDdbKeys(result.Item as BudgetConfig) : null;
}

// ─── List / Query Operations ──────────────────────────────────────────

/** Paginated result with optional cursor for continuation */
export interface PaginatedResult<T> {
    items: T[];
    cursor: string | null;
}

export async function listProviders(tenantId: string, limit = 50): Promise<Provider[]> {
    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': 'PROVIDER#',
            },
            Limit: limit,
        }),
    );
    return stripDdbKeysArray((result.Items as Provider[]) ?? []);
}

export async function listProviderModels(
    tenantId: string,
    providerId?: string,
    limit = 100,
): Promise<ProviderModel[]> {
    const prefix = providerId ? providerModelPrefix(providerId) : 'PROVIDER_MODEL#';
    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': prefix,
            },
            Limit: limit,
        }),
    );
    return stripDdbKeysArray((result.Items as ProviderModel[]) ?? []);
}

/**
 * Safety ceiling for {@link listAllProviderModels} — enough for every provider
 * catalog we sync (fal alone returns ~1,400 endpoints) while still bounding a
 * runaway partition.
 */
const MAX_PROVIDER_MODEL_SCAN = 20_000;

/**
 * Read EVERY provider model for a tenant, following DynamoDB pagination.
 *
 * {@link listProviderModels} issues one Query with a `Limit`, so it returns a
 * single page and silently drops the rest. That is wrong for any caller that
 * must consider the whole catalog — notably the capability-filtered model picker:
 * `capability` is DERIVED from a model's modalities rather than stored, so it
 * cannot be pushed into the Query, and filtering one truncated page makes models
 * beyond it simply unselectable with nothing to indicate they exist. Observed
 * live: with 1,394 fal endpoints synced, a `capability=transcribe` picker
 * returned 3 of 10 speech-to-text models and omitted `fal-ai/wizper` entirely.
 *
 * A `Limit` alone could not fix it either: DynamoDB also caps a Query response
 * at 1 MB, so completeness requires following `LastEvaluatedKey`.
 */
export async function listAllProviderModels(
    tenantId: string,
    providerId?: string,
): Promise<ProviderModel[]> {
    const { items } = await queryProviderModelPages(tenantId, providerId, MAX_PROVIDER_MODEL_SCAN);
    return items;
}

/**
 * Raised when a read that must be complete stopped at its safety ceiling with
 * more rows still in the partition.
 */
export class ProviderModelReadTruncatedError extends Error {
    constructor(
        readonly tenantId: string,
        readonly providerId: string | undefined,
        readonly itemsRead: number,
    ) {
        super(
            `Provider model read for tenant '${tenantId}'` +
                (providerId ? ` provider '${providerId}'` : '') +
                ` stopped at ${itemsRead} rows with more remaining`,
        );
        this.name = 'ProviderModelReadTruncatedError';
    }
}

/**
 * Read EVERY provider model for a provider, and refuse to return a partial set.
 *
 * For writers that reconcile against the stored catalog (catalog sync). A
 * truncated "existing" set makes rows past the cut look new (full re-put that
 * drops their pricing, a fresh price-history row each night) and makes rows the
 * provider withdrew look untouched. {@link listAllProviderModels} stops silently
 * at its ceiling, which is acceptable for a picker and wrong for a writer, so
 * this variant throws instead.
 *
 * @throws {ProviderModelReadTruncatedError} when the ceiling is hit before the
 *   last page.
 */
export async function listCompleteProviderModels(
    tenantId: string,
    providerId: string,
    maxItems: number = MAX_PROVIDER_MODEL_SCAN,
): Promise<ProviderModel[]> {
    const { items, truncated, rawCount } = await queryProviderModelPages(
        tenantId,
        providerId,
        maxItems,
    );
    if (truncated) {
        throw new ProviderModelReadTruncatedError(tenantId, providerId, rawCount);
    }
    return items;
}

/** Follow `LastEvaluatedKey` until the partition ends or `maxItems` raw rows are read. */
async function queryProviderModelPages(
    tenantId: string,
    providerId: string | undefined,
    maxItems: number,
): Promise<{ items: ProviderModel[]; truncated: boolean; rawCount: number }> {
    const prefix = providerId ? providerModelPrefix(providerId) : 'PROVIDER_MODEL#';
    const items: ProviderModel[] = [];
    let exclusiveStartKey: Record<string, unknown> | undefined;

    do {
        const result = await client.send(
            new QueryCommand({
                TableName: TABLE_NAME,
                KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
                ExpressionAttributeValues: {
                    ':pk': pk(tenantId),
                    ':prefix': prefix,
                },
                ExclusiveStartKey: exclusiveStartKey,
            }),
        );
        items.push(...((result.Items as ProviderModel[]) ?? []));
        exclusiveStartKey = result.LastEvaluatedKey;
    } while (exclusiveStartKey && items.length < maxItems);

    return {
        items: stripDdbKeysArray(items),
        // A key left over means DynamoDB had more to give when the loop stopped.
        truncated: exclusiveStartKey !== undefined,
        rawCount: items.length,
    };
}

// ─── Provider Model Write Operations ──────────────────────────────────

/**
 * Fetch a single raw provider model by composite id. Used by the resolver to
 * hydrate capabilities / pricing / status for both alias routes and direct refs.
 */
export async function getProviderModel(
    tenantId: string,
    providerId: string,
    providerModelId: string,
): Promise<ProviderModel | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: providerModelSk(providerId, providerModelId) },
        }),
    );
    return result.Item ? stripDdbKeys(result.Item as ProviderModel) : null;
}

/**
 * Upsert a raw provider model record discovered during catalog sync.
 */
export async function putProviderModel(model: ProviderModel): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(model.tenantId),
                SK: providerModelSk(model.providerId, model.providerModelId),
                ...model,
            },
        }),
    );
}

/**
 * Update the status of a provider model (e.g., active → removed).
 */
export async function updateProviderModelStatus(
    tenantId: string,
    providerId: string,
    providerModelId: string,
    status: ModelStatus,
): Promise<void> {
    await client.send(
        new UpdateCommand({
            TableName: TABLE_NAME,
            Key: {
                PK: pk(tenantId),
                SK: providerModelSk(providerId, providerModelId),
            },
            UpdateExpression: 'SET #status = :status, lastSyncedAt = :now',
            ExpressionAttributeNames: { '#status': 'status' },
            ExpressionAttributeValues: {
                ':status': status,
                ':now': new Date().toISOString(),
            },
        }),
    );
}

// ─── Pricing Operations ───────────────────────────────────────────────

/** A point-in-time pricing record, appended only when a model's rate changes. */
export interface PriceHistoryEntry {
    tenantId: string;
    providerId: string;
    providerModelId: string;
    /** ISO-8601 timestamp this rate took effect (the SCD anchor). */
    effectiveFrom: string;
    pricing: ModelPricing;
}

/**
 * Set the current pricing on a provider model (targeted update so other
 * attributes — modalities, status — are untouched). Called by catalog sync
 * ONLY when the resolved rate differs from the stored one.
 */
export async function updateProviderModelPricing(
    tenantId: string,
    providerId: string,
    providerModelId: string,
    pricing: ModelPricing,
): Promise<void> {
    await client.send(
        new UpdateCommand({
            TableName: TABLE_NAME,
            Key: {
                PK: pk(tenantId),
                SK: providerModelSk(providerId, providerModelId),
            },
            UpdateExpression: 'SET pricing = :p',
            // An UpdateItem on a missing key CREATES the item. Without this guard a key
            // mismatch silently mints a row that holds only `pricing` — no
            // providerModelId, no modalities — which every catalog reader then has to
            // survive. A price for a model that is not in the catalog has nowhere to go.
            ConditionExpression: 'attribute_exists(SK)',
            ExpressionAttributeValues: { ':p': pricing },
        }),
    ).catch((error: unknown) => {
        if ((error as { name?: string })?.name === 'ConditionalCheckFailedException') return;
        throw error;
    });
}

/**
 * Append a durable point-in-time price-history entry. Written only on change,
 * so identical pricing is never re-logged. Never expires (no TTL).
 */
export async function putPriceHistory(entry: PriceHistoryEntry): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(entry.tenantId),
                SK: priceHistorySk(entry.providerId, entry.providerModelId, entry.effectiveFrom),
                entityType: 'PriceHistory',
                ...entry,
            },
        }),
    );
}

/**
 * Upsert one price override.
 *
 * Overrides are DATA: this is the write behind the admin route, so correcting a
 * rate or scheduling a step-up is an API call rather than a code deploy. Keyed by
 * (region, providerModelId, effectiveFrom) so a future-dated rate coexists with
 * the current one instead of replacing it.
 *
 * Validation mirrors `resolvePricing` exactly, because a row this accepts and the
 * resolver then reads as unknown is a rate that looks configured and prices
 * nothing:
 *   - every SUPPLIED rate must be a finite non-negative number. `PriceOverride`
 *     declares them `string | number`, so a non-numeric string type-checks and
 *     would land in the table; the resolver reads it as unknown (fail-safe), but a
 *     rate nobody can use is a misconfiguration worth failing at the write rather
 *     than discovering later as an unexplained gap in the priced-fact count;
 *   - the token pair is all-or-nothing, since half a pair silently drops one side
 *     of every charge;
 *   - at least one rate must be present, or the row prices nothing at all.
 *
 * @throws If any supplied rate is unusable, if only half the token pair is
 *   supplied, or if the row carries no rate.
 */
export async function putPriceOverride(
    tenantId: string,
    override: PriceOverride,
): Promise<void> {
    validateOverrideRates(override);
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(tenantId),
                SK: `${priceOverrideSk(override.region, override.providerModelId)}#${override.effectiveFrom}`,
                entityType: 'PriceOverride',
                ...override,
            },
        }),
    );
}

/**
 * Validate a hand-written rate row, whether an operator override or a seed.
 *
 * Shared by both writers so they cannot drift on what counts as usable. See
 * {@link putPriceOverride} for why each rule exists.
 *
 * @throws If any supplied rate is unusable, if only half the token pair is
 *   supplied, or if the row carries no rate.
 */
function validateOverrideRates(override: PriceOverride): void {
    const checkRates = (source: Record<string, unknown>, label: string): string[] => {
        const supplied = RATE_FIELDS.filter(
            (field) => source[field] !== undefined && source[field] !== null,
        );
        for (const field of supplied) {
            // Mirrors `overrideRate` in domain/pricing.ts exactly, which is what the
            // docstring above promises. `Number('')` and `Number(' ')` are 0 — both
            // finite and non-negative — so a bare `Number()` check WROTE rows the
            // resolver then read as no-rate-known: precisely the mismatch the doc warns
            // about, where an accepted write silently prices nothing.
            const value = source[field];
            const rate =
                typeof value === 'string' && value.trim() === '' ? Number.NaN : Number(value);
            if (!Number.isFinite(rate) || rate < 0) {
                throw new Error(
                    `price override ${label}${field} must be a finite non-negative number, got ` +
                        `${JSON.stringify(source[field])} for ${override.providerModelId}`,
                );
            }
        }
        return supplied;
    };

    const supplied = checkRates(override as unknown as Record<string, unknown>, '');

    // Named tables are validated the same way. A mis-typed batch rate that reached
    // the table would make the whole row resolve as no-rate-known, so failing here
    // is the difference between a rejected write and a model that silently loses
    // every rate it had.
    const tables = { variants: override.variants, tiers: override.tiers };
    let tableRates = 0;
    for (const [kind, table] of Object.entries(tables)) {
        for (const [name, rates] of Object.entries(table ?? {})) {
            const label = `${kind}.${name}.`;
            const suppliedInTable = checkRates(rates as Record<string, unknown>, label);
            tableRates += suppliedInTable.length;
            // The all-or-nothing token rule applies to every table, not just the base
            // card: a `batch` row with only an input rate prices batch prompts and
            // silently drops batch completions, which is the same half-charge the base
            // rule exists to prevent.
            const tableTokens = suppliedInTable.filter(
                (field) => field === 'inputPer1kTokens' || field === 'outputPer1kTokens',
            );
            if (tableTokens.length === 1) {
                throw new Error(
                    `price override ${label} must supply inputPer1kTokens and ` +
                        `outputPer1kTokens together (only ${tableTokens[0]} given for ` +
                        `${override.providerModelId})`,
                );
            }
        }
    }

    const tokenFields = supplied.filter(
        (field) => field === 'inputPer1kTokens' || field === 'outputPer1kTokens',
    );
    if (tokenFields.length === 1) {
        throw new Error(
            'price override must supply inputPer1kTokens and outputPer1kTokens together ' +
                `(only ${tokenFields[0]} given for ${override.providerModelId})`,
        );
    }
    if (supplied.length === 0 && tableRates === 0) {
        throw new Error(
            `price override for ${override.providerModelId} carries no rate: supply a token ` +
                'pair or any per-unit rate (perImage, perMegapixel, perInferenceStep, ' +
                'perAudioSecond, perVideoSecond, per1kCharacters, perComputeSecond, per1kRequests)',
        );
    }
}

/**
 * Every price override for a tenant.
 *
 * Read whole rather than queried per model: catalog sync prices every discovered
 * model in one pass, and the set is small (tens of rows), so one query beats N
 * point reads. `resolveOverride` then does region and window selection in memory.
 *
 * Strongly consistent: the caller in `sync-pricing` seeds the overrides and then
 * reads them back in the same invocation, and an eventually-consistent Query can
 * miss rows written milliseconds earlier. The consequence is not a retry, it is a
 * wrong number — the first sync after seeding would fall through to the AWS Price
 * List for every model whose curated override it failed to see, publish that rate
 * as `aws-price-list`, and only self-correct on the next scheduled run.
 */
export async function listPriceOverrides(tenantId: string): Promise<PriceOverride[]> {
    const rows: PriceOverride[] = [];
    let lastKey: Record<string, unknown> | undefined;
    do {
        const result = await client.send(
            new QueryCommand({
                TableName: TABLE_NAME,
                KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
                ExpressionAttributeValues: {
                    ':pk': pk(tenantId),
                    ':prefix': PRICE_OVERRIDE_PREFIX,
                },
                ConsistentRead: true,
                ExclusiveStartKey: lastKey as never,
            }),
        );
        rows.push(...stripDdbKeysArray((result.Items as PriceOverride[]) ?? []));
        lastKey = result.LastEvaluatedKey;
    } while (lastKey);
    return rows;
}

/**
 * Write the seeded prices this repository states, under the `PRICE_SEED#` prefix.
 *
 * Idempotent and safe to run on every sync: the rows are keyed by region, model and
 * `effectiveFrom`, so re-running rewrites the same items rather than accumulating.
 * Editing a price in `domain/price-seed.ts` and advancing `effectiveFrom` adds a new
 * row and leaves the old one as history.
 *
 * Validated through the same rules as an operator override, because a seeded number
 * the resolver later reads as unknown is worse than no seed at all: it looks
 * configured and prices nothing. A row that fails validation throws, since the file
 * is committed content and a bad entry should fail loudly at deploy rather than
 * quietly widen the unpriced count.
 *
 * CHANGE-ONLY, like every other pricing write in this service. `existing` is the rows
 * already stored; a seed whose stored row is identical is skipped. Writing all of them
 * unconditionally cost a write per row on every sync of every provider forever — 39
 * today — to store bytes that had not moved, and quietly contradicted the doctrine the
 * rest of the pricing path follows.
 *
 * Never touches `PRICE_OVERRIDE#`. An operator's correction outranks a seed and must
 * survive any reseed.
 */
export async function hydratePriceSeeds(
    tenantId: string,
    seeds: readonly SeededPrice[],
    existing: readonly PriceOverride[] = [],
): Promise<{ written: number; unchanged: number }> {
    const storedBy = new Map(
        existing.map((row) => [
            `${row.region}\u0000${row.providerModelId}\u0000${row.effectiveFrom}`,
            row,
        ]),
    );
    let written = 0;
    let unchanged = 0;

    for (const seed of seeds) {
        // Reuses the override validator by shape, so the two cannot drift on what
        // counts as a usable rate. Runs for every seed, changed or not, so a bad
        // committed entry is caught even when its row is already stored.
        validateOverrideRates(seed as unknown as PriceOverride);

        const key = `${seed.region}\u0000${seed.providerModelId}\u0000${seed.effectiveFrom}`;
        const stored = storedBy.get(key);
        if (stored && seedRowMatches(stored, seed)) {
            unchanged += 1;
            continue;
        }

        await client.send(
            new PutCommand({
                TableName: TABLE_NAME,
                Item: {
                    PK: pk(tenantId),
                    SK: `${priceSeedSk(seed.region, seed.providerModelId)}#${seed.effectiveFrom}`,
                    entityType: 'PriceSeed',
                    ...seed,
                },
            }),
        );
        written += 1;
    }
    return { written, unchanged };
}

/**
 * Whether a stored seed row already states exactly what the committed seed says.
 *
 * Compares the rate fields plus the provenance, so correcting a `source` or `note`
 * still republishes even when the number is unchanged — a citation nobody can follow
 * is the failure mode the required provenance exists to prevent.
 */
function seedRowMatches(stored: PriceOverride, seed: SeededPrice): boolean {
    const storedRow = stored as unknown as Record<string, unknown>;
    const seedRow = seed as unknown as Record<string, unknown>;
    for (const field of [...RATE_FIELDS, 'source', 'note', 'currency'] as string[]) {
        const a = storedRow[field];
        const b = seedRow[field];
        if (a === undefined && b === undefined) continue;
        // Rates are declared `string | number`, so compare numerically where both
        // sides are numeric to avoid rewriting a row over "0.07" versus 0.07.
        const bothNumeric = a !== undefined && b !== undefined
            && Number.isFinite(Number(a)) && Number.isFinite(Number(b));
        if (bothNumeric ? Number(a) !== Number(b) : a !== b) return false;
    }
    return true;
}

/**
 * Every seeded price for a tenant.
 *
 * Read alongside the overrides by catalog sync, and handed to `resolvePricing` as
 * the LOWEST-precedence source. Strongly consistent for the same reason
 * `listPriceOverrides` is: sync hydrates and then reads back within one invocation.
 */
export async function listPriceSeeds(tenantId: string): Promise<PriceOverride[]> {
    const rows: PriceOverride[] = [];
    let lastKey: Record<string, unknown> | undefined;
    do {
        const result = await client.send(
            new QueryCommand({
                TableName: TABLE_NAME,
                KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
                ExpressionAttributeValues: {
                    ':pk': pk(tenantId),
                    ':prefix': PRICE_SEED_PREFIX,
                },
                ConsistentRead: true,
                ExclusiveStartKey: lastKey as never,
            }),
        );
        rows.push(...stripDdbKeysArray((result.Items as PriceOverride[]) ?? []));
        lastKey = result.LastEvaluatedKey;
    } while (lastKey);
    return rows;
}

/** Remove one override. Deliberate deletions survive reseeding — see below. */
export async function deletePriceOverride(
    tenantId: string,
    region: string,
    providerModelId: string,
    effectiveFrom: string,
): Promise<void> {
    await client.send(
        new DeleteCommand({
            TableName: TABLE_NAME,
            Key: {
                PK: pk(tenantId),
                SK: `${priceOverrideSk(region, providerModelId)}#${effectiveFrom}`,
            },
        }),
    );
}

/** List a model's price-history entries, newest first. */
export async function listPriceHistory(
    tenantId: string,
    providerId: string,
    providerModelId: string,
    limit = 50,
): Promise<PriceHistoryEntry[]> {
    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': priceHistoryPrefix(providerId, providerModelId),
            },
            Limit: limit,
            ScanIndexForward: false,
        }),
    );
    return stripDdbKeysArray((result.Items as PriceHistoryEntry[]) ?? []);
}

/**
 * Update the lastSyncedAt timestamp and modelCount on a provider record.
 */
export async function updateProviderSyncStatus(
    tenantId: string,
    providerId: string,
    modelCount: number,
): Promise<void> {
    await client.send(
        new UpdateCommand({
            TableName: TABLE_NAME,
            Key: {
                PK: pk(tenantId),
                SK: providerSk(providerId),
            },
            UpdateExpression: 'SET lastSyncedAt = :now, modelCount = :count',
            ExpressionAttributeValues: {
                ':now': new Date().toISOString(),
                ':count': modelCount,
            },
        }),
    );
}

// ─── AgentCore infrastructure rates ───────────────────────────────────

/**
 * Persist one fetched infrastructure rate.
 *
 * Keyed `INFRA_RATE#{dimension}#{region}` — one row per dimension per region, so a
 * refresh overwrites the rate it replaces rather than accumulating history here. The
 * durable audit trail is the rate VERSION each cost fact pins, which is the effective
 * date AWS itself published.
 *
 * These rates are account-wide rather than per-model, but they are still written under
 * the tenant partition: every other row in this table is tenant-scoped, and a
 * cross-tenant row would be the one exception every reader has to know about.
 */
export async function putInfraRate(tenantId: string, row: InfraRateRow): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(tenantId),
                SK: infraRateSk(row.dimension, row.region),
                entityType: 'InfraRate',
                ...row,
            },
        }),
    );
}

/** Every persisted infrastructure rate for a tenant. */
export async function listInfraRates(tenantId: string): Promise<InfraRateRow[]> {
    const rows: InfraRateRow[] = [];
    let lastKey: Record<string, unknown> | undefined;
    do {
        const result = await client.send(
            new QueryCommand({
                TableName: TABLE_NAME,
                KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
                ExpressionAttributeValues: {
                    ':pk': pk(tenantId),
                    ':prefix': INFRA_RATE_PREFIX,
                },
                ExclusiveStartKey: lastKey as never,
            }),
        );
        for (const item of result.Items ?? []) {
            rows.push(stripDdbKeys(item as InfraRateRow));
        }
        lastKey = result.LastEvaluatedKey;
    } while (lastKey);
    return rows;
}
