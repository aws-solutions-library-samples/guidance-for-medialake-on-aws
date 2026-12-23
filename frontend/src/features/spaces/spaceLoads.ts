import type { SpaceRegistry } from './registry';
import { registerSpaceStrings } from './strings';
import type { LoadedSpace } from './types';

// One pending load per Space, so React's `use()` sees the same promise on every render. A
// failed load is forgotten, so the next visit tries again.
const loads = new Map<string, Promise<LoadedSpace>>();
// The ids whose code loaded. The place recorder saves a place only for these.
const loaded = new Set<string>();

/** True once the Space's code has loaded in this page. */
export const hasLoadedSpace = (id: string): boolean => loaded.has(id);

// Called with a Space's id when its load ends, well or not.
const watchers = new Set<(id: string) => void>();
const loadEnded = (id: string) => [...watchers].forEach((watch) => watch(id));

/**
 * Resolves true once the Space's code has loaded, false when its load fails or `ms` pass first.
 * Resolves true at once for a Space that has loaded already.
 */
export function whenSpaceLoaded(id: string, ms: number): Promise<boolean> {
  if (loaded.has(id)) return Promise.resolve(true);
  return new Promise((resolve) => {
    const finish = (ok: boolean) => {
      clearTimeout(timer);
      watchers.delete(watch);
      resolve(ok);
    };
    const watch = (ended: string) => {
      if (ended === id) finish(loaded.has(id));
    };
    const timer = setTimeout(() => finish(false), ms);
    watchers.add(watch);
  });
}

export function loadOnce(registry: SpaceRegistry, id: string): Promise<LoadedSpace> {
  let pending = loads.get(id);
  if (!pending) {
    // The Space's strings are in place before anything of it renders.
    pending = registry.load(id).then((space) => {
      registerSpaceStrings(space.manifest.id, space.locales);
      loaded.add(id);
      loadEnded(id);
      return space;
    });
    loads.set(id, pending);
    pending.catch(() => {
      loads.delete(id);
      loadEnded(id);
    });
  }
  return pending;
}

/** Test seam: forget every cached load. */
export function resetSpaceLoads(): void {
  loads.clear();
  loaded.clear();
}
