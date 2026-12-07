/**
 * Names for entity ids the UI has seen (entity lens, plan E.3).
 *
 * The `#` token is CANONICAL on the wire — `#person:entity-083b00f1-…` — because the id
 * is what the server filters on and the only thing that survives a rename. But the id is
 * unreadable, and it leaked into three places at once: the search box after a pick, the
 * "Results for" heading, and the filter chip. Seen live: a reader picked "Hugo Lindqvist"
 * from a menu and was shown a UUID in return.
 *
 * Every surface that renders an entity id looks its name up here. The cache is fed by
 * whatever has seen the entity — the picker, the rail, the pivot — and PERSISTED, because
 * a deep link or a reload arrives carrying only the id; without persistence the heading
 * would read as a UUID exactly on the paths a shared link takes. Small, string-to-string,
 * and bounded by eviction so it cannot grow without limit.
 */
import { create } from 'zustand';
import { persist } from 'zustand/middleware';

import { nameKey } from './nameNormalization';

const MAX_ENTRIES = 500;

interface EntityNameStore {
  names: Record<string, string>;
  remember: (entries: { id: string; name: string }[]) => void;
}

const useEntityNameStore = create<EntityNameStore>()(
  persist(
    (set) => ({
      names: {},
      remember: (entries) =>
        set((state) => {
          const next = { ...state.names };
          for (const { id, name } of entries) if (id && name) next[id] = name;
          const keys = Object.keys(next);
          if (keys.length > MAX_ENTRIES) {
            for (const key of keys.slice(0, keys.length - MAX_ENTRIES)) delete next[key];
          }
          return { names: next };
        }),
    }),
    { name: 'search-entity-names' }
  )
);

/** Remember names for ids, from any surface that has resolved them. */
export const rememberEntityNames = (entries: { id: string; name: string }[]): void =>
  useEntityNameStore.getState().remember(entries);

/** The known name for an id, or `undefined`. Non-reactive; for one-off formatting. */
export const entityNameFor = (id: string): string | undefined =>
  useEntityNameStore.getState().names[id];

/**
 * The id for a known name, or `undefined`. Case-insensitive and initials-insensitive
 * (`rt kessler` finds `R.T. Kessler`), the same rule search and identity resolution apply.
 */
export const entityIdForName = (name: string): string | undefined => {
  const wanted = nameKey(name);
  for (const [id, known] of Object.entries(useEntityNameStore.getState().names)) {
    if (nameKey(known) === wanted) return id;
  }
  return undefined;
};

/** Reactive lookup for components. */
export const useEntityNames = (): Record<string, string> => useEntityNameStore((s) => s.names);

/**
 * Render a query string for display, replacing `#type:id` tokens with `#type:Name`.
 *
 * Display only — the address and the request keep the id. An id with no known name is
 * left as-is rather than hidden, so the reader can still see that a filter applies.
 */
export function displayQuery(query: string, names: Record<string, string>): string {
  return query.replace(/#([A-Za-z0-9_.-]+):(entity-[A-Za-z0-9-]+)/g, (whole, type, id) => {
    const name = names[id];
    return name ? `#${type}:${quoteIfNeeded(name)}` : whole;
  });
}

function quoteIfNeeded(name: string): string {
  return /[\s:"]/.test(name) ? `"${name.replace(/"/g, '\\"')}"` : name;
}
