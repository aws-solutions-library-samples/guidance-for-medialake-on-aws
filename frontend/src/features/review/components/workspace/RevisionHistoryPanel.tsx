/**
 * RevisionHistoryPanel — per-cycle records.
 *
 * Shows one entry per revision cycle up to the current one, with the current
 * cycle marked and prior cycles carrying a read-only badge (their annotations
 * are immutable). Each cycle is enriched with its recorded decisions
 * (who decided what, when, and any notes) from the detail read's `decisions[]`
 * include. Selecting a prior cycle scopes the annotation list to that cycle
 * (handled by the shell via `onSelectCycle`).
 */

import { parseKeyExtent } from '../../utils/subjects';
import { describeExtent } from '@/features/asset-bin/utils/toBinItem';
import { useMemo } from 'react';
import { clsx } from 'clsx';
import { History, Lock } from 'lucide-react';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { DecisionRecord } from '../../types/review';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { formatDateTime } from '../../utils/review-formatters';

interface RevisionHistoryPanelProps {
  currentCycle: number;
  selectedCycle: number;
  /** Recorded decisions from the detail read (newest first). */
  decisions?: DecisionRecord[];
  onSelectCycle: (cycle: number) => void;
}

function decisionBadgeVariant(verb: string): 'success' | 'danger' | 'warning' | 'default' {
  if (verb === 'approve') return 'success';
  if (verb === 'reject') return 'danger';
  if (verb === 'request_changes') return 'warning';
  return 'default';
}

export function RevisionHistoryPanel({
  currentCycle,
  selectedCycle,
  decisions = [],
  onSelectCycle,
}: RevisionHistoryPanelProps) {
  const { t, i18n } = useI18n('review');
  const locale = i18n.language;
  const { resolveUser } = useUserLabels();
  // Cycles are 0-indexed; render newest (current) first.
  const cycles = Array.from({ length: currentCycle + 1 }, (_, i) => currentCycle - i);

  const decisionsByCycle = useMemo(() => {
    const map = new Map<number, DecisionRecord[]>();
    for (const d of decisions) {
      const list = map.get(d.revisionCycle) ?? [];
      list.push(d);
      map.set(d.revisionCycle, list);
    }
    return map;
  }, [decisions]);

  return (
    <div className="space-y-1 p-3">
      <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold text-text">
        <History size={14} />
        {t('WORKSPACE.HISTORY.TITLE')}
      </h3>
      <ul className="space-y-1">
        {cycles.map((cycle) => {
          const isCurrent = cycle === currentCycle;
          const selected = cycle === selectedCycle;
          const cycleDecisions = decisionsByCycle.get(cycle) ?? [];
          return (
            <li key={cycle}>
              <button
                type="button"
                onClick={() => onSelectCycle(cycle)}
                aria-current={selected}
                className={clsx(
                  'flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
                  selected
                    ? 'bg-primary/10 text-text'
                    : 'text-text-secondary hover:bg-[var(--surface-bg-hover)]'
                )}
              >
                <span>{t('WORKSPACE.HISTORY.CYCLE', { cycle: cycle + 1 })}</span>
                {isCurrent ? (
                  <Badge variant="primary">{t('WORKSPACE.HISTORY.CURRENT')}</Badge>
                ) : (
                  <span className="flex items-center gap-1 text-xs text-text-secondary">
                    <Lock size={12} />
                    {t('WORKSPACE.HISTORY.READ_ONLY')}
                  </span>
                )}
              </button>
              {cycleDecisions.length > 0 && (
                <ul className="mb-1 ml-2 space-y-1 border-l border-border pl-3">
                  {cycleDecisions.map((d, i) => (
                    <li key={`${d.decidedAt ?? i}-${d.decidedBy}`} className="space-y-0.5 text-xs">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={decisionBadgeVariant(d.verb)}>
                          {t(`DECISION.${d.verb.toUpperCase()}`, { defaultValue: d.verb })}
                        </Badge>
                        <span className="font-medium text-text">{resolveUser(d.decidedBy)}</span>
                        {d.subjectKey && (
                          <span className="text-text-secondary" title={d.subjectKey}>
                            {t('WORKSPACE.HISTORY.SEGMENT', {
                              segment: subjectLabel(d.subjectKey),
                            })}
                          </span>
                        )}
                      </div>
                      {d.decidedAt && (
                        <p className="text-text-secondary">{formatDateTime(d.decidedAt, locale)}</p>
                      )}
                      {d.notes && <p className="whitespace-pre-line text-text">{d.notes}</p>}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** A decision's subject as the history shows it: its extent when the key carries one. */
function subjectLabel(subjectKey: string): string {
  const extent = parseKeyExtent(subjectKey);
  return extent ? describeExtent(extent) : subjectKey;
}
