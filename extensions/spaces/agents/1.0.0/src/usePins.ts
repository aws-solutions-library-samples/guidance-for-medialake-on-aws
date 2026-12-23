/**
 * The pinned sessions: ONE item of the Space's preferences (`pins`), the list of session ids, so
 * pins cost one of the Space's 200 stored items, not one per session.
 *
 * - The item is read-modify-written only after a read that worked. A read that failed is an
 *   error, never "no pins" (the preferences hook's rule), so nothing is written over it.
 * - A write that the server refuses (the Space's item limit, offline) shows a message and leaves
 *   the pins as they were; the cache changes only when the server accepted.
 * - Deleting a session removes its id here (`prune`), next to removing its results tabs item.
 * - Writes go one at a time, each starting from the newest accepted value.
 */
import { useLayoutEffect, useRef } from 'react';
import { useSpacePreference } from '@/features/spaces/preferences';
import { toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { prunePin, readPins, togglePin } from './sessionGroups';

export const PINS_KEY = 'pins';

export interface Pins {
  ids: string[];
  /** The item was read: pinning and pruning may write. */
  ready: boolean;
  /** `known`: the ids of the sessions that exist; pins of any other id are dropped on the way. */
  toggle: (sessionId: string, known?: ReadonlySet<string>) => Promise<void>;
  /** Removes a deleted session's id; no write when it was not pinned or the read failed. */
  prune: (sessionId: string) => Promise<void>;
}

export function usePins(spaceId: string, messages: { full: string; failed: string }): Pins {
  const stored = useSpacePreference<unknown>(spaceId, PINS_KEY);
  const ready = !stored.isLoading && !stored.isError;
  const ids = readPins(stored.value);
  const latest = useRef({ ids, ready, set: stored.set });
  const idsKey = JSON.stringify(ids);
  useLayoutEffect(() => {
    latest.current = { ids, ready, set: stored.set };
    // `ids` is rebuilt every render; its content (`idsKey`) is what matters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idsKey, ready, stored.set]);
  const queue = useRef<Promise<void>>(Promise.resolve());

  const write = (change: (current: string[]) => string[] | null, onRefused?: () => void) => {
    const run = async () => {
      const { ids: current, ready: ok, set } = latest.current;
      if (!ok) return;
      const next = change(current);
      if (next === null) {
        onRefused?.();
        return;
      }
      try {
        await set(next);
        // The hook's cache holds the accepted value now; the next write starts from it.
        latest.current = { ...latest.current, ids: next };
      } catch (error) {
        logger.warn('[Agents] Could not store the pinned sessions', {
          error: String(error),
        });
        toast.error(messages.failed);
      }
    };
    queue.current = queue.current.then(run, run);
    return queue.current;
  };

  return {
    ids,
    ready,
    toggle: (sessionId, known) =>
      write(
        (current) =>
          // An empty `known` means the session list is not loaded: keep every pin then.
          togglePin(
            known && known.size > 0 ? current.filter((id) => known.has(id)) : current,
            sessionId
          ),
        () => toast.error(messages.full)
      ),
    prune: (sessionId) => write((current) => prunePin(current, sessionId)).then(() => undefined),
  };
}
