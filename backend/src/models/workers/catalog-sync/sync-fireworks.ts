/**
 * Fireworks.AI model discovery — calls the Fireworks Models API to list
 * all available serverless models with pagination support.
 *
 * Uses the native Fireworks API at /v1/accounts/fireworks/models (not the
 * OpenAI-compatible /inference/v1/models which returns a tiny subset).
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-fireworks' });

/** Native Fireworks API base URL */
const FIREWORKS_API_BASE = 'https://api.fireworks.ai/v1';

/** Account ID for public/serverless models */
const FIREWORKS_PUBLIC_ACCOUNT = 'fireworks';

/** Max models per page */
const PAGE_SIZE = 100;

// ─── Types ────────────────────────────────────────────────────────────

/** Shape of a single model from the native Fireworks /v1/accounts/{id}/models endpoint. */
export interface FireworksModelEntry {
    name: string;
    displayName?: string;
    description?: string;
    createTime?: string;
    state?: string;
    kind?: string;
    contextLength?: number;
    supportsImageInput?: boolean;
    supportsTools?: boolean;
    supportsServerless?: boolean;
    public?: boolean;
    baseModelDetails?: {
        parameterCount?: string;
        modelType?: string;
    };
    deprecationDate?: {
        year?: number;
        month?: number;
        day?: number;
    };
}

/** Shape of the paginated Fireworks models list response. */
export interface FireworksModelsResponse {
    models: FireworksModelEntry[];
    nextPageToken?: string;
    totalSize?: number;
}

// ─── Fetch function (injectable for testing) ──────────────────────────

let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to real fetch. */
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Helpers ──────────────────────────────────────────────────────────

/**
 * Derive input/output modalities from model metadata.
 */
function deriveModalities(entry: FireworksModelEntry): {
    inputModalities: string[];
    outputModalities: string[];
} {
    const inputModalities = ['text'];
    const outputModalities = ['text'];

    if (entry.supportsImageInput) {
        inputModalities.push('image');
    }

    // Infer from model type or name patterns
    const name = entry.name?.toLowerCase() ?? '';
    const modelType = entry.baseModelDetails?.modelType?.toLowerCase() ?? '';

    if (modelType.includes('embedding') || name.includes('embed')) {
        outputModalities.push('EMBEDDING');
    }
    if (
        modelType.includes('image') ||
        name.includes('stable-diffusion') ||
        name.includes('sdxl') ||
        name.includes('flux') ||
        name.includes('playground-v')
    ) {
        outputModalities.push('image');
    }
    if (name.includes('whisper') || modelType.includes('audio')) {
        inputModalities.push('audio');
        outputModalities.push('audio');
    }

    return { inputModalities, outputModalities };
}

/**
 * Extract a clean model ID from the Fireworks resource name.
 * Fireworks names look like "accounts/fireworks/models/llama-v3p1-8b-instruct"
 * We want the full path for invocation: "accounts/fireworks/models/llama-v3p1-8b-instruct"
 */
function extractModelId(name: string): string {
    return name;
}

/**
 * Map a Fireworks model entry to a ProviderModel record.
 */
function mapFireworksModel(
    entry: FireworksModelEntry,
    tenantId: string,
): ProviderModel {
    const { inputModalities, outputModalities } = deriveModalities(entry);
    const isDeprecated = entry.deprecationDate != null;

    return {
        providerId: 'fireworks',
        tenantId,
        providerModelId: extractModelId(entry.name),
        modelName: entry.displayName ?? entry.name,
        providerName: 'fireworks',
        region: 'us-central1',
        inputModalities,
        outputModalities,
        responseStreamingSupported: true,
        inferenceTypesSupported: entry.supportsServerless ? ['ON_DEMAND'] : ['PROVISIONED'],
        status: isDeprecated ? 'deprecated' : 'active',
        lastSyncedAt: new Date().toISOString(),
    };
}

// ─── Main sync function ───────────────────────────────────────────────

/**
 * Discover all available Fireworks serverless models with pagination.
 *
 * Calls GET /v1/accounts/fireworks/models?filter=supports_serverless=true
 * and follows nextPageToken until all pages are fetched.
 */
export async function syncFireworksModels(
    tenantId: string,
    apiKey: string,
): Promise<{ models: ProviderModel[]; rawEntries: FireworksModelEntry[] }> {
    logger.info('Listing Fireworks models');

    const allModels: ProviderModel[] = [];
    // Kept alongside the mapped models so the pricing step can interpret the SAME
    // payload instead of fetching it again. Verified: this response carries no
    // pricing today, so a second call would spend requests to learn nothing — but
    // the day Fireworks adds a price field, rates resolve with no deploy.
    const rawEntries: FireworksModelEntry[] = [];
    let pageToken: string | undefined;
    let pageCount = 0;

    do {
        const params = new URLSearchParams({
            'pageSize': String(PAGE_SIZE),
        });
        if (pageToken) {
            params.set('pageToken', pageToken);
        }

        const url = `${FIREWORKS_API_BASE}/accounts/${FIREWORKS_PUBLIC_ACCOUNT}/models?${params.toString()}`;

        const response = await fetchFn(url, {
            method: 'GET',
            headers: {
                Authorization: `Bearer ${apiKey}`,
                'Content-Type': 'application/json',
            },
        });

        if (!response.ok) {
            const body = await response.text().catch(() => '');
            throw new Error(
                `Fireworks API returned ${response.status}: ${body}`,
            );
        }

        const data = (await response.json()) as FireworksModelsResponse;
        const models = data.models ?? [];

        pageCount++;
        logger.info('Fireworks models page fetched', {
            page: pageCount,
            modelsOnPage: models.length,
            totalSize: data.totalSize,
        });

        const mapped = models
            .filter((m) => m.name)
            .map((m) => mapFireworksModel(m, tenantId));

        allModels.push(...mapped);
        rawEntries.push(...models.filter((m) => m.name));
        pageToken = data.nextPageToken;
    } while (pageToken);

    logger.info('Fireworks models discovered', { count: allModels.length, pages: pageCount });

    return { models: allModels, rawEntries };
}
