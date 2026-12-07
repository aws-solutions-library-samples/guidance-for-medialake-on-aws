/**
 * "Agents and the assistant" — Agents, Skills, Prompts, AI models, and the AI
 * assistant panel in the top bar.
 *
 * The Agents and Skills rail items gate on `read Workflow` (their routes carry no
 * RequirePermission of their own), so the tour does too. Prompts gates on `read
 * Prompt` and AI models on `read Model` (each route's RequirePermission), so those
 * steps carry their own audiences. The last two steps ask the user to open the
 * assistant and wait for its panel; that works from any page.
 */

import type { TourDefinition } from '../../engine/types';

export const agentsTour: TourDefinition = {
  id: 'agents',
  version: 1,
  category: 'service',
  minutes: 3,
  section: /^\/workflows\/(agents|skills|prompts|ai-models)(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Workflow'),
  helpChapter: '18-assistant-and-agents',
  steps: [
    {
      id: 'agents',
      route: '/workflows/agents',
      routeMatch: /^\/workflows\/agents\/?$/,
      target: 'agents-header',
      placement: 'bottom',
    },
    { id: 'agents-list', target: 'agents-list', placement: 'top' },
    {
      id: 'skills',
      route: '/workflows/skills',
      target: 'skills-header',
      placement: 'bottom',
    },
    {
      id: 'prompts',
      route: '/workflows/prompts',
      routeMatch: /^\/workflows\/prompts\/?$/,
      target: 'prompts-header',
      placement: 'bottom',
      audience: ({ can }) => can('read', 'Prompt'),
      helpChapter: '05-referencing-data',
    },
    {
      id: 'ai-models',
      route: '/workflows/ai-models',
      target: 'page-header',
      placement: 'bottom',
      audience: ({ can }) => can('read', 'Model'),
    },
    {
      id: 'open-assistant',
      target: 'assistant',
      placement: 'bottom',
      interactive: true,
      optional: true,
      advanceOn: { type: 'element', anchor: 'chat-panel' },
    },
    { id: 'assistant-panel', target: 'chat-panel', placement: 'left', optional: true },
    { id: 'done', helpChapter: '18-assistant-and-agents' },
  ],
};
