import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';
import type {
  MarkerSaveOutcome,
  SegmentDestination,
  SegmentFieldValue,
  StaleBaseError,
} from '../../../api/segment-write';

interface MarkerEditorSessionState {
  draft: Record<string, SegmentFieldValue>;
  outcome: MarkerSaveOutcome | null;
  stale: StaleBaseError | null;
  errors: Record<string, string>;
  confirming: SegmentDestination | null;
  dirty: boolean;
}

export interface MarkerEditorSession {
  state: MarkerEditorSessionState;
  setState: Dispatch<SetStateAction<MarkerEditorSessionState>>;
  reset: () => void;
}

function emptyEditorSession(): MarkerEditorSessionState {
  return {
    draft: {},
    outcome: null,
    stale: null,
    errors: {},
    confirming: null,
    dirty: false,
  };
}

/** Stable edit state shared by the inline and drawer placements. */
export function useMarkerEditorSession(): MarkerEditorSession {
  const [state, setState] = useState<MarkerEditorSessionState>(emptyEditorSession);
  const reset = useCallback(() => setState(emptyEditorSession()), []);
  return { state, setState, reset };
}
