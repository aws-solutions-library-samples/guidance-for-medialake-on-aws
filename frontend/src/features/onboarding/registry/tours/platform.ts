/**
 * "Run the platform" — the platform-setup tour for deployment-wide
 * administration: the overview, tenants, tenant defaults, release flags,
 * delegation, accounts and regions, and observability with its failed-message inbox.
 *
 * Read-only by design: the single interactive step asks the admin to open Tenants
 * from the lane (navigation only). Buttons such as Add Tenant and Add
 * Account/Region are pointed at, never pressed for the user.
 */

import type { TourDefinition } from '../../engine/types';

export const platformTour: TourDefinition = {
  id: 'platform',
  version: 1,
  category: 'setup',
  minutes: 4,
  audience: ({ isPlatformAdmin }) => isPlatformAdmin,
  section: /^\/platform(\/|$)/,
  offerOnFirstVisit: true,
  helpChapter: '23-platform-administration',
  steps: [
    {
      id: 'overview',
      route: '/platform',
      routeMatch: /^\/platform\/?$/,
      target: 'platform-overview',
      placement: 'bottom',
    },
    {
      id: 'go-tenants',
      target: 'lane-platform-tenants',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/platform\/tenants(\/|$)/ },
    },
    {
      id: 'tenants',
      route: '/platform/tenants',
      target: 'platform-tenants-new',
      placement: 'bottom',
    },
    {
      id: 'tenant-config',
      route: '/platform/tenant-config',
      target: 'platform-tenant-config',
      placement: 'bottom',
    },
    {
      id: 'release-flags',
      route: '/platform/release-flags',
      target: 'platform-release-flags',
      placement: 'bottom',
    },
    {
      id: 'delegation',
      route: '/platform/delegation',
      target: 'platform-delegation-list',
      placement: 'top',
      optional: true,
    },
    {
      id: 'regions',
      route: '/platform/regions',
      target: 'platform-regions-add-account',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('manage', 'Setting'),
    },
    {
      id: 'observability',
      route: '/platform/observability',
      routeMatch: /^\/platform\/observability\/?$/,
      target: 'platform-observability-services',
      placement: 'top',
      optional: true,
      audience: ({ can }) => can('read', 'PlatformObservability'),
    },
    {
      id: 'inbox',
      route: '/platform/observability',
      routeMatch: /^\/platform\/observability(\/|$)/,
      target: 'lane-platform-observability-dlq',
      placement: 'right',
      optional: true,
      audience: ({ can }) => can('read', 'PlatformObservability'),
    },
    { id: 'done' },
  ],
};
