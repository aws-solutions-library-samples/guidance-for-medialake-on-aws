/**
 * AgentCore infrastructure rate discovery — from the AWS Price List, not a file.
 *
 * WHY THIS REPLACED A SEED FILE
 * ----------------------------
 * These rates (AgentCore runtime vCPU/GB-hours, memory events, retrievals and
 * storage, Gateway invocations, search and tool indexing) were shipped as static
 * JSON. Checked against the live Price List, every one of the eight was still
 * correct — which is exactly what makes a seed file dangerous. It was right by
 * recency, nothing in the system could tell if it stopped being right, and the
 * failure mode is silent: agents keep pricing their facts at a number AWS no longer
 * charges.
 *
 * VERIFIED CONTRACT
 * -----------------
 * Service code `AmazonBedrockAgentCore` — confirmed present in the public offer
 * index. Its us-east-1 consumption usagetypes and units, read from the live offer
 * file (version 20260814004050):
 *
 *   Runtime:Consumption-based:vCPU                              vCPU-Hours
 *   Runtime:Consumption-based:Memory                            GB-Hours
 *   Memory:Consumption-based:Short-Term-Memory                  Events
 *   Memory:Consumption-based:Long-Term-Memory-Retrieval         Memory-Retrieved
 *   Memory:Consumption-based:Long-Term-Memory-Storage:Built-in-memory  MemoryStored-Month
 *   Memory:Consumption-based:Long-Term-Memory-Storage:Custom-memory    MemoryStored-Month
 *   Gateway:Consumption-based:API-Invocations                    Invocations
 *   Gateway:Consumption-based:Search-API                         Invocations
 *   Gateway:Consumption-based:Tool-Indexing                      ToolIndex-Month
 *
 * Each maps to one component of one platform dimension, and the per-1k components
 * are the published per-unit price × 1000 — which reproduces the retired seed's
 * numbers exactly (0.00025 per Event × 1000 = 0.25), so the conversion is confirmed
 * rather than assumed.
 *
 * The offer ALSO prices dimensions this platform does not yet record: BrowserTool and
 * CodeInterpreter (vCPU/GB-hours), Evaluations (per 1M input/output tokens, tiered),
 * Knowledge-Base (retrieval, agentic retrieval, GB-month storage), Policy
 * (authorization invocations, generation input tokens), WebSearchTool (queries) and
 * Gateway VPC data processing (GB). They are deliberately left unmapped: recording a
 * rate for consumption nothing measures would be a number with no fact to attach to.
 * Adding one is a row in {@link USAGETYPE_TO_RATE} plus a dimension to measure it.
 */

import { SignatureV4 } from '@smithy/signature-v4';
import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { HttpRequest } from '@smithy/protocol-http';
import { Logger } from '@aws-lambda-powertools/logger';
import type { InfraRateRow } from '../domain/infra-rates.js';
import { addCallerProof } from './caller-proof';

const logger = new Logger({ serviceName: 'models-agentcore-pricing' });

const PRICING_API_REGION = 'us-east-1';
const PRICING_HOST = `api.pricing.${PRICING_API_REGION}.amazonaws.com`;
const GET_PRODUCTS_TARGET = 'AWSPriceListService.GetProducts';
const SERVICE_CODE = 'AmazonBedrockAgentCore';
/**
 * Page ceiling — a runaway guard, not a size limit.
 *
 * Measured: the us-east-1 AgentCore offer holds 914 products (889 instance-based
 * runtime rows plus 25 consumption rows), so a full scan is 10 pages at
 * MaxResults=100. The loop exits as soon as AWS stops returning a token, so a high
 * ceiling costs nothing on a normal run — it only matters in the one case where a
 * lower ceiling would have TRUNCATED the scan. That makes a tight bound all cost and
 * no benefit: this exists solely to stop an unbounded loop if pagination ever
 * misbehaves, so it is set far above any plausible catalog rather than just above
 * today's.
 *
 * The ~889 instance-based rows are skipped by the parser but still have to be paged
 * THROUGH to reach the 25 consumption rows that matter, so truncation would lose real
 * dimensions — which is why the loop also warns when it stops with a token
 * outstanding. A truncated scan and a complete one must never look the same.
 */
const MAX_PAGES = 200;

/** A stalled call would otherwise hold the Lambda until its own timeout. */
const REQUEST_TIMEOUT_MS = 15_000;

/**
 * Where each verified usagetype's price belongs: which platform dimension, which
 * component of it, and how many published units one component covers.
 *
 * `per` is 1000 for the per-thousand components, because the platform's `UnitRate`
 * is defined per 1,000 units while AWS publishes per single event, retrieval,
 * invocation or index-month.
 */
const USAGETYPE_TO_RATE: Readonly<
    Record<string, { dimension: string; component: string; per: number }>
> = {
    'Runtime:Consumption-based:vCPU': {
        dimension: 'agentcore_runtime',
        component: 'per_vcpu_hour',
        per: 1,
    },
    'Runtime:Consumption-based:Memory': {
        dimension: 'agentcore_runtime',
        component: 'per_gb_hour',
        per: 1,
    },
    'Memory:Consumption-based:Short-Term-Memory': {
        dimension: 'agentcore_memory_events',
        component: 'per_1k',
        per: 1000,
    },
    'Memory:Consumption-based:Long-Term-Memory-Retrieval': {
        dimension: 'agentcore_memory_retrievals',
        component: 'per_1k',
        per: 1000,
    },
    'Memory:Consumption-based:Long-Term-Memory-Storage:Built-in-memory': {
        dimension: 'agentcore_memory_storage',
        component: 'per_1k',
        per: 1000,
    },
    'Memory:Consumption-based:Long-Term-Memory-Storage:Custom-memory': {
        dimension: 'agentcore_memory_storage_custom',
        component: 'per_1k',
        per: 1000,
    },
    'Gateway:Consumption-based:API-Invocations': {
        dimension: 'gateway_invocations',
        component: 'per_1k',
        per: 1000,
    },
    'Gateway:Consumption-based:Search-API': {
        dimension: 'gateway_search',
        component: 'per_1k',
        per: 1000,
    },
    'Gateway:Consumption-based:Tool-Indexing': {
        dimension: 'gateway_tool_indexing',
        component: 'per_1k',
        per: 1000,
    },
};

interface PriceListProduct {
    product?: { attributes?: Record<string, string> };
    terms?: { OnDemand?: Record<string, OnDemandTerm> };
}
interface OnDemandTerm {
    priceDimensions?: Record<{ toString(): string } & string, PriceDimension>;
    effectiveDate?: string;
}
interface PriceDimension {
    unit?: string;
    pricePerUnit?: { USD?: string };
}
interface GetProductsResponse {
    PriceList?: string[];
    NextToken?: string;
}

let fetchFn: typeof globalThis.fetch = globalThis.fetch;

export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/**
 * Fetch AgentCore infrastructure rates for a region.
 *
 * Returns one row per platform dimension, in the shape the rate resolver and the
 * rates endpoint already consume — so replacing the seed changed no consumer.
 *
 * Rates are decimal STRINGS end to end: a rate that passes through a float loses
 * precision exactly where money is least forgiving.
 */
export async function fetchAgentCoreRates(region: string): Promise<InfraRateRow[]> {
    const signer = new SignatureV4({
        service: 'pricing',
        region: PRICING_API_REGION,
        credentials: defaultProvider(),
        sha256: Sha256,
    });

    /** dimension → component → decimal string, plus the newest effective date seen. */
    const byDimension: Record<string, { values: Record<string, string>; effectiveDate?: string }> =
        {};
    const unmappedUsagetypes = new Set<string>();
    let productsSeen = 0;

    let nextToken: string | undefined;
    let pages = 0;
    do {
        const page = await getProductsPage(region, nextToken, signer);
        for (const raw of page.PriceList ?? []) {
            productsSeen += 1;
            let product: PriceListProduct;
            try {
                product = JSON.parse(raw) as PriceListProduct;
            } catch {
                continue;
            }

            const usagetype = product.product?.attributes?.usagetype;
            if (!usagetype) continue;

            // AWS prefixes most usagetypes with a region code (`USE1-`, `EUC1-`);
            // us-east-1 rows appear both bare and prefixed. The prefix is stripped
            // because the request already filtered on regionCode, so what remains
            // identifies the dimension.
            const bare = usagetype.replace(/^[A-Z]{2,4}[0-9]?-/, '');
            const target = USAGETYPE_TO_RATE[bare];
            if (!target) {
                // Instance-based runtime rows (thousands of them) and the dimensions
                // this platform does not measure land here. Sampled in the log rather
                // than listed, because there are ~6,400 of the former.
                if (unmappedUsagetypes.size < 12 && !/instance-based/i.test(bare)) {
                    unmappedUsagetypes.add(bare);
                }
                continue;
            }

            for (const term of Object.values(product.terms?.OnDemand ?? {})) {
                for (const dimension of Object.values(term.priceDimensions ?? {})) {
                    const usd = dimension.pricePerUnit?.USD;
                    if (usd === undefined) continue;
                    const scaled = scaleDecimal(usd, target.per);
                    if (scaled === null) continue;

                    const entry = (byDimension[target.dimension] ??= { values: {} });
                    entry.values[target.component] = scaled;
                    // NEWEST, not last-seen: the components of one dimension arrive as
                    // separate products in arbitrary order, and the version a consumer
                    // pins must be the most recent change among them.
                    if (
                        term.effectiveDate &&
                        (entry.effectiveDate === undefined || term.effectiveDate > entry.effectiveDate)
                    ) {
                        entry.effectiveDate = term.effectiveDate;
                    }
                }
            }
        }
        nextToken = page.NextToken;
        pages += 1;
    } while (nextToken && pages < MAX_PAGES);

    if (nextToken) {
        logger.warn('AgentCore price scan stopped at the page ceiling', {
            region,
            pages,
            productsSeen,
            dimensionsPriced: Object.keys(byDimension).length,
            hint: 'raise MAX_PAGES: a truncated scan silently loses dimensions',
        });
    }

    const rows: InfraRateRow[] = Object.entries(byDimension).map(([dimension, entry]) => ({
        dimension,
        region,
        values: entry.values,
        currency: 'USD',
        // The published effective date IS the rate version: it changes exactly when
        // AWS changes the price, which is what a consumer pins onto a cost fact.
        rateVersion: entry.effectiveDate ?? 'unversioned',
        effectiveFrom: entry.effectiveDate ?? '1970-01-01T00:00:00Z',
    }));

    logger.info('Fetched AgentCore rates', {
        region,
        productsSeen,
        dimensionsPriced: rows.length,
        dimensions: rows.map((r) => r.dimension),
        // A mapped dimension that stops appearing, or a new consumption usagetype AWS
        // adds, both show up here rather than as a rate that quietly went missing.
        unmappedConsumptionUsagetypes: [...unmappedUsagetypes],
    });
    return rows;
}

/**
 * Multiply a decimal STRING by a power of ten without going through a float.
 *
 * `Number('0.00025') * 1000` is 0.25000000000000006 in binary floating point. These
 * values are money and are stored as text for exactly that reason, so the scaling
 * shifts the decimal point instead of multiplying.
 */
export function scaleDecimal(value: string, factor: number): string | null {
    if (!/^\d+(?:\.\d+)?$/.test(value.trim())) return null;
    const places = Math.log10(factor);
    if (!Number.isInteger(places) || places < 0) return null;

    const [whole, fraction = ''] = value.trim().split('.');
    const digits = whole + fraction;
    const pointFromRight = fraction.length - places;

    let result: string;
    if (pointFromRight <= 0) {
        result = digits + '0'.repeat(-pointFromRight);
    } else {
        const cut = digits.length - pointFromRight;
        result = `${digits.slice(0, cut) || '0'}.${digits.slice(cut)}`;
    }
    // Trim leading zeros and a trailing decimal tail, keeping an exact value.
    result = result.replace(/^0+(?=\d)/, '');
    if (result.includes('.')) result = result.replace(/0+$/, '').replace(/\.$/, '');
    return result === '' ? '0' : result;
}

async function getProductsPage(
    region: string,
    nextToken: string | undefined,
    signer: SignatureV4,
): Promise<GetProductsResponse> {
    const body = JSON.stringify({
        ServiceCode: SERVICE_CODE,
        Filters: [{ Type: 'TERM_MATCH', Field: 'regionCode', Value: region }],
        MaxResults: 100,
        ...(nextToken ? { NextToken: nextToken } : {}),
    });

    const request = new HttpRequest({
        method: 'POST',
        protocol: 'https:',
        hostname: PRICING_HOST,
        path: '/',
        headers: {
            host: PRICING_HOST,
            'Content-Type': 'application/x-amz-json-1.1',
            'X-Amz-Target': GET_PRODUCTS_TARGET,
        },
        body,
    });

    // Inside the signature: the authorizer binds models-api to its role.

    await addCallerProof(request);

    const signed = await signer.sign(request);
    const response = await fetchFn(`https://${PRICING_HOST}/`, {
        method: 'POST',
        headers: signed.headers as Record<string, string>,
        body,
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    if (!response.ok) {
        throw new Error(`Price List API ${response.status} ${response.statusText}`);
    }
    return (await response.json()) as GetProductsResponse;
}
