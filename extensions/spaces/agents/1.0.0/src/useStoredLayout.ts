/**
 * The Agents layout kept in this browser, for this user and tenant (`layoutPrefs.ts`).
 *
 * `update(patch, persist)`: a drag changes the width on every move with `persist` false and keeps
 * it once at the end. A change of user or tenant reads that person's layout at once, in the same
 * render, so one person's widths are never drawn for another.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { loadLayout, saveLayout, type StoredLayout } from './layoutPrefs';

export function useStoredLayout(key: string) {
  const [state, setState] = useState(() => ({ key, layout: loadLayout(key, window.innerWidth) }));
  let layout = state.layout;
  if (state.key !== key) {
    // Adjusting state while rendering, the documented way to reset it for a new key.
    const fresh = { key, layout: loadLayout(key, window.innerWidth) };
    setState(fresh);
    layout = fresh.layout;
  }

  // What the last update left, for a second update in the same event (no render between them).
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
  }, [state]);

  const update = useCallback(
    (patch: Partial<StoredLayout>, persist: boolean) => {
      const base =
        latest.current.key === key ? latest.current.layout : loadLayout(key, window.innerWidth);
      const next = { key, layout: { ...base, ...patch } };
      latest.current = next;
      setState(next);
      if (persist) saveLayout(key, next.layout);
    },
    [key]
  );
  return [layout, update] as const;
}
