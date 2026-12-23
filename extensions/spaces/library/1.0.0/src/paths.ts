/**
 * Library's addresses, as the shared page components name them (Console's) and as Library
 * serves them. One table: `PathMapProvider` in `index.tsx` applies it to every link, navigate
 * call and address the shared pages draw, so no page edits a path by hand.
 *
 * The same routes are in `space-manifest.json` `handles`, which the resolver reads.
 */
import type { PathMap } from '@/shared/components/navigation/spaceLinks';

export const LIBRARY_BASE = '/s/library';

export const LIBRARY_PATHS: PathMap = [
  { from: '/search', to: `${LIBRARY_BASE}/search` },
  { from: '/assets', to: `${LIBRARY_BASE}/assets` },
  {
    from: '/assets/$assetId',
    to: `${LIBRARY_BASE}/assets/$assetId`,
    reserved: ['duplicate-review'],
  },
  { from: '/collections', to: `${LIBRARY_BASE}/collections` },
  {
    from: '/collections/$collectionId',
    to: `${LIBRARY_BASE}/collections/$collectionId`,
    reserved: ['types', 'orphaned'],
  },
  { from: '/metadata/entities', to: `${LIBRARY_BASE}/entities` },
  {
    from: '/metadata/entities/$entityId',
    to: `${LIBRARY_BASE}/entities/$entityId`,
  },
];

export type LibraryPage =
  | { page: 'search' }
  | { page: 'assets' }
  | { page: 'asset'; id: string }
  | { page: 'collections' }
  | { page: 'collection'; id: string }
  | { page: 'entities' }
  | { page: 'entity'; id: string }
  | { page: 'not-found' };

function decode(segment: string | undefined): string | null {
  if (!segment) return null;
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

/** The page the path below `/s/library/` names. The root is Search. */
export function pageOf(subpath: string): LibraryPage | { page: 'root' } {
  const parts = subpath.split('/').filter(Boolean);
  const [head, rest, ...more] = parts;
  if (parts.length === 0) return { page: 'root' };
  if (more.length > 0) return { page: 'not-found' };
  const id = decode(rest);
  if (rest && id === null) return { page: 'not-found' };
  switch (head?.toLowerCase()) {
    case 'search':
      return rest ? { page: 'not-found' } : { page: 'search' };
    case 'assets':
      return id ? { page: 'asset', id } : { page: 'assets' };
    case 'collections':
      return id ? { page: 'collection', id } : { page: 'collections' };
    case 'entities':
      return id ? { page: 'entity', id } : { page: 'entities' };
    default:
      return { page: 'not-found' };
  }
}
