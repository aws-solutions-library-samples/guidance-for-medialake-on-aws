/**
 * Fireworks.ai rate discovery — and the verified finding that there is nothing to
 * discover.
 *
 * PROBED, NOT ASSUMED
 * -------------------
 * Every Fireworks surface reachable with an account API key was checked, and NONE
 * publishes a rate:
 *
 *   GET /v1/accounts/{acct}/models              200 — no pricing field of any kind
 *   GET /v1/accounts/{acct}/models/{model}      200 — no pricing field of any kind
 *   GET /inference/v1/models                    200 — no pricing field of any kind
 *   GET /v1/pricing                             404 NOT_FOUND
 *   GET /v1/models/pricing                      404 NOT_FOUND
 *   GET /v1/pricing/models                      404 NOT_FOUND
 *   GET /v1/accounts/{acct}/models/{m}/pricing  404
 *   GET /v1/accounts/{acct}/{usage,billing,usageRecords,invoices}   404
 *   (only /models, /deployments and /quotas exist under an account)
 *
 * The model payload is entirely operational — `contextLength`,
 * `baseModelDetails.parameterCount`, `serverlessModes`, `supportsTools`,
 * `deprecationDate`. Fireworks bands its serverless text pricing by parameter count
 * and publishes those bands on its pricing PAGE, which is a document for humans, not
 * a contract: scraping it would put a number in this system that no API stands
 * behind, which is the same failure as shipping a rate — it just fails later.
 *
 * WHAT THIS MODULE THEREFORE DOES
 * -------------------------------
 * It interprets the model entries the catalog sync ALREADY fetched, rather than
 * making a second call that is known to return no prices. Today that yields nothing
 * and Fireworks models are recorded UNPRICED — which the cost calculator reports as
 * an explicit unknown, and which an operator can correct with a price override.
 *
 * The extraction is kept for one reason: the day Fireworks adds a price field to the
 * payload it already returns, rates start resolving with no deploy and no new call.
 * The alternative — hardcoding "Fireworks has no rates" — would mean a real pricing
 * API could appear and go unnoticed indefinitely.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { extractRates, hasRates } from '../domain/rate-extraction.js';
import type { ProviderRate } from '../domain/pricing.js';

const logger = new Logger({ serviceName: 'models-fireworks-pricing' });

/**
 * Read rates out of the Fireworks model entries this sync already fetched.
 *
 * @param entries Raw entries from `GET /v1/accounts/{acct}/models`, as returned by
 *   discovery. Passed in rather than re-fetched: the call is known to carry no
 *   pricing, so making it twice per sync would spend requests to learn nothing.
 * @returns Rates keyed by exact resource name (`accounts/{acct}/models/{id}`),
 *   which is what the catalog stores as `providerModelId`.
 */
export function extractFireworksRates(
    entries: readonly unknown[],
): Record<string, ProviderRate> {
    const rates: Record<string, ProviderRate> = {};
    let entriesSeen = 0;
    let withoutRates = 0;
    const unreadableSamples: string[] = [];

    for (const entry of entries) {
        const name = modelNameOf(entry);
        if (!name) continue;
        entriesSeen += 1;

        const extracted = extractRates(entry, name);
        if (!hasRates(extracted)) {
            withoutRates += 1;
            if (unreadableSamples.length < 3) {
                unreadableSamples.push(`${name}: ${keySample(entry)}`);
            }
            continue;
        }

        rates[name] = {
            source: 'fireworks-api',
            rates: extracted.rates,
            ...(extracted.perSecondUnattributed !== undefined
                ? { perSecondUnattributed: extracted.perSecondUnattributed }
                : {}),
        };
    }

    // Expected to be "all of them" until Fireworks publishes prices. Logged at INFO
    // with samples so the state is a visible fact rather than an unexplained gap in a
    // cost report — and so the day it changes, the change is visible too.
    logger.info('Interpreted Fireworks model entries for rates', {
        entriesSeen,
        priced: Object.keys(rates).length,
        withoutReadableRates: withoutRates,
        unreadableSamples,
        note:
            withoutRates === entriesSeen && entriesSeen > 0
                ? 'Fireworks publishes no rate API; these models are unpriced until an operator override supplies a rate'
                : undefined,
    });
    return rates;
}

/** The resource name an entry describes. */
function modelNameOf(entry: unknown): string | null {
    if (!entry || typeof entry !== 'object') return null;
    const record = entry as Record<string, unknown>;
    const name = record.name ?? record.id;
    return typeof name === 'string' && name.trim() !== '' ? name : null;
}

/** A short list of an entry's keys, for a log that has to be actionable. */
function keySample(entry: unknown): string {
    if (!entry || typeof entry !== 'object') return typeof entry;
    const record = entry as Record<string, unknown>;
    const keys = Object.keys(record).slice(0, 10);
    const nested = Object.entries(record)
        .filter(([, value]) => value !== null && typeof value === 'object')
        .slice(0, 2)
        .map(([key, value]) => `${key}{${Object.keys(value as object).slice(0, 6).join(',')}}`);
    return [...keys, ...nested].join(',');
}
