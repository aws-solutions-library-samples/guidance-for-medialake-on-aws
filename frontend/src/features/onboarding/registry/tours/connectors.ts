/**
 * "Connect your storage" — the tenant-setup tour for storage connectors and the
 * integrations (credentials) pipelines use to reach external services.
 *
 * It shows the fleet page, where monitoring lives, and where credentials are
 * kept, then ends by opening the New Connector wizard so the admin can carry on
 * from there. Opening the wizard is the only interactive action — it creates
 * nothing until the admin presses Create on the last wizard step.
 */

import type { TourDefinition } from '../../engine/types';

const CONNECTORS_LIST = /^\/settings\/connectors\/?$/;

export const connectorsTour: TourDefinition = {
  id: 'connectors',
  version: 1,
  category: 'setup',
  minutes: 3,
  audience: ({ can }) => can('list', 'Connector'),
  section: /^\/settings\/connectors(\/|$)/,
  offerOnFirstVisit: true,
  helpChapter: '20-storage-and-integrations',
  steps: [
    {
      id: 'overview',
      route: '/settings/connectors',
      routeMatch: CONNECTORS_LIST,
      target: 'connectors-header',
      placement: 'bottom',
    },
    {
      id: 'list',
      route: '/settings/connectors',
      routeMatch: CONNECTORS_LIST,
      target: 'connectors-list',
      placement: 'top',
      optional: true,
    },
    {
      id: 'monitoring',
      route: '/settings/connectors',
      routeMatch: CONNECTORS_LIST,
      target: 'connectors-monitoring',
      placement: 'bottom',
    },
    {
      id: 'integrations',
      route: '/workflows/integrations',
      target: 'integrations-create',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('read', 'Integration'),
    },
    {
      id: 'new-connector',
      route: '/settings/connectors',
      routeMatch: CONNECTORS_LIST,
      target: 'connectors-new',
      placement: 'bottom',
      interactive: true,
      optional: true,
      advanceOn: { type: 'element', anchor: 'connectors-wizard' },
      audience: ({ can }) => can('create', 'Connector'),
    },
    {
      id: 'wizard',
      target: 'connectors-wizard',
      placement: 'left',
      optional: true,
      audience: ({ can }) => can('create', 'Connector'),
    },
    { id: 'done' },
  ],
};
