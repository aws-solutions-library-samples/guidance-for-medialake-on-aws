/**
 * GET /models/invocations — the tiered read facade for invocation history.
 *
 * WHY THIS IS THE ONLY INVOCATION READ
 * ------------------------------------
 * It replaced /models/usage/invocations, which read the domain's DynamoDB rows directly
 * and was bounded by the hot table's TTL — a storage decision rather than an answer to
 * any question a user asked. "Show me what this model has been doing" does not stop
 * being reasonable on day eight.
 *
 * Those rows are now this endpoint's FIRST RUNG rather than a separate route, so
 * read-your-write survives: a caller sees the invocation it just made. Two endpoints
 * answering one question is two things to keep in step, and they had already diverged on
 * what an empty answer means.
 *
 * Behind the hot rung are the OBSERVABILITY tiers: OpenSearch for the recent
 * window, with the Iceberg export behind it. It is the endpoint the UI's
 * invocations view uses.
 *
 * THE TIER SIGNAL, AND WHY IT IS IN THE RESPONSE
 * ---------------------------------------------
 * The fast tier answers for a bounded window — ISM eventually deletes its indices.
 * An empty page from it is therefore ambiguous in a way that matters: it can mean
 * "this model has never run" or "it ran, but longer ago than we keep searchable",
 * and those need opposite next steps from the person reading the screen.
 *
 * So every response says which tier answered:
 *
 *   { items: [...], searchedTier: "recent", window: "30d", coldQueryAvailable: true }
 *
 * and an empty recent result with `coldQueryAvailable` lets the UI say "nothing in
 * the last 30 days — searching long-term storage…" rather than the flat, wrong
 * "no invocations". The alternative — silently querying the archive on every empty
 * page — would make the common case pay Athena latency to confirm a negative.
 *
 * The archive query is therefore a DELIBERATE second request (`tier=archive`), which
 * is what keeps the interactive path fast while still making the whole history
 * reachable.
 */

import type { RouteHandler } from '../router.js';
import { errorResponse, paginatedResponse } from '@medialake/utilities';
import { searchInvocations } from '../../infra/invocation-search.js';
import {
    readArchive,
    ArchiveReaderNotConfiguredError,
    archiveReaderConfigured,
} from '../../infra/archive-reader.js';
import { listInvocationsPage } from '../../infra/invocation-repository.js';
import { renderKnownError } from '../http/render-error.js';
import { fromConformedRow, fromStoredRecord } from '../invocation-rows.js';

/** Matches the agents and models list routes, so the three do not disagree. */
const DEFAULT_LIMIT = 50;

/**
 * This domain's stored status onto the conformed vocabulary.
 *
 * The hot rung returns the domain's OWN rows, so without this the same invocation reads
 * "success" on the default tier and "SUCCEEDED" on the two below it. A caller filtering on
 * status then silently matches nothing on the rung it lands on first — and the whole point
 * of the ladder is that a user moves between rungs.
 *
 * Mirrors shared_utilities.invocation.InvocationStatus, which is what the projector maps
 * these same records onto for the deeper tiers.
 */
const CONFORMED_STATUS: Record<string, string> = {
    success: 'SUCCEEDED',
    succeeded: 'SUCCEEDED',
    error: 'FAILED',
    failed: 'FAILED',
    timeout: 'FAILED',
    cancelled: 'CANCELLED',
    in_progress: 'IN_PROGRESS',
    running: 'IN_PROGRESS',
};

/**
 * Unknown values pass through UPPERCASED rather than being dropped: a status no reader
 * recognises is still better than a missing one, and dropping it would hide the row from
 * every status filter while it still counted in totals.
 */
function conformStatus(status: unknown): unknown {
    if (typeof status !== 'string' || status === '') return status;
    return CONFORMED_STATUS[status.toLowerCase()] ?? status.toUpperCase();
}

const MAX_LIMIT = 200;

/** Which tier answered. Part of the response contract, not a debug field. */
export type SearchedTier = 'hot' | 'recent' | 'archive';

/**
 * Requested tier, cheapest first.
 *
 * `hot` is the default and reads the domain's own DynamoDB rows: instant and strongly
 * consistent, so a caller sees the invocation it just made. That read-your-write property
 * is why this rung exists at all — the searchable tier refreshes every 5s, and a list that
 * omitted the call you just watched happen reads as a bug however fast it is.
 *
 * Each deeper rung is opt-in precisely so nobody pays for it by accident.
 */
const TIERS: SearchedTier[] = ['hot', 'recent', 'archive'];

export const listInvocationHistory: RouteHandler = async (event, ctx) => {
    const query = event.queryStringParameters ?? {};

    let limit = DEFAULT_LIMIT;
    const rawLimit = query.limit;
    if (rawLimit !== undefined && rawLimit !== null && rawLimit !== '') {
        // Rejected rather than clamped, matching the sibling routes: a caller that
        // asked for 500 and silently got 200 would read the short page as "there
        // are only 200 records".
        const parsed = Number(rawLimit);
        if (!Number.isInteger(parsed) || parsed < 1 || parsed > MAX_LIMIT) {
            return errorResponse(
                400,
                'VALIDATION_ERROR',
                `limit must be an integer between 1 and ${MAX_LIMIT}`,
            );
        }
        limit = parsed;
    }

    const tier = (query.tier || 'hot') as SearchedTier;
    if (!TIERS.includes(tier)) {
        return errorResponse(
            400,
            'VALIDATION_ERROR',
            `tier must be one of ${TIERS.join(', ')}`,
        );
    }

    if (tier === 'hot') {
        // The domain's own rows, straight out of DynamoDB. Cursor-paginated, unlike the
        // deeper rungs: this index IS ordered, so a resume token is stable and cheap —
        // which is not true of OpenSearch deep paging or of Athena, which has no resume
        // token at all.
        const page = await listInvocationsPage(ctx.tenantId, {
            limit,
            cursor: query.cursor || undefined,
        });
        // Status conformed on the way out, so all three rungs speak one vocabulary.
        // Flattened onto the one row shape every tier returns, and status conformed, so
        // all three rungs speak one vocabulary AND one shape.
        const conformed = page.items.map((item) => {
            const row = fromStoredRecord(item);
            return { ...row, status: String(conformStatus(row.status)) };
        });
        return paginatedResponse(conformed, {
            nextCursor: page.cursor ?? null,
            pageSize: limit,
            meta: {
                searchedTier: 'hot' satisfies SearchedTier,
                // The TTL bounds this rung, and it is a deploy-config value rather than a
                // constant here, so the window is reported as unknown rather than
                // asserted wrongly. The notice only shows a window when it has one.
                window: process.env.INVOCATION_HOT_WINDOW || 'recent',
                recentQueryAvailable: true,
                coldQueryAvailable: archiveReaderConfigured(),
            },
        });
    }

    if (tier === 'archive') {
        // A distinct, explicit branch rather than an automatic fallback folded into
        // the recent query, so the cost and latency difference is as visible in the
        // code as it is to the caller.
        try {
            const archive = await readArchive({
                tenantId: ctx.tenantId,
                modelId: query.modelId || undefined,
                status: query.status || undefined,
                since: query.since || undefined,
                until: query.until || undefined,
                limit,
            });
            return paginatedResponse(archive.items.map(fromConformedRow), {
                // Athena has no stable resume token, and emulating one with OFFSET
                // re-scans everything before it. A caller who needs more narrows the
                // window instead.
                nextCursor: null,
                pageSize: limit,
                meta: {
                    searchedTier: archive.searchedTier,
                    // The archive answers for all retained history, so there is no
                    // window to report and nothing further behind it.
                    window: 'all',
                    coldQueryAvailable: false,
                },
            });
        } catch (error) {
            if (error instanceof ArchiveReaderNotConfiguredError) {
                // Honest about the environment rather than returning an empty page,
                // which would claim the history does not exist.
                return errorResponse(
                    501,
                    'NOT_IMPLEMENTED',
                    'archive tier queries are not enabled in this environment',
                );
            }
            throw error;
        }
    }

    let page;
    try {
        page = await searchInvocations(ctx.tenantId, {
            scopeId: query.modelId || undefined,
            status: query.status || undefined,
            since: query.since || undefined,
            until: query.until || undefined,
            pageSize: limit,
            cursor: query.cursor || undefined,
        });
    } catch (error) {
        // The cursor is client-supplied, so a malformed one is a 400. Everything
        // else propagates: swallowing it would turn a cluster outage into a tidy
        // empty page and hide it from every alarm — and an empty page is exactly
        // what this endpoint uses to mean "look in the archive", so a silent
        // failure here would actively mislead.
        const rendered = renderKnownError(error);
        if (rendered) return rendered;
        throw error;
    }

    const window = `${page.windowDays}d`;
    return paginatedResponse(page.items.map(fromConformedRow), {
        nextCursor: page.cursor,
        pageSize: limit,
        // The tier signal. Present on EVERY response, not only empty ones: a caller
        // that has to infer which tier answered from whether the list is empty is a
        // caller that will get it wrong.
        meta: {
            searchedTier: 'recent' satisfies SearchedTier,
            window,
            total: page.total,
            // True when the archive could hold older matches. The UI uses this to
            // decide whether "searching long-term storage…" is an honest thing to
            // offer, rather than offering it unconditionally and finding nothing.
            coldQueryAvailable: page.items.length === 0,
        },
    });
};
