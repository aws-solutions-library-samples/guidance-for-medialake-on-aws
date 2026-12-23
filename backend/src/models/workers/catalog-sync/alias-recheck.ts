/**
 * Re-check the aliases a catalog change touched and tell the owners.
 *
 * A sync that removes or deprecates a model, or changes what it takes, changes the
 * verdict of every prompt and node that reaches that model through an alias. After
 * the sync writes its rows, the aliases whose enabled routes point at a changed model
 * are fit-checked against their followers, and an `AliasFitChanged` event names what
 * became `cannot_run` with the owners to tell: the alias's creator and each follower
 * prompt's owner. The Notifications service's models bridge turns that into a bell
 * for each of them. Nothing here fails the sync: the catalog is already written.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { checkAliasFollowers, type AliasFitCheck, type FollowerVerdict } from '../../application/alias-fit-check.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import type { Alias } from '../../domain/models.js';
import { listAliases } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { fetchAliasFollowers } from '../../infra/prompt-resolver.js';

const logger = new Logger({ serviceName: 'models-catalog-sync' });

export interface AliasFitChangedEvent {
    source: string;
    detailType: 'AliasFitChanged';
    schemaVersion: string;
    tenantId: string;
    timestamp: string;
    aliasId: string;
    aliasDisplayName: string;
    /** Why the check ran: the provider models whose status or shape changed. */
    changedModels: string[];
    cannotRun: {
        kind: FollowerVerdict['kind'];
        promptId: string;
        promptVersion?: string | null;
        pipelineId?: string;
        nodeId?: string;
        pipelineName?: string;
        reason: string;
    }[];
    /** Who to tell: the alias's creator and every affected prompt's owner. */
    ownerUserIds: string[];
    checkedAt: string;
}

/** The aliases of `tenantId` with an enabled route on one of `changedModelIds`. */
export async function aliasesTouchedBy(tenantId: string, changedModelIds: Set<string>): Promise<Alias[]> {
    const touched: Alias[] = [];
    let cursor: string | undefined;
    do {
        const page = await listAliases(tenantId, 200, cursor);
        for (const alias of page.items) {
            if (
                alias.routes.some(
                    (r) => r.enabled !== false && changedModelIds.has(r.target.providerModelId),
                )
            ) {
                touched.push(alias);
            }
        }
        cursor = page.cursor ?? undefined;
    } while (cursor);
    return touched;
}

function cannotRunOf(check: AliasFitCheck): AliasFitChangedEvent['cannotRun'] {
    const out: AliasFitChangedEvent['cannotRun'] = [];
    for (const verdict of check.verdicts) {
        const failing = verdict.routes.filter((r) => r.verdict === 'cannot_run');
        if (!failing.length) continue;
        out.push({
            kind: verdict.kind,
            promptId: verdict.promptId,
            promptVersion: verdict.promptVersion,
            pipelineId: verdict.pipelineId,
            nodeId: verdict.nodeId,
            pipelineName: verdict.pipelineName,
            reason: failing.map((r) => `${r.providerId}/${r.providerModelId}: ${r.reason ?? 'cannot run'}`).join('; '),
        });
    }
    return out;
}

/**
 * Run the follower check for every alias a sync touched and publish what became
 * `cannot_run`. Returns the number of events published.
 */
export async function recheckAliasesAfterSync(
    tenantId: string,
    changedModelIds: Set<string>,
    deps: {
        touched?: typeof aliasesTouchedBy;
        check?: typeof checkAliasFollowers;
        publish?: (event: AliasFitChangedEvent) => Promise<void>;
        followers?: typeof fetchAliasFollowers;
    } = {},
): Promise<number> {
    if (!changedModelIds.size) return 0;
    const aliases = await (deps.touched ?? aliasesTouchedBy)(tenantId, changedModelIds);
    let published = 0;
    for (const alias of aliases) {
        try {
            const check = await (deps.check ?? checkAliasFollowers)(alias);
            const cannotRun = cannotRunOf(check);
            if (!cannotRun.length) continue;
            const owners = new Set<string>();
            if (alias.createdBy && alias.createdBy !== 'system') owners.add(alias.createdBy);
            const failing = new Set(cannotRun.map((c) => c.promptId));
            const followers = await (deps.followers ?? fetchAliasFollowers)(alias.aliasId, tenantId);
            for (const prompt of followers.prompts) {
                if (failing.has(prompt.promptId) && prompt.owner) owners.add(prompt.owner);
            }
            const event: AliasFitChangedEvent = {
                source: EVENT_SOURCE,
                detailType: 'AliasFitChanged',
                schemaVersion: SCHEMA_VERSION,
                tenantId,
                timestamp: check.checkedAt,
                aliasId: alias.aliasId,
                aliasDisplayName: alias.displayName,
                changedModels: [...changedModelIds].filter((id) =>
                    alias.routes.some((r) => r.target.providerModelId === id),
                ),
                cannotRun,
                ownerUserIds: [...owners],
                checkedAt: check.checkedAt,
            };
            await (deps.publish ?? ((e) => publishEvent(e as never)))(event);
            published += 1;
        } catch (error) {
            logger.error('Alias re-check after sync failed', {
                aliasId: alias.aliasId,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }
    return published;
}
