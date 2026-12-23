/**
 * The collection the detail route is showing, read from the address bar. Inside a Space that
 * re-hosts the pages (Library) the address is the Space's, so it is mapped back to the page's
 * own (`/s/library/collections/c1` -> `/collections/c1`) before it is read.
 */
import { useRouterState } from '@tanstack/react-router';
import { unmapHref, usePathMap } from '@/shared/components/navigation/spaceLinks';
import { collectionIdFromPath } from './paths';

export function useSelectedCollectionId(): string | null {
  const pathMap = usePathMap();
  const pathname = unmapHref(pathMap, useRouterState({ select: (s) => s.location.pathname }));
  return collectionIdFromPath(pathname);
}
