/**
 * Hugging Face catalog sync.
 *
 * One row per (Hub model, downstream) pair the provider allows:
 * - the models are the shipped `remote` list plus the provider's `allowedModels`;
 * - the downstreams are its `allowedDownstream`;
 * - a pair needs a `live`, non-adapter mapping for one of the supported tasks.
 *
 * Each model is read with `GET /api/models/<repo>?expand[]=inferenceProviderMapping`. That is
 * bounded by the allowlist (at most a few hundred models) and needs no pagination, which a
 * per-downstream listing (`/api/models?inference_provider=`) would: fal alone lists thousands.
 * The read is unauthenticated, because the inference token is allowed only on the router and
 * `whoami-v2`, and every model on the allowlist is public.
 *
 * Removals are classified so the dispatcher can guard only the listing-driven ones:
 * - a row whose model or downstream left the allowlist is `allowlistRemoved`, removed
 *   directly (the administrator asked for it);
 * - a row whose mapping stopped being `live`, or whose model the Hub no longer serves, is
 *   simply not discovered, and goes through the mass-removal guard.
 *
 * Prices are not set: the router passes provider rates through and reports no per-request
 * cost for these tasks, so the row stays unpriced unless an operator override exists.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel, Provider, HuggingFaceRowSpec } from '../../domain/models.js';
import { DEFAULT_HUGGINGFACE_CONFIG } from '../../domain/huggingface.js';
import {
    HUGGINGFACE_CATALOG,
    postureOf,
    type HuggingFaceCatalog,
    type RemoteTask,
} from '../../domain/huggingface-catalog.js';

const logger = new Logger({ serviceName: 'catalog-sync-huggingface' });

export const HUB_MODEL_API = 'https://huggingface.co/api/models';
const CONCURRENCY = 8;
const TIMEOUT_MS = 15_000;

/** What each supported task takes and returns, in the catalog's modality words. */
export const TASK_MODALITIES: Record<RemoteTask, { input: string[]; output: string[] }> = {
    'text-to-image': { input: ['text'], output: ['image'] },
    'image-to-image': { input: ['text', 'image'], output: ['image'] },
    'text-to-video': { input: ['text'], output: ['video'] },
    'image-to-video': { input: ['text', 'image'], output: ['video'] },
    'automatic-speech-recognition': { input: ['audio'], output: ['text'] },
    'text-to-speech': { input: ['text'], output: ['audio'] },
};
const TASKS = new Set<string>(Object.keys(TASK_MODALITIES));

/** Hub license ids for the SPDX ids the catalog uses (grows as the catalog adds licenses). */
const HUB_LICENSE_TO_SPDX: Record<string, string> = {
    'apache-2.0': 'Apache-2.0',
    mit: 'MIT',
    'bsd-3-clause': 'BSD-3-Clause',
    'bsd-2-clause': 'BSD-2-Clause',
    openrail: 'OpenRAIL',
    'openrail++': 'OpenRAIL++',
};

interface HubMapping {
    status?: string;
    providerId?: string;
    task?: string;
    adapter?: string;
    adapterWeightsPath?: string;
}

interface HubModel {
    id?: string;
    pipeline_tag?: string;
    cardData?: { license?: string; license_name?: string };
    inferenceProviderMapping?: Record<string, HubMapping> | Array<HubMapping & { provider?: string }>;
}

export interface HuggingFaceSyncResult {
    models: ProviderModel[];
    /** Stored ids whose model or downstream left the allowlist: removed without the guard. */
    allowlistRemoved: Set<string>;
    /** Allowed models the Hub did not answer for (gone, private, or unreachable). */
    unreadable: string[];
}

export type HubFetch = (repo: string) => Promise<HubModel | null>;

/** Read one public model's mappings. `null` when the Hub does not serve it (401 or 404). */
export const fetchHubModel: HubFetch = async (repo) => {
    const [owner, name] = repo.split('/');
    const url =
        `${HUB_MODEL_API}/${encodeURIComponent(owner)}/${encodeURIComponent(name)}` +
        '?expand%5B%5D=inferenceProviderMapping&expand%5B%5D=pipeline_tag&expand%5B%5D=cardData';
    const response = await fetch(url, { redirect: 'error', signal: AbortSignal.timeout(TIMEOUT_MS) });
    // The Hub answers 401, not 404, for a repository it will not show anonymously.
    if (response.status === 401 || response.status === 404) return null;
    if (!response.ok) throw new Error(`Hub model API returned ${response.status} for ${repo}`);
    const body = (await response.json()) as HubModel;
    if (body.id !== repo) throw new Error(`Hub answered for '${body.id}' when asked for '${repo}'`);
    return body;
};

function mappingsOf(model: HubModel): Record<string, HubMapping> {
    const raw = model.inferenceProviderMapping;
    if (!raw) return {};
    if (Array.isArray(raw)) {
        return Object.fromEntries(raw.filter((m) => m.provider).map((m) => [m.provider as string, m]));
    }
    return raw;
}

export function rowId(repo: string, downstream: string): string {
    return `${repo}:${downstream}`;
}

function spdx(model: HubModel): string | null {
    const id = model.cardData?.license?.toLowerCase();
    if (!id) return null;
    if (id === 'other') return model.cardData?.license_name ? `other:${model.cardData.license_name}` : 'other';
    return HUB_LICENSE_TO_SPDX[id] ?? id;
}

async function mapLimited<T, R>(items: T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
    const out: R[] = new Array(items.length);
    let next = 0;
    await Promise.all(
        Array.from({ length: Math.min(limit, items.length) }, async () => {
            while (next < items.length) {
                const i = next++;
                out[i] = await fn(items[i]);
            }
        }),
    );
    return out;
}

/**
 * Discover the provider's rows. `existing` is the stored catalog, used only to name the
 * rows that left the allowlist.
 */
export async function syncHuggingFaceModels(
    provider: Provider,
    existing: ProviderModel[],
    deps: { fetchModel?: HubFetch; catalog?: HuggingFaceCatalog; now?: Date } = {},
): Promise<HuggingFaceSyncResult> {
    const catalog = deps.catalog ?? HUGGINGFACE_CATALOG;
    const fetchModel = deps.fetchModel ?? fetchHubModel;
    const now = (deps.now ?? new Date()).toISOString();
    const settings = { ...DEFAULT_HUGGINGFACE_CONFIG, ...(provider.config.huggingface ?? {}) };
    const downstreams = settings.allowedDownstream;

    const reviewed = new Map(catalog.remote.map((m) => [m.repo, m]));
    const repos = [...new Set([...catalog.remote.map((m) => m.repo), ...settings.allowedModels])];

    const allowedPairs = new Set(repos.flatMap((r) => downstreams.map((d) => rowId(r, d))));
    const allowlistRemoved = new Set(
        existing
            .filter((m) => m.status !== 'removed' && !allowedPairs.has(m.providerModelId))
            .map((m) => m.providerModelId),
    );

    if (downstreams.length === 0) {
        logger.info('No downstream allowed; nothing to discover', { providerId: provider.providerId });
        return { models: [], allowlistRemoved, unreadable: [] };
    }

    const unreadable: string[] = [];
    const answers = await mapLimited(repos, CONCURRENCY, async (repo) => {
        try {
            const model = await fetchModel(repo);
            if (model === null) unreadable.push(repo);
            return model;
        } catch (error) {
            // A transient Hub failure must not read as a withdrawal of every row for this
            // model: rethrow, so the whole sync fails and nothing is written.
            throw new Error(`Hub read failed for ${repo}: ${error instanceof Error ? error.message : String(error)}`);
        }
    });

    const models: ProviderModel[] = [];
    repos.forEach((repo, i) => {
        const model = answers[i];
        if (!model) return;
        const mappings = mappingsOf(model);
        const entry = reviewed.get(repo);
        for (const downstream of downstreams) {
            const mapping = mappings[downstream];
            if (!mapping || mapping.status !== 'live' || !mapping.providerId) continue;
            // Adapter (LoRA) mappings are out of scope for the first release.
            if (mapping.adapter) continue;
            const task = mapping.task ?? model.pipeline_tag;
            if (!task || !TASKS.has(task)) continue;
            const posture = postureOf(downstream, catalog);
            const modalities = TASK_MODALITIES[task as RemoteTask];
            const spec: HuggingFaceRowSpec = {
                repo,
                downstream,
                mappedId: mapping.providerId,
                task: task as RemoteTask,
                trust: entry?.trust ?? 'unreviewed',
                license: entry?.license ?? spdx(model),
            };
            models.push({
                providerId: 'huggingface',
                tenantId: provider.tenantId,
                providerModelId: rowId(repo, downstream),
                modelName: `${repo} via ${posture?.company ?? downstream}`,
                providerName: 'Hugging Face',
                region: 'global',
                inputModalities: [...modalities.input],
                outputModalities: [...modalities.output],
                responseStreamingSupported: false,
                inferenceTypesSupported: ['ON_DEMAND'],
                status: 'active',
                lastSyncedAt: now,
                // Anything but a published "does not train" counts as may-train, so a
                // tenant policy that refuses training-eligible models refuses it.
                trainsOnInput: posture?.trainsOnInput !== 'false',
                huggingface: spec,
            });
        }
    });

    logger.info('Hugging Face models discovered', {
        providerId: provider.providerId,
        repos: repos.length,
        downstreams: downstreams.length,
        rows: models.length,
        unreadable: unreadable.length,
        allowlistRemoved: allowlistRemoved.size,
    });
    return { models, allowlistRemoved, unreadable };
}
