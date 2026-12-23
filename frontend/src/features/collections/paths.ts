/**
 * The one place that knows where Collections screens live.
 *
 * Navigation entries, tours, breadcrumbs, the command palette, chat context and the dashboard
 * widgets import from here instead of writing `/collections/...` literals, so a route move is
 * a one-file change. React-free on purpose: the palette and the onboarding registry import it.
 */

/** The collections list and tree: the section root, which every Collections screen lives under. */
export const COLLECTIONS_LIST_PATH = '/collections' as const;
/** The route pattern of one collection (the TanStack `to` value). */
export const COLLECTION_DETAIL_ROUTE = '/collections/$collectionId' as const;
/** Collection types administration. */
export const COLLECTION_TYPES_PATH = '/collections/types' as const;
/** The tenant admin view of orphaned collections. */
export const COLLECTIONS_ORPHANED_PATH = '/collections/orphaned' as const;

/** Static pages under `/collections`; any other single segment is a collection id. */
const STATIC_SEGMENTS = ['types', 'orphaned'] as const;

/** Any page of the Collections section. */
export const COLLECTIONS_SECTION_PATTERN = /^\/collections(\/|$)/;
/** Only the list page. */
export const COLLECTIONS_LIST_PATTERN = /^\/collections\/?$/;
/** One collection's own page: not a static page. Group 1 is the id. */
export const COLLECTION_DETAIL_PATTERN = new RegExp(
  `^/collections/(?!(?:${STATIC_SEGMENTS.join('|')})/?$)([^/]+)/?$`
);

/** The path of one collection's page. */
export function collectionDetailPath(collectionId: string): string {
  return `/collections/${encodeURIComponent(collectionId)}`;
}

/** The collection id a pathname shows, or null on any other page. */
export function collectionIdFromPath(pathname: string): string | null {
  const match = COLLECTION_DETAIL_PATTERN.exec(pathname);
  return match ? decodeURIComponent(match[1]) : null;
}
