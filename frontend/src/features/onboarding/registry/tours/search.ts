/**
 * "Search" — the global search bar and the results page it leads to.
 *
 * The bar lives in the top bar on every page; the results, filters, sort and save
 * controls live on `/search`. Scope and profile pickers only render when the
 * deployment offers a choice, and Save only once there is a query, so those steps
 * are optional. Opening Filters is interactive: the tour waits for the dialog the
 * sliders button opens, then lets the user try a facet inside it.
 */

import type { TourDefinition } from '../../engine/types';

const SEARCH_PAGE = /^\/search\/?$/;

export const searchTour: TourDefinition = {
  id: 'search',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/search(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Asset'),
  helpChapter: '13-search',
  steps: [
    {
      id: 'bar',
      route: '/search',
      routeMatch: SEARCH_PAGE,
      target: 'search',
      placement: 'bottom',
    },
    {
      id: 'scope',
      target: 'search-scope',
      placement: 'bottom',
      optional: true,
    },
    {
      id: 'profile',
      target: 'search-profile',
      placement: 'bottom',
      optional: true,
    },
    {
      id: 'open-filters',
      target: 'search',
      placement: 'bottom',
      interactive: true,
      advanceOn: { type: 'element', anchor: 'search-filters' },
    },
    {
      id: 'filters',
      target: 'search-facets',
      placement: 'auto',
      interactive: true,
      optional: true,
    },
    {
      id: 'sort',
      route: '/search',
      routeMatch: SEARCH_PAGE,
      target: 'search-sort',
      placement: 'bottom',
    },
    {
      id: 'save',
      target: 'search-save',
      placement: 'bottom',
      optional: true,
    },
  ],
};
