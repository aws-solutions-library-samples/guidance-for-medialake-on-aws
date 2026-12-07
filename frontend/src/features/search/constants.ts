/**
 * Search request constants.
 *
 * Extracted because `DEFAULT_PAGE_SIZE` was declared TWICE — once in `api/index.ts`
 * as the `useContentSearch` parameter default, once in `store/searchStore.ts` as the
 * persisted preference's initial value. Two literals that must agree, in modules
 * that do not import each other, is a silent drift waiting to happen: raising one
 * and not the other changes nothing observable, because the store's value is the one
 * that reaches the request.
 */

/**
 * Rows requested per page.
 *
 * 50 rather than the previous 24. A merged result set routinely reports far more
 * moments than one page holds — 143 contributors collapsing to 118 moments while 24
 * rows rendered — and the first screenful is what a reader judges the search on, so
 * a short first page reads as "the search found little" rather than "the page ended".
 * The rest arrives by infinite scroll (`useInfiniteScrollTrigger` in
 * `VirtualCardGrid`), so this is the size of the FIRST bite, not a cap on results.
 *
 * Bounded by the server at 100 (`_MAX_PAGE_SIZE` in
 * `backend/src/search/api/routes/content_search.py`); values above that are rejected
 * as a validation error, not silently clamped. Raising this is not free — `POST
 * /search` is the most expensive read in the product (msearch fan-out, RRF fusion, a
 * diversity pass, optionally a cross-encoder rerank), and every row on the first page
 * is also a card the grid must render before the user has scrolled anywhere.
 */
export const DEFAULT_PAGE_SIZE = 50;
