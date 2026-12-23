/**
 * Fit-check everything that follows an alias against its routes.
 *
 * Re-pointing an alias changes the model every prompt that recommends it and every
 * node bound through it will run on. Before the change is saved, each follower's
 * latest version is compiled (no render of substance: an empty variable set is
 * enough to learn what the prompt NEEDS) and classified against EVERY enabled route
 * of the new alias with the same gates and fit check an invocation runs. The
 * verdicts go back to the alias editor, which confirms what becomes `cannot run`;
 * saving without the check is allowed and recorded (`fitCheckSkippedBy/At`).
 *
 * The spec sketches this as an async job with progress. It runs synchronously here,
 * bounded: the shipped catalogs have a dozen prompts and a few hundred bindings at
 * most, each check is a compile and a pure classification, and a synchronous
 * answer is what lets the editor confirm before the save rather than after it.
 * Followers past the cap are reported as `unchecked` with the count, never
 * silently skipped.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { Alias, ResolvedModel } from '../domain/models.js';
import { hydratePointer } from '../domain/catalog-resolver.js';
import { buildDestinationProfile, checkCostGate, checkNeedsGate, GateError, maxPassCount } from '../domain/destination-profile.js';
import { checkFit, countSuppliedMedia, type FitVerdict } from '../domain/prompt-fit.js';
import type { CompileResult } from '../domain/prompt-ir.js';
import { fetchAliasFollowers, resolvePrompt, type AliasFollowers } from '../infra/prompt-resolver.js';

const logger = new Logger({ serviceName: 'models-alias-fit-check' });

/** Followers compiled per check; the rest are reported `unchecked`. */
export const FOLLOWER_CAP = 50;

export interface FollowerVerdict {
    kind: 'prompt' | 'binding';
    promptId: string;
    promptVersion?: string | null;
    /** The binding's pipeline and node, for a `binding` follower. */
    pipelineId?: string;
    nodeId?: string;
    pipelineName?: string;
    /** One entry per enabled route of the alias. */
    routes: {
        providerId: string;
        providerModelId: string;
        verdict: FitVerdict | 'unchecked';
        reason?: string;
        adaptations: string[];
    }[];
}

export interface AliasFitCheck {
    checkedAt: string;
    followers: number;
    checked: number;
    /** Followers past the cap, reported rather than skipped. */
    unchecked: number;
    cannotRun: number;
    verdicts: FollowerVerdict[];
}

type Compile = (promptRef: Parameters<typeof resolvePrompt>[0], tenantId: string) => Promise<CompileResult>;

export interface AliasFitCheckDeps {
    followers?: (aliasId: string, tenantId: string) => Promise<AliasFollowers>;
    compile?: Compile;
    hydrate?: (route: Alias['routes'][number], tenantId: string) => Promise<ResolvedModel>;
}

function classify(compiled: CompileResult, model: ResolvedModel): FollowerVerdict['routes'][number] {
    const base = { providerId: model.providerId, providerModelId: model.providerModelId };
    try {
        checkNeedsGate(compiled.needs, buildDestinationProfile(model));
        checkCostGate(compiled.needs.passCount);
    } catch (error) {
        if (!(error instanceof GateError)) throw error;
        return { ...base, verdict: 'cannot_run', reason: error.message, adaptations: [] };
    }
    const fit = checkFit(compiled, model, {
        maxPassCount: maxPassCount(),
        suppliedMediaByPurpose: countSuppliedMedia(compiled),
        recommendedFamily: null,
    });
    return {
        ...base,
        verdict: fit.verdict,
        ...(fit.reason ? { reason: fit.reason } : {}),
        adaptations: fit.adaptations.filter((a) => a.shown).map((a) => a.message),
    };
}

/**
 * Run the check for `alias` as it WOULD be after the change (its new routes), for
 * the tenant's followers of `alias.aliasId`.
 */
export async function checkAliasFollowers(
    alias: Pick<Alias, 'aliasId' | 'routes' | 'tenantId'>,
    deps: AliasFitCheckDeps = {},
): Promise<AliasFitCheck> {
    const followers = await (deps.followers ?? fetchAliasFollowers)(alias.aliasId, alias.tenantId);
    const compile = deps.compile ?? ((ref, tenantId) => resolvePrompt(ref, tenantId));
    const hydrate =
        deps.hydrate ??
        ((route, tenantId) =>
            hydratePointer(
                route.target,
                { tenantId, userId: 'system', correlationId: `alias-fit-${alias.aliasId}` },
                { kind: 'direct' },
            ));

    const enabledRoutes = alias.routes.filter((r) => r.enabled !== false);
    const models: ResolvedModel[] = [];
    for (const route of enabledRoutes) {
        try {
            models.push(await hydrate(route, alias.tenantId));
        } catch (error) {
            logger.warn('Alias route could not be resolved for the fit check', {
                aliasId: alias.aliasId,
                route: `${route.target.providerId}/${route.target.providerModelId}`,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }

    const all: { kind: FollowerVerdict['kind']; ref: { promptId: string; range?: string; label?: string; version?: string }; meta: Partial<FollowerVerdict> }[] = [
        ...followers.prompts.map((p) => ({ kind: 'prompt' as const, ref: { promptId: p.promptId }, meta: { promptVersion: p.version } })),
        ...followers.bindings.map((b) => ({
            kind: 'binding' as const,
            ref: {
                promptId: b.promptId,
                ...(b.version ? { version: b.version } : b.label ? { label: b.label } : b.range ? { range: b.range } : {}),
            },
            meta: { pipelineId: b.pipelineId, nodeId: b.nodeId, pipelineName: b.pipelineName },
        })),
    ];

    const verdicts: FollowerVerdict[] = [];
    let cannotRun = 0;
    for (const [index, follower] of all.entries()) {
        if (index >= FOLLOWER_CAP) {
            verdicts.push({
                kind: follower.kind,
                promptId: follower.ref.promptId,
                ...follower.meta,
                routes: models.map((m) => ({ providerId: m.providerId, providerModelId: m.providerModelId, verdict: 'unchecked', adaptations: [] })),
            });
            continue;
        }
        let compiled: CompileResult;
        try {
            compiled = await compile({ type: 'prompt_service', promptRef: follower.ref, variables: {} }, alias.tenantId);
        } catch (error) {
            verdicts.push({
                kind: follower.kind,
                promptId: follower.ref.promptId,
                ...follower.meta,
                routes: models.map((m) => ({
                    providerId: m.providerId,
                    providerModelId: m.providerModelId,
                    verdict: 'unchecked',
                    reason: `could not compile: ${error instanceof Error ? error.message : String(error)}`,
                    adaptations: [],
                })),
            });
            continue;
        }
        const routes = models.map((m) => classify(compiled, m));
        if (routes.some((r) => r.verdict === 'cannot_run')) cannotRun += 1;
        verdicts.push({
            kind: follower.kind,
            promptId: compiled.promptId,
            promptVersion: compiled.version ?? follower.meta.promptVersion ?? null,
            ...follower.meta,
            routes,
        });
    }

    return {
        checkedAt: new Date().toISOString(),
        followers: all.length,
        checked: Math.min(all.length, FOLLOWER_CAP),
        unchecked: Math.max(0, all.length - FOLLOWER_CAP),
        cannotRun,
        verdicts,
    };
}
