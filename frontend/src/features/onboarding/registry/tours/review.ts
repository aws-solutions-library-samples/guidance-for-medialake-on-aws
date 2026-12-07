/**
 * "Content reviews" — the `/review` landing page: queues, the Next Review loop,
 * and where reviews come from.
 *
 * The route gates on `read Review` (the same permission as the rail item), so the
 * tour does too. The review workspace itself lives at `/review/$reviewId`, which a
 * tour cannot navigate to, so its decision flow is explained in copy rather than
 * spotlighted. The last step points admins at Settings, where review types and
 * queues are configured (`manage Review`).
 */

import type { TourDefinition } from '../../engine/types';

export const reviewTour: TourDefinition = {
  id: 'review',
  version: 1,
  category: 'service',
  minutes: 2,
  section: /^\/review(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Review'),
  helpChapter: '16-review',
  steps: [
    {
      id: 'review-intro',
      route: '/review',
      routeMatch: /^\/review\/?$/,
      target: 'review-header',
      placement: 'bottom',
    },
    { id: 'review-next', target: 'review-next', placement: 'bottom' },
    { id: 'review-stats', target: 'review-stats', placement: 'bottom' },
    {
      id: 'review-queues',
      target: 'review-queue-list',
      placement: 'right',
      interactive: true,
      advanceOn: { type: 'click' },
    },
    { id: 'review-view-mode', target: 'review-view-mode', placement: 'bottom' },
    { id: 'review-filters', target: 'review-filters', placement: 'bottom' },
    { id: 'review-request' },
    {
      id: 'review-admin',
      target: 'nav-settings',
      placement: 'right',
      optional: true,
      audience: ({ can }) => can('manage', 'Review'),
    },
  ],
};
