/**
 * "Media Lake basics" — the how-to-use journey every user is offered.
 *
 * Interactive where it matters: instead of describing the sidebar, it asks the
 * user to click Assets / Collections / Workflows and moves on when they arrive,
 * so the first tour also teaches the muscle memory. Every interactive step can be
 * skipped, and permission-gated steps drop out for viewers who cannot use them.
 */

import type { TourDefinition } from '../../engine/types';
import { COLLECTIONS_LIST_PATH, COLLECTIONS_SECTION_PATTERN } from '@/features/collections/paths';

export const basicsTour: TourDefinition = {
  id: 'basics',
  version: 1,
  category: 'basics',
  minutes: 3,
  helpChapter: '01-orientation',
  steps: [
    { id: 'welcome' },
    { id: 'sidebar', target: 'sidebar', placement: 'right' },
    { id: 'search', target: 'search', placement: 'bottom', helpChapter: '01-orientation' },
    {
      id: 'upload',
      target: 'upload',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('create', 'Asset'),
    },
    {
      id: 'go-assets',
      target: 'nav-assets',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/assets(\/|$)/ },
      audience: ({ can }) => can('read', 'Asset'),
    },
    {
      id: 'assets-page',
      route: '/assets',
      routeMatch: /^\/assets(\/|$)/,
      target: 'page-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'Asset'),
    },
    {
      id: 'go-collections',
      target: 'nav-collections',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: COLLECTIONS_SECTION_PATTERN },
      audience: ({ can }) => can('read', 'Collection'),
    },
    {
      id: 'collections-page',
      route: COLLECTIONS_LIST_PATH,
      routeMatch: COLLECTIONS_SECTION_PATTERN,
      target: 'page-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'Collection'),
    },
    {
      id: 'go-workflows',
      target: 'nav-workflows',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/workflows(\/|$)/ },
      audience: ({ can }) => can('read', 'Workflow'),
      helpChapter: '02-first-pipeline',
    },
    { id: 'assistant', target: 'assistant', placement: 'bottom', optional: true },
    { id: 'help', target: 'help-launcher', placement: 'bottom' },
    { id: 'done' },
  ],
};
