/**
 * "Your assets" — the library list, and what opening one shows you.
 *
 * The list steps are pinned to `/assets` so the tour can be started from anywhere.
 * The detail page has an `$assetId` we cannot know, so the tour asks the user to
 * open a card themselves and moves on when they land on a detail route; the
 * detail steps are optional, so skipping that click (or an empty library) simply
 * ends the tour instead of pointing at nothing.
 */

import type { TourDefinition } from '../../engine/types';

/** The browse list itself, not a detail page or the duplicate-review screen. */
const ASSETS_LIST = /^\/assets\/?$/;

/** `/assets/<id>` — a single asset. `duplicate-review` is a sibling static route. */
const ASSET_DETAIL = /^\/assets\/(?!duplicate-review(?:\/|$))[^/]+\/?$/;

export const assetsTour: TourDefinition = {
  id: 'assets',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/assets(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Asset'),
  helpChapter: '12-assets',
  steps: [
    {
      id: 'intro',
      route: '/assets',
      routeMatch: ASSETS_LIST,
      target: 'assets-header',
      placement: 'bottom',
    },
    {
      id: 'view-controls',
      route: '/assets',
      routeMatch: ASSETS_LIST,
      target: 'assets-view-controls',
      placement: 'bottom',
    },
    {
      id: 'cards',
      route: '/assets',
      routeMatch: ASSETS_LIST,
      target: 'assets-grid',
      placement: 'auto',
    },
    {
      id: 'select',
      route: '/assets',
      routeMatch: ASSETS_LIST,
      target: 'assets-grid',
      placement: 'auto',
      helpChapter: '09-running',
    },
    {
      id: 'open-asset',
      route: '/assets',
      routeMatch: ASSETS_LIST,
      target: 'assets-grid',
      placement: 'auto',
      interactive: true,
      advanceOn: { type: 'route', pattern: ASSET_DETAIL },
    },
    {
      id: 'detail-header',
      target: 'assets-detail-header',
      placement: 'bottom',
      optional: true,
    },
    {
      id: 'detail-files',
      target: 'assets-detail-left',
      placement: 'right',
      optional: true,
    },
    {
      id: 'detail-metadata',
      target: 'assets-detail-right',
      placement: 'left',
      optional: true,
    },
  ],
};
