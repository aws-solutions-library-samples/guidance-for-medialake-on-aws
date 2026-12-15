/**
 * Which user-guide chapters explain which part of the app.
 *
 * Drives the help panel's "About this page" list. First match wins, so list the
 * more specific patterns first. Chapter paths are relative to frontend/user-guide
 * (no extension); `routeChapters.test.ts` fails if one does not exist.
 */

import { COLLECTIONS_SECTION_PATTERN } from '@/features/collections/paths';

export interface RouteChapters {
  pattern: RegExp;
  chapters: string[];
}

export const ROUTE_CHAPTERS: RouteChapters[] = [
  { pattern: /^\/$/, chapters: ['11-getting-started'] },
  { pattern: /^\/assets(\/|$)/, chapters: ['12-assets'] },
  { pattern: /^\/search(\/|$)/, chapters: ['13-search'] },
  { pattern: COLLECTIONS_SECTION_PATTERN, chapters: ['14-collections'] },
  { pattern: /^\/(metadata|entities)(\/|$)/, chapters: ['15-entities-and-schema'] },
  { pattern: /^\/settings\/(review-types|review-queues)(\/|$)/, chapters: ['16-review'] },
  { pattern: /^\/settings\/ai-assistants(\/|$)/, chapters: ['18-assistant-and-agents'] },
  { pattern: /^\/review(\/|$)/, chapters: ['16-review'] },
  { pattern: /^\/editor(\/|$)/, chapters: ['17-video-editor'] },
  {
    pattern: /^\/workflows\/(agents|skills|prompts|ai-models)(\/|$)/,
    chapters: ['18-assistant-and-agents'],
  },
  { pattern: /^\/workflows\/templates(\/|$)/, chapters: ['19-templates', '02-first-pipeline'] },
  {
    pattern: /^\/workflows\/canvas(\/|$)/,
    chapters: ['04-canvas', '05-referencing-data', '04a-blocks', '06-triggers'],
  },
  { pattern: /^\/workflows\/executions(\/|$)/, chapters: ['09-running'] },
  {
    pattern: /^\/workflows\/nodes(\/|$)/,
    chapters: ['03-understanding-nodes', '10-node-reference/index'],
  },
  { pattern: /^\/workflows\/integrations(\/|$)/, chapters: ['20-storage-and-integrations'] },
  {
    pattern: /^\/workflows(\/|$)/,
    chapters: ['01-orientation', '08-deploying', '07-connecting-pipelines'],
  },
  { pattern: /^\/settings\/connectors(\/|$)/, chapters: ['20-storage-and-integrations'] },
  {
    pattern: /^\/settings\/(users|teams|permissions|activity)(\/|$)/,
    chapters: ['21-users-teams-permissions'],
  },
  { pattern: /^\/(settings|me)(\/|$)/, chapters: ['22-workspace-settings'] },
  { pattern: /^\/platform(\/|$)/, chapters: ['23-platform-administration'] },
];

/** Always offered after the page-specific chapters. */
export const GENERAL_CHAPTERS = ['11-getting-started', '24-troubleshooting'];

export function chaptersForPath(pathname: string): string[] {
  const match = ROUTE_CHAPTERS.find((r) => r.pattern.test(pathname));
  const specific = match?.chapters ?? [];
  return [...specific, ...GENERAL_CHAPTERS.filter((c) => !specific.includes(c))];
}
