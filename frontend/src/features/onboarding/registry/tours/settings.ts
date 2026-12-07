/**
 * "Workspace settings" — an overview of the tenant's own settings: the overview
 * page, General (tenant configuration and limits), Appearance (themes and, for
 * admins, branding), API keys, and search profiles, ending at the user menu where
 * each person's own profile lives.
 *
 * The one interactive step asks the user to open General from the lane, which
 * only navigates. Pages a viewer cannot open drop out through step audiences that
 * mirror each route's own gate.
 */

import type { TourDefinition } from '../../engine/types';

export const settingsTour: TourDefinition = {
  id: 'settings',
  version: 1,
  category: 'service',
  minutes: 2,
  audience: ({ can }) => can('read', 'Setting'),
  section: /^\/settings\/?$|^\/settings\/(general|branding|appearance|api|search)(\/|$)/,
  offerOnFirstVisit: true,
  helpChapter: '22-workspace-settings',
  steps: [
    {
      id: 'overview',
      route: '/settings',
      routeMatch: /^\/settings\/?$/,
      target: 'settings-quick-links',
      placement: 'top',
    },
    {
      id: 'go-general',
      target: 'lane-settings-general',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/settings\/general(\/|$)/ },
    },
    {
      id: 'general',
      route: '/settings/general',
      target: 'settings-general',
      placement: 'bottom',
    },
    {
      id: 'appearance',
      route: '/settings/appearance',
      target: 'settings-appearance',
      placement: 'bottom',
    },
    {
      id: 'api-keys',
      route: '/settings/api',
      target: 'api-keys-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'ApiKey'),
    },
    {
      id: 'search-profiles',
      route: '/settings/search',
      target: 'search-profiles-header',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('configure', 'Tenant'),
    },
    { id: 'profile', target: 'user-menu', placement: 'right', optional: true },
    { id: 'done' },
  ],
};
