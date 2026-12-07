/**
 * useLiveSessions — decides which chat sessions keep a live runtime mounted.
 *
 * Each live session owns its own runtime and message repository, so a run that
 * is still streaming keeps writing into ITS OWN transcript after the user has
 * switched away. That only works while the session stays mounted, so the
 * retention rules are:
 *
 *   1. The active session is always live (it is on screen).
 *   2. A session with a run in flight is always live — this is the rule that
 *      lets a background run finish. It is unbounded on purpose: dropping a
 *      streaming session to honour a size cap would lose the answer, which is
 *      the whole bug this exists to fix.
 *   3. Remaining capacity is filled with the most recently viewed sessions, so
 *      switching away and back is instant and does not discard local state.
 *
 * Evicting a session unmounts its runtime and discards its in-memory
 * transcript; re-opening it reloads from the server. That is acceptable for
 * idle sessions (the server is the source of truth) and never happens to a
 * streaming one.
 */
import { useCallback, useMemo, useState } from 'react';

/**
 * How many idle sessions to keep warm, including the active one. Sessions with
 * a run in flight are retained on top of this and are not counted against it.
 */
export const MAX_WARM_SESSIONS = 4;

export interface LiveSessions {
  /** Session ids that should currently have a runtime mounted. */
  liveSessionIds: readonly string[];
  /** Reports a session's run starting or ending, pinning it while in flight. */
  setSessionRunning: (sessionId: string, running: boolean) => void;
}

export function useLiveSessions(activeSessionId: string | null): LiveSessions {
  // Sessions with a run in flight. Pinned regardless of recency.
  const [runningSessionIds, setRunningSessionIds] = useState<ReadonlySet<string>>(
    () => new Set<string>()
  );
  // Most-recently-viewed first. Derived from the active session, so it is
  // adjusted during render rather than in an effect: React discards the
  // in-progress render and re-runs it immediately, with no extra commit.
  const [recent, setRecent] = useState<{
    activeSessionId: string | null;
    ids: readonly string[];
  }>(() => ({ activeSessionId, ids: activeSessionId ? [activeSessionId] : [] }));

  if (recent.activeSessionId !== activeSessionId) {
    setRecent((prev) => ({
      activeSessionId,
      ids: activeSessionId
        ? [activeSessionId, ...prev.ids.filter((id) => id !== activeSessionId)]
        : prev.ids,
    }));
  }
  const recentSessionIds = recent.ids;

  const setSessionRunning = useCallback((sessionId: string, running: boolean) => {
    setRunningSessionIds((prev) => {
      if (prev.has(sessionId) === running) return prev;
      const next = new Set(prev);
      if (running) next.add(sessionId);
      else next.delete(sessionId);
      return next;
    });
  }, []);

  const liveSessionIds = useMemo(() => {
    // Pinned: on screen, or mid-run and must be allowed to finish.
    const pinned = new Set<string>();
    if (activeSessionId) pinned.add(activeSessionId);
    for (const id of runningSessionIds) pinned.add(id);

    const live = [...pinned];
    // Fill the remaining warm slots with recently viewed sessions. A large
    // pinned set (many concurrent runs) can exceed the cap; that is intended.
    const capacity = Math.max(MAX_WARM_SESSIONS, pinned.size);
    for (const id of recentSessionIds) {
      if (live.length >= capacity) break;
      if (!pinned.has(id)) live.push(id);
    }
    return live;
  }, [activeSessionId, runningSessionIds, recentSessionIds]);

  return { liveSessionIds, setSessionRunning };
}
