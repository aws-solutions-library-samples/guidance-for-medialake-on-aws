/**
 * "Workflows" — the automation surface: the Pipelines list, Executions, and the
 * way into Templates.
 *
 * The Pipelines and Executions routes and their rail items gate on `read
 * Workflow`, so the tour does too. Presets ride the node catalog's capability
 * (`read Node`, matching routes/_layout/workflows/presets.tsx), and Create is
 * wrapped in a `create Workflow` PermissionGate, so those steps carry their own
 * audiences. The canvas has its own tour (`canvas`); this one stops at the list.
 */

import type { TourDefinition } from '../../engine/types';

export const workflowsTour: TourDefinition = {
  id: 'workflows',
  version: 1,
  category: 'service',
  minutes: 3,
  section: /^\/workflows\/(pipelines|executions|presets|nodes)(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Workflow'),
  helpChapter: '01-orientation',
  steps: [
    {
      id: 'pipelines',
      route: '/workflows/pipelines',
      routeMatch: /^\/workflows\/pipelines(\/|$)/,
      target: 'page-header',
      placement: 'bottom',
    },
    {
      id: 'pipelines-list',
      target: 'pipelines-list',
      placement: 'top',
      helpChapter: '08-deploying',
    },
    {
      id: 'create',
      target: 'page-actions',
      placement: 'bottom',
      optional: true,
      audience: ({ can }) => can('create', 'Workflow'),
      helpChapter: '04-canvas',
    },
    {
      id: 'go-executions',
      target: 'lane-workflows-executions',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/workflows\/executions(\/|$)/ },
    },
    {
      id: 'executions',
      route: '/workflows/executions',
      routeMatch: /^\/workflows\/executions(\/|$)/,
      target: 'executions-list',
      placement: 'top',
      helpChapter: '09-running',
    },
    {
      id: 'presets',
      target: 'lane-workflows-presets',
      placement: 'right',
      optional: true,
      audience: ({ can }) => can('read', 'Node'),
      helpChapter: '04-canvas',
    },
    {
      id: 'go-templates',
      target: 'lane-workflows-templates',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/workflows\/templates(\/|$)/ },
      helpChapter: '02-first-pipeline',
    },
    { id: 'done', helpChapter: '02-first-pipeline' },
  ],
};
