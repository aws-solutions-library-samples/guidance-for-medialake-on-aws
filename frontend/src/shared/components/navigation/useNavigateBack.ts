/**
 * "Back" for an in-page back button: return to wherever the reader came from.
 *
 * A back button wired to a fixed list sends the reader somewhere they may never have
 * been — a canvas opened from an execution, or an asset opened from search, "went back"
 * to the pipeline list or the asset list. Stepping back through history returns them to
 * the page they left, with its state. Only a cold open (a pasted link, a new tab) has no
 * in-app entry behind it; that falls back to `fallback`.
 */
import { useCallback } from 'react';
import { useCanGoBack, useRouter, type NavigateOptions } from '@tanstack/react-router';
import { mapOptions, usePathMap } from './spaceLinks';

export function useNavigateBack(fallback: NavigateOptions): () => void {
  const router = useRouter();
  const map = usePathMap();
  const canGoBack = useCanGoBack();
  return useCallback(() => {
    if (canGoBack) router.history.back();
    else void router.navigate(mapOptions(map, fallback) as NavigateOptions);
    // `fallback` is a literal at every call site; depending on its identity would
    // re-create the handler on every render for no change in behaviour.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canGoBack, router, map]);
}
