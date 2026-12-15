/**
 * LastRunContext — which saved pipeline the canvas is editing, for the parts of
 * the editor that can show what its last run produced.
 *
 * Provided by WorkflowCanvas only for a pipeline that has been saved: a new,
 * unsaved pipeline has never run. Null everywhere else (Storybook, tests, the
 * template import form), which is what turns the last-run affordances off there
 * instead of having them fail.
 */

import { createContext, useContext } from 'react';

export interface LastRunContextValue {
  pipelineId: string;
}

export const LastRunContext = createContext<LastRunContextValue | null>(null);

/** The pipeline whose last run can be read, or null when there is none to read. */
export function useLastRunPipelineId(): string | null {
  return useContext(LastRunContext)?.pipelineId ?? null;
}
