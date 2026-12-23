/**
 * TurnShell: one assistant turn (consecutive assistant messages) with one summary line.
 *
 * The summary says "Worked for 12 s · 3 steps" and folds or opens the turn's steps. The
 * steps stay MOUNTED while folded (they are hidden, not removed): an approval, a confirm
 * card, a delegation row or a graph result keeps its state, and a step that needs the
 * person or has failed opens the turn by itself. Every message keeps its own
 * `[data-message-id]` root, so a tab link to a folded message still has a node to scroll to.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useAuiState } from '@assistant-ui/react';
import { ChevronRight } from 'lucide-react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';

import { parseSummary, summarizeTurn, summarySignature, wholeSeconds } from './turns';

interface TurnFoldValue {
  /** Whether the turn's steps are shown. */
  open: boolean;
  /** Index (in the thread) of the turn's last message: it carries Copy, Retry and branches. */
  lastIndex: number;
  /** A step reports that it needs the person. While any does, the turn stays open. */
  setAttention: (id: string, needed: boolean) => void;
}

// Outside a turn (a test, another host) the steps are simply shown.
const OPEN_ALWAYS: TurnFoldValue = { open: true, lastIndex: -1, setAttention: () => undefined };

const TurnFoldContext = createContext<TurnFoldValue>(OPEN_ALWAYS);

export function useTurnFold(): TurnFoldValue {
  return useContext(TurnFoldContext);
}

/** Tell the turn this step needs the person (approval, confirm) for as long as `needed`. */
export function useTurnAttention(id: string, needed: boolean): void {
  const { setAttention } = useTurnFold();
  useEffect(() => {
    if (!needed) return undefined;
    setAttention(id, true);
    return () => setAttention(id, false);
  }, [id, needed, setAttention]);
}

export function TurnShell({
  indices,
  children,
}: {
  indices: readonly number[];
  children: ReactNode;
}) {
  const { t } = useI18n(['chat']);
  const signature = useAuiState((s) =>
    summarySignature(summarizeTurn(s.thread.messages as never, indices))
  );
  const summary = useMemo(() => parseSummary(signature), [signature]);
  const [chosen, setChosen] = useState<boolean | null>(null);
  const [attention, setAttentionSet] = useState<ReadonlySet<string>>(() => new Set());
  const setAttention = useCallback((id: string, needed: boolean) => {
    setAttentionSet((previous) => {
      if (previous.has(id) === needed) return previous;
      const next = new Set(previous);
      if (needed) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  const needsPerson = attention.size > 0;
  // Open while it runs, when a step needs the person (the person cannot close that one) and
  // when a step failed; otherwise folded. Once the person chose, their choice wins, except
  // for a step that is waiting on them.
  const open = needsPerson || (chosen ?? (summary.running || summary.failed > 0));
  const lastIndex = indices[indices.length - 1] ?? -1;
  const value = useMemo(() => ({ open, lastIndex, setAttention }), [open, lastIndex, setAttention]);

  const showSummary = summary.steps > 0 || summary.thought;
  const count = summary.steps;
  const seconds = summary.durationMs === null ? null : wholeSeconds(summary.durationMs);
  const label = summary.running
    ? t('chat:TURN.WORKING', { count, defaultValue: 'Working · {{count}} steps' })
    : seconds === null
      ? t('chat:TURN.WORKED', { count, defaultValue: 'Worked · {{count}} steps' })
      : t('chat:TURN.WORKED_FOR', {
          count,
          seconds,
          defaultValue: 'Worked for {{seconds}} s · {{count}} steps',
        });

  return (
    <TurnFoldContext.Provider value={value}>
      <div data-turn="" className="flex flex-col">
        {showSummary && summary.steps > 0 ? (
          <button
            type="button"
            aria-expanded={open}
            disabled={needsPerson}
            onClick={() => setChosen(!open)}
            className="flex w-fit items-center gap-1.5 rounded py-1 text-[13px] text-[var(--color-text-secondary)] hover:text-[var(--color-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-primary)]"
          >
            <ChevronRight
              aria-hidden="true"
              className={clsx('h-3.5 w-3.5 motion-safe:transition-transform', open && 'rotate-90')}
            />
            <span className={clsx(summary.running && 'motion-safe:animate-pulse')}>{label}</span>
            {summary.failed > 0 ? (
              <span role="status" className="text-[var(--color-danger)]">
                ·{' '}
                {t('chat:STEPS.FAILED', {
                  count: summary.failed,
                  defaultValue: '{{count}} failed',
                })}
              </span>
            ) : null}
          </button>
        ) : null}
        {children}
      </div>
    </TurnFoldContext.Provider>
  );
}
