/**
 * "The canvas" — building a pipeline: the header, the node palette, the control
 * strip, and Save / Test / Deploy.
 *
 * Both canvas routes (the blank `/workflows/canvas` and an existing
 * `/workflows/canvas/$pipelineId`) gate on `update Workflow`, so the tour does
 * too. The first step only navigates when the user is not already on a canvas, so
 * starting the tour from an existing pipeline tours that pipeline.
 *
 * The palette starts collapsed (WorkflowCanvas `isPaletteOpen` defaults to
 * false) and its expand arrow lives inside the shared SidePanel, which carries no
 * anchor. So `open-palette` spotlights the whole canvas and waits for the palette
 * body (`canvas-palette`) to render. Test only exists on a saved pipeline and
 * Deploy only for `execute`-capable users, hence `optional`.
 */

import type { TourDefinition } from '../../engine/types';

export const canvasTour: TourDefinition = {
  id: 'canvas',
  version: 1,
  category: 'service',
  minutes: 3,
  section: /^\/workflows\/canvas(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('update', 'Workflow'),
  helpChapter: '04-canvas',
  steps: [
    {
      id: 'header',
      route: '/workflows/canvas',
      routeMatch: /^\/workflows\/canvas(\/|$)/,
      target: 'canvas-header',
      placement: 'bottom',
    },
    {
      id: 'open-palette',
      target: 'canvas-surface',
      placement: 'left',
      interactive: true,
      advanceOn: { type: 'element', anchor: 'canvas-palette' },
    },
    {
      id: 'palette',
      target: 'canvas-palette',
      placement: 'left',
      optional: true,
      helpChapter: '03-understanding-nodes',
    },
    { id: 'controls', target: 'canvas-controls', placement: 'top' },
    {
      id: 'save',
      target: 'canvas-save',
      placement: 'bottom',
      optional: true,
      helpChapter: '05-referencing-data',
    },
    { id: 'test', target: 'canvas-test', placement: 'bottom', optional: true },
    {
      id: 'deploy',
      target: 'canvas-deploy',
      placement: 'bottom',
      optional: true,
      helpChapter: '08-deploying',
    },
    { id: 'assistant', target: 'assistant', placement: 'bottom', optional: true },
    { id: 'done', helpChapter: '04-canvas' },
  ],
};
