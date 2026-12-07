/**
 * Query → impression → click emitters.
 *
 * The acceptance criterion is a client-side one: "a query issued in the UI produces one
 * impression record listing the returned row ids and their positions, and a click produces a
 * record joinable to it." The server can build the document but only the client knows what was
 * actually put on screen, in what order, and what was clicked.
 *
 * ## Fire-and-forget, deliberately
 *
 * Nothing here awaits, retries, surfaces an error or blocks a navigation. A failed telemetry
 * write must cost the event and nothing else — the same posture `useRecordSearchHistory` already
 * takes, and the same posture the server takes in `record_telemetry`. A click emitter that
 * awaited a POST before navigating would make analytics a latency tax on every result open.
 *
 * ## The impression id is minted here, not by the server
 *
 * A server-issued id would make the click write depend on the impression write having completed,
 * so a fast click after a slow impression would be unrecordable — exactly the click most worth
 * having. The client mints one per settled search and holds it, so a click is always joinable
 * even if the impression POST failed outright.
 *
 * ## Positions are cumulative across pages
 *
 * The results list is an infinite query, so a row's position is its index in the *flattened*
 * list, not within its page. Getting this wrong silently invalidates every position-based
 * metric downstream — a click on the first row of page 3 would record as position 0 — and
 * nothing about the data would look wrong.
 *
 * ## Reformulation is a chain, and the client is the only thing that can see it
 *
 * "Search effectiveness — lower reformulation is better" compares *consecutive* queries by one
 * person. The server cannot reconstruct that from timestamps, which cannot tell two users
 * searching at once from one user rephrasing. So the impression carries a per-tab
 * `searchSessionId`, a `querySequence` within it, and the `previousQuery` — see
 * {@link searchSessionId}.
 */

import { api } from '@/shared/api';
import { logger } from '@/utils/logger';

/** A row as it was rendered, in flattened order. */
export interface TelemetryRow {
  docId: string;
  position: number;
  documentKind?: string;
}

interface ImpressionPayload {
  kind: 'impression';
  impressionId: string;
  query?: string;
  rows: TelemetryRow[];
  matchedDocuments?: number;
  searchPlan?: unknown;
  /** Query-chain fields — see {@link searchSessionId}. */
  searchSessionId?: string;
  querySequence?: number;
  previousQuery?: string;
  /** What the page searched, and where that came from. */
  scope?: 'assets' | 'entities' | 'all';
  scopeSource?: 'query' | 'url' | 'profile' | 'unavailable';
  /** How this search was reached. */
  transitionOrigin?: SearchTransitionKind;
  /** Rows the client dropped because their kind does not belong on the asset rail. */
  railRowsRemoved?: number;
}

/** Every way the search address can change, for telemetry. */
export type SearchTransitionKind = 'new' | 'edit' | 'refine' | 'replay' | 'profile-change';

interface ClickPayload {
  kind: 'click';
  impressionId: string;
  query?: string;
  docId: string;
  position: number;
  documentKind?: string;
  searchPlan?: unknown;
}

/** Mint an impression id. One per settled search. */
export function newImpressionId(): string {
  // `crypto.randomUUID` is available in every browser this app supports and is stubbed by the
  // determinism setup in visual tests, so a seeded run produces stable ids.
  return crypto.randomUUID();
}

/** Where the per-tab search session id is kept. */
const SESSION_STORAGE_KEY = 'ml.searchSessionId';

/** Fallback for environments with no `sessionStorage` (tests, and a hardened browser). */
let inMemorySessionId: string | undefined;

/**
 * The id linking consecutive searches into one reformulation chain.
 *
 * **Scoped to the browser tab, via `sessionStorage`.** A module-level variable would have been
 * simpler and would start a new chain on every reload — losing precisely the case where someone
 * refreshes and tries different words. `localStorage` would go too far the other way and chain
 * searches across days.
 *
 * **Not reset on a click, and not on an idle timeout.** The client collects; analysis interprets. A
 * consumer that wants "chains ending in a click" or "a 30-minute session" can derive either from
 * `occurred_at` and the click events, whereas a client that had already cut the chain would have
 * thrown that choice away.
 *
 * **It carries no tenant.** An analysis must group by `(tenant_id, search_session_id)`, which it
 * must do for everything else in this stream anyway. The consequence is that switching tenant in
 * one tab continues the id, which is why `querySequence` is documented as an ORDERING key and not
 * a count.
 *
 * Reads and writes are individually guarded: `sessionStorage` access throws outright in some
 * privacy modes, and a telemetry helper must never be the reason a search page fails to render.
 */
export function searchSessionId(): string {
  try {
    const existing = sessionStorage.getItem(SESSION_STORAGE_KEY);
    if (existing) return existing;
    const minted = crypto.randomUUID();
    sessionStorage.setItem(SESSION_STORAGE_KEY, minted);
    return minted;
  } catch {
    inMemorySessionId ??= crypto.randomUUID();
    return inMemorySessionId;
  }
}

/** Reset the per-tab session. Exported for tests, which must not leak a chain between cases. */
export function resetSearchSession(): void {
  inMemorySessionId = undefined;
  try {
    sessionStorage.removeItem(SESSION_STORAGE_KEY);
  } catch {
    // Nothing to clear when storage is unavailable; the in-memory reset above is the whole job.
  }
}

/**
 * Post one event without waiting for it.
 *
 * Failures are logged at `info` and swallowed. `error` would be wrong twice over: the user's
 * search worked, and a telemetry outage would otherwise fill the console on every keystroke-free
 * page load, training everyone to ignore it.
 *
 * **`try`/`catch` AND `.catch()`, because they cover different failures.** `.catch()` handles a
 * rejected request; the `try` handles `api.post` throwing *synchronously* — a misconfigured
 * client, a missing session — which `.catch()` never sees. This is called from an effect and
 * from a click handler, so a synchronous throw would propagate into the render that called it
 * and take down the results page over a bookkeeping write. Belt and braces is the right amount
 * of paranoia for a call that must never be the reason something breaks.
 */
function emit(payload: ImpressionPayload | ClickPayload): void {
  try {
    void api.post('search/telemetry', payload).catch((error: unknown) => {
      logger.info('Recording search telemetry failed', { error, kind: payload.kind });
    });
  } catch (error) {
    logger.info('Recording search telemetry failed', { error, kind: payload.kind });
  }
}

/** Record what was shown, in the order it was shown. */
export function recordImpression(payload: Omit<ImpressionPayload, 'kind'>): void {
  emit({ kind: 'impression', ...payload });
}

/** Record a result open, joinable to its impression by `impressionId`. */
export function recordClick(payload: Omit<ClickPayload, 'kind'>): void {
  emit({ kind: 'click', ...payload });
}
