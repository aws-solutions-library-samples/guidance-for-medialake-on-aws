/**
 * StepList: the consecutive tool calls of one assistant message, as one
 * collapsible list of steps (FE "Component hierarchy", rows 23 and 24).
 *
 * Collapsed it reads "N steps"; it starts open while the message is still
 * running, so the running step is in view, and the user may close or open it at
 * any time. A failed or denied step is announced. Each step is the tool call's
 * own row (ToolFallback), and a delegation step is a DelegationStep with a
 * link to the child run.
 */

import { useMemo, useState, type PropsWithChildren } from 'react';
import { useAuiState } from '@assistant-ui/react';
import { ChevronRight } from 'lucide-react';

import { useI18n } from '@/i18n';

import { parseStepSummary, stepSummaryKey } from '../utils/steps';
import { GraphResultView, graphResultFrom } from '@/features/search/graph';

export function StepList({
  startIndex,
  endIndex,
  children,
}: PropsWithChildren<{ startIndex: number; endIndex: number }>) {
  const { t } = useI18n(['chat']);
  // A primitive, so the selector is stable for the same state (React #185).
  const summary = useAuiState((s) => stepSummaryKey(s.message?.parts, startIndex, endIndex));
  const messageRunning = useAuiState((s) => s.message?.status?.type === 'running');
  const { count, running, failed } = parseStepSummary(summary);
  // Starts open while streaming; once the user toggles it, their choice wins.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? (running || messageRunning);
  const label = t('chat:STEPS.SUMMARY', { count, defaultValue: '{{count}} steps' });
  // A graph search's answer is its places and moments: keep the last one in view when the
  // steps collapse, rather than hiding it behind "N steps". The selected value is the
  // part's own result object, so the selector is stable between renders.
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
    <div className="my-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)]/40">
      <button
        type="button"
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left text-xs text-[var(--color-text-secondary)]"
        aria-expanded={open}
        onClick={() => setChosen(!open)}
      >
        <ChevronRight
          aria-hidden="true"
          className={`h-3 w-3 transition-transform ${open ? 'rotate-90' : ''}`}
        />
        <span>{label}</span>
        {running && (
          <span className="text-[var(--color-primary)]">
            · {t('chat:STEPS.RUNNING', { defaultValue: 'running' })}
          </span>
        )}
      </button>
      {failed > 0 && (
        <p role="status" className="px-2.5 pb-1 text-xs text-[var(--color-danger)]">
          {t('chat:STEPS.FAILED', { count: failed, defaultValue: '{{count}} failed' })}
        </p>
      )}
      {open && <div className="border-t border-[var(--color-border)] px-2 py-1">{children}</div>}
      {!open && graphResult && (
        <div className="border-t border-[var(--color-border)] px-2.5 py-2">
          <GraphResultView result={graphResult} />
        </div>
      )}
    </div>
  );
}
