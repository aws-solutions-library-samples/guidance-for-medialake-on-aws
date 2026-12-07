/**
 * Data Grid — auto-load sentinel for the NON-virtualized body.
 *
 * A zero-height marker after the table; when it scrolls into view the next
 * cursor page is fetched. `rootMargin` fires it before the marker is actually
 * visible, so the list keeps growing ahead of the scroll instead of stalling at
 * the bottom edge.
 *
 * Only for the RAC-table path, where the PAGE scrolls. The virtualized body owns
 * its own scroller and would keep this marker permanently in view (it sits
 * below the fixed-height container), which would auto-fetch every page at once
 * — so that path triggers off the virtualizer's rendered range instead.
 */

import { useEffect, useRef } from 'react';
import { useDataGridContext } from '../context';
import { useAutoLoad } from '../utils/use-auto-load';

/** Start fetching this far before the marker enters the viewport. */
const PREFETCH_MARGIN = '400px';

export function AutoLoadSentinel<TRow>() {
  const { server, infiniteScroll } = useDataGridContext<TRow>();
  const maybeFetch = useAutoLoad(server, infiniteScroll);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const node = ref.current;
    // No observer (older engines, some test environments) → the footer's
    // fallback button remains the way forward rather than nothing happening.
    if (!node || typeof IntersectionObserver === 'undefined') return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) maybeFetch();
      },
      { rootMargin: PREFETCH_MARGIN }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [maybeFetch]);

  return <div ref={ref} aria-hidden="true" data-testid="dg-autoload-sentinel" />;
}
