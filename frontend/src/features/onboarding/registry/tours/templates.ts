/**
 * "Templates" — the catalog of ready-made pipelines and packages, and the Imports
 * view that tracks what you brought in.
 *
 * Every templates route gates on `read Workflow` (no Template subject in V1), so
 * the tour does too. Entry, import and job pages carry `$params` and cannot be
 * navigated to by a tour, so the import flow is explained in the closing copy.
 * The featured rail withdraws itself when empty or degraded, hence `optional`;
 * the Imports half is reached by the user clicking its tab (`?view=imports`).
 */

import type { TourDefinition } from '../../engine/types';

export const templatesTour: TourDefinition = {
  id: 'templates',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/workflows\/templates(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Workflow'),
  helpChapter: '19-templates',
  steps: [
    {
      id: 'catalog',
      route: '/workflows/templates',
      target: 'page-header',
      placement: 'bottom',
    },
    { id: 'featured', target: 'templates-featured', placement: 'bottom', optional: true },
    { id: 'catalog-grid', target: 'templates-catalog', placement: 'top' },
    {
      id: 'open-imports',
      target: 'templates-imports-tab',
      placement: 'bottom',
      interactive: true,
      optional: true,
      advanceOn: { type: 'element', anchor: 'templates-imports' },
    },
    { id: 'imports', target: 'templates-imports', placement: 'top', optional: true },
    { id: 'done', helpChapter: '02-first-pipeline' },
  ],
};
