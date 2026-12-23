/**
 * Bedrock model discovery — calls ListFoundationModels and ListInferenceProfiles
 * and maps the results to ProviderModel records.
 *
 */

import {
    BedrockClient,
    ListFoundationModelsCommand,
    ListInferenceProfilesCommand,
    type FoundationModelSummary,
    type InferenceProfileSummary,
} from '@aws-sdk/client-bedrock';
import { Logger } from '@aws-lambda-powertools/logger';
import { classifyProfileForRegion, geoProfilePreference } from '../../domain/inference-profile.js';
import type { ProviderModel } from '../../domain/models.js';
import { bedrockCapabilities } from '../../domain/bedrock-capabilities.js';

const logger = new Logger({ serviceName: 'catalog-sync-bedrock' });

/**
 * One client per Region.
 *
 * A single module-level client was created with the first Region a warm container
 * synced and reused for every later one, so a second Region's sync listed the first
 * Region's models and stamped them with the second Region. With inference profiles
 * now recorded per Region, that would also record the wrong Region's profiles.
 */
const clients = new Map<string, BedrockClient>();

/** Test override: when set, used for every Region. */
let injectedClient: BedrockClient | null = null;

function getClient(region: string): BedrockClient {
    if (injectedClient) return injectedClient;
    let client = clients.get(region);
    if (!client) {
        client = new BedrockClient({ region });
        clients.set(region, client);
    }
    return client;
}

/** Visible for testing — allows injecting a mock client. */
export function _setClient(client: BedrockClient | null): void {
    injectedClient = client;
    clients.clear();
}

/** The profiles one Region offers for one bare model id. */
interface RegionProfiles {
    geo?: string;
    global?: string;
}

/**
 * Discover the system-defined inference profiles a Region offers, keyed by the bare
 * model id they route to.
 *
 * Only ACTIVE profiles, and only a geographic profile acceptable for this Region
 * (`geoProfilePreference`) — when several are, the most local wins (`ca.` over `us.`
 * in Canada). Returns `null` when the listing itself failed, so the caller can tell
 * "no profiles" from "could not look", and rows fall back to the Region-derived
 * prefix instead of being recorded as having none.
 */
export async function discoverInferenceProfiles(
    region: string,
): Promise<Map<string, RegionProfiles> | null> {
    const client = getClient(region);
    const preference = geoProfilePreference(region);
    const byModel = new Map<string, RegionProfiles>();
    let nextToken: string | undefined;
    let pages = 0;
    try {
        do {
            const page = await client.send(
                new ListInferenceProfilesCommand({
                    typeEquals: 'SYSTEM_DEFINED',
                    maxResults: 100,
                    ...(nextToken ? { nextToken } : {}),
                }),
            );
            for (const summary of page.inferenceProfileSummaries ?? []) {
                fileProfile(summary, region, preference, byModel);
            }
            nextToken = page.nextToken;
            pages += 1;
        } while (nextToken && pages < 50);
    } catch (error) {
        // Never fail the model sync over this: the models are still worth listing,
        // and a row without profile fields keeps the old derivation.
        logger.warn('Listing Bedrock inference profiles failed; profiles not recorded', {
            region,
            error: error instanceof Error ? error.message : String(error),
        });
        return null;
    }
    return byModel;
}

function fileProfile(
    summary: InferenceProfileSummary,
    region: string,
    preference: readonly string[],
    byModel: Map<string, RegionProfiles>,
): void {
    if (summary.status && summary.status !== 'ACTIVE') return;
    const profileId = summary.inferenceProfileId;
    if (!profileId) return;
    const classified = classifyProfileForRegion(profileId, region);
    if (!classified) return;
    const entry = byModel.get(classified.modelId) ?? {};
    if (classified.scope === 'global') {
        entry.global = profileId;
    } else {
        const current = entry.geo ? preference.indexOf(entry.geo.slice(0, entry.geo.indexOf('.'))) : -1;
        const candidate = preference.indexOf(classified.prefix);
        if (current === -1 || candidate < current) entry.geo = profileId;
    }
    byModel.set(classified.modelId, entry);
}

/**
 * Map a Bedrock FoundationModelSummary to a ProviderModel record.
 *
 * `modelLifecycle.status` is carried into the catalog status: Bedrock marks
 * superseded models `LEGACY`, and invoking one fails with "marked by provider
 * as Legacy … please upgrade to an active model". Recording it as `active`
 * made a dead model look selectable everywhere in the UI.
 */
function mapBedrockModel(
    summary: FoundationModelSummary,
    tenantId: string,
    region: string,
    profiles: Map<string, RegionProfiles> | null,
): ProviderModel {
    const lifecycle = summary.modelLifecycle?.status;
    const modelId = summary.modelId ?? '';
    const found = profiles?.get(modelId);
    const declared = bedrockCapabilities(modelId);
    return {
        providerId: 'bedrock',
        tenantId,
        providerModelId: modelId,
        modelName: summary.modelName ?? summary.modelId ?? '',
        providerName: summary.providerName ?? 'unknown',
        region,
        inputModalities: (summary.inputModalities as string[]) ?? [],
        outputModalities: (summary.outputModalities as string[]) ?? [],
        responseStreamingSupported: summary.responseStreamingSupported ?? false,
        inferenceTypesSupported: (summary.inferenceTypesSupported as string[]) ?? [],
        // Recorded only when discovery ran, so a row the listing could not inform
        // uses the Region-derived prefix rather than reading as "no profile".
        ...(profiles
            ? {
                  inferenceProfileRegion: region,
                  ...(found?.geo ? { geoInferenceProfileId: found.geo } : {}),
                  ...(found?.global ? { globalInferenceProfileId: found.global } : {}),
              }
            : {}),
        status: lifecycle === 'LEGACY' ? 'deprecated' : 'active',
        lastSyncedAt: new Date().toISOString(),
        // What the prompt fit check reads: the family's declared behaviour,
        // which the listing does not carry. Absent for a family the table does not know.
        ...(declared ? { metadata: { family: declared.family, capabilities: declared.capabilities } } : {}),
    };
}

/**
 * Discover all available Bedrock foundation models for a tenant.
 * Returns an array of ProviderModel records ready for upsert.
 */
export async function syncBedrockModels(
    tenantId: string,
    region?: string,
): Promise<ProviderModel[]> {
    const effectiveRegion = region || process.env.AWS_REGION || 'us-east-1';
    const client = getClient(effectiveRegion);

    logger.info('Listing Bedrock foundation models', { region: effectiveRegion });

    const [response, profiles] = await Promise.all([
        client.send(new ListFoundationModelsCommand({})),
        discoverInferenceProfiles(effectiveRegion),
    ]);
    const summaries = response.modelSummaries ?? [];

    logger.info('Bedrock models discovered', {
        count: summaries.length,
        modelsWithProfiles: profiles?.size ?? null,
    });

    return summaries
        .filter((s) => s.modelId)
        .map((s) => mapBedrockModel(s, tenantId, effectiveRegion, profiles));
}
