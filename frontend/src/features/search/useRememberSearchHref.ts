/**
 * Remembers the address of the search on screen, for the asset page's "Search Results" crumb.
 *
 * Stored as the search page's own address (`/search?...`), whichever Space draws it: inside
 * Library the address is `/s/library/search?...`, which `unmapHref` turns back. The crumb maps
 * it into the Space it is drawn in.
 */
import { useEffect } from 'react';
import { useLocation } from '@tanstack/react-router';
import { unmapHref, usePathMap } from '@/shared/components/navigation/spaceLinks';
import { setLastSearchHref } from './lastSearchHref';

export function useRememberSearchHref(): void {
  const href = useLocation({ select: (location) => location.href });
  const pathMap = usePathMap();
  useEffect(() => {
    setLastSearchHref(unmapHref(pathMap, href));
  }, [href, pathMap]);
}
