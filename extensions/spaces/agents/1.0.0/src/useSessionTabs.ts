/**
 * One session's results tabs: rebuilt from its history, shaped by its stored item.
 *
 * The item is `tabs:<sessionId>` in the Agents Space's preferences (one per session, R 20, 35).
 * Writes go through `compactTabPrefs` and `storedTabPrefs`, so the item never passes the
 * server's size limit.
 *
 * The stored item is never overwritten by a copy that was not built from it:
 * - The page's own copy (`local`) exists only once the item was read with success.
 * - A change made before that (the item is loading, or its read failed) is held, shown on
 *   screen, and replayed on the item once it is read. A read that never succeeds writes nothing.
 * - A write that changes nothing is not sent. Writes go one at a time and the newest waiting
 *   value is sent next, so the last change is the one the server keeps.
 * - A write the server refuses with 409 (the Space's item limit) sets `notSaved`; the strip
 *   keeps working in memory.
 *
 * A tab that appears in the history, or that a later call updates or focuses, becomes the
 * active tab. The first non-empty, ready history is the baseline: tabs already in it keep the
 * stored active tab.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '@/shared/api';
import { useSpacePreference } from '@/features/spaces/preferences';
import { logger } from '@/utils/logger';
import { registerInFlightWork, tenantChangeState } from '@/shared/utils/inFlightWork';
import {
  closeTab,
  compactTabPrefs,
  EMPTY_PREFS,
  openRequest,
  pruneTabPrefs,
  readTabPrefs,
  recordRefine,
  refineAnswer,
  selectTab,
  storedTabPrefs,
  viewOf,
  type HistoryMessage,
  type RefineAnswer,
  type TabPrefs,
  type TabRequest,
  type TabsView,
} from './tabRules';

export const tabsKey = (sessionId: string) => `tabs:${sessionId}`;

let nextId = 0;
/** An id for a tab opened from inside a tab. Unique in this page; stored with the tab. */
const newTabId = () => `tab-${Date.now().toString(36)}-${(nextId++).toString(36)}`;

export interface SessionTabs {
  view: TabsView;
  /** True until the stored item is read. No tab content shows before it: the stored active
   *  tab is not known yet, and showing another would load a tab that is not active. */
  loading: boolean;
  /** The server refused to store the layout (409: too many stored items). */
  notSaved: boolean;
  select: (id: string) => void;
  close: (id: string) => void;
  open: (request: TabRequest, fromTab?: string) => void;
  /** The `results_refine` answer for call `callId`; records the binding when it refines. */
  refine: (args: Record<string, unknown>, callId: string) => RefineAnswer;
}

type Change = (prefs: TabPrefs, view: TabsView) => TabPrefs;
interface Held {
  change: Change;
  keepCall?: string;
}

const same = (a: TabPrefs, b: TabPrefs) => JSON.stringify(a) === JSON.stringify(b);

export function useSessionTabs(
  spaceId: string,
  sessionId: string,
  history: readonly HistoryMessage[],
  historyReady: boolean
): SessionTabs {
  const stored = useSpacePreference<unknown>(spaceId, tabsKey(sessionId));
  const readOk = !stored.isLoading && !stored.isError;
  const [local, setLocal] = useState<TabPrefs | null>(null);
  // Changes held until the item is read. Once the page's copy exists the list is never read
  // again, so it needs no clearing.
  const [held, setHeld] = useState<Held[]>([]);
  const [notSaved, setNotSaved] = useState(false);
  // The tenant changes completed before this view mounted. While a switch runs, or once a later
  // one changed the tenant, this view starts no send (a send already on its way finishes, and
  // the switch waits for it): the value is dropped, never sent under the next tenant's token.
  // A switch that ends without changing the tenant lets saves go on. After a change the view
  // mounts again for the new tenant (the frame is keyed by tenant). The count moves in the
  // store update that carries the new tenant, so that view reads the new count even when it
  // mounts before the switch ends.
  const [mountChanges] = useState(() => tenantChangeState().completed);

  // What the screen shows: the page's copy, or the item (when read) with the held changes on it.
  const prefs = useMemo(() => {
    if (local) return local;
    let p = readOk ? readTabPrefs(stored.value) : EMPTY_PREFS;
    for (const h of held) p = h.change(p, viewOf(history, p));
    return p;
  }, [local, readOk, stored.value, held, history]);
  const view = useMemo(() => viewOf(history, prefs), [history, prefs]);

  const latest = useRef({ prefs, view, history, historyReady, readOk, local, held, stored });
  useLayoutEffect(() => {
    latest.current = { prefs, view, history, historyReady, readOk, local, held, stored };
  });

  /** Prune (against a loaded, non-empty history: an empty one may be a failed restore) and cap. */
  const finalize = useCallback((next: TabPrefs, keepCalls: string[]) => {
    const now = latest.current;
    let out = next;
    if (now.historyReady && now.history.length > 0) {
      out = pruneTabPrefs(out, viewOf(now.history, out), now.history, keepCalls);
    }
    return compactTabPrefs(out);
  }, []);

  // One write at a time; the newest waiting value goes next.
  const writer = useRef<{ waiting: TabPrefs | null; busy: boolean }>({
    waiting: null,
    busy: false,
  });
  const write = useCallback(
    (next: TabPrefs) => {
      const w = writer.current;
      w.waiting = next;
      if (w.busy) return;
      w.busy = true;
      // Registered as in-flight work while it runs: a tenant switch waits for it before the token
      // changes, so a layout of the old tenant is never sent under the new tenant's token.
      let done!: () => void;
      const finished = new Promise<void>((resolve) => (done = resolve));
      const unregister = registerInFlightWork(() => finished);
      void (async () => {
        while (w.waiting) {
          const value = w.waiting;
          w.waiting = null;
          const tenant = tenantChangeState();
          if (tenant.running || tenant.completed !== mountChanges) {
            // A tenant switch runs, or changed the tenant: drop, never send under its token.
            logger.warn('[Agents] Dropped a tab layout write after a tenant switch began');
            continue;
          }
          try {
            await latest.current.stored.set(storedTabPrefs(value) as unknown);
          } catch (error: unknown) {
            if (error instanceof ApiError && error.status === 409) setNotSaved(true);
            logger.warn('[Agents] Could not store the result tabs', { error: String(error) });
          }
        }
        w.busy = false;
        unregister();
        done();
      })();
    },
    [mountChanges]
  );

  const commit = useCallback(
    (base: TabPrefs, next: TabPrefs) => {
      latest.current = {
        ...latest.current,
        prefs: next,
        local: next,
        view: viewOf(latest.current.history, next),
      };
      setLocal(next);
      if (!same(base, next)) write(next);
    },
    [write]
  );

  const update = useCallback(
    (change: Change, keepCall?: string) => {
      const now = latest.current;
      if (now.local === null && !now.readOk) {
        // Not read yet (loading or failed): hold the change and replay it on the item.
        const nextHeld = [...now.held, { change, keepCall }];
        latest.current = { ...now, held: nextHeld };
        setHeld(nextHeld);
        return;
      }
      const next = finalize(change(now.prefs, now.view), keepCall ? [keepCall] : []);
      if (same(now.prefs, next)) return;
      commit(now.prefs, next);
    },
    [finalize, commit]
  );

  // The item was read: replay the held changes on it, once, then write.
  useEffect(() => {
    if (!readOk || local !== null || held.length === 0) return;
    const loaded = readTabPrefs(stored.value);
    let next = loaded;
    for (const h of held) next = h.change(next, viewOf(history, next));
    next = finalize(
      next,
      held.flatMap((h) => (h.keepCall ? [h.keepCall] : []))
    );
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the read (an external result) just arrived; the replay must run once, after it, and before any write
    commit(loaded, next);
  }, [readOk, local, held, stored.value, history, finalize, commit]);

  // Focus a tab when the conversation opens or updates it after the baseline.
  const seen = useRef<Map<string, number> | null>(null);
  useEffect(() => {
    if (!historyReady) return;
    if (seen.current === null && view.all.length === 0) return;
    const counts = new Map(view.all.map((t) => [t.id, t.messageIds.length]));
    const before = seen.current;
    seen.current = counts;
    if (!before) return;
    let changed: string | null = null;
    for (const tab of view.all) {
      if (tab.messageIds.length > (before.get(tab.id) ?? 0)) changed = tab.id;
    }
    if (changed && (view.active?.id !== changed || prefs.closed.includes(changed))) {
      const id = changed;
      update((p, v) => selectTab(p, v, id));
    }
  }, [view, historyReady, prefs.closed, update]);

  return useMemo(
    () => ({
      view,
      loading: local === null && stored.isLoading,
      notSaved,
      select: (id) => update((p, v) => selectTab(p, v, id)),
      close: (id) => update((p, v) => closeTab(p, v, id)),
      open: (request, fromTab) => {
        // Minted once, outside the change: a held change is applied on every render until the
        // item is read, and must give the same tab each time.
        const id = newTabId();
        update((p, v) => openRequest(p, v, request, fromTab, id));
      },
      refine: (args, callId) => {
        const answer = refineAnswer(latest.current.view, args);
        if (answer.refined && answer.tab_id) {
          const tabId = answer.tab_id;
          update((p) => recordRefine(p, callId, tabId), callId);
        }
        return answer;
      },
    }),
    [view, update, local, stored.isLoading, notSaved]
  );
}
