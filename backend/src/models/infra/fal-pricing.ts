/**
 * fal.ai rate discovery — reads what fal charges from fal's own pricing API.
 *
 * VERIFIED CONTRACT (probed against the live API)
 * ----------------------------------------------
 *   GET https://api.fal.ai/v1/models/pricing?endpoint_id=…&endpoint_id=…
 *   Authorization: Key {key}
 *   → { "prices": [ { "endpoint_id": "fal-ai/flux/dev",
 *                     "unit_price": 0.025,
 *                     "unit": "megapixels",
 *                     "currency": "USD" } ],
 *       "next_cursor": null, "has_more": false }
 *
 * Three facts about it that shape this module, each established by probing rather
 * than assumed:
 *   1. `endpoint_id` is REQUIRED — there is no list-everything form. Omitting it,
 *      or passing `limit` alone, answers 400 `validation_error`. So the ids to
 *      price come from the catalog sync that just discovered them, which also means
 *      exactly the catalog gets priced and nothing is fetched wastefully.
 *   2. `endpoint_id` may be REPEATED, up to 50 per request. 50 succeeds, 51 answers
 *      400 — so the batch size here is a measured ceiling, not a guess.
 *   3. The model LIST endpoint (`/v1/models`) carries no pricing at all: its
 *      `metadata` is display name, category, tags, thumbnail. Pricing lives only
 *      behind this separate route, which is why discovery alone left every fal
 *      model unpriced.
 *
 * WHY `units` IS LEFT UNPRICED
 * ---------------------------
 * fal's unit vocabulary is `megapixels`, `processed megapixels`, `images`,
 * `generations`, `audios`, `seconds`, `minutes`, `compute seconds`, `1000 tokens`,
 * `1m tokens`, `1000 characters`, `steps` — and `units`, its generic billing unit,
 * whose meaning the API does not state. `openai/gpt-image-2` is "1 per unit" while
 * `bytedance/seedance-2.0/image-to-video` is "0.014 per unit"; those cannot both be
 * per image. Mapping it to a guess would price a real charge by a unit the endpoint
 * does not bill in, so those endpoints stay unpriced and are COUNTED in the log —
 * a visible coverage gap rather than a confident wrong number.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { parseRateUnit, rateFieldFor, toFieldScale } from '../domain/cost-units.js';
import type { ProviderRate } from '../domain/pricing.js';
import type { RateCard } from '../domain/models.js';

const logger = new Logger({ serviceName: 'models-fal-pricing' });

const FAL_PRICING_URL = 'https://api.fal.ai/v1/models/pricing';

/**
 * Ids per request. Measured: 50 returns 200, 51 returns 400 `validation_error`.
 * Kept at the ceiling because a fal catalog runs to thousands of endpoints and each
 * request is a round trip inside a Lambda's budget.
 */
const MAX_IDS_PER_REQUEST = 50;

/** Bounded so a paging bug cannot spend the whole budget. */
const MAX_PAGES_PER_BATCH = 20;

/** A stalled call would otherwise hold the Lambda until its own timeout. */
const REQUEST_TIMEOUT_MS = 15_000;

/**
 * Retry policy for a throttled (429) pricing request.
 *
 * A fal catalog of ~1,500 endpoints is ~30 pricing requests issued back to back,
 * and fal rate-limits them. Without a retry each 429 dropped a whole batch of 50
 * endpoints to "unpriced" for the night. Bounded on attempts and on the single
 * wait, and the whole call is bounded by `totalBudgetMs`: a fal that keeps
 * throttling would otherwise spend up to `maxAttempts × maxDelayMs` on EVERY batch,
 * which for thirty batches is minutes of the sync's Lambda budget.
 */
export const FAL_PRICING_RETRY = {
    /** Total attempts per request, the first included. */
    maxAttempts: 4,
    baseDelayMs: 500,
    /** Ceiling for any single wait, `Retry-After` included. */
    maxDelayMs: 10_000,
    /**
     * Wall-clock budget for one `fetchFalRates` call, requests and waits together.
     * When it runs out the call stops and returns the rates it has; the unfetched
     * batches stay unpriced until the next sync, as a failed batch already does.
     */
    totalBudgetMs: 120_000,
} as const;

let fetchFn: typeof globalThis.fetch = globalThis.fetch;
let sleepFn: (ms: number) => Promise<void> = (ms) =>
    new Promise((resolve) => setTimeout(resolve, ms));
let randomFn: () => number = Math.random;
let nowFn: () => number = Date.now;

export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
    sleepFn = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    randomFn = Math.random;
    nowFn = Date.now;
}

/** Test seam: replace the wait between retries, the jitter source and the clock. */
export function _setRetryClock(
    sleep: (ms: number) => Promise<void>,
    random?: () => number,
    now?: () => number,
): void {
    sleepFn = sleep;
    if (random) randomFn = random;
    if (now) nowFn = now;
}

/**
 * Milliseconds a `Retry-After` header asks for, or null when absent or unreadable.
 * Accepts both forms RFC 9110 allows: delay-seconds and an HTTP-date.
 */
export function parseRetryAfterMs(value: string | null | undefined, now = Date.now()): number | null {
    if (!value) return null;
    const trimmed = value.trim();
    if (/^\d+$/.test(trimmed)) return Number(trimmed) * 1000;
    const at = Date.parse(trimmed);
    if (Number.isNaN(at)) return null;
    return Math.max(0, at - now);
}

/**
 * Wait before retry `attempt` (1-based): the server's `Retry-After` when it gives
 * one, otherwise exponential backoff with full jitter. Capped at `maxDelayMs`.
 */
export function retryDelayMs(attempt: number, retryAfter: string | null | undefined): number {
    const requested = parseRetryAfterMs(retryAfter);
    if (requested !== null) return Math.min(requested, FAL_PRICING_RETRY.maxDelayMs);
    const ceiling = Math.min(
        FAL_PRICING_RETRY.baseDelayMs * 2 ** (attempt - 1),
        FAL_PRICING_RETRY.maxDelayMs,
    );
    // Full jitter: concurrent syncs that were throttled together do not retry together.
    return Math.floor(randomFn() * ceiling);
}

/** Raised when the call's budget runs out; ends the call rather than one batch. */
class FalPricingBudgetExhaustedError extends Error {
    constructor() {
        super('fal pricing budget exhausted');
        this.name = 'FalPricingBudgetExhaustedError';
    }
}

/** Discard a response body we will not read, so its connection is released now. */
async function discardBody(response: Response): Promise<void> {
    try {
        await response.body?.cancel();
    } catch {
        // Already consumed or errored: nothing left to release.
    }
}

/**
 * One pricing request, retried on 429 within {@link FAL_PRICING_RETRY} and within
 * the call's `deadline` (epoch ms).
 *
 * @throws {FalPricingBudgetExhaustedError} when the deadline leaves no time to make
 *   the request, or to wait out a 429 and try again.
 */
async function fetchPricingPage(url: string, apiKey: string, deadline: number): Promise<Response> {
    for (let attempt = 1; ; attempt += 1) {
        const remaining = deadline - nowFn();
        if (remaining <= 0) throw new FalPricingBudgetExhaustedError();
        const response = await fetchFn(url, {
            headers: { Authorization: `Key ${apiKey}` },
            signal: AbortSignal.timeout(Math.min(REQUEST_TIMEOUT_MS, remaining)),
        });
        if (response.status !== 429 || attempt >= FAL_PRICING_RETRY.maxAttempts) {
            return response;
        }
        // Released before the wait, not after: a 10 s sleep holding an unread body
        // keeps the socket checked out of the pool for the whole wait.
        await discardBody(response);
        const delay = retryDelayMs(attempt, response.headers?.get?.('retry-after'));
        if (delay >= deadline - nowFn()) {
            // Waiting would end past the deadline, so the retry could never be made.
            throw new FalPricingBudgetExhaustedError();
        }
        logger.info('fal pricing request throttled; retrying', { attempt, delayMs: delay });
        await sleepFn(delay);
    }
}

/** One row of fal's pricing response. */
interface FalPrice {
    endpoint_id?: string;
    unit_price?: number | string;
    unit?: string;
    currency?: string;
}

interface FalPricingPage {
    prices?: FalPrice[];
    next_cursor?: string | null;
    has_more?: boolean;
}

/**
 * Fetch rates for the given fal endpoints, keyed by exact `endpoint_id`.
 *
 * @param endpointIds The ids to price — normally the models catalog sync just
 *   discovered. Required by the API, and passing only these means the call prices
 *   exactly what the catalog holds.
 */
export async function fetchFalRates(
    apiKey: string,
    endpointIds: readonly string[],
    opts: { budgetMs?: number } = {},
): Promise<Record<string, ProviderRate>> {
    const rates: Record<string, ProviderRate> = {};
    const unpriceableUnits: Record<string, number> = {};
    let rowsSeen = 0;
    let failedBatches = 0;
    let skippedEndpoints = 0;
    const deadline = nowFn() + (opts.budgetMs ?? FAL_PRICING_RETRY.totalBudgetMs);

    for (let i = 0; i < endpointIds.length; i += MAX_IDS_PER_REQUEST) {
        const batch = endpointIds.slice(i, i + MAX_IDS_PER_REQUEST);
        let cursor: string | null = null;
        let pages = 0;

        try {
            do {
                const params = new URLSearchParams();
                for (const id of batch) params.append('endpoint_id', id);
                if (cursor) params.set('cursor', cursor);

                const response = await fetchPricingPage(
                    `${FAL_PRICING_URL}?${params.toString()}`,
                    apiKey,
                    deadline,
                );
                if (!response.ok) {
                    await discardBody(response);
                    throw new Error(`fal pricing API ${response.status} ${response.statusText}`);
                }
                const page = (await response.json()) as FalPricingPage;

                for (const row of page.prices ?? []) {
                    rowsSeen += 1;
                    const id = row.endpoint_id;
                    if (!id) continue;

                    const card = cardFor(row);
                    if (!card) {
                        // The unit was stated but is not interpretable (fal's generic
                        // `units`), or the price was not a usable number. Counted by
                        // unit so the gap is attributable rather than mysterious.
                        unpriceableUnits[row.unit ?? '(none)'] =
                            (unpriceableUnits[row.unit ?? '(none)'] ?? 0) + 1;
                        continue;
                    }
                    rates[id] = { source: 'fal-api', ...card };
                }

                // Both signals are honoured: a cursor with `has_more: false` is the end
                // of the batch, and continuing on it would re-request the same page.
                cursor = page.has_more === false ? null : (page.next_cursor ?? null);
                pages += 1;
            } while (cursor && pages < MAX_PAGES_PER_BATCH);
        } catch (error) {
            if (error instanceof FalPricingBudgetExhaustedError) {
                // Out of time, not a bad batch: stop here and keep what was priced.
                // Rates already collected from this batch's earlier pages stand.
                skippedEndpoints = endpointIds.length - i;
                logger.warn('fal pricing budget exhausted; remaining endpoints left unpriced', {
                    batchStart: i,
                    endpointsSkipped: skippedEndpoints,
                    budgetMs: opts.budgetMs ?? FAL_PRICING_RETRY.totalBudgetMs,
                });
                break;
            }
            // One bad batch must not cost the others their rates: a partial map
            // prices the endpoints it covers, while throwing would leave a whole
            // catalog sync unpriced.
            failedBatches += 1;
            logger.warn('fal pricing batch failed; continuing with the remaining batches', {
                batchStart: i,
                batchSize: batch.length,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }

    logger.info('Fetched fal rates', {
        endpointsRequested: endpointIds.length,
        rowsReturned: rowsSeen,
        priced: Object.keys(rates).length,
        failedBatches,
        skippedEndpoints,
        // The coverage number, broken down by the wording that defeated it. `units`
        // appearing here is expected and documented; anything else is a new fal
        // wording and a one-line fix in `parseRateUnit`.
        unpriceableUnits,
    });
    return rates;
}

/**
 * Turn one fal price row into a rate card, or null when it cannot be interpreted.
 *
 * A token price is filed on BOTH sides at the same rate. fal publishes a single
 * blended token price with no input/output split (`1000 tokens`, `1m tokens` — used
 * by the Seedance video models), and a blended rate applied to every token the
 * endpoint counts sums to exactly the blended charge. Filing it on one side only
 * would drop the other half.
 */
function cardFor(row: FalPrice): Pick<ProviderRate, 'rates' | 'perSecondUnattributed'> | null {
    // `Number(null)` and `Number('')` are both 0, and a rate of 0 asserts the
    // endpoint is FREE. Only an actual number, or a string that is entirely numeric,
    // is a price; anything else reads as no-rate-known.
    const raw = row.unit_price;
    const price =
        typeof raw === 'number'
            ? raw
            : typeof raw === 'string' && /^\s*\d+(?:\.\d+)?\s*$/.test(raw)
              ? Number(raw)
              : Number.NaN;
    if (!Number.isFinite(price) || price < 0) return null;
    if (!row.unit) return null;

    const parsed = parseRateUnit(row.unit);
    if (!parsed) return null;

    if (parsed.family === 'tokens') {
        const rate = toFieldScale(price, parsed, 1000);
        return { rates: { inputPer1kTokens: rate, outputPer1kTokens: rate } };
    }

    const target = rateFieldFor(parsed);
    if (!target) return null;
    const rate = toFieldScale(price, parsed, target.scale);

    if (target.field === 'perSecondUnattributed') {
        // fal says `seconds` / `minutes` without saying of what. The model's own
        // modalities decide audio vs video — see `attributeSeconds`.
        return { rates: {}, perSecondUnattributed: rate };
    }
    return { rates: { [target.field]: rate } as RateCard };
}
