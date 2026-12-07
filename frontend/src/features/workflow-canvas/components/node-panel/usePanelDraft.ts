/**
 * usePanelDraft — the node settings panel's draft state for one canvas node.
 *
 * Built once when the panel opens, from the node as it is then and its version's
 * parameters; the reducer in `panelDraft.ts` does the work. The panel reads
 * `state.draft` to render and dispatches actions to edit; on Save it passes
 * `state.baseline` and `state.draft` to `planPanelCommit`.
 *
 * Reopening the panel builds a new baseline: the hook is keyed by the caller on the
 * node id (and version), so a draft never outlives the node it was built from.
 */

import { useReducer } from 'react';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';
import {
  initPanelState,
  panelReducer,
  unsavedCount,
  type PanelAction,
  type PanelNodeData,
  type PanelState,
} from './panelDraft';

export interface UsePanelDraft {
  state: PanelState;
  dispatch: (action: PanelAction) => void;
  /** Unsaved changes since the panel opened ("Revert N changes"). */
  unsaved: number;
}

export function usePanelDraft(
  data: PanelNodeData,
  parameters: readonly NodeFieldDescriptor[]
): UsePanelDraft {
  const [state, dispatch] = useReducer(
    panelReducer,
    { data, parameters },
    ({ data: d, parameters: p }) => initPanelState(d, p)
  );
  return { state, dispatch, unsaved: unsavedCount(state) };
}
