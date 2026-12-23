/**
 * The `navigate` a shared page receives: it rewrites the page's own address, and nothing else.
 *
 * Console's route file passes the router's `useNavigate({ from })`, and Library passes a
 * function that does the same on its own path, so the pages are typed to neither. A page that
 * must go to another page uses `useNavigate` from `spaceLinks`, which maps the address into
 * the host Space.
 */
import type { HistoryState } from '@tanstack/react-router';

export interface PageNavigateOptions<TSearch> {
  search?: TSearch | ((previous: TSearch) => TSearch);
  state?: (previous: HistoryState) => HistoryState;
  replace?: boolean;
}

export type PageNavigate<TSearch> = (options: PageNavigateOptions<TSearch>) => unknown;
