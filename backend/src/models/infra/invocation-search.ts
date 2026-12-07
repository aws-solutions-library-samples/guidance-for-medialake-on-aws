/**
 * Reads the model-invocations fast tier.
 *
 * WHY A SEPARATE READER FROM `search-client.ts`
 * ---------------------------------------------
 * That module searches the model CATALOG — aliases and provider models, a small
 * slowly-changing set. This searches invocation HISTORY: a high-cardinality,
 * time-ordered stream with a different index, a different mapping and a different
 * lifecycle (ISM rolls it over and eventually deletes it). Sharing one module would
 * mean one set of query builders serving two shapes that only coincidentally look
 * alike, and the catalog's `updated_at` sort has no meaning here.
 *
 * WHAT MAKES THIS THE FAST TIER
 * -----------------------------
 * `scope_id` is a keyword and `started_at` is a real date, so "last X for this
 * model" is a term filter plus a sort — tens of milliseconds. The same question
 * against the Iceberg export is an Athena query measured in seconds. Both answer it
 * correctly; only one is acceptable on a page load.
 *
 * WHY THE WINDOW IS RETURNED RATHER THAN ASSUMED
 * ----------------------------------------------
 * ISM deletes indices past `invocations_warm_total_days`, so this tier answers for a
 * bounded window and knows nothing before it. A caller that got an empty page could
 * not otherwise tell "this model has never run" from "it ran, but longer ago than we
 * keep searchable" — and those need opposite next steps. So an empty result carries
 * the window it searched and whether an archive query is available, and the read
 * facade turns that into a signal the UI can show.
 */

import { getClient } from './search-client.js';

/** The read alias. Never an index name: ISM rolls the underlying index over. */
export const INVOCATIONS_READ_ALIAS = 'ml-model-invocations-read';

/** Mirrors `invocations_warm_total_days`; surfaced so callers can say what was searched. */
const DEFAULT_WINDOW_DAYS = 90;

export interface InvocationSearchOptions {
    /** Narrow to one model. The `scope_id` of the conformed contract. */
    scopeId?: string;
    /** Filter by outcome: SUCCEEDED | FAILED | CANCELLED | IN_PROGRESS. */
    status?: string;
    /** Lower bound on `started_at`, ISO-8601. */
    since?: string;
    /** Upper bound on `started_at`, ISO-8601. */
    until?: string;
    pageSize?: number;
    /** Opaque `search_after` cursor from a previous page. */
    cursor?: string;
}

export interface InvocationSearchResult {
    items: Record<string, unknown>[];
    cursor: string | null;
    /** Total matching the filter, for a count the UI can show honestly. */
    total: number;
    /** Days of history this tier can answer for. */
    windowDays: number;
}

function encodeCursor(sortValues: unknown[]): string {
    return Buffer.from(JSON.stringify(sortValues)).toString('base64url');
}

function decodeCursor(cursor: string): unknown[] {
    let parsed: unknown;
    try {
        parsed = JSON.parse(Buffer.from(cursor, 'base64url').toString());
    } catch {
        throw new InvalidInvocationCursorError('not base64url-encoded JSON');
    }
    if (!Array.isArray(parsed)) {
        throw new InvalidInvocationCursorError('must decode to a sort-value array');
    }
    return parsed;
}

/**
 * A cursor that did not survive validation.
 *
 * Its own type so the route can answer 400 rather than 500: the cursor arrives in
 * the query string, so a truncated or hand-edited one is a client mistake, and
 * letting `JSON.parse` throw would render it as a server fault.
 */
export class InvalidInvocationCursorError extends Error {
    constructor(reason: string) {
        super(`invalid cursor: ${reason}`);
        this.name = 'InvalidInvocationCursorError';
    }
}

/**
 * Search invocations for one tenant, newest first.
 *
 * The tenant filter is applied here rather than trusted from the caller, and it is a
 * `filter` clause rather than a `must`: filters are not scored and are cacheable,
 * and nothing about tenancy should influence relevance.
 */
export async function searchInvocations(
    tenantId: string,
    options: InvocationSearchOptions = {},
): Promise<InvocationSearchResult> {
    const client = getClient();
    const pageSize = Math.min(Math.max(options.pageSize ?? 50, 1), 200);

    const filters: Record<string, unknown>[] = [{ term: { tenant_id: tenantId } }];
    if (options.scopeId) filters.push({ term: { scope_id: options.scopeId } });
    if (options.status) filters.push({ term: { status: options.status } });
    if (options.since || options.until) {
        const range: Record<string, string> = {};
        if (options.since) range.gte = options.since;
        if (options.until) range.lte = options.until;
        filters.push({ range: { started_at: range } });
    }

    const body: Record<string, unknown> = {
        query: { bool: { filter: filters } },
        // Newest first, with the invocation id as a stable tiebreaker: two calls can
        // share a millisecond, and without a tiebreaker `search_after` can skip or
        // repeat a row at a page boundary.
        sort: [{ started_at: 'desc' }, { invocation_id: 'asc' }],
        size: pageSize,
        track_total_hits: true,
    };
    if (options.cursor) body.search_after = decodeCursor(options.cursor);

    const response = await client.search({
        index: INVOCATIONS_READ_ALIAS,
        body,
    });

    const hits = (response.body?.hits?.hits ?? []) as {
        _source: Record<string, unknown>;
        sort?: unknown[];
    }[];
    const last = hits[hits.length - 1];

    return {
        items: hits.map((hit) => hit._source),
        // Only when the page was full: a short page is the end, and handing back a
        // cursor there invites a pointless extra round trip that returns nothing.
        cursor: hits.length === pageSize && last?.sort ? encodeCursor(last.sort) : null,
        total:
            typeof response.body?.hits?.total === 'object'
                ? (response.body.hits.total.value as number)
                : ((response.body?.hits?.total as number) ?? hits.length),
        windowDays: DEFAULT_WINDOW_DAYS,
    };
}
