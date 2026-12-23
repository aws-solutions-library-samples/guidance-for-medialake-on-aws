/**
 * Built-in aliases.
 *
 * Every tenant gets the same named aliases (`default-text`, `default-vision`,
 * `video-segmentation`, …) so a shipped prompt can recommend a model by role
 * and run anywhere. Their default targets live in `infra/constants/`
 * (`ModelsServiceConstants.BUILT_IN_ALIASES`), delivered here as
 * `BUILT_IN_ALIASES_JSON`, per Region with `"*"` as the fallback.
 *
 * Seeding happens once, when the tenant's first Bedrock provider finishes its
 * first catalog sync — the moment the catalog can say whether a default target
 * exists. An alias whose target is absent from the catalog is still created,
 * `not_ready`, so it is visible and the fit check names the reason; a later
 * sync that finds the model re-points it and marks it ready. A tenant alias
 * that already carries one of these ids is left exactly as it is and reported.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { Alias, Capability, ProviderModel, ProviderType } from '../../domain/models.js';
import { getAlias, putAlias, updateAlias } from '../../infra/catalog-repository.js';

const logger = new Logger({ serviceName: 'models-catalog-sync' });

export interface BuiltInAliasSpec {
    displayName: string;
    capability: Capability;
    /** Region → Bedrock provider model id; `"*"` is the fallback. */
    targets: Record<string, string>;
}

export const BUILT_IN_TAG = 'built-in';

/** The declared aliases, from the environment; `{}` when the deployment declares none. */
export function builtInAliasSpecs(env: NodeJS.ProcessEnv = process.env): Record<string, BuiltInAliasSpec> {
    const raw = env.BUILT_IN_ALIASES_JSON;
    if (!raw) return {};
    try {
        const parsed = JSON.parse(raw) as Record<string, BuiltInAliasSpec>;
        return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (error) {
        logger.error('BUILT_IN_ALIASES_JSON is not JSON; seeding nothing', {
            error: error instanceof Error ? error.message : String(error),
        });
        return {};
    }
}

export function defaultTargetFor(spec: BuiltInAliasSpec, region: string): string | undefined {
    return spec.targets[region] ?? spec.targets['*'];
}

/** The catalog model id a declared target names, or undefined when the sync has not found it. */
export function resolveTarget(
    declared: string,
    discovered: readonly ProviderModel[],
): string | undefined {
    for (const m of discovered) {
        if (
            m.providerModelId === declared ||
            m.geoInferenceProfileId === declared ||
            m.globalInferenceProfileId === declared
        ) {
            return m.providerModelId;
        }
    }
    return undefined;
}

export interface SeedReport {
    created: string[];
    readied: string[];
    notReady: string[];
    /** Tenant aliases that already carried a built-in id: left alone, named here. */
    leftAlone: string[];
}

function newAlias(
    tenantId: string,
    aliasId: string,
    spec: BuiltInAliasSpec,
    providerId: ProviderType,
    providerModelId: string,
    ready: boolean,
    now: string,
): Alias {
    return {
        aliasId,
        type: 'alias',
        tenantId,
        displayName: spec.displayName,
        description: `Built-in ${spec.displayName.toLowerCase()}; re-point it to change the model every shipped prompt that recommends it runs on.`,
        capability: spec.capability,
        routingStrategy: 'rule_based',
        routes: [{ target: { providerId, providerModelId }, enabled: true }],
        retryConfig: { maxRetries: 3, backoffMultiplier: 2, initialDelayMs: 1000 },
        status: 'active',
        enabled: true,
        teamId: null,
        tags: [BUILT_IN_TAG],
        createdBy: 'system',
        createdAt: now,
        updatedAt: now,
        version: 1,
        builtIn: true,
        readiness: ready ? 'ready' : 'not_ready',
        ...(ready
            ? {}
            : { readinessReason: `${providerId}/${providerModelId} is not in this tenant's catalog yet` }),
    };
}

/**
 * Seed (or ready) the built-in aliases against the models a Bedrock sync discovered.
 *
 * Idempotent: an alias this seeder created earlier is re-pointed only when it is
 * still `not_ready` and its default target has now appeared; a tenant-authored alias
 * with the same id is never touched.
 */
export async function seedBuiltInAliases(
    tenantId: string,
    providerId: ProviderType,
    region: string,
    discovered: readonly ProviderModel[],
    specs: Record<string, BuiltInAliasSpec> = builtInAliasSpecs(),
): Promise<SeedReport> {
    const report: SeedReport = { created: [], readied: [], notReady: [], leftAlone: [] };
    const now = new Date().toISOString();

    for (const [aliasId, spec] of Object.entries(specs)) {
        const declared = defaultTargetFor(spec, region);
        if (!declared) continue;
        // A spec names either a catalog model id or an inference profile id
        // (`us.anthropic.claude-sonnet-4-6`). The catalog row is keyed by the model
        // id and carries its profiles as attributes, and a route points at the row
        // (invocation picks the profile from it), so a profile target resolves to the
        // row that carries it. Found live: every built-in alias stayed `not_ready`
        // after a sync that had discovered the model.
        const resolved = resolveTarget(declared, discovered);
        const target = resolved ?? declared;
        const present = resolved !== undefined;
        const existing = await getAlias(tenantId, aliasId);
        if (existing && !existing.builtIn) {
            report.leftAlone.push(aliasId);
            continue;
        }
        if (existing) {
            if (existing.readiness === 'not_ready' && present) {
                await updateAlias(tenantId, aliasId, {
                    routes: [{ target: { providerId, providerModelId: target }, enabled: true }],
                    readiness: 'ready',
                    readinessReason: '',
                    updatedAt: now,
                    version: existing.version + 1,
                });
                report.readied.push(aliasId);
            }
            continue;
        }
        await putAlias(newAlias(tenantId, aliasId, spec, providerId, target, present, now));
        (present ? report.created : report.notReady).push(aliasId);
    }

    if (report.created.length || report.readied.length || report.notReady.length || report.leftAlone.length) {
        logger.info('Built-in aliases seeded', { tenantId, providerId, region, ...report });
    }
    return report;
}
