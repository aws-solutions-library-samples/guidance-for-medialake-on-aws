/**
 * Rates for the models this deployment runs ITSELF, and for Amazon Transcribe — read
 * from the AWS Price List, never shipped.
 *
 * WHY THESE WERE UNPRICED
 * -----------------------
 * Every internal job and every Transcribe job recorded `PRICING_UNAVAILABLE` (or, for
 * the Lambda-hosted models, no cost at all), on the reasoning that an in-account model
 * "bills through this account, not a provider rate card". That is true and it is
 * exactly why it can be priced: AWS publishes the rate for each thing these models run
 * on. Measured on a test deployment: a six-meeting run cost $1.04 on MOSS, $0.83 on the native
 * Whisper pipeline and $0.61 on Transcribe, and the platform's own job records could
 * say none of it.
 *
 * WHAT IS PRICED, AND ON WHAT
 * ---------------------------
 *   internal SageMaker async   → `perComputeSecond` = the instance's hosting $/h ÷ 3600,
 *                                charged on the seconds the container reports holding
 *                                the GPU. Startup and idle-before-scale-in are endpoint
 *                                standby, not any job's compute, and are not attributed.
 *   internal Lambda            → `perComputeSecond` = memory GB × the first-tier
 *                                GB-second rate for the architecture, plus
 *                                `per1kRequests`, charged on Lambda's billed duration.
 *   Amazon Transcribe batch    → `perAudioSecond` (diarization is included in the rate).
 *
 * The facts that PICK a rate come from where the model runs. For a SageMaker model that
 * is the Deployment: its target descriptor's `billing` carries the instance type AND the
 * region, because both can differ per location — {@link billingFromTarget}
 * turns it into an {@link InternalBilling}. The Deployment is the one the route chooser
 * pins jobs to (currently the single home Deployment). A `lambda-container` Deployment's
 * descriptor names the function's memory and architecture instead. The rates
 * themselves come from here on every catalog sync, so a price AWS moves is picked up the
 * next night.
 */

import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { HttpRequest } from '@smithy/protocol-http';
import { SignatureV4 } from '@smithy/signature-v4';
import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderRate } from '../domain/pricing.js';
import type { TargetDescriptor } from './runtime-descriptors.js';
import { pooledTypes, runningServingType } from './serving-instance.js';
import { addCallerProof } from './caller-proof';

const logger = new Logger({ serviceName: 'compute-pricing' });

const PRICING_API_REGION = 'us-east-1';
const PRICING_HOST = `api.pricing.${PRICING_API_REGION}.amazonaws.com`;
const GET_PRODUCTS_TARGET = 'AWSPriceListService.GetProducts';
const MAX_PAGES = 20;

/**
 * The facts that pick an internal model's rate.
 *
 * `region` on the SageMaker form is the DEPLOYMENT's region (target descriptor
 * `billing.region`); absent, the caller's region applies (the Lambda form).
 */
export type InternalBilling =
    | {
          runtime: 'sagemaker-async';
          instanceType: string;
          region?: string;
          /** A pooled install: every type SageMaker may place the endpoint on, in order. */
          instanceTypes?: string[];
          /** Set with `instanceTypes`: the endpoint to ask which type is running. */
          endpointName?: string;
      }
    | { runtime: 'lambda'; memoryMb: number; architecture: string };

/** The billing facts of one Deployment's target descriptor, or undefined when it names none. */
export function billingFromTarget(target: TargetDescriptor): InternalBilling | undefined {
    if (target.driverId === 'lambda-container') {
        // Memory and architecture: what Lambda's GB-second rate is picked by.
        const memoryMb = Number(target.billing.memoryMb);
        const architecture = target.billing.architecture;
        if (!Number.isInteger(memoryMb) || memoryMb <= 0 || !architecture) return undefined;
        return { runtime: 'lambda', memoryMb, architecture };
    }
    if (target.driverId !== 'sagemaker-async') return undefined;
    const instanceType = target.billing.instanceType;
    if (!instanceType) return undefined;
    const pool = pooledTypes(target.billing);
    return {
        runtime: 'sagemaker-async',
        instanceType,
        ...(target.billing.region ? { region: target.billing.region } : {}),
        // A gateway-fronted Deployment has no endpoint of its own to ask.
        ...(pool.length > 0 && target.endpointName && !target.gateway
            ? { instanceTypes: pool, endpointName: target.endpointName }
            : {}),
    };
}

export interface InternalBillingEntry {
    modelId: string;
    billing?: InternalBilling;
}

interface PriceDimension {
    unit?: string;
    beginRange?: string;
    pricePerUnit?: { USD?: string };
}
interface PriceListProduct {
    product?: { attributes?: Record<string, string> };
    terms?: { OnDemand?: Record<string, { effectiveDate?: string; priceDimensions?: Record<string, PriceDimension> }> };
}

/** One on-demand price, with the date AWS says it took effect. */
export interface ListPrice {
    usd: number;
    unit: string;
    effectiveDate?: string;
}

type Filter = { Field: string; Value: string };
type Fetch = typeof globalThis.fetch;

let fetchFn: Fetch = globalThis.fetch;
/** Test seam. */
export function _setFetchFn(fn: Fetch): void {
    fetchFn = fn;
}
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

async function getProducts(serviceCode: string, filters: Filter[]): Promise<PriceListProduct[]> {
    const signer = new SignatureV4({
        service: 'pricing',
        region: PRICING_API_REGION,
        credentials: defaultProvider(),
        sha256: Sha256,
    });
    const out: PriceListProduct[] = [];
    let nextToken: string | undefined;
    let pages = 0;
    do {
        const body = JSON.stringify({
            ServiceCode: serviceCode,
            Filters: filters.map((f) => ({ Type: 'TERM_MATCH', ...f })),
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
        });
        if (!response.ok) {
            throw new Error(`Price List API ${response.status} ${response.statusText} (${serviceCode})`);
        }
        const page = (await response.json()) as { PriceList?: string[]; NextToken?: string };
        for (const raw of page.PriceList ?? []) {
            try {
                out.push(JSON.parse(raw) as PriceListProduct);
            } catch {
                /* a malformed product is skipped, not fatal */
            }
        }
        nextToken = page.NextToken;
        pages += 1;
    } while (nextToken && pages < MAX_PAGES);
    return out;
}

/** The region prefix AWS puts on usagetypes (`USE1-`) is stripped: the query filtered on region. */
export function bareUsagetype(usagetype: string): string {
    return usagetype.replace(/^[A-Z]{2,4}[0-9]?-/, '');
}

/**
 * The first-tier (beginRange 0) on-demand price among products whose bare usagetype
 * satisfies `match`. First tier because these are per-model unit rates, and volume
 * tiers are an account-level discount the job cannot see; pricing at tier 1 can only
 * over-state, which the reconciler reports as drift rather than hiding.
 */
export function pickPrice(products: PriceListProduct[], match: (bare: string) => boolean): ListPrice | null {
    for (const product of products) {
        const usagetype = product.product?.attributes?.usagetype;
        if (!usagetype || !match(bareUsagetype(usagetype))) continue;
        for (const term of Object.values(product.terms?.OnDemand ?? {})) {
            const dims = Object.values(term.priceDimensions ?? {});
            const first = dims.find((d) => (d.beginRange ?? '0') === '0') ?? dims[0];
            const usd = Number(first?.pricePerUnit?.USD);
            if (first && Number.isFinite(usd) && usd > 0) {
                return { usd, unit: first.unit ?? '', effectiveDate: term.effectiveDate };
            }
        }
    }
    return null;
}

/** SageMaker real-time/async hosting, $/hour, for an instance type. */
export async function fetchSageMakerHostingPrice(region: string, instanceType: string): Promise<ListPrice | null> {
    const products = await getProducts('AmazonSageMaker', [
        { Field: 'regionCode', Value: region },
        { Field: 'instanceName', Value: instanceType },
    ]);
    return pickPrice(products, (bare) => bare === `Host:${instanceType}`);
}

/** Lambda duration $/GB-second and requests $/request for an architecture. */
export async function fetchLambdaPrices(
    region: string,
    architecture: string,
): Promise<{ gbSecond: ListPrice | null; request: ListPrice | null }> {
    const arm = architecture === 'arm64';
    const [duration, requests] = await Promise.all([
        getProducts('AWSLambda', [
            { Field: 'regionCode', Value: region },
            { Field: 'group', Value: arm ? 'AWS-Lambda-Duration-ARM' : 'AWS-Lambda-Duration' },
        ]),
        getProducts('AWSLambda', [
            { Field: 'regionCode', Value: region },
            { Field: 'group', Value: arm ? 'AWS-Lambda-Requests-ARM' : 'AWS-Lambda-Requests' },
        ]),
    ]);
    return {
        gbSecond: pickPrice(duration, (b) => b === (arm ? 'Lambda-GB-Second-ARM' : 'Lambda-GB-Second')),
        request: pickPrice(requests, (b) => b === (arm ? 'Request-ARM' : 'Request')),
    };
}

/** Amazon Transcribe standard batch, $/second of audio. */
export async function fetchTranscribeBatchPrice(region: string): Promise<ListPrice | null> {
    const products = await getProducts('transcribe', [{ Field: 'regionCode', Value: region }]);
    return pickPrice(products, (bare) => bare === 'TranscribeAudio');
}

/**
 * The rate card of a pooled SageMaker model: one entry per pool type under `tiers`
 * (keyed by instance type), so the catalog can list every machine's price. The base
 * rate is the price of the type serving now when the endpoint is running; when it is
 * scaled to zero the base is left empty and resolves to the cheapest type (the
 * "from" price), because no one machine is known to be the one that will start.
 */
async function pooledRate(
    billing: Extract<InternalBilling, { runtime: 'sagemaker-async' }>,
    priceOf: (type: string) => Promise<ListPrice | null>,
    at: string,
): Promise<ProviderRate | null> {
    const types = billing.instanceTypes ?? [];
    const prices = await Promise.all(types.map(async (type) => [type, await priceOf(type)] as const));
    const tiers: Record<string, { perComputeSecond: number }> = {};
    let effectiveDate: string | undefined;
    for (const [type, price] of prices) {
        if (!price) continue;
        tiers[type] = { perComputeSecond: price.usd / 3600 };
        effectiveDate = effectiveDate ?? price.effectiveDate;
    }
    if (Object.keys(tiers).length === 0) return null;
    const running = billing.endpointName
        ? await runningServingType(billing.endpointName, {
              basis: '',
              instanceType: billing.instanceType,
              instanceTypes: types.join(','),
              ...(billing.region ? { region: billing.region } : {}),
          })
        : undefined;
    const serving = running ? tiers[running] : undefined;
    if (running && !serving) {
        logger.warn('Serving type has no list price; showing the pool', { instanceType: running, region: at });
    }
    return {
        rates: serving ? { perComputeSecond: serving.perComputeSecond } : {},
        tiers,
        source: 'aws-price-list',
        ...(effectiveDate ? { effectiveDate } : {}),
    };
}

/**
 * Rate cards for every internal model whose registry entry names its billing facts.
 *
 * A model whose rate cannot be fetched is simply absent — the caller leaves it
 * unpriced, which reports an explicit unknown rather than a guessed number.
 */
export async function fetchInternalModelRates(
    region: string,
    entries: readonly InternalBillingEntry[],
): Promise<Record<string, ProviderRate>> {
    const out: Record<string, ProviderRate> = {};
    const hosting = new Map<string, Promise<ListPrice | null>>();
    const lambda = new Map<string, Promise<{ gbSecond: ListPrice | null; request: ListPrice | null }>>();

    for (const entry of entries) {
        const billing = entry.billing;
        if (!billing) continue;
        try {
            if (billing.runtime === 'sagemaker-async') {
                // The Deployment's own region when its descriptor names one: the same
                // instance type is priced differently per region.
                const at = billing.region || region;
                const priceOf = (type: string) => {
                    const key = `${at}\u0000${type}`;
                    if (!hosting.has(key)) hosting.set(key, fetchSageMakerHostingPrice(at, type));
                    return hosting.get(key)!;
                };
                if (billing.instanceTypes && billing.instanceTypes.length > 1) {
                    const pooled = await pooledRate(billing, priceOf, at);
                    if (pooled) out[entry.modelId] = pooled;
                    continue;
                }
                const hourly = await priceOf(billing.instanceType);
                if (!hourly) continue;
                out[entry.modelId] = {
                    rates: { perComputeSecond: hourly.usd / 3600 },
                    source: 'aws-price-list',
                    ...(hourly.effectiveDate ? { effectiveDate: hourly.effectiveDate } : {}),
                };
            } else if (billing.runtime === 'lambda') {
                if (!lambda.has(billing.architecture)) {
                    lambda.set(billing.architecture, fetchLambdaPrices(region, billing.architecture));
                }
                const { gbSecond, request } = await lambda.get(billing.architecture)!;
                if (!gbSecond) continue;
                out[entry.modelId] = {
                    rates: {
                        perComputeSecond: (billing.memoryMb / 1024) * gbSecond.usd,
                        ...(request ? { per1kRequests: request.usd * 1000 } : {}),
                    },
                    source: 'aws-price-list',
                    ...(gbSecond.effectiveDate ? { effectiveDate: gbSecond.effectiveDate } : {}),
                };
            }
        } catch (error) {
            logger.error('Price List lookup failed for an internal model; leaving it unpriced', {
                modelId: entry.modelId,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }
    return out;
}

/** The single Transcribe batch row's rate card, keyed by its provider model id. */
export async function fetchTranscribeRates(region: string): Promise<Record<string, ProviderRate>> {
    const price = await fetchTranscribeBatchPrice(region);
    if (!price) return {};
    return {
        batch: {
            rates: { perAudioSecond: price.usd },
            source: 'aws-price-list',
            ...(price.effectiveDate ? { effectiveDate: price.effectiveDate } : {}),
        },
    };
}
