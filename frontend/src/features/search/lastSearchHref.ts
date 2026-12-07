/**
 * The address of the search the reader last had on screen.
 *
 * The asset page's "Search Results" breadcrumb links back to it. A bare `/search` is an
 * empty results page, so following that crumb lost the query, the filters and the sort.
 * Kept in sessionStorage so a reload of the asset page still knows the way back, and
 * scoped to the tab so two tabs with different searches do not overwrite each other.
 */
const KEY = 'medialake:last-search-href';

export function setLastSearchHref(href: string): void {
  // While a navigation away from search is in flight, the search page still renders but
  // the router location already names the destination. Recording that would replace the
  // search with, say, the asset being opened.
  if (!isSearchHref(href)) return;
  try {
    sessionStorage.setItem(KEY, href);
  } catch {
    // Storage disabled or full: the crumb falls back to `/search`.
  }
}

export function getLastSearchHref(): string | null {
  try {
    const href = sessionStorage.getItem(KEY);
    // Only an in-app search address; anything else is ignored rather than followed.
    return href && isSearchHref(href) ? href : null;
  } catch {
    return null;
  }
}

function isSearchHref(href: string): boolean {
  return href === '/search' || href.startsWith('/search?') || href.startsWith('/search#');
}
