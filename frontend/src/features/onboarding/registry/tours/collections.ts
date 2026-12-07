/**
 * "Collections" — finding, filtering and creating collections, then opening one.
 *
 * The list steps are pinned to `/collections/all`. A collection's own page has an
 * id we cannot know, so the tour asks the user to open one and advances when they
 * arrive; the detail step is optional, so an empty list or a skipped click just
 * ends the tour. Create is permission-gated and drops out for viewers without it.
 */

import type { TourDefinition } from '../../engine/types';

const COLLECTIONS_LIST = /^\/collections\/all\/?$/;

/** `/collections/<id>` — not the static `all` or `types` pages. */
const COLLECTION_DETAIL = /^\/collections\/(?!(?:all|types)\/?$)[^/]+\/?$/;

export const collectionsTour: TourDefinition = {
  id: 'collections',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/collections(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Collection'),
  helpChapter: '14-collections',
  steps: [
    {
      id: 'intro',
      route: '/collections/all',
      routeMatch: COLLECTIONS_LIST,
      target: 'collections-header',
      placement: 'bottom',
    },
    {
      id: 'new',
      target: 'collections-new',
      placement: 'left',
      optional: true,
      audience: ({ can }) => can('create', 'Collection'),
    },
    {
      id: 'search',
      route: '/collections/all',
      routeMatch: COLLECTIONS_LIST,
      target: 'collections-search',
      placement: 'bottom',
    },
    {
      id: 'open-filters',
      route: '/collections/all',
      routeMatch: COLLECTIONS_LIST,
      target: 'collections-filters',
      placement: 'bottom',
      interactive: true,
      advanceOn: { type: 'element', anchor: 'collections-filters-panel' },
    },
    {
      id: 'filters',
      target: 'collections-filters-panel',
      placement: 'left',
      interactive: true,
      optional: true,
    },
    {
      id: 'browse',
      route: '/collections/all',
      routeMatch: COLLECTIONS_LIST,
      target: 'collections-grid',
      placement: 'auto',
    },
    {
      id: 'open-collection',
      route: '/collections/all',
      routeMatch: COLLECTIONS_LIST,
      target: 'collections-grid',
      placement: 'auto',
      interactive: true,
      advanceOn: { type: 'route', pattern: COLLECTION_DETAIL },
    },
    {
      id: 'detail-actions',
      target: 'collections-detail-actions',
      placement: 'bottom',
      optional: true,
    },
  ],
};
