import { useEffect, useState } from 'react';

/**
 * Load a Spaces module on demand, without a Suspense boundary.
 *
 * `React.lazy` needs a `<Suspense>` around it, and that boundary would also catch every later
 * suspend inside the Spaces screens (a query, a Space's own lazy load), replacing the whole
 * screen with its fallback. Spaces had no such boundary before the flag, so this loads the
 * module in an effect and draws nothing until it is there. Once loaded, it is drawn at once on
 * every later mount. A failed load is thrown during render, so the route's error screen shows
 * it as it would for any failed chunk; the next mount tries again.
 *
 * Create one per module, at module level, so the import runs only when a component that needs
 * it is drawn (with the `spaces` release flag on).
 */
export function lazySpacesModule<M>(load: () => Promise<M>): () => M | null {
  let loaded: M | null = null;
  let pending: Promise<M> | null = null;
  const start = () => {
    pending ??= load().then(
      (m) => {
        loaded = m;
        return m;
      },
      (error: unknown) => {
        pending = null;
        throw error;
      }
    );
    return pending;
  };
  return function useSpacesModule() {
    const [state, setState] = useState<{ mod: M | null; error?: unknown }>(() => ({
      mod: loaded,
    }));
    useEffect(() => {
      if (state.mod || state.error) return;
      let live = true;
      start().then(
        (mod) => live && setState({ mod }),
        (error: unknown) => live && setState({ mod: null, error })
      );
      return () => {
        live = false;
      };
    }, [state]);
    if (state.error) throw state.error;
    return state.mod;
  };
}
