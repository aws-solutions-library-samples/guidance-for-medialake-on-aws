/**
 * Pure rules of the results panel: what its Activity tab lists, which tab a step's results
 * live in, and when the panel is open. No React.
 */
import { toolLabel } from '@/features/chat/utils/toolLabel';
import { keyArgument } from '@/features/chat/thread/keyArgument';
import {
  bareToolName,
  kindOf,
  requestOfCall,
  titleOf,
  type HistoryMessage,
  type ResultsTab,
} from './tabRules';

export interface ActivityItem {
  /** The tool call's id. */
  id: string;
  label: string;
  detail?: string;
  status: 'running' | 'done' | 'failed';
  args: Record<string, unknown>;
}

/** The refine tool answers the page itself; it is not a step the person needs to see. */
const HIDDEN_TOOLS = new Set(['results_refine']);

/** An answer that says it failed: an `error`, an `isError` flag, or JSON text with an `error`. */
export function failedResult(result: unknown): boolean {
  let value = result;
  if (typeof value === 'string') {
    const text = value.trim();
    if (!text.startsWith('{')) return false;
    try {
      value = JSON.parse(text);
    } catch {
      return false;
    }
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return Boolean(record.error) || record.isError === true;
}

/**
 * Every tool call of the conversation, in order. A call with no answer yet is running while
 * the session runs, and done otherwise (a stored history has no answer for a call that was cut off).
 */
export function activityOf(
  history: readonly HistoryMessage[],
  sessionRunning: boolean
): ActivityItem[] {
  const items: ActivityItem[] = [];
  for (const message of history) {
    for (const call of message.calls) {
      if (HIDDEN_TOOLS.has(bareToolName(call.name))) continue;
      items.push({
        id: call.id,
        label: toolLabel(call.name),
        detail: keyArgument(call.args),
        status:
          call.result === undefined
            ? sessionRunning
              ? 'running'
              : 'done'
            : failedResult(call.result)
              ? 'failed'
              : 'done',
        args: call.args,
      });
    }
  }
  return items;
}

/**
 * Which tab each result-producing call opened or updated. The tab a call made has the call's id;
 * a later call that fell on an existing tab (the same asset, a refine) is found by its message,
 * kind and title. A call with no tab has no link.
 */
export function stepLinks(
  history: readonly HistoryMessage[],
  tabs: readonly ResultsTab[]
): Map<string, string> {
  const links = new Map<string, string>();
  for (const message of history) {
    for (const call of message.calls) {
      const request = requestOfCall(call);
      if (!request) continue;
      const own = tabs.find((t) => t.id === call.id);
      const found =
        own ??
        tabs.find(
          (t) =>
            t.messageIds.includes(message.id) &&
            t.kind === kindOf(request) &&
            t.title === titleOf(request)
        );
      if (found) links.set(call.id, found.id);
    }
  }
  return links;
}

/**
 * Whether the panel is open in a wide window. It opens by itself only when a search or asset
 * tab exists, and stays shut where the person closed it. With no such tab it is open only when
 * the person asked for it (the Activity tab).
 */
export function resultsOpenFor(state: {
  tabs: number;
  closedHere: boolean;
  askedHere: boolean;
}): boolean {
  return state.tabs > 0 ? !state.closedHere : state.askedHere;
}
