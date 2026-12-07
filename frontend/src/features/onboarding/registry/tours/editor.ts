/**
 * "Video editor" — the standalone editor at `/editor`: viewport, timeline,
 * transport, and how clips get onto the timeline (dragged from the asset bin).
 *
 * The route gates on `update Asset` (the same permission as the rail item). The
 * editor is presentation-only — nothing is saved — so the last step says so.
 * The asset bin's toggle lives in the shared top bar and carries no anchor, so the
 * bin step is a centered card.
 */

import type { TourDefinition } from '../../engine/types';

export const editorTour: TourDefinition = {
  id: 'editor',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/editor(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('update', 'Asset'),
  helpChapter: '17-video-editor',
  steps: [
    {
      id: 'editor-intro',
      route: '/editor',
      routeMatch: /^\/editor\/?$/,
      target: 'editor-header',
      placement: 'bottom',
    },
    { id: 'editor-viewport', target: 'editor-viewport', placement: 'bottom' },
    { id: 'editor-bin' },
    { id: 'editor-timeline', target: 'editor-timeline', placement: 'top' },
    {
      id: 'editor-zoom',
      target: 'editor-zoom-in',
      placement: 'top',
      interactive: true,
      advanceOn: { type: 'click' },
    },
    { id: 'editor-transport', target: 'editor-transport', placement: 'top' },
    { id: 'editor-session' },
  ],
};
