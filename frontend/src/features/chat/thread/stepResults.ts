/**
 * Where a step's results live. A host that shows results somewhere else than the thread (the
 * Agents results panel) provides `opener`: for a tool call it returns the function that opens
 * that call's results, or undefined when the call has none. Without a provider (Console's
 * panel, the full-page chat) no step shows the "N results" link.
 */
import { createContext, useContext } from 'react';

export interface StepResultsLinks {
  opener: (toolCallId: string) => (() => void) | undefined;
}

export const StepResultsContext = createContext<StepResultsLinks | null>(null);

export function useStepResultsOpener(toolCallId: string): (() => void) | undefined {
  return useContext(StepResultsContext)?.opener(toolCallId);
}
