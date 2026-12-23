/**
 * StepList: the consecutive tool calls of one assistant message, as the body of the
 * turn's fold (the summary line and its toggle are TurnShell's).
 *
 * The rows stay mounted when the turn is folded: they are hidden, not removed, so an
 * approval or a delegation row keeps its state. A graph search's answer is its places and
 * moments, so the last one stays in view when the steps fold.
 */

import { useMemo, type PropsWithChildren } from 'react';
import { useAuiState } from '@assistant-ui/react';

import { useTurnFold } from '../thread/TurnShell';
import { GraphResultView, graphResultFrom } from '@/features/search/graph';

export function StepList({
  startIndex,
  endIndex,
  children,
}: PropsWithChildren<{ startIndex: number; endIndex: number }>) {
  const { open } = useTurnFold();
  // The selected value is the part's own result object, so the selector is stable between
  // renders (React #185).
  const graphPayload = useAuiState((s) => {
    const parts = (s.message?.parts ?? []).slice(startIndex, endIndex + 1) as readonly {
      type?: string;
      toolName?: string;
      result?: unknown;
    }[];
    for (let i = parts.length - 1; i >= 0; i -= 1) {
      const part = parts[i];
      if (
        part?.type === 'tool-call' &&
        part.toolName?.endsWith('search_graph') &&
        part.result != null
      )
        return part.result;
    }
    return undefined;
  });
  const graphResult = useMemo(() => graphResultFrom(graphPayload), [graphPayload]);

  return (
    <>
      <div hidden={!open} className="my-1 border-l border-[var(--color-border)] pl-3">
        {children}
      </div>
      {!open && graphResult && (
        <div className="py-1">
          <GraphResultView result={graphResult} />
        </div>
      )}
    </>
  );
}
